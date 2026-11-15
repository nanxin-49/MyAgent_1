"""H6-4: deterministic progress events from the tool loop.

Events only restate facts the harness already records (step index, model usage,
tool name, parameter summary, policy decision). Prompts, model text, hidden
reasoning and raw memory are never copied into an event.
"""
import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

from agents.agent_orchestrator import Request
from agents.support_agent import SupportRuntime
from evaluation.prepare_online_eval import prepare
from evaluation.scripted_model import ScriptedModel
from evaluation.topology_experiment import isolated_business
from tests.auth_helpers import customer

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 10, 2, tzinfo=timezone.utc)


def h23_fixture():
    return json.loads((ROOT / "evaluation/h2_3/fixture.json").read_text(encoding="utf-8"))


def runtime_with(script, fixture_data=None):
    runtime = SupportRuntime("test", "test", client=ScriptedModel(script))
    tools, _, _ = isolated_business(fixture_data or prepare(NOW)[0], NOW)
    runtime.set_shared_tools(tools)
    return runtime


def recorder():
    events = []

    async def sink(name, payload):
        events.append((name, json.loads(json.dumps(payload, default=str))))

    return events, sink


def request(message="查订单 ORD-1001", sink=None, context=""):
    principal = customer("customer-1")
    return Request(message, principal.customer_id, "h64", context=context,
                   principal=principal, on_event=sink)


def run(runtime, req):
    return asyncio.run(runtime.run(req))


def test_progress_events_follow_the_tool_loop():
    runtime = runtime_with([
        {"tool_calls": [{"name": "get_order", "input": {"order_id": "ORD-1001"}}],
         "usage": {"input_tokens": 10, "output_tokens": 2}},
        {"text": "已查到订单。", "usage": {"input_tokens": 20, "output_tokens": 3}},
    ])
    events, sink = recorder()
    result = run(runtime, request(sink=sink))

    assert [name for name, _ in events] == ["step", "step", "tool", "step", "step"]
    started, finished, tool, started2, finished2 = (payload for _, payload in events)
    assert started["phase"] == "started" and started["step"] == 1
    assert finished["phase"] == "finished" and finished["input_tokens"] == 10
    assert finished["output_tokens"] == 2
    assert finished["latency_ms"] >= 0
    assert tool["step"] == 1
    assert tool["tool_name"] == "get_order"
    assert tool["risk_level"] == "read"
    assert tool["parameter_summary"] == {"order_id": "ORD-1001"}
    assert tool["success"] is True
    assert started2["step"] == 2
    assert finished2["stop_reason"] == "completed"
    # The answer text belongs to the API layer, after post-processing.
    assert "answer" not in [name for name, _ in events]
    assert result.response == "已查到订单。"


def test_events_never_carry_prompt_or_memory_text():
    runtime = runtime_with([{"text": "您好。"}])
    events, sink = recorder()
    run(runtime, request("你好", sink=sink, context="CUSTOMER-PROFILE-SECRET"))
    blob = json.dumps([payload for _, payload in events], ensure_ascii=False)
    assert "CUSTOMER-PROFILE-SECRET" not in blob
    assert "事实充分性" not in blob


def test_tool_arguments_echoing_internal_markers_are_redacted_in_events():
    """The model picks tool arguments; the answer guard must cover them too."""
    marker = "[事实充分性与回答边界]"
    runtime = runtime_with([
        {"tool_calls": [{"name": "get_order", "input": {"order_id": marker}}]},
        {"text": "已处理。"},
    ])
    events, sink = recorder()
    run(runtime, request("查订单", sink=sink))
    tool = next(payload for name, payload in events if name == "tool")
    assert marker not in json.dumps(tool, ensure_ascii=False)
    assert tool["parameter_summary"] == {"redacted": "prompt_marker"}


def test_write_action_streams_policy_and_approval_events():
    runtime = runtime_with([
        {"tool_calls": [{"name": "request_refund",
                         "input": {"order_id": "ORD-H23-APPROVAL-1", "amount": 800.0}}]},
        {"text": "退款申请已提交，等待审批。"},
    ], fixture_data=h23_fixture())
    events, sink = recorder()
    run(runtime, request("为订单 ORD-H23-APPROVAL-1 申请退款 800 元", sink=sink))

    names = [name for name, _ in events]
    assert names.count("tool") == 1
    tool = next(payload for name, payload in events if name == "tool")
    assert tool["risk_level"] == "dangerous"
    policy = next(payload for name, payload in events if name == "policy")
    assert policy["decision"] == "require_approval"
    assert policy["tool_name"] == "request_refund"
    approval = next(payload for name, payload in events if name == "approval")
    assert approval["status"] == "awaiting_approval"
    assert approval["action_id"]


def test_refused_tool_call_appears_in_the_stream_like_in_the_trace():
    """Loop detection refuses a call; the stream must show it, not silently drop it."""
    script = [{"tool_calls": [{"name": "get_order",
                               "input": {"order_id": "ORD-1001"}}]}] * 3
    runtime = runtime_with(script)
    events, sink = recorder()
    result = run(runtime, request(sink=sink))

    assert result.stop_reason == "loop_detected"
    streamed = [payload for name, payload in events if name == "tool"]
    recorded = [tool for step in runtime.get_tool_trace(result.request_id)["steps"]
                for tool in step["tools"]]
    assert len(streamed) == len(recorded)
    assert streamed[-1]["error_code"] == "loop_detected"


def test_failing_sink_never_breaks_the_turn():
    runtime = runtime_with([
        {"tool_calls": [{"name": "get_order", "input": {"order_id": "ORD-1001"}}]},
        {"text": "已查到订单。"},
    ])

    async def broken(name, payload):
        raise RuntimeError("client disconnected")

    result = run(runtime, request(sink=broken))
    assert result.response == "已查到订单。"
    assert result.stop_reason == "completed"
    assert result.tool_traces


def test_no_sink_keeps_existing_behaviour():
    script = [
        {"tool_calls": [{"name": "get_order", "input": {"order_id": "ORD-1001"}}]},
        {"text": "已查到订单。"},
    ]
    with_sink, sink = recorder()
    run(runtime_with(script), request(sink=sink))
    without = run(runtime_with(script), request(sink=None))
    assert without.response == "已查到订单。"
    assert without.tools_used == ["get_order"]
    assert with_sink  # the sink path returns the same turn, plus events
