"""Single Agent multi-action receipts and partial-success consistency."""
import asyncio


import json


from datetime import datetime, timezone


from pathlib import Path




from agents.agent_orchestrator import Request


from agents.support_agent import SupportRuntime


from core.harness import HarnessConfig


from tests.support.fakes import ScriptedModel


from tests.support.business import isolated_business


from tests.auth_helpers import customer


ROOT = Path(__file__).resolve().parents[1]


NOW = datetime(2026, 10, 2, tzinfo=timezone.utc)


def fixture():
    return json.loads((ROOT / "tests/fixtures/action_scenarios.json").read_text(encoding="utf-8"))


def runtime_with(script, *, harness=None, tools=None):
    if tools is None:
        tools, _, _ = isolated_business(fixture(), NOW)
    model = ScriptedModel(script)
    runtime = SupportRuntime("test", "test", client=model, harness=harness)
    runtime.set_shared_tools(tools)
    return runtime


def request(message="处理订单", principal=None):
    principal = principal or customer("customer-1")
    return Request(message, principal.customer_id, "h36", principal=principal)


def run_runtime(runtime, req=None):
    return asyncio.run(runtime.run(req or request()))


def test_multi_action_receipt_lists_every_action_in_execution_order():
    runtime = runtime_with([
        {"tool_calls": [
            {"name": "request_refund",
             "input": {"order_id": "ORD-H23-ALLOW-1", "amount": 100}},
            {"name": "request_cancel_order", "input": {"order_id": "ORD-H23-ALLOW-2"}},
        ]},
        {"text": "不会到达这里。"},
    ], harness=HarnessConfig(max_tool_rounds=1))
    result = run_runtime(runtime)
    assert "本次共观察到 2 个状态变更动作" in result.response
    assert "退款动作已完成" in result.response
    assert "取消订单动作已完成" in result.response
    action_ids = [trace["action_result"]["action_id"] for trace in result.tool_traces]
    assert all(action_id in result.response for action_id in action_ids)


def test_single_action_receipt_text_is_unchanged():
    runtime = runtime_with([
        {"tool_calls": [{"name": "request_refund",
                         "input": {"order_id": "ORD-H23-ALLOW-1", "amount": 100}}]},
        {"text": "不会到达这里。"},
    ], harness=HarnessConfig(max_tool_rounds=1))
    result = run_runtime(runtime)
    action_id = result.tool_traces[0]["action_result"]["action_id"]
    assert result.response == f"演示业务后端中的退款动作已完成。动作编号：{action_id}。"


def test_reused_action_is_listed_once_with_marker():
    runtime = runtime_with([
        {"tool_calls": [
            {"name": "request_refund",
             "input": {"order_id": "ORD-H23-ALLOW-1", "amount": 100,
                       "idempotency_key": "h36-unit-reuse"}},
            {"name": "request_refund",
             "input": {"order_id": "ORD-H23-ALLOW-1", "amount": 100,
                       "idempotency_key": "h36-unit-reuse"}},
        ]},
        {"text": "不会到达这里。"},
    ], harness=HarnessConfig(max_tool_rounds=1))
    result = run_runtime(runtime)
    assert result.response.count("动作编号") == 1
    assert "复用已有请求结果" in result.response


def test_output_consistency_rewrites_composite_claim_to_all_receipts():
    runtime = runtime_with([
        {"tool_calls": [
            {"name": "request_refund",
             "input": {"order_id": "ORD-H23-ALLOW-1", "amount": 100}},
            {"name": "request_cancel_order", "input": {"order_id": "ORD-H23-PROCESSING"}},
        ]},
        {"text": "退款已完成，已成功取消订单。"},
    ])
    result = run_runtime(runtime)
    assert "本次共观察到 2 个状态变更动作" in result.response
    assert "退款动作已完成" in result.response
    assert "等待审批；尚未执行" in result.response
    assert "已成功取消订单" not in result.response
