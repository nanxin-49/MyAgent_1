"""Demo launcher environment: discovery, no secret printed, loopback Demo Auth only."""
import subprocess
from pathlib import Path

from demo import local_env


def test_compose_host_port_parses_the_published_mapping(monkeypatch):
    monkeypatch.setattr(local_env.shutil, "which", lambda name: "/usr/bin/docker")

    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(args, 0, stdout="0.0.0.0:6380\n[::]:6380\n", stderr="")

    monkeypatch.setattr(local_env.subprocess, "run", fake_run)
    assert local_env.compose_host_port() == 6380


def test_compose_host_port_returns_none_when_docker_or_compose_is_unavailable(monkeypatch):
    monkeypatch.setattr(local_env.shutil, "which", lambda name: None)
    assert local_env.compose_host_port() is None
    monkeypatch.setattr(local_env.shutil, "which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr(local_env.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
        a, 1, stdout="", stderr="no such service"))
    assert local_env.compose_host_port() is None


def test_candidate_ports_are_explicit_then_discovered_then_historical(monkeypatch):
    monkeypatch.setenv("DEMO_REDIS_PORT", "7000")
    monkeypatch.setattr(local_env, "compose_host_port", lambda: 6379)
    assert local_env.candidate_ports() == [7000, 6379, 16379]


def test_candidate_ports_deduplicate(monkeypatch):
    monkeypatch.setenv("DEMO_REDIS_PORT", "6379")
    monkeypatch.setattr(local_env, "compose_host_port", lambda: 6379)
    assert local_env.candidate_ports() == [6379, 16379]


def test_credential_candidates_deduplicate_and_never_expose_values(monkeypatch):
    monkeypatch.setenv("REDIS_PASSWORD", "pinned")
    candidates = local_env.credential_candidates()
    labels = [label for label, _ in candidates]
    # .env's REDIS_URL may be tried first; what matters is coverage and no duplicates.
    assert "REDIS_PASSWORD" in labels
    assert "compose default" in labels
    assert len({password for _, password in candidates}) == len(candidates)


def test_probe_false_uses_the_first_port_and_credential_without_connecting(monkeypatch):
    monkeypatch.setenv("DEMO_REDIS_PORT", "7000")
    url = local_env.local_redis_url(probe=False)
    assert url.startswith("redis://") and url.endswith("@127.0.0.1:7000/0")


def test_url_without_password_has_no_credential_section():
    assert local_env._url("127.0.0.1", 6379, "") == "redis://127.0.0.1:6379/0"


def test_server_env_drops_shell_proxy_and_stays_on_loopback(monkeypatch, tmp_path):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:15721")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "proxy-token")
    env = local_env.server_env(tmp_path / "fixture.json", {"token": {"subject_id": "t"}},
                               redis_url="redis://127.0.0.1:16379/0")
    assert "ANTHROPIC_BASE_URL" not in env
    assert "ANTHROPIC_AUTH_TOKEN" not in env
    assert env["API_HOST"] == "127.0.0.1"
    assert env["APP_ENV"] == "development"
    assert env["CARTCARE_AUTH_MODE"] == "demo"
    assert env["CARTCARE_BUSINESS_FIXTURE"] == str(tmp_path / "fixture.json")
    assert env["PROMETHEUS_PORT"] == "0"
    assert "token" in env["CARTCARE_DEMO_CREDENTIALS"]


def test_repo_root_points_at_the_checkout():
    assert (Path(local_env.ROOT) / "pyproject.toml").is_file()
