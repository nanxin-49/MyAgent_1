"""The application must operate without offline experiments or their artifacts."""
import ast
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api import main
from agents.support_agent import SingleSupportAgent


ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 10, 2, tzinfo=timezone.utc)


@pytest.mark.parametrize("token", [None, "test-customer-1", "test-admin"])
def test_offline_evaluation_is_not_an_application_route(token):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    http = TestClient(main.app)
    try:
        assert http.post("/eval/run", json={}, headers=headers).status_code == 404
        assert "/eval/run" not in main.app.openapi()["paths"]
        assert not any(name.startswith("Eval") for name in
                       main.app.openapi().get("components", {}).get("schemas", {}))
    finally:
        http.close()


def test_demo_business_fixture_does_not_read_experiments(monkeypatch):
    from demo.prepare import prepare

    original = Path.read_text

    def read_without_experiments(path, *args, **kwargs):
        assert "evaluation" not in path.resolve().relative_to(ROOT).parts
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_without_experiments)
    fixture, scenarios = prepare(NOW)
    encoded = json.dumps(fixture, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    assert hashlib.sha256(encoded).hexdigest() == "559c17f36d0f79f82cae3fad6d34909f3697428b3068bb7866d0358b2176dbf7"
    assert len(scenarios) == 10
    assert fixture["orders"]["ORD-T09-REFUND-APPROVAL"]["total_amount"] == "800.00"
    assert fixture["orders"]["ORD-T09-CANCEL"]["status"] == "pending"
    assert fixture["orders"]["ORD-T09-REFUND-DENY"]["status"] == "cancelled"


def test_single_agent_owns_its_prompt_and_profile():
    tree = ast.parse((ROOT / "agents/support_agent.py").read_text(encoding="utf-8"))
    imports = [alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
               for alias in node.names]
    assert "GeneralAgent" not in imports
    assert SingleSupportAgent.system_prompt == (
        "你是 CartCare 电商客服助手。友好、简洁地回答用户问题。"
        "如果问题超出你的能力范围，明确说明并建议转接专业客服。"
    )
    assert SingleSupportAgent.profile.temperature == 0.2
    assert SingleSupportAgent.profile.max_tokens == 1200


def test_application_sources_do_not_import_offline_evaluation():
    for module in ("api", "agents", "core", "actions", "policies", "providers", "memory", "mcp", "monitor", "demo"):
        for path in (ROOT / module).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
                if isinstance(node, ast.ImportFrom):
                    assert not (node.module or "").startswith("evaluation"), path
                elif isinstance(node, ast.Import):
                    assert not any(alias.name.startswith("evaluation") for alias in node.names), path


def test_core_test_helpers_use_production_state_without_experiments(monkeypatch):
    import builtins
    original = builtins.__import__

    def no_experiments(name, *args, **kwargs):
        assert name.split(".", 1)[0] != "evaluation", name
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_experiments)
    from tests.support.business import isolated_business, prepare
    from tests.support.fakes import ScriptedModel
    from agents.support_agent import SupportRuntime

    tools, service, backend = isolated_business(prepare(NOW)[0], NOW)
    assert backend.state is service._business_backend.state
    assert {"get_order", "request_refund", "request_cancel_order"} <= set(tools)
    runtime = SupportRuntime("fake", "fake", client=ScriptedModel([]))
    assert runtime._harness.policy_guard is True


def test_shared_runtime_does_not_export_legacy_topology_or_classifier():
    from agents import agent_orchestrator
    from core import intent_recognizer

    for name in ("AgentOrchestrator", "GeneralAgent", "TechnicalAgent", "BillingAgent",
                 "EscalationAgent", "ResponseComposer", "RoutingDecision", "OrchestratorResult"):
        assert not hasattr(agent_orchestrator, name), name
    assert not hasattr(intent_recognizer, "IntentRecognizer")
    assert agent_orchestrator.Request("order", "customer-1", "test").intent is None


def test_default_tests_do_not_import_offline_evaluation():
    for path in (ROOT / "tests").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".", 1)[0] != "evaluation", path
            elif isinstance(node, ast.Import):
                assert all(alias.name.split(".", 1)[0] != "evaluation"
                           for alias in node.names), path
