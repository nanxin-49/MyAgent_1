"""Development-only bootstrap: same app and storage, scripted SDK, no local secrets."""
from contextlib import contextmanager
import ipaddress
import os
from pathlib import Path
import sys
from unittest.mock import patch
from urllib.parse import urlsplit
import weakref


def clean_environment(source=None):
    env = dict(os.environ if source is None else source)
    prefixes = ("ANTHROPIC_", "OPENAI_", "CARTCARE_", "ECHOMIND_", "CHROMA_", "REDIS_",
                "DEMO_REDIS_", "DEMO_CHROMA_")
    names = {"APP_ENV", "API_HOST", "API_PORT", "PROMETHEUS_PORT",
             "ALERT_WEBHOOK_URL", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
             "PYTEST_PLUGINS", "PYTEST_ADDOPTS"}
    for key in list(env):
        if key.upper().startswith(prefixes) or key.upper() in names:
            env.pop(key)
    env.update(NO_PROXY="127.0.0.1,localhost,::1", PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    return env


@contextmanager
def without_dotenv():
    with patch("dotenv.load_dotenv", return_value=False), \
         patch("dotenv.main.load_dotenv", return_value=False), \
         patch("dotenv.dotenv_values", return_value={}), \
         patch("dotenv.main.dotenv_values", return_value={}):
        yield


@contextmanager
def scripted_sdk():
    """Scoped SDK replacement; never install the fake into the production bootstrap."""
    from demo.scripted_client import ScriptedClient
    with without_dotenv(), patch("agents.support_agent.AsyncAnthropic", ScriptedClient), \
         patch("mcp.tool_manager.AsyncAnthropic", ScriptedClient), \
         patch("anthropic.AsyncAnthropic", ScriptedClient):
        yield


def install_safety(port: int):
    """Fail closed on secrets and remote sockets for the entire child process."""
    if os.getenv("CARTCARE_DEMO_MODE") != "scripted" or os.getenv("APP_ENV") != "development":
        raise RuntimeError("Scripted bootstrap requires an explicit development demo environment")
    redis = urlsplit(os.environ["REDIS_URL"])
    chroma = os.environ["CHROMA_HOST"]
    for host in (redis.hostname, chroma):
        if host != "localhost" and not ipaddress.ip_address(host).is_loopback:
            raise ValueError("Scripted demo storage must use loopback endpoints")
    ports = {port, redis.port or 6379, int(os.environ["CHROMA_PORT"])}
    bindings = weakref.WeakSet()

    def audit(event, args):
        if event == "socket.bind":
            bindings.add(args[0])
        if event == "open" and isinstance(args[0], (str, bytes, os.PathLike)):
            name = Path(os.fsdecode(args[0])).name.lower()
            if name == ".env" or (name.startswith(".env.") and name != ".env.example") or (
                name.startswith("credentials") and name.endswith(".json")
            ):
                raise PermissionError("Scripted demo does not access local credential files")
        if event != "socket.connect" or not isinstance(args[1], tuple):
            return
        host, target = args[1][:2]
        try:
            local = host == "localhost" or ipaddress.ip_address(host).is_loopback
        except ValueError:
            local = False
        owned = target in ports
        if local and not owned:
            for listener in list(bindings):
                try:
                    address = listener.getsockname()
                    if isinstance(address, tuple) and len(address) > 1 and address[1] == target:
                        owned = True
                        break
                except OSError:
                    pass
        if not local or not owned:
            raise PermissionError("Scripted demo allows only its loopback storage and API sockets")
    sys.addaudithook(audit)


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    install_safety(args.port)
    with scripted_sdk():
        import uvicorn
        uvicorn.run("api.main:app", host="127.0.0.1", port=args.port, log_level="info", access_log=False)


if __name__ == "__main__":
    main()
