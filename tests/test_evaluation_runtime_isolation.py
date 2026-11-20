"""Production lifespan must be independent of the retired offline evaluation API.

Only external SDK/storage boundaries are fake; runtime, tools, Policy and actions
use the actual application composition.
"""
import builtins
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from actions import ActionService, InMemoryActionStore
from agents.support_agent import SupportRuntime
from api import main
from core.checkpoint import InMemoryCheckpointStore
from tests.support.fakes import EmptyMemory, FakeClient
from tests.test_action_service import NOW, raw_data

pytestmark = pytest.mark.usefixtures("authenticated_http")


@pytest.fixture
def started(monkeypatch, tmp_path):
    from agents import support_agent
    from memory import conversation_memory
    from mcp import knowledge_base, tool_manager
    from core import intent_recognizer
    from monitor import performance_monitor
    import actions

    fixture = tmp_path / "business.json"
    fixture.write_text(json.dumps(raw_data(refunds=False, status="paid", total="800")), encoding="utf-8")
    monkeypatch.setenv("CARTCARE_BUSINESS_FIXTURE", str(fixture))
    monkeypatch.setattr(main, "_anthropic_cfg", lambda: {"api_key": "fake", "model": "fake"})
    for name in ("_orchestrator", "_memory", "_tool_manager", "_action_service", "_monitor", "_skill_manager"):
        monkeypatch.setattr(main, name, None)

    class SDK(FakeClient):
        closed = False
        async def close(self):
            self.closed = True

    class Memory(EmptyMemory):
        closed = False
        async def readiness(self):
            return {"redis": True, "chroma": True}
        async def close(self):
            self.closed = True

    sdk = SDK("get_order", {"order_id": "ORD-1001"})
    runtime = SupportRuntime("fake", "fake", client=sdk)
    memory = Memory()
    monkeypatch.setattr(support_agent, "SupportRuntime", lambda **kwargs: runtime)
    monkeypatch.setattr(conversation_memory, "MemoryManager", lambda **kwargs: memory)
    monkeypatch.setattr(actions, "RedisActionStore", lambda *args, **kwargs: InMemoryActionStore())
    monkeypatch.setattr(actions, "RedisCheckpointStore", lambda *args, **kwargs: InMemoryCheckpointStore())
    monkeypatch.setattr(actions, "ActionService", lambda **kwargs: ActionService(**kwargs, clock=lambda: NOW))

    class KB:
        def __init__(self, **kwargs): pass
        async def doc_count_async(self): return 0
        async def search_handler(self, *args): return []

    class Manager:
        def __init__(self, **kwargs):
            self._client = SDK("unused", {})
            self._tools, self._cache = {}, {}
        def register(self, tool): self._tools[tool.name] = tool

    class Monitor:
        def __init__(self, **kwargs): pass
        async def start(self): pass
        async def stop(self): pass

    monkeypatch.setattr(knowledge_base, "KnowledgeBase", KB)
    monkeypatch.setattr(tool_manager, "MCPToolManager", Manager)
    monkeypatch.setattr(performance_monitor, "PerformanceMonitor", Monitor)

    def no_classifier(**kwargs):
        raise AssertionError("production must not construct the offline intent classifier")
    monkeypatch.setattr(intent_recognizer, "IntentRecognizer", no_classifier, raising=False)
    original_import = builtins.__import__

    def no_experiments(name, *args, **kwargs):
        assert name.split(".", 1)[0] != "evaluation", "production imported " + name
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_experiments)
    with TestClient(main.app, headers={"Authorization": "Bearer test-customer-1"}) as http:
        yield SimpleNamespace(http=http, runtime=runtime, sdk=sdk, memory=memory,
                              service=main._action_service)
    assert sdk.closed and memory.closed


def test_startup_owns_single_runtime_without_evaluator(started):
    assert main._orchestrator is started.runtime
    assert started.runtime.make_agent().agent_type.value == "support"
    assert not hasattr(main, "_evaluator")
    assert started.sdk.calls == []


def test_health_and_readiness_do_not_call_the_model(started):
    assert started.http.get("/health").status_code == 200
    assert started.http.get("/ready").json()["status"] == "ready"
    assert started.sdk.calls == []


def test_business_tool_loop_and_memory_work_after_startup(started):
    response = started.http.post("/chat", json={"message": "查询订单 ORD-1001"})
    assert response.status_code == 200
    body = response.json()
    trace = started.runtime.get_tool_trace(body["request_id"])
    assert body["tools_used"] == ["get_order"]
    assert trace["tool_calls"][0]["business_result"]["order_id"] == "ORD-1001"
    assert len(started.sdk.calls) == 2 and len(started.memory.writes) == 2


def test_refund_approval_and_duplicate_approval_share_production_state(started):
    started.sdk.responses = FakeClient("request_refund", {
        "order_id": "ORD-1001", "amount": 600, "idempotency_key": "mainline-refund"
    }).responses
    response = started.http.post("/chat", json={"message": "请为订单 ORD-1001 退款 600 元"})
    assert response.status_code == 200
    action = response.json()["action_results"][0]
    backend = started.service._executor._backend
    assert action["status"] == "awaiting_approval" and backend.calls == []
    assert backend.state is started.service._business_backend.state
    for _ in range(2):
        approved = started.http.post(f"/actions/{action['action_id']}/approve", json={},
                                     headers={"Authorization": "Bearer test-reviewer"})
        assert approved.status_code == 200 and approved.json()["status"] == "completed"
    assert len(backend.calls) == 1
    assert started.service._business_backend.get_refund_for_order("ORD-1001")["status"] == "pending"


def test_explicit_handoff_still_uses_a_receipt_without_model_calls(started):
    response = started.http.post("/chat", json={"message": "请转人工客服"})
    assert response.status_code == 200
    handoff = response.json()["handoff"]
    assert handoff["handoff_created"] is True
    assert started.http.get("/handoffs/" + handoff["handoff_id"]).status_code == 200
    assert started.sdk.calls == []


def test_retired_evaluation_has_no_runtime_or_state_side_effect(started):
    response = started.http.post("/eval/run", json={},
                                 headers={"Authorization": "Bearer test-admin"})
    assert response.status_code == 404
    assert started.sdk.calls == [] and started.memory.writes == []
    assert started.service._store._actions == {}
