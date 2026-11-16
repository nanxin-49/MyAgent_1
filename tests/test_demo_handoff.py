"""Demo launcher hand-off: one-time ticket -> HttpOnly cookie -> /demo-config.

The launcher cannot reliably deliver credentials through the URL fragment (a
same-document navigation never reloads, and some openers drop the fragment), so it
hands them over through the server instead. Both endpoints must be inert unless the
launcher supplied CARTCARE_DEMO_LAUNCH.
"""
import json

import pytest

pytestmark = pytest.mark.usefixtures("authenticated_http")

from fastapi.testclient import TestClient

from api import main

TICKET = "t" * 43
TOKENS = {"customer-1": "cust-1-token", "customer-2": "cust-2-token",
          "reviewer": "reviewer-token", "admin": "admin-token"}


@pytest.fixture()
def launched(monkeypatch):
    monkeypatch.setenv("CARTCARE_DEMO_LAUNCH", json.dumps({"ticket": TICKET, "tokens": TOKENS}))


def client():
    return TestClient(main.app, headers={"Authorization": "Bearer test-customer-1"})


def test_handshake_sets_an_httponly_cookie_and_redirects(launched):
    response = client().get("/demo-handoff", params={"ticket": TICKET},
                            follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/demo"
    cookie = response.headers["set-cookie"]
    assert main._DEMO_HANDOFF_COOKIE in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=strict" in cookie.lower().replace("samesite=strict", "SameSite=strict")
    assert "Path=/" in cookie


def test_wrong_ticket_is_a_plain_404(launched):
    assert client().get("/demo-handoff", params={"ticket": "x" * 43},
                        follow_redirects=False).status_code == 404
    assert client().get("/demo-handoff", follow_redirects=False).status_code == 404


def test_config_requires_the_handshake_cookie(launched):
    assert client().get("/demo-config").status_code == 404
    as_wrong = TestClient(main.app, headers={"Authorization": "Bearer test-customer-1",
                                             "Cookie": f"{main._DEMO_HANDOFF_COOKIE}=nope"})
    assert as_wrong.get("/demo-config").status_code == 404


def test_config_returns_the_tokens_and_is_not_cacheable(launched):
    http = client()
    http.get("/demo-handoff", params={"ticket": TICKET})       # client keeps the cookie
    response = http.get("/demo-config")
    assert response.status_code == 200
    assert response.json() == TOKENS
    assert response.headers["cache-control"] == "no-store"


def test_both_endpoints_are_inert_without_the_launcher(monkeypatch):
    monkeypatch.delenv("CARTCARE_DEMO_LAUNCH", raising=False)
    assert client().get("/demo-handoff", params={"ticket": TICKET},
                        follow_redirects=False).status_code == 404
    assert client().get("/demo-config").status_code == 404


def test_malformed_launch_payload_is_ignored(monkeypatch):
    for payload in ("not-json", json.dumps({"ticket": "short"}),
                    json.dumps({"ticket": TICKET, "tokens": {"customer-1": "only"}})):
        monkeypatch.setenv("CARTCARE_DEMO_LAUNCH", payload)
        assert main._demo_launch() is None
        assert client().get("/demo-config").status_code == 404
