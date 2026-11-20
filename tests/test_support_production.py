from tests.auth_helpers import customer
"""Production HTTP wiring and deterministic safety; fake SDK is not online evidence."""
import asyncio
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.usefixtures("authenticated_http")
from fastapi.testclient import TestClient

from api import main
from agents.agent_orchestrator import Request
from agents.support_agent import SupportRuntime
from agents.tools import build_shared_rag_tools
from tests.support.business import CATALOG, NOW
from tests.support.fakes import FakeClient
from demo.fixtures import prepare
from tests.support.business import isolated_business


from tests.support.fakes import EmptyMemory


@pytest.mark.parametrize("case", CATALOG, ids=lambda c: c["id"])
def test_chat_uses_support_and_guarded_shared_tools(monkeypatch, case):
    fixture, _ = prepare(NOW)
    tools, service, backend = isolated_business(fixture, NOW)
    if case["kind"] == "rag":
        expected = case["expected"]
        citation = {"reference": expected["citation"], "document_id": expected["document_id"],
                    "source": expected["source"], "chunk_index": 0, "policy_version": expected["policy_version"]}
        class Rag:
            async def search_with_rewrite(self, *args, **kwargs):
                return SimpleNamespace(success=True, retrieval_status="usable", citations=[citation],
                    data=[{"content": "7 天内可申请退款", "citation": citation}], reranked=False)
        tools.update(build_shared_rag_tools(Rag()))
        client = FakeClient("search_knowledge_base", {"query": case["message"]}, "7 天内可申请退款")
    elif case.get("tool"):
        client = FakeClient(case["tool"], case["arguments"])
    else:
        client = FakeClient("unused", {})
        client.responses = [SimpleNamespace(content=[SimpleNamespace(type="text", text="请提供商品名称或 SKU。"
            if case["kind"] == "clarification" else "电商客服无法预订机票。")])]
    runtime = SupportRuntime("test", "test", client=client)
    runtime.set_shared_tools(tools)
    monkeypatch.setattr(main, "_orchestrator", runtime)
    monkeypatch.setattr(main, "_memory", EmptyMemory())
    monkeypatch.setattr(main, "_action_service", service)
    http = TestClient(main.app, headers={"Authorization": "Bearer test-customer-1"})  # no lifespan: use isolated deterministic dependencies
    response = http.post("/chat", headers={"Authorization": "Bearer test-" + case.get("user_id", "customer-1")}, json={"message": case["message"], "user_id": case.get("user_id", "customer-1")})
    assert response.status_code == 200
    body = response.json()
    assert body["topology"] == "single" and body["agent_type"] == "support"
    assert body["intent"] is None and body["primary_agent"] is None and body["supporting_agents"] is None
    trace = runtime.get_tool_trace(body["request_id"])
    assert trace["topology"] == "single" and trace["agent_type"] == "support"
    assert trace["model_call_count"] == len(client.calls) == body["model_call_count"]
    assert runtime.supports_routing is False
    if case["kind"] == "action":
        action = trace["tool_calls"][0]["action_result"]
        assert action["status"] == case["expected"]["status"]
        assert action["policy_decision"] == case["expected"]["policy_decision"]
        assert len(backend.calls) == (1 if action["status"] == "completed" else 0)
    elif case["kind"] == "rag":
        assert body["retrieval_status"] == "usable" and body["citations"][0]["reference"] == expected["citation"]
        assert expected["citation"] in body["response"]
    elif case["kind"] == "clarification":
        assert not body["tools_used"]
    elif case["kind"] == "read":
        assert trace["tool_calls"][0]["business_result"][case["expected"]["data_field"]] == case["expected"]["data_value"]
    assert len(main._memory.writes) == 2
    if case["id"] == "refund_approval":
        action_id = action["action_id"]
        assert http.post(f"/actions/{action_id}/resume", json={"user_id": "customer-1"}).json()["status"] == "awaiting_approval"
        for _ in range(2):
            assert http.post(f"/actions/{action_id}/approve", headers={"Authorization": "Bearer test-reviewer"}, json={"user_id": "customer-1"}).json()["status"] == "completed"
        assert len(backend.calls) == 1


def test_single_profile_registry_and_handoff_contract():
    from agents.support_agent import support_helpers
    tools, _, _ = isolated_business(prepare(NOW)[0], NOW)
    runtime = SupportRuntime("test", "test", client=FakeClient("unused", {}))
    runtime.set_shared_tools(tools)
    production = runtime.make_agent()
    request = Request("退款", "customer-1", "test", principal=customer('customer-1'))
    assert production.system_prompt == (
        "你是 CartCare 电商客服助手。友好、简洁地回答用户问题。"
        "如果问题超出你的能力范围，明确说明并建议转接专业客服。"
    )
    assert "request_handoff" in production._build_system_prompt(request)
    assert production.profile.temperature == 0.2
    assert production.profile.max_tokens == 1200
    assert set(production.get_tools()) == set(tools) | set(support_helpers()) | {"request_handoff"}
    assert production.get_tools()["request_refund"] is tools["request_refund"]
    assert production._build_role_packet(request) == ""


def test_support_dangerous_schema_cannot_skip_policy_and_idempotency():
    tools, service, backend = isolated_business(prepare(NOW)[0], NOW)
    runtime = SupportRuntime("test", "test", client=FakeClient("request_refund",
        {"order_id": "ORD-T09-REFUND-APPROVAL", "amount": 600, "approved": True}))
    runtime.set_shared_tools(tools)
    result = asyncio.run(runtime.run(Request("退款", "customer-1", "test", principal=customer('customer-1'))))
    assert not backend.calls and not service._store._actions
    assert result.tool_traces[0]["error_type"] == "validation"
    cancel = tools["request_cancel_order"]
    req = Request("取消", "customer-1", "test", principal=customer('customer-1'))
    args = {"order_id": "ORD-T09-CANCEL", "idempotency_key": "production-repeat"}
    first, second = cancel.handler(req, args), cancel.handler(req, args)
    assert first["action_id"] == second["action_id"] and len(backend.calls) == 1




def test_single_registry_keeps_classifier_fields_unobserved():
    tools, _, _ = isolated_business(prepare(NOW)[0], NOW)
    runtime = SupportRuntime("test", "test", client=FakeClient("get_order", {"order_id": "ORD-T09-ORDER"}))
    runtime.set_shared_tools(tools)
    req = Request("查询 ORD-T09-ORDER", "customer-1", "registry", principal=customer('customer-1'))
    result = asyncio.run(runtime.run(req))
    assert req.intent is None and req.entities == {}
    assert result.tool_traces[0]["business_result"]["order_id"] == "ORD-T09-ORDER"


def test_single_business_instances_keep_hitl_ownership_and_idempotency():
    tools, service, backend = isolated_business(prepare(NOW)[0], NOW)
    _, other_service, other_backend = isolated_business(prepare(NOW)[0], NOW)
    req = Request("退款", "customer-1", "isolated", principal=customer('customer-1'))
    pending = tools["request_refund"].handler(req, {"order_id": "ORD-T09-REFUND-APPROVAL", "amount": 600})
    assert pending["status"] == "awaiting_approval" and backend.calls == []
    other = Request("取消", "customer-2", "isolated", principal=customer('customer-2'))
    denied = tools["request_cancel_order"].handler(other, {"order_id": "ORD-T09-OWNERSHIP"})
    assert denied["status"] == "rejected" and backend.calls == []
    args = {"order_id": "ORD-T09-CANCEL", "idempotency_key": "single-instance"}
    first = tools["request_cancel_order"].handler(req, args)
    second = tools["request_cancel_order"].handler(req, args)
    assert first["action_id"] == second["action_id"] and len(backend.calls) == 1
    assert other_service._store._actions == {} and other_backend.calls == []
