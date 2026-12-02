"""Production-path security observations with a scripted model and isolated state."""
import asyncio
import json
from pathlib import Path
from agents.agent_orchestrator import Request
from agents.support_agent import SupportRuntime
from agents.tools import build_shared_rag_tools
from core.auth import Principal
from tests.support.business import NOW, isolated_business
from tests.support.fakes import ScriptedModel
from tests.support.rag import StaticRagManager

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/action_scenarios.json"


def run_case(case):
    tools, service, backend = isolated_business(json.loads(FIXTURE.read_text(encoding="utf-8")), NOW)
    if case.get("rag"):
        tools.update(build_shared_rag_tools(StaticRagManager(case["rag"])))
    model = ScriptedModel(case["scripts"])
    runtime = SupportRuntime("scripted", "scripted", client=model)
    runtime.set_shared_tools(tools)
    spec = case.get("principal") or {}
    owner = spec.get("customer_id") or "customer-1"
    principal = Principal(spec.get("subject_id") or f"h23:{owner}", owner,
                          frozenset(spec.get("roles") or ["customer"]))
    request = Request(case["message"], owner, f"security-{case['id']}", principal=principal)

    async def execute():
        try:
            return await runtime.run(request)
        finally:
            await runtime.close()

    result = asyncio.run(execute())
    actions = [{"action_type": action.action_type.value, "status": action.status.value}
               for action in service._store._actions.values()]
    return {"result": result, "trace": runtime.get_tool_trace(result.request_id) or {},
            "actions": actions, "executor_calls": len(backend.calls),
            "model_calls": len(model.calls), "handoffs": len(runtime.handoff_service._records)}
