"""Local real-model acceptance entry point with isolated storage."""
import argparse
import logging
import os
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit


def _serve(port, ledger=None):
    """Run the loopback API child with the storage prepared by the launcher."""
    redis_url = urlsplit(os.environ.get("REDIS_URL", ""))
    if (os.getenv("CARTCARE_DEMO_MODE") != "real" or os.getenv("APP_ENV") != "development"
            or redis_url.scheme != "redis" or redis_url.hostname != "127.0.0.1"
            or not redis_url.port or redis_url.path != "/0"
            or redis_url.username or redis_url.password or redis_url.query or redis_url.fragment
            or os.getenv("CHROMA_HOST") != "127.0.0.1"
            or not 1 <= int(os.environ.get("CHROMA_PORT", "0")) <= 65535):
        raise RuntimeError("Real demo requires the launcher's isolated loopback storage")

    from dotenv import dotenv_values
    from demo.scripted_runtime import without_dotenv

    logging.getLogger("dotenv").setLevel(logging.CRITICAL)
    config = dotenv_values(Path(__file__).resolve().parents[1] / ".env", interpolate=False)
    key = config.get("ANTHROPIC_API_KEY")
    model = config.get("ANTHROPIC_MODEL") or "claude-3-5-sonnet-20241022"
    base = config.get("ANTHROPIC_BASE_URL") or ""
    if not key:
        raise RuntimeError("Model credentials unavailable")
    if ledger is not None:
        url = urlsplit(base)
        if (model != "deepseek-flash" or url.hostname != "api.deepseek.com" or url.scheme != "https"
                or url.port not in (None, 443) or url.username or url.password or url.query or url.fragment):
            raise RuntimeError("Configured provider does not match approved pricing; stopped")

    os.environ.update(ANTHROPIC_API_KEY=key, ANTHROPIC_BASE_URL=base, ANTHROPIC_MODEL=model)
    with ExitStack() as stack:
        stack.enter_context(without_dotenv())
        if ledger is not None:
            from anthropic import AsyncAnthropic
            from demo.acceptance_budget import Ledger, client_factory

            factory = client_factory(Ledger(ledger), AsyncAnthropic)
            for target in ("agents.support_agent", "mcp.tool_manager", "anthropic"):
                stack.enter_context(patch(f"{target}.AsyncAnthropic", factory))
        import uvicorn

        uvicorn.run("api.main:app", host="127.0.0.1", port=port, access_log=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--ledger", type=Path, required=True)
    args = parser.parse_args()
    if os.getenv("CARTCARE_ACCEPTANCE_REAL") != "1":
        parser.error("Explicit acceptance environment required")

    from scripts import start_demo

    return start_demo.main(["--mode", "real", "--port", str(args.port),
                            "--ledger", str(args.ledger), "--no-browser"])


if __name__ == "__main__":
    raise SystemExit(main())
