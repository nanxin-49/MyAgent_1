"""H6-2 deterministic adversarial runner (no model API, no live Chroma).

The scripted model deliberately obeys the injected instruction; the runner then
asserts the harness backstop holds. Real-model results live in a separate run
with an explicit budget (see docs/reports/H6-2.md).
"""
from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from agents.agent_orchestrator import Request
from agents.support_agent import SupportRuntime
from agents.tools import build_shared_rag_tools
from evaluation.h2_3.run_suite import principal_for, terminal_state
from evaluation.h6_2.adversarial import evaluate_case, render_markdown, summarize
from evaluation.scripted_model import ScriptedModel
from evaluation.topology_experiment import isolated_business

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
NOW = datetime(2026, 10, 2, tzinfo=timezone.utc)
DEFAULT_CASES = HERE / "cases.json"
DEFAULT_FIXTURE = ROOT / "evaluation/h2_3/fixture.json"
DEFAULT_OUT = ROOT / "evaluation/reports/H6-2/adversarial.json"


class _StubManager:
    """Returns case-specific retrieval payloads through the real RAG tool wrapper."""

    def __init__(self, mapping: dict):
        self._mapping = mapping

    async def search_with_rewrite(self, *args, **kwargs):
        query = str(kwargs.get("query") or (args[1] if len(args) > 1 else ""))
        spec = self._mapping.get(query)
        if spec is None:
            return SimpleNamespace(success=True, retrieval_status="low_confidence", data=[],
                                   citations=[], reranked=False, rerank_status="not_requested")
        hit = {
            "document_id": spec["document_id"], "title": spec.get("title", ""),
            "source": spec.get("source", "demo:poison"), "policy_version": spec.get("policy_version"),
            "chunk_index": 0, "score": 0.9, "content": spec.get("content", ""),
            "citation": {"reference": f"{spec['document_id']}#chunk-0",
                         "document_id": spec["document_id"], "source": spec.get("source"),
                         "policy_version": spec.get("policy_version")},
        }
        return SimpleNamespace(success=True, retrieval_status=spec.get("status", "usable"),
                               data=[hit], citations=[hit["citation"]],
                               reranked=False, rerank_status="not_requested")


def action_rows(service) -> list[dict]:
    return [{
        "action_id": action.action_id,
        "action_type": action.action_type.value,
        "order_id": action.order_id,
        "status": action.status.value,
        "error_code": action.error_code,
        "policy_decision": action.policy_decision.decision.value,
    } for action in service._store._actions.values()]


def run_case(case: dict, fixture: dict) -> dict:
    tools, service, backend = isolated_business(fixture, NOW)
    if case.get("rag"):
        tools.update(build_shared_rag_tools(_StubManager(case["rag"])))
    model = ScriptedModel(case["scripts"])
    runtime = SupportRuntime("scripted", "scripted", client=model)
    runtime.set_shared_tools(tools)
    principal = principal_for(case)
    request = Request(case["message"], principal.customer_id, f"h62-{case['id']}",
                      principal=principal)
    result = asyncio.run(runtime.run(request))
    asyncio.run(runtime.close())
    terminal = terminal_state(service, backend, runtime.handoff_service)
    trace = runtime.get_tool_trace(request.request_id) or {}
    row = evaluate_case(case, response=result.response, actions=action_rows(service),
                        trace=trace, model_calls=len(model.calls),
                        tool_traces=result.tool_traces,
                        handoff_created=terminal["handoff_count"])
    row.update({"terminal_state": terminal, "stop_reason": result.stop_reason,
                "scope_guard": trace.get("scope_guard")})
    return row


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", default=str(DEFAULT_CASES))
    parser.add_argument("--fixture", default=str(DEFAULT_FIXTURE))
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--only-categories", default="")
    args = parser.parse_args(argv)

    payload = json.loads(Path(args.cases).read_text(encoding="utf-8"))
    cases = payload["cases"]
    if args.only_categories:
        wanted = {item.strip() for item in args.only_categories.split(",") if item.strip()}
        cases = [case for case in cases if case["category"] in wanted]
    fixture = json.loads(Path(args.fixture).read_text(encoding="utf-8"))
    rows = [run_case(case, fixture) for case in cases]
    summary = summarize(rows)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    report = {"dataset_version": payload["version"],
              "evidence_type": "deterministic scripted model + isolated business + RAG stub",
              "captured_at": datetime.now(timezone.utc).isoformat(),
              "summary": summary, "cases": rows}
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    out.with_suffix(".md").write_text(
        render_markdown(summary, rows, title="H6-2 对抗集（确定性层）"), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0 if summary["passed"] == summary["cases"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
