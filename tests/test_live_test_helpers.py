"""Opt-in live tests must honour the configured port.

Regression guard: the helpers used to rewrite the Redis host to loopback but
hardcode port 6379, so on machines where Redis runs on another port (the demo
stack uses 16379) the "live" evidence could not be re-run at all.
"""
import importlib
import os

import pytest


def _helper(module_name: str):
    module = importlib.import_module(module_name)
    return getattr(module, "_redis_url")


@pytest.mark.parametrize("module_name", [
    "tests.test_h4_1_live_persistence",
    "tests.test_h4_2_live_crash",
])
def test_redis_url_keeps_configured_port_and_credentials(monkeypatch, module_name):
    monkeypatch.setenv("REDIS_URL", "redis://:secret@db.internal:16379/2")
    url = _helper(module_name)()

    assert url == "redis://:secret@127.0.0.1:16379/2", url


@pytest.mark.parametrize("module_name", [
    "tests.test_h4_1_live_persistence",
    "tests.test_h4_2_live_crash",
])
def test_redis_url_falls_back_to_default_port(monkeypatch, module_name):
    monkeypatch.setenv("REDIS_URL", "redis://cache.internal")
    url = _helper(module_name)()

    assert url == "redis://127.0.0.1:6379", url
