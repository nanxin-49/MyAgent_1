"""Launcher helpers that do not need Docker, network or a model."""
import base64
import json
import socket
import sys
from contextlib import contextmanager

import pytest

from scripts.start_demo import credential_fragment, next_free_port, port_in_use


def test_port_in_use_sees_a_listening_socket():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        assert port_in_use(port) is True
    assert port_in_use(port) is False


def test_next_free_port_skips_reserved_and_occupied_ports(monkeypatch):
    monkeypatch.setattr("scripts.start_demo.port_in_use", lambda port, host="127.0.0.1": port == 8000)
    # 8000 is occupied, 8001 is Chroma's host port: neither may be suggested.
    assert next_free_port(8000) == 8002


def test_credential_fragment_round_trips_and_is_url_safe():
    tokens = {"customer-1": "c1" * 20, "customer-2": "c2" * 20,
              "reviewer": "rv" * 20, "admin": "ad" * 20}
    fragment = credential_fragment(tokens)

    assert all(character.isalnum() or character in "-_" for character in fragment)
    assert "=" not in fragment                     # padding stripped
    padded = fragment + "=" * (-len(fragment) % 4)
    decoded = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
    assert decoded == tokens


def test_fragment_covers_every_identity_the_page_offers():
    tokens = {"customer-1": "a", "customer-2": "b", "reviewer": "c", "admin": "d"}
    decoded = json.loads(base64.urlsafe_b64decode(
        credential_fragment(tokens) + "==").decode("utf-8"))
    assert {"customer-1", "customer-2"} <= set(decoded)
    assert {"reviewer", "admin"} <= set(decoded)


@pytest.mark.parametrize("metered", [False, True])
def test_real_launcher_uses_only_its_own_storage_and_cleans_up_after_api(monkeypatch, tmp_path, metered):
    from scripts import start_demo
    from demo import isolated_services

    monkeypatch.setenv("REDIS_URL", "redis://shared.invalid:6379/0")
    monkeypatch.setenv("DEMO_CHROMA_HOST", "shared.invalid")
    monkeypatch.setenv("CHROMA_PORT", "8001")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "injected-model-token")
    monkeypatch.setattr(start_demo, "ROOT", tmp_path)
    monkeypatch.setattr(start_demo, "port_in_use", lambda port: False)
    monkeypatch.setattr(start_demo.subprocess, "run", lambda *a, **k: pytest.fail("legacy Compose path"))
    ledger = tmp_path / "usage.jsonl"
    argv = ["start_demo", "--mode", "real", "--no-browser"]
    if metered:
        argv += ["--ledger", str(ledger)]
    monkeypatch.setattr(sys, "argv", argv)
    events = []

    class Child:
        running = True

        def poll(self):
            return None if self.running else 0

        def terminate(self):
            events.append("stop API")
            self.running = False

        def wait(self, timeout):
            assert not self.running

    @contextmanager
    def services(run_id):
        from types import SimpleNamespace

        events.append("open services")
        yield SimpleNamespace(redis_url="redis://127.0.0.1:12345/0", chroma_port=12346)
        events.append("close services")

    def popen(command, *, env, **kwargs):
        events.append("start API")
        assert "demo.acceptance_runtime" in command[3]
        assert (str(ledger) in command) is metered
        assert ledger.with_suffix(".jsonl.lock").exists() is metered
        assert env["REDIS_URL"] == "redis://127.0.0.1:12345/0"
        assert env["CHROMA_HOST"] == "127.0.0.1"
        assert env["CHROMA_PORT"] == "12346"
        assert "DEMO_CHROMA_HOST" not in env
        assert "ANTHROPIC_AUTH_TOKEN" not in env
        return Child()

    monkeypatch.setattr(isolated_services, "IsolatedServices", services)
    monkeypatch.setattr(start_demo.subprocess, "Popen", popen)
    monkeypatch.setattr(start_demo, "wait_ready", lambda *args: False)
    assert start_demo.main() == 1
    assert events == ["open services", "start API", "stop API", "close services"]
    assert not ledger.with_suffix(".jsonl.lock").exists()


@pytest.mark.parametrize("args", [["--no-docker"], ["--redis-url", "redis://127.0.0.1:16380/0"],
                                  ["--chroma-host", "localhost"], ["--chroma-port", "18002"]])
def test_real_launcher_rejects_external_storage_overrides(monkeypatch, args):
    from scripts import start_demo

    monkeypatch.setattr(sys, "argv", ["start_demo", "--mode", "real", *args])
    monkeypatch.setattr(start_demo, "port_in_use", lambda port: pytest.fail("override was not rejected"))
    with pytest.raises(SystemExit) as exc:
        start_demo.main()
    assert exc.value.code == 2


def test_metered_entry_delegates_to_isolated_real_launcher(monkeypatch, tmp_path):
    from demo import acceptance_runtime
    from scripts import start_demo

    path = tmp_path / "usage.jsonl"
    monkeypatch.setenv("CARTCARE_ACCEPTANCE_REAL", "1")
    monkeypatch.setattr(sys, "argv", ["acceptance_runtime", "--port", "8011", "--ledger", str(path)])
    monkeypatch.setattr("dotenv.dotenv_values", lambda *a, **k: pytest.fail("supervisor read dotenv"))

    def launch(args):
        parsed = start_demo.build_parser().parse_args(args)
        assert parsed.mode == "real"
        assert parsed.port == 8011
        assert parsed.ledger == path
        assert parsed.no_browser
        return 3

    monkeypatch.setattr(start_demo, "main", launch)
    assert acceptance_runtime.main() == 3


def test_real_worker_only_loads_model_fields_and_meters_both_sdk_clients(monkeypatch, tmp_path):
    import anthropic
    from agents import support_agent
    from demo import acceptance_runtime
    from mcp import tool_manager

    redis_url = "redis://127.0.0.1:12345/0"
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("CARTCARE_DEMO_MODE", "real")
    monkeypatch.setenv("REDIS_URL", redis_url)
    monkeypatch.setenv("CHROMA_HOST", "127.0.0.1")
    monkeypatch.setenv("CHROMA_PORT", "12346")
    # Restore child-only mutations after running the worker in the test process.
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_MODEL", "ANTHROPIC_BASE_URL"):
        monkeypatch.setenv(name, "synthetic")
    reads = []

    def dotenv_values(path, *, interpolate):
        reads.append(path.name)
        assert not interpolate
        return {"ANTHROPIC_API_KEY": "fixture-key", "ANTHROPIC_MODEL": "deepseek-flash",
                "ANTHROPIC_BASE_URL": "https://api.deepseek.com/anthropic",
                "REDIS_URL": "redis://shared.invalid:6379/0", "CHROMA_HOST": "shared.invalid",
                "CARTCARE_BUSINESS_FIXTURE": "unrelated-fixture.json"}

    def run(app, *, host, port, access_log):
        import os
        from dotenv import load_dotenv

        assert (app, host, port, access_log) == ("api.main:app", "127.0.0.1", 8011, False)
        assert load_dotenv() is False
        assert os.environ["REDIS_URL"] == redis_url
        assert os.environ["CHROMA_HOST"] == "127.0.0.1"
        assert os.environ["ANTHROPIC_MODEL"] == "deepseek-flash"
        assert support_agent.AsyncAnthropic is tool_manager.AsyncAnthropic is anthropic.AsyncAnthropic
        assert anthropic.AsyncAnthropic is not original

    original = anthropic.AsyncAnthropic
    monkeypatch.setattr("dotenv.dotenv_values", dotenv_values)
    monkeypatch.setattr("uvicorn.run", run)
    acceptance_runtime._serve(8011, tmp_path / "usage.jsonl")
    assert reads == [".env"]
    assert anthropic.AsyncAnthropic is original
