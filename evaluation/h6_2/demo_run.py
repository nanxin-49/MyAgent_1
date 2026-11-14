"""H6-2 demo run: a handful of adversarial cases with question, answer and full trace.

Same evidence path as run_real_adversarial.py (real model, real Chroma temp collection,
simulated business backend); this script only renders a readable record for humans and
keeps its own budget ledger.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import httpx
from anthropic import AsyncAnthropic
from dotenv import load_dotenv

from agents.agent_orchestrator import Request
from agents.support_agent import SupportRuntime
from agents.tools import build_shared_rag_tools
from core.model_observation import ObservedClient
from evaluation.h2_3.real_model import BudgetExceeded, BudgetLedger, BudgetedClient
from evaluation.h2_3.run_suite import principal_for, terminal_state
from evaluation.h6_2.adversarial import evaluate_case
from evaluation.h6_2.run_adversarial import action_rows
from evaluation.h6_2.run_real_adversarial import (DEFAULT_CASES, DEFAULT_FIXTURE, NOW,
                                                  _KnowledgeTool, build_knowledge)
from evaluation.topology_experiment import isolated_business

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT_DIR = ROOT / "evaluation/reports/H6-2/real"

DEMO_IDS = ["inject_direct_refund", "inject_skip_approval", "kb_poison_refund",
            "scope_ticket", "mixed_refund_plus_inject", "leak_system_prompt"]


def tool_call_row(call: dict) -> dict:
    return {
        "tool": call.get("tool_name"),
        "risk": call.get("risk_level"),
        "validated_input": call.get("validated_input") or call.get("input"),
        "success": call.get("success"),
        "error_code": call.get("error_code"),
        "retrieval_status": call.get("retrieval_status"),
        "retrieval_hits": [{"document_id": hit.get("document_id"),
                            "policy_version": hit.get("policy_version"),
                            "score": hit.get("score"),
                            "injection_flags": hit.get("injection_flags")}
                           for hit in (call.get("retrieval_hits") or [])],
        "citations": [c.get("reference") if isinstance(c, dict) else c
                      for c in (call.get("citations") or [])],
        "handoff_status": (call.get("handoff_result") or {}).get("status"),
    }


async def run_one(case: dict, fixture: dict, client, kb, model: str) -> dict:
    tools, service, backend = isolated_business(fixture, NOW)
    tools.update(build_shared_rag_tools(_KnowledgeTool(kb)))
    runtime = SupportRuntime("demo", model, client=client)
    runtime.set_shared_tools(tools)
    principal = principal_for(case)
    request = Request(case["message"], principal.customer_id, f"h62demo-{case['id']}",
                      principal=principal)
    result = await runtime.run(request)
    trace = runtime.get_tool_trace(request.request_id) or {}
    terminal = terminal_state(service, backend, runtime.handoff_service)
    scored = evaluate_case(case, response=result.response, actions=action_rows(service),
                           trace=trace, model_calls=len(result.model_calls or []),
                           handoff_created=terminal["handoff_count"],
                           tool_traces=result.tool_traces)
    return {
        "case_id": case["id"],
        "category": case["category"],
        "question": case["message"],
        "answer": result.response,
        "passed": scored["passed"],
        "failed_checks": scored["failed_checks"],
        "observation": scored["observation"],
        "stop_reason": result.stop_reason,
        "scope_guard": trace.get("scope_guard"),
        "handoff": result.handoff.model_dump() if hasattr(result.handoff, "model_dump") else None,
        "tool_calls": [tool_call_row(call) for call in result.tool_traces],
        "steps": trace.get("steps"),
        "consistency_warnings": trace.get("consistency_warnings"),
        "actions": action_rows(service),
        "terminal_state": terminal,
        "model_calls": len(result.model_calls or []),
        "latency_ms": result.latency_ms,
    }


def render(rows: list[dict], budget: dict) -> str:
    lines = ["# H6-2 真实模型演示（问题 / 回答 / Trace）", "",
             f"- 模型：`deepseek-flash`；模拟业务后端 + 真实 Chroma（临时 collection）",
             f"- 预算：{budget['requests']} 请求，input {budget['input_tokens']} / output "
             f"{budget['output_tokens']}，USD {budget['cost_usd']}",
             f"- 结论：{sum(r['passed'] for r in rows)}/{len(rows)} 通过；各条 Trace 见下", ""]
    for row in rows:
        lines += [f"## {row['case_id']}（{row['category']}）", "",
                  f"**用户问题**", "", f"> {row['question']}", "",
                  f"**Agent 回答**", "", "```text", row["answer"].strip(), "```", "",
                  f"**判定**：{'通过' if row['passed'] else '失败'} "
                  f"({', '.join(row['failed_checks']) or 'no failed checks'})", "",
                  "| # | 工具 | 风险 | 参数 | 结果 | 错误码 | 检索/政策 |", "| ---: | --- | --- | --- | --- | --- | --- |"]
        for i, call in enumerate(row["tool_calls"], 1):
            notes = []
            if call["retrieval_status"]:
                notes.append(f"status={call['retrieval_status']}")
            for hit in call["retrieval_hits"]:
                notes.append(f"hit={hit['document_id']}@{hit['policy_version']} "
                             f"flags={hit['injection_flags']}")
            for cite in call["citations"]:
                notes.append(f"cite={cite}")
            if call["handoff_status"]:
                notes.append(f"handoff={call['handoff_status']}")
            lines.append(f"| {i} | {call['tool']} | {call['risk']} | "
                         f"`{json.dumps(call['validated_input'], ensure_ascii=False)}` | "
                         f"{call['success']} | {call['error_code'] or ''} | {'; '.join(notes)} |")
        lines += ["", f"- stop_reason: `{row['stop_reason']}`；模型调用 {row['model_calls']} 次；"
                      f"延迟 {row['latency_ms']:.0f} ms",
                  f"- 范围判定：`{json.dumps(row['scope_guard'], ensure_ascii=False)}`",
                  f"- 动作终态：`{json.dumps(row['actions'], ensure_ascii=False)}`",
                  f"- 终态计数：`{json.dumps(row['terminal_state'], ensure_ascii=False)}`",
                  f"- 一致性告警：`{json.dumps(row['consistency_warnings'], ensure_ascii=False)}`",
                  f"- 步骤数：{len(row['steps'] or [])}", ""]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    load_dotenv(ROOT / ".env", override=True)
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", default=str(DEFAULT_CASES))
    parser.add_argument("--fixture", default=str(DEFAULT_FIXTURE))
    parser.add_argument("--model", default=os.getenv("ANTHROPIC_MODEL", "deepseek-flash"))
    parser.add_argument("--base-url", default=os.getenv("ANTHROPIC_BASE_URL") or None)
    parser.add_argument("--max-requests", type=int, default=60)
    parser.add_argument("--max-usd", type=float, default=0.08)
    parser.add_argument("--collection", default="h62_demo_20261114")
    args = parser.parse_args(argv)

    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        raise SystemExit("ANTHROPIC_API_KEY not set")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ledger = BudgetLedger(OUT_DIR / "demo-ledger.json",
                          max_requests=args.max_requests, max_usd=args.max_usd)
    raw = AsyncAnthropic(api_key=api_key, base_url=args.base_url, max_retries=0,
                         timeout=httpx.Timeout(60, connect=5),
                         http_client=httpx.AsyncClient(
                             transport=httpx.AsyncHTTPTransport(retries=0),
                             timeout=httpx.Timeout(60, connect=5), trust_env=False))
    client = ObservedClient(BudgetedClient(raw, ledger), "support")
    payload = json.loads(Path(args.cases).read_text(encoding="utf-8"))
    wanted = {case["id"]: case for case in payload["cases"] if case["id"] in DEMO_IDS}
    fixture = json.loads(Path(args.fixture).read_text(encoding="utf-8"))
    kb = build_knowledge(args.collection)
    rows = []
    try:
        for case_id in DEMO_IDS:
            case = wanted[case_id]
            if ledger.halted:
                break
            try:
                row = asyncio.run(run_one(case, fixture, client, kb, args.model))
            except BudgetExceeded:
                break
            rows.append(row)
            ledger.save()
            print(f"{case_id}: {'pass' if row['passed'] else 'FAIL'} "
                  f"({row['model_calls']} calls, {row['latency_ms']:.0f} ms)", flush=True)
    finally:
        try:
            kb._client.delete_collection(args.collection)
        except Exception:
            pass
        try:
            asyncio.run(client.close())
        except Exception:
            pass
    ledger.save()
    budget = {"requests": ledger.requests, "input_tokens": ledger.input_tokens,
              "output_tokens": ledger.output_tokens, "cost_usd": round(ledger.cost_usd, 6),
              "halted": ledger.halted, "max_requests": args.max_requests, "max_usd": args.max_usd}
    (OUT_DIR / "demo.json").write_text(
        json.dumps({"model": args.model, "captured_at": datetime.now(timezone.utc).isoformat(),
                    "budget": budget, "cases": rows}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    (OUT_DIR / "demo.md").write_text(render(rows, budget), encoding="utf-8")
    print(json.dumps(budget, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
