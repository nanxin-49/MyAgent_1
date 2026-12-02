"""Launcher -> demo page credential injection.

Fragments get dropped by some openers and cookies are not always persisted, while a
query string always arrives. So the launcher opens ``/demo?t=<ticket>`` and the
server inlines the tokens into that response — no browser state involved.

Without the launcher (no CARTCARE_DEMO_LAUNCH) or without the right ticket, the page
is served untouched.
"""
import json

import pytest

pytestmark = pytest.mark.usefixtures("authenticated_http")

from fastapi.testclient import TestClient

from api import main

TICKET = "t" * 43
TOKENS = {"customer-1": "cust-1-token", "customer-2": "cust-2-token",
          "reviewer": "reviewer-token", "admin": "admin-token"}
MARKER = "window.__CARTCARE_DEMO_CREDENTIALS__"


@pytest.fixture()
def launched(monkeypatch):
    monkeypatch.setenv("CARTCARE_DEMO_LAUNCH", json.dumps({"ticket": TICKET, "tokens": TOKENS}))


def client():
    return TestClient(main.app, headers={"Authorization": "Bearer test-customer-1"})


def test_matching_ticket_inlines_the_credentials(launched):
    response = client().get("/demo", params={"t": TICKET})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert MARKER in response.text
    for token in TOKENS.values():
        assert token in response.text
    # The page itself is still served intact.
    assert 'id="identity"' in response.text


def test_console_page_gets_the_same_ticket_treatment(launched):
    response = client().get("/console", params={"t": TICKET})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert MARKER in response.text
    assert "商家端控制台" in response.text
    assert MARKER not in client().get("/console").text


def test_page_without_the_ticket_carries_no_credentials(launched):
    for response in (client().get("/demo"),
                     client().get("/demo", params={"t": "x" * 43})):
        assert response.status_code == 200
        assert MARKER not in response.text
        assert "cust-1-token" not in response.text


def test_without_the_launcher_nothing_is_inlined(monkeypatch):
    monkeypatch.delenv("CARTCARE_DEMO_LAUNCH", raising=False)
    response = client().get("/demo", params={"t": TICKET})
    assert response.status_code == 200
    assert MARKER not in response.text


def test_ticket_is_compared_in_constant_time_and_malformed_payloads_are_ignored(monkeypatch):
    for payload in ("not-json", json.dumps({"ticket": "short"}),
                    json.dumps({"ticket": TICKET, "tokens": {"customer-1": "only"}})):
        monkeypatch.setenv("CARTCARE_DEMO_LAUNCH", payload)
        assert main._demo_launch() is None
        assert MARKER not in client().get("/demo", params={"t": TICKET}).text


def test_script_breakout_is_escaped(launched, monkeypatch):
    hostile = {"customer-1": "</script><script>alert(1)</script>", "customer-2": "c2",
               "reviewer": "rv", "admin": "ad"}
    monkeypatch.setenv("CARTCARE_DEMO_LAUNCH", json.dumps({"ticket": TICKET, "tokens": hostile}))
    page = client().get("/demo", params={"t": TICKET}).text
    assert "</script><script>alert(1)" not in page
    assert "<\\/script>" in page


def test_versioned_mode_metadata_is_server_owned_and_ticket_gated(monkeypatch):
    config = {"mode": "scripted", "scenario_version": "cartcare-demo-v2", "run_id": "a" * 32}
    monkeypatch.setenv("CARTCARE_DEMO_LAUNCH", json.dumps({"ticket": TICKET, "tokens": TOKENS, "config": config}))
    page = client().get("/demo", params={"t": TICKET}).text
    assert "window.__CARTCARE_DEMO_CONFIG__" in page
    assert '"mode": "scripted"' in page
    assert "__CARTCARE_DEMO_CONFIG__" not in client().get("/demo").text
    config["mode"] = "scripted</script>"
    monkeypatch.setenv("CARTCARE_DEMO_LAUNCH", json.dumps({"ticket": TICKET, "tokens": TOKENS, "config": config}))
    assert "__CARTCARE_DEMO_CONFIG__" not in client().get("/demo", params={"t": TICKET}).text
