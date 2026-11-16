"""H6-4: POST /chat/stream — ordered SSE progress frames, validated answer.

The answer frame is produced only after the same post-processing /chat applies
(output consistency, prompt-marker guard, citation rendering). A disconnected
client must not cancel the business turn.
"""
import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("authenticated_http")

from fastapi.testclient import TestClient

from agents.support_agent import SupportRuntime
from api import main
from evaluation.prepare_online_eval import prepare
from evaluation.scripted_model import ScriptedModel
from evaluation.topology_experiment import isolated_business
from tests.test_support_production import EmptyMemory

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 10, 2, tzinfo=timezone.utc)


def h23_fixture():
    return json.loads((ROOT / "evaluation/h2_3/fixture.json").read_text(encoding="utf-8"))


def frames(body):
    """Parse an SSE body into [(event, payload)]."""
    parsed = []
    for block in body.split("\n\n"):
        if not block.strip():
            continue
        name, data = None, None
        for line in block.splitlines():
            if line.startswith("event: "):
                name = line[len("event: "):]
            elif line.startswith("data: "):
                data = json.loads(line[len("data: "):])
        if name is not None:
            parsed.append((name, data))
    return parsed


@pytest.fixture()
def streamed(monkeypatch):
    def setup(script, memory=None, fixture_data=None):
        runtime = SupportRuntime("test", "test", client=ScriptedModel(script))
        tools, service, _ = isolated_business(fixture_data or prepare(NOW)[0], NOW)
        runtime.set_shared_tools(tools)
        memory = memory or EmptyMemory()
        monkeypatch.setattr(main, "_orchestrator", runtime)
        monkeypatch.setattr(main, "_memory", memory)
        monkeypatch.setattr(main, "_action_service", service)
        monkeypatch.setattr(main, "_checkpoint_service", None)
        monkeypatch.setattr(main, "_intent_label_store", None)
        return TestClient(main.app, headers={"Authorization": "Bearer test-customer-1"}), memory
    return setup


def read(http, message="查订单 ORD-1001"):
    with http.stream("POST", "/chat/stream", json={"message": message}) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers.get("cache-control") == "no-cache"
        body = "".join(response.iter_text())
    return frames(body)


def test_stream_emits_ordered_frames_and_ends_with_final(streamed):
    http, memory = streamed([
        {"tool_calls": [{"name": "get_order", "input": {"order_id": "ORD-1001"}}]},
        {"text": "已查到订单。"},
    ])
    events = read(http)
    names = [name for name, _ in events]

    assert names[0] == "request"
    assert names.count("tool") == 1
    assert names.count("answer") == 1      # exactly once, after post-processing
    assert names[-3:] == ["stop", "answer", "final"]
    assert names.index("tool") < names.index("answer")
    assert [payload for name, payload in events if name == "stop"][0]["stop_reason"] == "completed"

    request_frame = events[0][1]
    assert request_frame["request_id"]
    assert request_frame["conv_id"]
    assert request_frame["event_version"] == 1

    answer = events[-2][1]
    assert answer["text"] == "已查到订单。"
    final = events[-1][1]
    assert final["response"] == "已查到订单。"
    assert final["request_id"] == request_frame["request_id"]
    assert final["tools_used"] == ["get_order"]

    # The business turn completes even though the stream has ended.
    assert [w[2].value for w in memory.writes] == ["user", "assistant"]


def test_answer_frame_carries_post_processed_text(streamed):
    raw = "退款已完成，款项已到账。"
    http, _ = streamed([
        {"tool_calls": [{"name": "request_refund",
                         "input": {"order_id": "ORD-H23-APPROVAL-1", "amount": 800.0}}]},
        {"text": raw},
    ], fixture_data=h23_fixture())
    events = read(http, "为订单 ORD-H23-APPROVAL-1 申请退款 800 元")
    answer = [payload for name, payload in events if name == "answer"][0]

    assert answer["text"] != raw
    assert "已到账" not in answer["text"]
    approval = [payload for name, payload in events if name == "approval"][0]
    assert approval["status"] == "awaiting_approval"
    stop = [payload for name, payload in events if name == "stop"][0]
    assert stop["stop_reason"] == "awaiting_approval"


def test_stream_and_chat_return_the_same_turn(streamed):
    turn = [
        {"tool_calls": [{"name": "get_order", "input": {"order_id": "ORD-1001"}}]},
        {"text": "已查到订单。"},
    ]
    script = turn + turn  # one scripted turn per endpoint call
    http, _ = streamed(script)
    streamed_final = read(http)[-1][1]
    plain = http.post("/chat", json={"message": "查订单 ORD-1001"}).json()

    # Whole payload, not a few fields: /chat and the final frame are the same
    # contract. Only per-run identifiers and timing can differ.
    assert set(streamed_final) == set(plain)
    for volatile in ("conv_id", "request_id", "latency_ms"):
        assert streamed_final.pop(volatile) is not None
        plain.pop(volatile)
    assert streamed_final == plain


def test_final_frame_serialises_timestamps_exactly_like_chat(streamed):
    """A turn carrying actions has datetimes and Decimals; the frame must match /chat."""
    turn = [
        {"tool_calls": [{"name": "request_refund",
                         "input": {"order_id": "ORD-H23-APPROVAL-1", "amount": 800.0}}]},
        {"text": "退款申请已提交，等待审批。"},
    ]
    http, _ = streamed(turn + turn, fixture_data=h23_fixture())
    message = "为订单 ORD-H23-APPROVAL-1 申请退款 800 元"
    final = read(http, message)[-1][1]
    plain = http.post("/chat", json={"message": message}).json()

    def datetimes(result):
        action = result["action"]
        return [action["created_at"], action["updated_at"],
                action["policy_decision"]["evaluated_at"]]

    streamed_times = datetimes(final["action_results"][0])
    chat_times = datetimes(plain["action_results"][0])
    assert streamed_times == chat_times
    for value in streamed_times:
        # ISO-8601, not str(datetime) -> "2026-10-02 00:00:00+00:00"
        assert "T" in value and " " not in value

    # Everything except the run-specific identifiers must be identical.
    def stable(result):
        action = result["action"]
        # ``reused`` differs because the second call hits the idempotent action.
        return {k: v for k, v in result.items() if k not in {"action_id", "reused"}} | {
            "action": {k: v for k, v in action.items()
                       if k not in {"action_id", "idempotency_key", "request_id"}}}

    assert stable(final["action_results"][0]) == stable(plain["action_results"][0])


def test_deterministic_handoff_gate_streams_its_tool_call(streamed):
    """The explicit-handoff path makes no model call, but it does write a record."""
    http, _ = streamed([])                     # no scripted turns: nothing may call the model
    events = read(http, "请帮我转人工客服")
    names = [name for name, _ in events]

    assert "step" not in names                 # deterministic gate, no model step
    tool = [payload for name, payload in events if name == "tool"][0]
    assert tool["tool_name"] == "request_handoff"
    assert tool["risk_level"] == "write"
    assert tool["step"] == 0                   # 0 = deterministic gate, not a model step
    final = events[-1][1]
    assert final["handoff"]["handoff_created"] is True


def test_identity_mismatch_fails_with_http_status_not_a_stream(streamed):
    http, _ = streamed([{"text": "不会走到这里"}])
    response = TestClient(main.app, headers={"Authorization": "Bearer test-customer-2"}).post(
        "/chat/stream", json={"message": "查订单", "user_id": "customer-1"})
    assert response.status_code == 403
    assert "event:" not in response.text


def test_pipeline_failure_is_reported_as_an_error_frame(streamed):
    class BrokenMemory(EmptyMemory):
        async def get_context(self, *args, **kwargs):
            from redis.exceptions import ConnectionError as RedisConnectionError
            raise RedisConnectionError("memory down")

    http, _ = streamed([{"text": "不会走到这里"}], memory=BrokenMemory())
    events = read(http)
    names = [name for name, _ in events]
    assert names[0] == "request"
    assert names[-1] == "error"
    error = events[-1][1]
    assert error["error_code"] == "memory_unavailable"
    assert error["retryable"] is False
    assert "answer" not in names


@pytest.mark.parametrize("frames_before_close", [0, 1])
def test_closing_the_stream_does_not_cancel_the_turn(frames_before_close):
    """A disconnected client must not abort memory writes or action receipts.

    Parametrised over both suspension points: closing right after the ``request``
    frame and closing mid-stream. Only the second one used to be exercised, and a
    ``task.cancel()`` in the generator's ``finally`` slipped through the first.
    """
    async def scenario():
        finished = []

        async def work():
            await asyncio.sleep(0.05)
            finished.append("done")

        queue: asyncio.Queue = asyncio.Queue()
        task = asyncio.create_task(work())
        await queue.put(("step", {"step": 1, "phase": "started"}))
        stream = main._sse_frames(queue, task, "req-1", "conv-1")
        assert "event: request" in await stream.__anext__()
        if frames_before_close:
            assert "event: step" in await stream.__anext__()
        await stream.aclose()          # client went away
        await asyncio.sleep(0.1)
        assert task.cancelled() is False
        assert finished == ["done"]

    asyncio.run(scenario())


def test_cancelling_the_stream_leaves_no_pending_queue_reader():
    """A cancelled stream must not orphan the ``queue.get()`` future."""
    import contextlib

    async def scenario():
        queue: asyncio.Queue = asyncio.Queue()
        never = asyncio.create_task(asyncio.sleep(3600))
        stream = main._sse_frames(queue, never, "req-3", "conv-3")
        assert "event: request" in await stream.__anext__()

        reader = asyncio.ensure_future(stream.__anext__())   # waiting for an event
        await asyncio.sleep(0.05)
        reader.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await reader
        await stream.aclose()
        await asyncio.sleep(0.05)

        leftovers = [t for t in asyncio.all_tasks()
                     if t not in (asyncio.current_task(), never) and not t.done()]
        never.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await never
        assert leftovers == []

    asyncio.run(scenario())


def test_sse_frames_stop_when_the_pipeline_finishes():
    async def scenario():
        async def work():
            return None

        queue: asyncio.Queue = asyncio.Queue()
        task = asyncio.create_task(work())
        await queue.put(("step", {"step": 1, "phase": "started"}))
        frames_out = [frame async for frame in
                      main._sse_frames(queue, task, "req-2", "conv-2")]
        assert len(frames_out) == 2          # request + the one queued step
        assert "event: step" in frames_out[1]

    asyncio.run(scenario())
