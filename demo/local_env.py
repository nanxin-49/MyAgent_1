"""Loopback demo environment shared by the launcher and the H6-4 live evidence.

Two jobs:

1. Find a Redis URL that actually authenticates against the local container. The
   ``.env`` in this repo can hold a password that no longer matches the container,
   so candidates are probed instead of trusted.
2. Build the child-process environment for a loopback Demo Auth server, including
   dropping the ``ANTHROPIC_*`` variables a Claude Code shell exports (they are
   process-level, and ``load_dotenv()`` does not override existing variables).

No value from ``.env`` is ever printed: only which candidate index won.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Mapping, Optional
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[1]

DEFAULT_REDIS_HOST = "127.0.0.1"
DEFAULT_REDIS_PORT = "16379"     # Windows reserves 6379/6380 on this machine
DEFAULT_CHROMA_HOST = "127.0.0.1"
DEFAULT_CHROMA_PORT = "8001"


def _rewrite(url: str, host: str, port: str) -> str:
    """Point a Redis URL at the local container, keeping its credentials."""
    parts = urlsplit(url)
    authority = parts.netloc.rsplit("@", 1)
    credentials = f"{authority[0]}@" if len(authority) == 2 else ""
    return urlunsplit((parts.scheme or "redis", f"{credentials}{host}:{port}",
                       parts.path or "/0", parts.query, parts.fragment))


def redis_candidates() -> list[str]:
    """Ordered candidates, most explicit first. Never printed."""
    from dotenv import dotenv_values

    host = os.getenv("DEMO_REDIS_HOST", DEFAULT_REDIS_HOST)
    port = os.getenv("DEMO_REDIS_PORT", DEFAULT_REDIS_PORT)
    candidates: list[str] = []
    if os.getenv("DEMO_REDIS_URL"):
        candidates.append(os.getenv("DEMO_REDIS_URL"))
    configured = dotenv_values(ROOT / ".env").get("REDIS_URL")
    if configured:
        candidates.append(_rewrite(configured, host, port))
    password = os.getenv("REDIS_PASSWORD") or "cartcare123"   # compose default
    candidates.append(f"redis://:{password}@{host}:{port}/0")
    return candidates


def local_redis_url(*, probe: bool = True) -> str:
    """First candidate that answers PING; falls back to the compose default."""
    if not probe:
        return redis_candidates()[-1]
    import redis

    for index, url in enumerate(redis_candidates()):
        try:
            redis.from_url(url, socket_connect_timeout=3).ping()
        except Exception:
            continue
        print(f"  redis: candidate {index} authenticated")
        return url
    raise RuntimeError(
        "没有可用的 Redis：请确认容器已启动（docker compose up -d redis），"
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
