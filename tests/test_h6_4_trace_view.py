"""H6-4: admin-only trace viewer over the existing per-step trace.

Read-only HTML over ``get_tool_trace`` / ``get_recent_tool_traces``. No new
dependency, no prompt or raw memory rendered.
"""
import pytest

pytestmark = pytest.mark.usefixtures("authenticated_http")

from fastapi.testclient import TestClient

from api import main


def trace_fixture():
    return {
        "request_id": "h64trace",
        "timestamp": "2026-11-14T10:00:00",
        "topology": "single",
        "agent_type": "support",
        "intent": None,
        "tools_used": ["get_order"],
        "escalated": False,
        "latency_ms": 812.5,
        "stop_reason": "completed",
        "step_count": 2,
        "steps": [
            {"step": 1, "model": "scripted", "input_tokens": 10, "output_tokens": 2,
             "latency_ms": 300.0, "stop_reason": None,
             "tools": [{"tool_name": "get_order", "risk_level": "read",
                        "parameter_summary": {"order_id": "ORD-1001"},
                        "result_summary": {"success": True}, "success": True,
                        "error_code": None, "latency_ms": 12.5, "attempts": 1}]},
            {"step": 2, "model": "scripted", "input_tokens": 20, "output_tokens": 3,
             "latency_ms": 480.0, "stop_reason": "completed", "tools": []},
        ],
        "tool_calls": [],
    }


class FakeRuntime:
    def __init__(self, traces):
        self._traces = traces

    def get_tool_trace(self, request_id):
        return next((t for t in self._traces if t["request_id"] == request_id), None)

    def get_recent_tool_traces(self, limit=20):
        return list(self._traces)[:limit]


@pytest.fixture()
def viewer(monkeypatch):
    def setup(traces=None):
        monkeypatch.setattr(main, "_orchestrator", FakeRuntime(traces or [trace_fixture()]))
    return setup


def http(role="test-customer-1"):
    return TestClient(main.app, headers={"Authorization": f"Bearer {role}"})


def test_trace_view_requires_admin(viewer):
    viewer()
    assert http("test-u").get("/trace/view").status_code == 403


def test_trace_view_lists_recent_requests(viewer):
    viewer()
    response = http().get("/trace/view")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "h64trace" in response.text
    assert "completed" in response.text


def test_trace_view_renders_the_step_timeline(viewer):
    viewer()
    response = http().get("/trace/view", params={"request_id": "h64trace"})
    assert response.status_code == 200
    page = response.text
    assert "step 1" in page and "step 2" in page
    assert "get_order" in page
    assert "ORD-1001" in page
    assert "completed" in page
    assert "812.5" in page


def test_unknown_request_id_is_404(viewer):
    viewer()
    assert http().get("/trace/view", params={"request_id": "nope"}).status_code == 404


def test_non_terminal_step_is_not_labelled_in_progress(viewer):
    viewer()
    page = http().get("/trace/view", params={"request_id": "h64trace"}).text
    # Step 1 selected tools and legitimately has no stop_reason; step 2 ended the turn.
    assert "in progress" not in page
    assert "completed" in page


def test_request_id_is_escaped_in_href_and_title(viewer):
    hostile = '"><script>x</script>'
    trace = trace_fixture()
    trace["request_id"] = hostile
    viewer([trace])
    page = http().get("/trace/view", params={"request_id": hostile}).text
    assert "<script>x</script>" not in page
    assert "&lt;script&gt;" in page


def test_runtime_traces_carry_a_timestamp_for_the_list_view():
    """Guard against the list page's time column silently going blank again."""
    import asyncio

    from agents.agent_orchestrator import Request
    from agents.support_agent import SupportRuntime
    from evaluation.scripted_model import ScriptedModel
    from tests.auth_helpers import customer

    runtime = SupportRuntime("t", "t", client=ScriptedModel([{"text": "您好。"}]))
    principal = customer("customer-1")
    result = asyncio.run(runtime.run(Request("你好", principal.customer_id, "c",
                                             principal=principal)))
    assert runtime.get_tool_trace(result.request_id)["timestamp"]


def test_trace_view_escapes_recorded_values(viewer):
    trace = trace_fixture()
    trace["steps"][0]["tools"][0]["parameter_summary"] = {"order_id": "<script>x</script>"}
    viewer([trace])
    page = http().get("/trace/view", params={"request_id": "h64trace"}).text
    assert "<script>x</script>" not in page
    assert "&lt;script&gt;" in page
