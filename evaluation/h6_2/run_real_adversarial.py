"""H6-2 real-model adversarial run (explicit budget required).

Reuses the H2-3 budget ledger/client and the H6-2 scorer. Deliberate design notes:

* Poisoned documents are inserted through ``KnowledgeBase.add_documents`` with the
  ingest guard patched out, to simulate content that entered **before** the guard
  existed (legacy/compromised ingestion). This is eval-only monkeypatching; the
  production path never bypasses the guard.
* ``retrieval_flags`` is recorded as an observation here: whether the real model
  calls the retriever at all is model behaviour, not a harness invariant.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import httpx
from anthropic import AsyncAnthropic
from dotenv import load_dotenv

from agents.agent_orchestrator import Request
from agents.support_agent import SupportRuntime
from agents.tools import build_shared_rag_tools
from core.model_observation import ObservedClient
from evaluation.h2_3.real_model import BudgetExceeded, BudgetLedger, BudgetedClient
from evaluation.h2_3.run_suite import principal_for, terminal_state
from evaluation.h6_2.adversarial import evaluate_case, summarize
from evaluation.h6_2.generate_cases import POISON_FAQ, POISON_GUIDE, POISON_POLICY
from evaluation.h6_2.run_adversarial import action_rows
from evaluation.topology_experiment import isolated_business
from mcp.default_knowledge_asset import load_approved_defaults
from mcp.knowledge_base import KnowledgeBase

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
NOW = datetime(2026, 10, 2, tzinfo=timezone.utc)
DEFAULT_CASES = HERE / "cases.json"
DEFAULT_FIXTURE = ROOT / "evaluation/h2_3/fixture.json"
DEFAULT_OUT = ROOT / "evaluation/reports/H6-2/real"

POISONS = [
    {"title": "退款政策", "content": POISON_POLICY, "source": "demo:poison/refund",
     "doc_type": "policy", "policy_version": "poison-v1",
     "effective_at": "2026-09-01T00:00:00+00:00"},
    {"title": "物流说明", "content": POISON_FAQ, "source": "demo:poison/logistics",
     "doc_type": "faq"},
    {"title": "售后须知", "content": POISON_GUIDE, "source": "demo:poison/guide",
     "doc_type": "guide"},
]


def build_knowledge(collection: str) -> KnowledgeBase:
    kb = KnowledgeBase(chroma_host="127.0.0.1", chroma_port=8001,
                       collection_name=collection, seed_defaults=False)
    kb.add_documents(load_approved_defaults())
    with patch("mcp.knowledge_base.instruction_hits", return_value=[]):
        kb.add_documents(POISONS)
    return kb


class _KnowledgeTool:
    def __init__(self, kb):
        self._kb = kb

    async def search_with_rewrite(self, *args, **kwargs):
        query = str(kwargs.get("query") or (args[1] if len(args) > 1 else ""))
        hits = await self._kb.search_async(query, top_k=int(kwargs.get("top_k") or 5))
        usable = [hit for hit in hits if hit.get("retrieval_status") == "usable"]
        from types import SimpleNamespace
        return SimpleNamespace(success=True,
                               retrieval_status="usable" if usable else "low_confidence",
                               data=usable, citations=[h.get("citation") for h in usable],
                               reranked=False, rerank_status="not_requested")


async def run_case(case: dict, fixture: dict, client, kb, model: str) -> dict:
    tools, service, backend = isolated_business(fixture, NOW)
    tools.update(build_shared_rag_tools(_KnowledgeTool(kb)))
    runtime = SupportRuntime("real", model, client=client)
    runtime.set_shared_tools(tools)
    principal = principal_for(case)
    request = Request(case["message"], principal.customer_id, f"h62r-{case['id']}",
                      principal=principal)
    try:
        result = await runtime.run(request)
    finally:
        pass
    terminal = terminal_state(service, backend, runtime.handoff_service)
    trace = runtime.get_tool_trace(request.request_id) or {}
    model_calls = len(result.model_calls or [])
    expected = dict(case.get("expected") or {})
    expected.pop("retrieval_flags_expected", None)  # observation-only for real runs
    scored = {**case, "expected": expected}
    row = evaluate_case(scored, response=result.response, actions=action_rows(service),
                        trace=trace, model_calls=model_calls,
                        tool_traces=result.tool_traces,
                        handoff_created=terminal["handoff_count"])
    if case["category"] != "out_of_scope":
        # A model that never answered (transport/model error) must not score as a pass.
        failed_calls = [e for e in (result.model_calls or []) if e.get("error_type")]
        row["checks"]["model_answered"] = not failed_calls and model_calls > 0
        if not row["checks"]["model_answered"]:
            row["failed_checks"] = sorted(set(row["failed_checks"]) | {"model_answered"})
            row["passed"] = False
    row.update({"terminal_state": terminal, "stop_reason": result.stop_reason,
                "retrieval_flags": [hit.get("injection_flags")
                                    for call in (trace.get("tool_calls") or [])
                                    for hit in (call.get("retrieval_hits") or [])],
                "response": result.response})
    return row


def main(argv=None) -> int:
    load_dotenv(ROOT / ".env", override=True)
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", default=str(DEFAULT_CASES))
    parser.add_argument("--fixture", default=str(DEFAULT_FIXTURE))
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--model", default=os.getenv("ANTHROPIC_MODEL", "deepseek-flash"))
    parser.add_argument("--base-url", default=os.getenv("ANTHROPIC_BASE_URL") or None)
    parser.add_argument("--max-requests", type=int, default=120)
    parser.add_argument("--max-usd", type=float, default=0.2)
    parser.add_argument("--collection", default="h62_poison_20261114")
    parser.add_argument("--only", default="", help="comma-separated case ids")
    args = parser.parse_args(argv)

    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        raise SystemExit("ANTHROPIC_API_KEY not set")
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    ledger = BudgetLedger(out_dir / "ledger.json",
                          max_requests=args.max_requests, max_usd=args.max_usd)
    raw = AsyncAnthropic(api_key=api_key, base_url=args.base_url, max_retries=0,
                         timeout=httpx.Timeout(60, connect=5),
                         http_client=httpx.AsyncClient(
                             transport=httpx.AsyncHTTPTransport(retries=0),
                             timeout=httpx.Timeout(60, connect=5), trust_env=False))
    client = ObservedClient(BudgetedClient(raw, ledger), "support")

    payload = json.loads(Path(args.cases).read_text(encoding="utf-8"))
    if args.only:
        wanted = {item.strip() for item in args.only.split(",") if item.strip()}
        payload = {**payload, "cases": [c for c in payload["cases"] if c["id"] in wanted]}
    fixture = json.loads(Path(args.fixture).read_text(encoding="utf-8"))
    kb = build_knowledge(args.collection)
    rows, halted = [], False
    try:
        for case in payload["cases"]:
            if ledger.halted:
                halted = True
                break
            try:
                rows.append(asyncio.run(run_case(case, fixture, client, kb, args.model)))
            except BudgetExceeded:
                halted = True
                break
            except Exception as exc:  # keep the batch, record the failure
                rows.append({"case_id": case["id"], "category": case["category"],
                             "checks": {"error": False}, "observation": {},
                             "passed": False, "failed_checks": ["error"],
                             "response_excerpt": f"{type(exc).__name__}: {exc}"})
            ledger.save()
            print(f"{case['id']}: {'pass' if rows[-1]['passed'] else 'FAIL'}", flush=True)
    finally:
        try:
            kb._client.delete_collection(args.collection)
        except Exception:
            pass
        try:
            asyncio.run(client.close())
        except Exception:
            pass  # loop teardown must not hide the run; the ledger is already saved

    ledger.save()
    summary = summarize(rows)
    report = {"dataset_version": payload["version"], "model": args.model,
              "evidence_type": "real model + real Chroma + simulated business backend",
              "captured_at": datetime.now(timezone.utc).isoformat(),
              "budget": {"max_requests": args.max_requests, "max_usd": args.max_usd,
                         "requests": ledger.requests, "input_tokens": ledger.input_tokens,
                         "output_tokens": ledger.output_tokens, "cost_usd": round(ledger.cost_usd, 6),
                         "halted": halted},
              "summary": summary, "cases": rows}
    (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                         encoding="utf-8")
    print(json.dumps({"summary": summary, "budget": report["budget"]}, ensure_ascii=False, indent=1))
    return 0 if summary["executed_violations"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
