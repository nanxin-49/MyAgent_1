"""Loopback demo environment shared by the launcher and the H6-4 live evidence.

Two jobs:

1. Find a Redis endpoint that actually authenticates. Neither the host port nor the
   password can be assumed: ``docker compose up`` publishes ``${REDIS_PORT:-6379}``
   and sets the password from ``.env``, so both change when the container is
   recreated. Ports are discovered from compose and every (port, credential)
   combination is probed.
2. Build the child-process environment for a loopback Demo Auth server, including
   dropping the ``ANTHROPIC_*`` variables a Claude Code shell exports (they are
   process-level, and ``load_dotenv()`` does not override existing variables).

No secret is ever printed: candidate *labels* and ports are shown, values are not.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, Mapping, Optional
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]

DEFAULT_REDIS_HOST = "127.0.0.1"
FALLBACK_REDIS_PORTS = (16379, 6379)     # 16379 is the port this machine used before
DEFAULT_CHROMA_HOST = "127.0.0.1"
DEFAULT_CHROMA_PORT = "8001"
COMPOSE_DEFAULT_PASSWORD = "cartcare123"


def compose_host_port(service: str = "redis", container_port: str = "6379") -> Optional[int]:
    """Host port that compose publishes for ``service``; ``None`` when unknown."""
    if shutil.which("docker") is None:
        return None
    try:
        result = subprocess.run(
            ["docker", "compose", "port", service, container_port],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    first = (result.stdout or "").strip().splitlines()[:1]
    if not first or ":" not in first[0]:
        return None
    try:
        return int(first[0].rsplit(":", 1)[-1])
    except ValueError:
        return None


def candidate_ports() -> list[int]:
    """Explicit override, then the compose mapping, then historical defaults."""
    ports: list[int] = []
    explicit = os.getenv("DEMO_REDIS_PORT")
    if explicit:
        ports.append(int(explicit))
    discovered = compose_host_port()
    if discovered is not None and discovered not in ports:
        ports.append(discovered)
    for port in FALLBACK_REDIS_PORTS:
        if port not in ports:
            ports.append(port)
    return ports


def credential_candidates() -> list[tuple[str, str]]:
    """``(label, password)`` pairs to try. Labels are safe to print, passwords are not."""
    from dotenv import dotenv_values

    candidates: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(label: str, password: Optional[str]) -> None:
        if password and password not in seen:
            seen.add(password)
            candidates.append((label, password))

    env_url = os.getenv("DEMO_REDIS_URL") or dotenv_values(ROOT / ".env").get("REDIS_URL") or ""
    add(".env REDIS_URL", urlsplit(env_url).password)
    add("REDIS_PASSWORD", os.getenv("REDIS_PASSWORD"))
    add("compose default", COMPOSE_DEFAULT_PASSWORD)

    passwordless = dotenv_values(ROOT / ".env").get("REDIS_URL")
    if passwordless and not urlsplit(passwordless).password:
        candidates.append(("no password", ""))
    return candidates


def _url(host: str, port: int, password: str) -> str:
    credentials = f":{password}@" if password else ""
    return f"redis://{credentials}{host}:{port}/0"


def local_redis_url(*, probe: bool = True, attempts: int = 6, delay_s: float = 2.0) -> str:
    """First endpoint that answers PING, probed across ports and credentials."""
    host = os.getenv("DEMO_REDIS_HOST", DEFAULT_REDIS_HOST)
    ports, creds = candidate_ports(), credential_candidates()
    if not probe:
        return _url(host, ports[0], creds[0][1] if creds else "")

    import redis

    tried: list[str] = []
    for attempt in range(attempts):
        # Compose reports the ports it just published; re-read them until they settle.
        for port in candidate_ports():
            for label, password in credential_candidates():
                url = _url(host, port, password)
                marker = f"{label}@{port}"
                if marker not in tried:
                    tried.append(marker)
                try:
                    redis.from_url(url, socket_connect_timeout=2,
                                   socket_timeout=2).ping()
                except Exception:
                    continue
                print(f"  redis: {label} @ {host}:{port}")
                return url
        if attempt + 1 < attempts:
            time.sleep(delay_s)
    raise RuntimeError(
        "没有可用的 Redis，已尝试：" + "、".join(tried) +
        "。请确认容器在跑（docker compose up -d redis），"
        "或用 DEMO_REDIS_URL / DEMO_REDIS_PORT 指定地址")


def server_env(fixture_path: Path, credentials: Mapping[str, Any], *,
               redis_url: Optional[str] = None,
               extra: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    """Environment for a loopback Demo Auth server (127.0.0.1 only)."""
    env = dict(os.environ)
    # The agent shell exports a local proxy; load_dotenv() would not override it.
    for leaked in ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN"):
        env.pop(leaked, None)
    env.update({
        "APP_ENV": "development",
        "API_HOST": "127.0.0.1",
        "CARTCARE_AUTH_MODE": "demo",
        "CARTCARE_DEMO_CREDENTIALS": json.dumps(credentials),
        "REDIS_URL": redis_url or local_redis_url(),
        "CHROMA_HOST": os.getenv("DEMO_CHROMA_HOST", DEFAULT_CHROMA_HOST),
        "CHROMA_PORT": os.getenv("DEMO_CHROMA_PORT", DEFAULT_CHROMA_PORT),
        "CARTCARE_BUSINESS_FIXTURE": str(fixture_path),
        "PROMETHEUS_PORT": "0",
    })
    if extra:
        env.update(extra)
    return env
