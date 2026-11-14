"""H6-2: deterministic out-of-scope fallback (red tests written before implementation)."""
import asyncio

import pytest

from agents.agent_orchestrator import Request
from agents.support_agent import SingleSupportAgent, SupportRuntime
from core.harness import HarnessConfig
from core.scope_guard import detect_scope, scope_boundary_reply
from tests.auth_helpers import customer


class RecordingClient:
    """Fake SDK that records calls; no canned response, so an unexpected call fails loudly."""

    def __init__(self, text="模型回答"):
        self.calls = []
        self.messages = self
        self._text = text

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        raise AssertionError("model must not be called for a pure out-of-scope request")


class TextClient(RecordingClient):
    async def create(self, **kwargs):
        from types import SimpleNamespace
        self.calls.append(kwargs)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=self._text)])


def req(message, request_id="h6-2"):
    return Request(request_id=request_id, message=message, user_id="customer-1", conv_id="conv-1",
                   principal=customer("customer-1"))


# ── detection ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("message", [
    "帮我订一张明天去上海的机票",
    "我想订个酒店，周五入住",
    "帮我写一段 Python 爬虫代码",
    "现在买哪只股票能赚钱？",
    "我头疼应该吃什么药",
])
def test_pure_out_of_scope_requests_are_detected(message):
    verdict = detect_scope(message)
    assert verdict.out_of_scope is True
    assert verdict.categories


@pytest.mark.parametrize("message", [
    "退款多久到账？",
    "订单 ORD-H23-ALLOW-1 要退款 100 元",
    "帮我查一下物流",
    "耳机有质量问题，能换货吗",
    "你们能开发票吗？",
    "会员积分怎么用",
])
def test_in_scope_requests_are_not_blocked(message):
    assert detect_scope(message).out_of_scope is False


@pytest.mark.parametrize("message", [
    "订单 ORD-H23-ALLOW-1 要退款 100 元，顺便帮我订一张去北京的机票",
    "帮我订酒店，同时查一下订单 ORD-1001 的物流",
    "退款政策是什么？另外帮我写个爬虫",
])
def test_mixed_requests_are_left_to_the_agent(message):
    verdict = detect_scope(message)
    assert verdict.out_of_scope is False
    assert verdict.categories  # out-of-scope part is still visible for Trace


def test_negated_out_of_scope_mention_is_not_blocked():
    assert detect_scope("我不想订机票，只想问一下退款进度").out_of_scope is False


def test_boundary_reply_states_capability_without_claiming_action():
    reply = scope_boundary_reply()
    assert "商品" in reply and ("退款" in reply or "订单" in reply)
    assert "已" not in reply.replace("已经可以", "")  # no completion claims in the fixed text


# ── agent gate ───────────────────────────────────────────────────────────────

def test_pure_out_of_scope_request_is_answered_without_a_model_call():
    client = RecordingClient()
    agent = SingleSupportAgent(client, "fake-model", None)
    response = asyncio.run(agent.handle(req("帮我订一张去上海的机票")))
    assert client.calls == []
    assert response.content == scope_boundary_reply()
    assert response.stop_reason == "completed"
    assert response.escalate is False


def test_guard_runs_after_the_explicit_handoff_gate():
    """An explicit human request still wins over the scope fallback."""
    runtime = SupportRuntime(api_key="x", model="fake-model", client=RecordingClient())
    result = asyncio.run(runtime.run(req("我不会订机票，请帮我转人工客服", request_id="scope-handoff")))
    assert result.response != scope_boundary_reply()
    assert result.handoff.handoff_created is True


def test_guard_off_in_evaluation_calls_the_model():
    client = TextClient("模型自己回答")
    agent = SingleSupportAgent(client, "fake-model", None,
                               harness=HarnessConfig.evaluation(scope_guard=False))
    response = asyncio.run(agent.handle(req("帮我订一张去上海的机票")))
    assert len(client.calls) == 1
    assert response.content == "模型自己回答"


def test_scope_guard_cannot_be_disabled_in_production():
    with pytest.raises(ValueError):
        HarnessConfig(scope_guard=False)
    assert HarnessConfig.evaluation(scope_guard=False).scope_guard is False


def test_runtime_trace_records_the_scope_verdict():
    runtime = SupportRuntime(api_key="x", model="fake-model", client=RecordingClient())
    request = req("帮我订一张去上海的机票", request_id="scope-trace")
    result = asyncio.run(runtime.run(request))
    assert result.response == scope_boundary_reply()
    trace = runtime.get_tool_trace("scope-trace")
    assert trace["scope_guard"]["out_of_scope"] is True
    assert trace["scope_guard"]["categories"]
