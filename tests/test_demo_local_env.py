"""Demo launcher environment: no secret printed, loopback Demo Auth only."""
from pathlib import Path

from demo import local_env


def test_rewrite_keeps_credentials_and_moves_host_and_port():
    rewritten = local_env._rewrite("redis://:secret@redis:6379/2", "127.0.0.1", "16379")
    assert rewritten == "redis://:secret@127.0.0.1:16379/2"


def test_rewrite_without_credentials_stays_credential_free():
    assert local_env._rewrite("redis://cache.internal/0", "127.0.0.1", "16379") == \
        "redis://127.0.0.1:16379/0"


def test_candidates_order_is_override_then_env_then_compose_default(monkeypatch):
    # REDIS_PASSWORD is pinned: importing api.main elsewhere in the suite loads .env
    # into os.environ, so the ambient value is not stable across tests.
    monkeypatch.setenv("DEMO_REDIS_URL", "redis://explicit@127.0.0.1:16379/0")
    monkeypatch.setenv("REDIS_PASSWORD", "pinned")
    candidates = local_env.redis_candidates()
    assert candidates[0] == "redis://explicit@127.0.0.1:16379/0"
    assert candidates[-1] == "redis://:pinned@127.0.0.1:16379/0"


def test_probe_false_returns_the_compose_default_without_connecting(monkeypatch):
    monkeypatch.delenv("DEMO_REDIS_URL", raising=False)
    monkeypatch.setenv("REDIS_PASSWORD", "pinned")
    assert local_env.local_redis_url(probe=False) == "redis://:pinned@127.0.0.1:16379/0"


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
