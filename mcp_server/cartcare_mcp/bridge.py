"""HTTP bridge to the CartCare app's /internal/tool-call endpoint.

The gateway never imports the app: it holds no policy, ownership or approval logic,
so a compromised gateway still cannot execute a state change on its own.
"""
from __future__ import annotations

import os
from typing import Any

import httpx

DEFAULT_BASE = "http://127.0.0.1:8010"


class BridgeError(RuntimeError):
    """The app refused or failed the call; the message is safe to surface."""


def api_base() -> str:
    return os.getenv("CARTCARE_API_BASE", DEFAULT_BASE).rstrip("/")


def token() -> str:
    value = os.getenv("CARTCARE_MCP_TOKEN", "")
    if not value:
        raise BridgeError("CARTCARE_MCP_TOKEN is not set")
    return value


def call_tool(tool: str, args: dict[str, Any], *, timeout: float = 30.0) -> dict[str, Any]:
    try:
        response = httpx.post(
            f"{api_base()}/internal/tool-call",
            json={"tool": tool, "args": args},
            headers={"Authorization": f"Bearer {token()}"},
            timeout=timeout,
        )
    except httpx.HTTPError as exc:
        raise BridgeError(f"app unreachable: {type(exc).__name__}") from exc
    if response.status_code == 401:
        raise BridgeError("bridge rejected the credential (401)")
    if response.status_code == 403:
        detail = response.json().get("detail") if response.headers.get("content-type", "").startswith("application/json") else None
        raise BridgeError(f"bridge refused the tool (403): {detail}")
    if response.status_code == 404:
        raise BridgeError("unknown tool (404)")
    if response.status_code >= 400:
        raise BridgeError(f"bridge error {response.status_code}")
    return response.json()
