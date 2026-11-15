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
    assert names[-2:] == ["answer", "final"]
    assert names.index("tool") < names.index("answer")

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


def test_stream_and_chat_return_the_same_turn(streamed):
    turn = [
        {"tool_calls": [{"name": "get_order", "input": {"order_id": "ORD-1001"}}]},
        {"text": "已查到订单。"},
    ]
    script = turn + turn  # one scripted turn per endpoint call
    http, _ = streamed(script)
    streamed_final = read(http)[-1][1]
    plain = http.post("/chat", json={"message": "查订单 ORD-1001"}).json()

    assert streamed_final["response"] == plain["response"]
    assert streamed_final["tools_used"] == plain["tools_used"]
    assert streamed_final["memory_write_status"] == plain["memory_write_status"]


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


def test_closing_the_stream_does_not_cancel_the_turn():
    """A disconnected client must not abort memory writes or action receipts."""
    async def scenario():
        finished = []

        async def work():
            await asyncio.sleep(0.05)
            finished.append("done")

        queue: asyncio.Queue = asyncio.Queue()
        task = asyncio.create_task(work())
        stream = main._sse_frames(queue, task, "req-1", "conv-1")
        first = await stream.__anext__()
        assert "event: request" in first
        await stream.aclose()          # client went away
        await asyncio.sleep(0.1)
        assert task.cancelled() is False
        assert finished == ["done"]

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
