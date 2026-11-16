"""H7-1: read-only approval and hand-off queues.

Both endpoints are for the merchant console: they must be operator-only, scope a
reviewer to their ``review_customers``, and return summaries rather than execution
payloads.
"""
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("authenticated_http")

from fastapi.testclient import TestClient

from actions.models import ActionStatus, ActionType, PendingAction
from actions.service import ActionService
from actions.store import InMemoryActionStore
from api import main
from core.auth import Principal
from core.handoff import HandoffService
from evaluation.prepare_online_eval import prepare
from evaluation.topology_experiment import isolated_business
from tests.auth_helpers import customer

NOW = datetime(2026, 10, 2, tzinfo=timezone.utc)


def http(token):
    return TestClient(main.app, headers={"Authorization": f"Bearer {token}"})


@pytest.fixture()
def business(monkeypatch):
    """Two pending refunds for two customers, plus one hand-off record."""
    fixture = json.loads((Path(__file__).resolve().parents[1]
                          / "evaluation/h2_3/fixture.json").read_text(encoding="utf-8"))
    tools, service, _ = isolated_business(fixture, NOW)
    service.request_refund(order_id="ORD-H23-APPROVAL-1", user_id="customer-1",
                           request_id="req-c1", amount=800, principal=customer("customer-1"))
    service.request_refund(order_id="ORD-H23-OTHER-2", user_id="customer-2",
                           request_id="req-c2", amount=800, principal=customer("customer-2"))

    handoffs = HandoffService()
    from agents.agent_orchestrator import Request
    for user in ("customer-1", "customer-2"):
        req = Request("请帮我转人工客服", user, "conv-" + user,
                      principal=customer(user))
        handoffs.request(req, "explicit_request")

    monkeypatch.setattr(main, "_action_service", service)
    monkeypatch.setattr(main, "_orchestrator", type("Runtime", (), {
        "handoff_service": handoffs})())
    return service


# ── store ────────────────────────────────────────────────────────────────────

def _pending(action_id, user, status, created_at):
    from actions.models import PolicyDecision

    return PendingAction(
        action_id=action_id, action_type=ActionType.REFUND, user_id=user,
        order_id="ORD-1", amount=None,
        policy_decision=PolicyDecision(
            action="refund", decision="require_approval",
            reason_code="amount_requires_approval", policy_version="v1",
            explanation="金额超过自动审批阈值", requires_approval=True,
            evaluated_at=created_at),
        policy_version="v1", status=status, created_at=created_at, updated_at=created_at,
        idempotency_key="key-" + action_id, request_id="req")


def test_in_memory_store_sorts_newest_first_filters_and_limits():
    store = InMemoryActionStore()
    for index in range(5):
        action = _pending(f"act-{index}", "customer-1", ActionStatus.AWAITING_APPROVAL,
                          datetime(2026, 10, 1 + index, tzinfo=timezone.utc))
        store.save(action)
    store.save(_pending("act-done", "customer-1", ActionStatus.COMPLETED,
                        datetime(2026, 10, 9, tzinfo=timezone.utc)))

    newest = store.list_recent(limit=3)
    assert [action.action_id for action in newest] == ["act-done", "act-4", "act-3"]

    pending = store.list_recent(status="awaiting_approval", limit=10)
    assert [action.action_id for action in pending] == ["act-4", "act-3", "act-2", "act-1", "act-0"]
    assert all(action.status.value == "awaiting_approval" for action in pending)


class StubRedis:
    """Just enough of the Redis client for the SCAN-based listing."""

    def __init__(self, values):
        self.values = values
        self.scanned = 0

    def ping(self):
        return True

    def register_script(self, _script):
        return lambda **kwargs: 1

    def scan_iter(self, match=None, count=None):
        from fnmatch import fnmatch

        for key in list(self.values):
            if match and not fnmatch(key, match):
                continue
            self.scanned += 1
            yield key

    def get(self, key):
        return self.values.get(key)


def test_redis_store_scans_filters_and_sorts():
    from actions.redis_store import RedisActionStore

    older = _pending("act-old", "customer-1", ActionStatus.AWAITING_APPROVAL,
                     datetime(2026, 10, 1, tzinfo=timezone.utc))
    newer = _pending("act-new", "customer-1", ActionStatus.AWAITING_APPROVAL,
                     datetime(2026, 10, 2, tzinfo=timezone.utc))
    done = _pending("act-done", "customer-1", ActionStatus.COMPLETED,
                    datetime(2026, 10, 3, tzinfo=timezone.utc))
    client = StubRedis({
        "cartcare:actions:action:act-old": older.model_dump_json(),
        "cartcare:actions:action:act-new": newer.model_dump_json(),
        "cartcare:actions:action:act-done": done.model_dump_json(),
        "cartcare:actions:idem:key": "not-an-action",
    })
    store = RedisActionStore("redis://unused", client=client)

    assert [a.action_id for a in store.list_recent(limit=10)] == ["act-done", "act-new", "act-old"]
    pending = store.list_recent(status="awaiting_approval", limit=1)
    assert [a.action_id for a in pending] == ["act-new"]


# ── service scoping ─────────────────────────────────────────────────────────

def test_service_scopes_before_limiting(business):
    everything = business.list_actions(limit=10)
    assert {action.user_id for action in everything} == {"customer-1", "customer-2"}

    scoped = business.list_actions(limit=10, customer_ids={"customer-2"})
    assert [action.user_id for action in scoped] == ["customer-2"]


# ── API ─────────────────────────────────────────────────────────────────────

def test_admin_sees_every_pending_action(business):
    body = http("test-customer-1").get("/actions", params={"status": "awaiting_approval"}).json()
    assert body["count"] == 2
    item = body["items"][0]
    assert set(item) >= {"action_id", "status", "user_id", "order_id", "amount",
                         "policy_decision", "reason_code", "request_id", "created_at"}
    assert all(entry["status"] == "awaiting_approval" for entry in body["items"])
    # Summaries deliberately carry no execution payload.
    assert "execution_result" not in item and "idempotency_key" not in item


def test_reviewer_only_sees_their_customers(business):
    body = http("test-reviewer").get("/actions").json()      # review_customers={customer-1}
    assert {entry["user_id"] for entry in body["items"]} == {"customer-1"}


def test_customer_cannot_read_the_queue(business):
    assert http("test-u").get("/actions").status_code == 403
    assert http("test-u").get("/handoffs").status_code == 403


def test_status_filter_is_observable_through_the_api(business):
    # Approve one action so the queue holds mixed statuses; without a working filter
    # the "awaiting_approval" view would still return both.
    reviewer = Principal("test-reviewer", None, frozenset({"reviewer"}),
                         frozenset({"customer-1"}))
    target = next(action for action in business.list_actions(status="awaiting_approval")
                  if action.user_id == "customer-1")
    business.approve(action_id=target.action_id, user_id="customer-1",
                     request_id="req-approve", principal=reviewer)

    filtered = http("test-customer-1").get(
        "/actions", params={"status": "awaiting_approval"}).json()
    everything = http("test-customer-1").get("/actions").json()
    assert filtered["count"] == 1
    assert everything["count"] == 2
    assert all(entry["status"] == "awaiting_approval" for entry in filtered["items"])


def test_unknown_status_is_rejected(business):
    response = http("test-customer-1").get("/actions", params={"status": "nonsense"})
    assert response.status_code == 422
    assert response.json()["detail"]["error_code"] == "invalid_status"


def test_handoff_queue_is_listed_and_scoped(business):
    everything = http("test-customer-1").get("/handoffs").json()
    assert everything["count"] == 2
    assert {entry["owner"] for entry in everything["items"]} == {"customer-1", "customer-2"}
    assert all(entry["simulated"] is True for entry in everything["items"])

    scoped = http("test-reviewer").get("/handoffs").json()
    assert {entry["owner"] for entry in scoped["items"]} == {"customer-1"}


def test_queue_is_unavailable_without_the_service(monkeypatch):
    monkeypatch.setattr(main, "_action_service", None)
    monkeypatch.setattr(main, "_orchestrator", None)
    assert http("test-customer-1").get("/actions").status_code == 503
    assert http("test-customer-1").get("/handoffs").status_code == 503
