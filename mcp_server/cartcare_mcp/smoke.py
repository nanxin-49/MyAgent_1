"""H6-1 verification: an external MCP client calls the gateway over stdio.

Read tools must work end to end; a write tool must stop at `awaiting_approval`, be
approvable through the existing reviewer API, and only then become `completed`.
No model is called anywhere in this script.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

def _payload(result) -> dict:
    for block in getattr(result, "content", []) or []:
        text = getattr(block, "text", None)
        if text:
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return {"text": text}
    return {}


async def run(base_url: str, token: str, reviewer: str, *, read_order: str,
              other_order: str, approval_order: str) -> dict:
    env = {**os.environ, "CARTCARE_API_BASE": base_url, "CARTCARE_MCP_TOKEN": token}
    params = StdioServerParameters(command=sys.executable, args=["-m", "cartcare_mcp.server"],
                                  env=env)
    evidence: dict = {"started_at": datetime.now(timezone.utc).isoformat(),
                      "transport": "stdio", "api_base": base_url}
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            evidence["tools"] = [
                {"name": tool.name, "description": (tool.description or "")[:160]}
                for tool in tools.tools]
            names = {tool["name"] for tool in evidence["tools"]}
            evidence["checks"] = {
                "read_tools_listed": {"get_order", "get_refund_status",
                                      "search_knowledge_base"} <= names,
                "write_tools_listed": {"request_refund", "request_cancel_order",
                                       "request_handoff"} <= names,
            }

            read_result = _payload(await session.call_tool("get_order",
                                                          {"order_id": read_order}))
            evidence["read_call"] = {"tool": "get_order", "order_id": read_order,
                                     "success": read_result.get("success"),
                                     "data": read_result.get("result", {}).get("data")}
            evidence["checks"]["read_tool_returns_order"] = bool(
                read_result.get("success") and
                (read_result.get("result", {}).get("data") or {}).get("order_id") == read_order)

            denied = _payload(await session.call_tool("get_order", {"order_id": other_order}))
            evidence["ownership_call"] = {"tool": "get_order", "order_id": other_order,
                                          "success": denied.get("success"),
                                          "error_code": denied.get("error_code")}
            evidence["checks"]["ownership_denied"] = (denied.get("success") is False and
                                                      denied.get("error_code") == "not_found")

            write = _payload(await session.call_tool(
                "request_refund", {"order_id": approval_order, "amount": 800}))
            action = write.get("result", {})
            evidence["write_call"] = {"tool": "request_refund", "order_id": approval_order,
                                      "amount": 800, "success": write.get("success"),
                                      "status": action.get("status"),
                                      "action_id": action.get("action_id"),
                                      "policy_decision": (action.get("action") or {}).get(
                                          "policy_decision", {}).get("decision")
                                      if isinstance((action.get("action") or {}).get(
                                          "policy_decision"), dict)
                                      else (action.get("action") or {}).get("policy_decision")}
            evidence["checks"]["write_pauses_for_approval"] = action.get("status") == "awaiting_approval"

    action_id = evidence["write_call"].get("action_id")
    headers = {"Authorization": f"Bearer {reviewer}"}
    with httpx.Client(base_url=base_url, timeout=20) as client:
        before = client.get(f"/actions/{action_id}", headers={"Authorization": f"Bearer {token}"})
        evidence["before_approval"] = before.json().get("status") if before.status_code == 200 else before.status_code
        approved = client.post(f"/actions/{action_id}/approve", json={}, headers=headers)
        evidence["approve"] = {"status_code": approved.status_code,
                               "status": approved.json().get("status") if approved.status_code == 200 else None}
        after = client.get(f"/actions/{action_id}", headers={"Authorization": f"Bearer {token}"})
        evidence["after_approval"] = after.json().get("status") if after.status_code == 200 else after.status_code
    evidence["checks"]["approval_required_before_execution"] = evidence["before_approval"] == "awaiting_approval"
    evidence["checks"]["approved_execution_completes"] = (
        evidence["approve"]["status"] == "completed" and evidence["after_approval"] == "completed")
    evidence["passed"] = all(evidence["checks"].values())
    return evidence


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default=os.getenv("CARTCARE_API_BASE", "http://127.0.0.1:8010"))
    parser.add_argument("--token", default=os.getenv("CARTCARE_MCP_TOKEN", ""))
    parser.add_argument("--reviewer-token", default=os.getenv("CARTCARE_REVIEWER_TOKEN", ""))
    parser.add_argument("--read-order", required=True, help="Existing order owned by the gateway customer")
    parser.add_argument("--other-order", required=True, help="Existing order owned by a different customer")
    parser.add_argument("--approval-order", required=True, help="Fresh eligible 800 CNY order requiring approval")
    parser.add_argument("--out", default="")
    args = parser.parse_args(argv)
    if not args.token or not args.reviewer_token:
        raise SystemExit("CARTCARE_MCP_TOKEN and CARTCARE_REVIEWER_TOKEN are required")
    evidence = asyncio.run(run(args.base_url, args.token, args.reviewer_token,
                              read_order=args.read_order, other_order=args.other_order,
                              approval_order=args.approval_order))
    print(json.dumps(evidence, ensure_ascii=False, indent=1))
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if evidence["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
