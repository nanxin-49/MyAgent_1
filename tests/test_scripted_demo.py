"""Deterministic demo inputs still execute the production runtime and guards."""
import asyncio
import json
from datetime import datetime, timezone

import pytest

from agents.agent_orchestrator import Request
from agents.support_agent import SupportRuntime
from tests.auth_helpers import customer
from tests.support.business import isolated_business

NOW = datetime(2026, 11, 20, tzinfo=timezone.utc)


def test_v2_scene_messages_and_tools_reference_the_generated_fixture():
    from demo.scenarios_v2 import load_manifest, prepare
    manifest = load_manifest()
    data, scenarios = prepare(NOW)
    assert manifest["version"] == "cartcare-demo-v2"
    assert len(scenarios) == 11
    assert len({s["id"] for s in scenarios}) == 11
    assert len({s["message"] for s in scenarios}) == 11
    write_orders = []
    for scene in scenarios:
        for call in scene["tools"]:
            order_id = call["input"].get("order_id")
            if order_id:
                order = data["orders"][order_id]
                assert order["created_at"].startswith("2026-11-18")
            if call["name"] in {"request_refund", "request_cancel_order"}:
                write_orders.append(order_id)
    assert len(set(write_orders)) == len(write_orders)
    ownership = next(s for s in scenarios if s["id"] == "ownership")
    assert data["orders"][ownership["tools"][0]["input"]["order_id"]]["customer_id"] != ownership["user_id"]
    with pytest.raises(ValueError):
        prepare(datetime(2026, 11, 20))


def test_scripted_client_interleaves_requests_without_a_global_turn_queue():
    from demo.scenarios_v2 import load_manifest
    from demo.scripted_client import ScriptedClient
    scenes = {s["id"]: s for s in load_manifest()["scenarios"]}
    client = ScriptedClient()

    async def run():
        a = [{"role": "user", "content": scenes["order"]["message"]}]
        b = [{"role": "user", "content": scenes["refund_approval"]["message"]}]
        first, second = await asyncio.gather(
            client.messages.create(messages=a, tools=[{}]),
            client.messages.create(messages=b, tools=[{}]))
        assert first.content[0].name == "get_order"
        assert second.content[0].name == "request_refund"
        finished = await client.messages.create(messages=a + [
            {"role": "assistant", "content": [{"type": "tool_use", "id": first.content[0].id}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": first.content[0].id,
                                           "content": '{"success":true}'}]}], tools=[{}])
        assert finished.stop_reason == "end_turn"
        assert all(block.type == "text" for block in finished.content)
        again = await client.messages.create(messages=b, tools=[{}])
        assert again.content[0].name == "request_refund"
        unknown = await client.messages.create(messages=[{"role": "user", "content": "unknown scenario"}], tools=[{}])
        assert all(block.type == "text" for block in unknown.content)
        assert "预设场景" in unknown.content[0].text
    asyncio.run(run())


def test_scripted_environment_strips_inherited_model_and_demo_configuration():
    from demo.scripted_runtime import clean_environment
    inherited = {"PATH": "tools", "ANTHROPIC_API_KEY": "must-not-survive", "OPENAI_API_KEY": "no",
                 "ANTHROPIC_BASE_URL": "remote", "CARTCARE_AUTH_MODE": "other",
                 "REDIS_URL": "shared", "CHROMA_HOST": "remote", "ECHOMIND_GENERAL_MODEL": "old",
                 "CARTCARE_DEMO_CREDENTIALS": "old-identities", "HTTPS_PROXY": "unwanted"}
    result = clean_environment(inherited)
    assert result["PATH"] == "tools"
    assert not any(k.startswith(("ANTHROPIC_", "OPENAI_", "CARTCARE_", "ECHOMIND_", "CHROMA_")) for k in result)
    assert "REDIS_URL" not in result and "HTTPS_PROXY" not in result
    assert inherited["ANTHROPIC_API_KEY"] == "must-not-survive"


@pytest.mark.parametrize("scene_id,tool,status", [
    ("order", "get_order", None),
    ("logistics", "get_shipment", None),
    ("refund_allow", "request_refund", "completed"),
    ("refund_approval", "request_refund", "awaiting_approval"),
    ("refund_deny", "request_refund", "rejected"),
    ("cancel", "request_cancel_order", "completed"),
    ("ownership", "request_cancel_order", None),
    ("composite", "request_refund", "awaiting_approval"),
])
def test_scripted_inputs_run_through_real_provider_policy_and_actions(scene_id, tool, status):
    from demo.scenarios_v2 import prepare
    from demo.scripted_client import ScriptedClient
    data, scenes = prepare(NOW)
    scene = next(s for s in scenes if s["id"] == scene_id)
    tools, service, backend = isolated_business(data, NOW)
    runtime = SupportRuntime("scripted", "scripted", client=ScriptedClient())
    runtime.set_shared_tools(tools)
    result = asyncio.run(runtime.run(Request(message=scene["message"], user_id=scene["user_id"], conv_id="scene-" + scene_id,
                                            request_id="request-" + scene_id, principal=customer(scene["user_id"]))))
    calls = [call for call in result.tool_traces if call["tool_name"] == tool]
    assert calls, json.dumps(result.tool_traces, ensure_ascii=False)
    if status:
        assert calls[-1]["action_result"]["status"] == status
    if scene_id in {"refund_approval", "refund_deny", "ownership"}:
        assert backend.calls == []
    if scene_id == "ownership":
        assert calls[-1]["result_success"] is False
        receipt = service.get(calls[-1]["action_result"]["action_id"],
                              user_id=scene["user_id"], principal=customer(scene["user_id"])).model_dump(mode="json")
        assert receipt["success"] is False
        assert receipt["status"] == "rejected" and receipt["error_code"] == "unauthorized"
        assert receipt["action"]["policy_decision"]["decision"] == "deny"
        assert receipt["action"]["execution_attempted_at"] is None
        assert receipt["action"]["execution_result"] is None
    if scene_id == "composite":
        assert [c["action_result"]["status"] for c in calls] == ["completed", "awaiting_approval"]
        assert len(backend.calls) == 1


def test_launcher_defaults_to_scripted_and_real_requires_explicit_selection():
    from scripts.start_demo import build_parser
    assert build_parser().parse_args([]).mode == "scripted"
    assert build_parser().parse_args(["--mode", "real"]).mode == "real"


def test_scripted_launch_never_uses_the_legacy_dotenv_service_probe(monkeypatch, tmp_path):
    from scripts import start_demo
    from demo.print_credentials import credentials
    args = start_demo.build_parser().parse_args([])
    tokens, identities = credentials()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-survive")
    monkeypatch.setenv("CARTCARE_DEMO_CREDENTIALS", "stale")
    monkeypatch.setattr("demo.local_env.server_env", lambda *a, **k: pytest.fail("legacy dotenv probe called"))
    tickets = {"demo": "t" * 43, "console": "m" * 43, "trace": "d" * 43}
    env = start_demo.build_launch_env(args, tmp_path / "business.json", identities, tokens, tickets,
                                    "a" * 32, redis_url="redis://127.0.0.1:12345/0", chroma_port=12346)
    assert env["ANTHROPIC_API_KEY"] == "scripted-no-real-key"
    assert env["REDIS_URL"] == "redis://127.0.0.1:12345/0"
    assert json.loads(env["CARTCARE_DEMO_LAUNCH"])["config"]["scenario_version"] == "cartcare-demo-v2"
    assert json.loads(env["CARTCARE_DEMO_LAUNCH"])["tickets"] == tickets
    assert env["CARTCARE_DEMO_CREDENTIALS"] != "stale"


def test_scripted_sdk_patch_is_scoped_and_never_changes_the_real_default():
    import anthropic
    from agents import support_agent
    from demo.scripted_runtime import scripted_sdk
    from demo.scripted_client import ScriptedClient
    original, support_original = anthropic.AsyncAnthropic, support_agent.AsyncAnthropic
    with scripted_sdk():
        assert anthropic.AsyncAnthropic is ScriptedClient
        assert support_agent.AsyncAnthropic is ScriptedClient
    assert anthropic.AsyncAnthropic is original
    assert support_agent.AsyncAnthropic is support_original


def test_isolated_cleanup_refuses_a_foreign_container(monkeypatch):
    from types import SimpleNamespace
    from demo.isolated_services import IsolatedServices
    services = IsolatedServices("a" * 32)
    commands = []

    def docker(*args, **kwargs):
        commands.append(args)
        return SimpleNamespace(returncode=0, stdout=json.dumps({"com.cartcare.demo.run": "foreign"}))
    monkeypatch.setattr(services, "_docker", docker)
    with pytest.raises(RuntimeError, match="not owned"):
        services.close()
    assert all(c[0] == "inspect" for c in commands)


def test_partial_service_startup_cleans_only_owned_resources(monkeypatch):
    from types import SimpleNamespace
    from demo.isolated_services import IsolatedServices
    services = IsolatedServices("a" * 32)
    commands = []

    def docker(*args, **kwargs):
        commands.append(args)
        if args[0] == "run":
            raise RuntimeError("partial startup")
        return SimpleNamespace(returncode=0, stdout=json.dumps({"com.cartcare.demo.run": services.run_id}))
    monkeypatch.setattr(services, "_docker", docker)
    with pytest.raises(RuntimeError, match="partial startup"):
        services.__enter__()
    removed = [c[-1] for c in commands if c[:2] == ("rm", "--force")]
    assert set(removed) <= set(services.names)
    assert ("network", "rm", services.network) in commands
