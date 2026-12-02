"""Local demo. Default scripted mode has no model keys or shared service state.

    uv run python scripts/start_demo.py --open-console
    uv run python scripts/start_demo.py --mode real --open-console

Scripted mode owns disposable loopback Redis/Chroma and removes them on exit.
Real mode retains the user's explicitly configured model/service environment.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import httpx

from demo.local_env import compose_host_port, server_env
from demo.scenarios_v2 import VERSION, prepare as prepare_fixture
from demo.print_credentials import credentials as make_credentials


def say(message: str = "") -> None:
    print(message, flush=True)


def launch_ticket() -> str:
    """One-time ticket shared with the server via CARTCARE_DEMO_LAUNCH."""
    import secrets

    return secrets.token_urlsafe(32)


def credential_fragment(tokens: dict) -> str:
    """base64url JSON of the demo tokens, for the page's ``#demo-creds=`` fragment."""
    import base64
    import json

    payload = json.dumps({"customer-1": tokens["customer-1"],
                          "customer-2": tokens["customer-2"],
                          "reviewer": tokens["reviewer"],
                          "admin": tokens["admin"]}, ensure_ascii=False)
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii").rstrip("=")


def ensure_containers(skip: bool) -> None:
    if skip:
        say("[1/5] 跳过 Docker（--no-docker）")
        return
    say("[1/5] 启动 Redis / Chroma 容器")
    if shutil.which("docker") is None:
        say("      未找到 docker，跳过；若 /ready 失败请手动启动依赖")
        return
    result = subprocess.run(["docker", "compose", "up", "-d", "redis", "chromadb"],
                            cwd=str(ROOT), capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
    if result.returncode != 0:
        say("      docker compose 失败，继续尝试启动服务：")
        say("      " + (result.stderr or result.stdout).strip().splitlines()[-1][:200])
        return
    # compose publishes ${REDIS_PORT:-6379}; report what it actually mapped instead
    # of assuming the historical 16379.
    published = compose_host_port()
    say(f"      已就绪（Redis 宿主机端口 {published if published else '未解析到，稍后按候选探测'}）")


def write_fixture(fixture: Path, scenarios: Path) -> None:
    say("[2/5] 生成演示 fixture（退款窗口重新计时）")
    from datetime import datetime, timezone
    data, scenario_list = prepare_fixture(datetime.now(timezone.utc))
    import json
    fixture.parent.mkdir(parents=True, exist_ok=True)
    scenarios.parent.mkdir(parents=True, exist_ok=True)
    fixture.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    scenarios.write_text(json.dumps({"version": VERSION, "scenarios": scenario_list}, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8")
    say(f"      fixture 已生成（{len(scenario_list)} 个匹配场景）")


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    """True when something already accepts connections on the port."""
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(1.0)
        return sock.connect_ex((host, port)) == 0


def next_free_port(start: int, *, reserved: tuple[int, ...] = (8001,)) -> int:
    """First port above ``start`` that is free and not one of the dependency ports."""
    for candidate in range(start, start + 40):
        if candidate in reserved:
            continue
        if not port_in_use(candidate):
            return candidate
    return start + 1


def wait_ready(base: str, proc: subprocess.Popen, timeout_s: float = 120) -> bool:
    """True only when the *child* answers /ready, not a leftover server."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        try:
            if httpx.get(f"{base}/ready", timeout=3, trust_env=False).status_code == 200:
                return proc.poll() is None      # the responder may have died on bind
        except httpx.HTTPError:
            pass
        time.sleep(1.0)
    return False


def log_tail(path: Path, lines: int = 6) -> list[str]:
    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [line for line in content if line.strip()][-lines:]


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("scripted", "real"), default="scripted")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--no-docker", action="store_true", help="use explicitly selected services")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--open-console", action="store_true")
    parser.add_argument("--fixture", type=Path, help="new output file; existing files are never overwritten")
    parser.add_argument("--scenarios", type=Path, help="new scenario output file")
    parser.add_argument("--redis-url", help="explicit loopback Redis URL for scripted --no-docker")
    parser.add_argument("--chroma-host", default=None)
    parser.add_argument("--chroma-port", type=int)
    return parser


def build_launch_env(args, fixture, identities, tokens, ticket, run_id, *, redis_url=None, chroma_port=None):
    config = {"mode": args.mode, "scenario_version": VERSION, "run_id": run_id}
    extra = {"CARTCARE_ACTION_PREFIX": "ui-" + run_id + "-actions",
             "CARTCARE_CHECKPOINT_PREFIX": "ui-" + run_id + "-checkpoints",
             "CARTCARE_DEMO_MODE": args.mode,
             "CARTCARE_DEMO_LAUNCH": json.dumps({"ticket": ticket, "tokens": tokens, "config": config})}
    if args.mode == "scripted":
        from demo.scripted_runtime import clean_environment
        env = clean_environment()
        env.update({"APP_ENV": "development", "API_HOST": "127.0.0.1", "CARTCARE_AUTH_MODE": "demo",
                    "CARTCARE_DEMO_CREDENTIALS": json.dumps(identities),
                    "CARTCARE_BUSINESS_FIXTURE": str(fixture.resolve()),
                    "REDIS_URL": redis_url, "CHROMA_HOST": args.chroma_host or "127.0.0.1",
                    "CHROMA_PORT": str(chroma_port), "PROMETHEUS_PORT": "0", "CARTCARE_INTENT_LABELS": "0",
                    "ANTHROPIC_API_KEY": "scripted-no-real-key", "ANTHROPIC_MODEL": "cartcare-scripted-v2",
                    "ANTHROPIC_BASE_URL": "http://127.0.0.1:1", **extra})
        return env
    env = server_env(fixture, identities, redis_url=redis_url, extra=extra)
    if args.chroma_host:
        env["CHROMA_HOST"] = args.chroma_host
    if chroma_port:
        env["CHROMA_PORT"] = str(chroma_port)
    return env


def main() -> int:
    from contextlib import ExitStack
    import uuid
    parser = build_parser()
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    if args.mode == "scripted" and args.no_docker and not (args.redis_url and args.chroma_port):
        parser.error("scripted --no-docker requires --redis-url and --chroma-port; shared services are never auto-detected")
    if args.mode == "scripted":
        import ipaddress
        from urllib.parse import urlsplit
        for host in (urlsplit(args.redis_url).hostname if args.redis_url else "127.0.0.1",
                     args.chroma_host or "127.0.0.1"):
            try:
                if host != "localhost" and not ipaddress.ip_address(host).is_loopback:
                    raise ValueError()
            except ValueError:
                parser.error("scripted storage must use explicit loopback endpoints")
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    base = f"http://127.0.0.1:{args.port}"
    if port_in_use(args.port):
        say(f"端口 {args.port} 已被占用；请选择 --port {next_free_port(args.port + 1)}")
        return 2
    run_id = uuid.uuid4().hex
    directory = ROOT / "data" / "demo" / run_id
    fixture = args.fixture or directory / "business.json"
    scenarios = args.scenarios or directory / "scenarios.json"
    if fixture.resolve() == scenarios.resolve() or fixture.exists() or scenarios.exists():
        parser.error("fixture/scenario output paths must be distinct new files")
    say("CartCare · " + ("脚本模型演示（无模型请求）" if args.mode == "scripted" else "真实模型模式（由用户配置）"))
    proc = None
    try:
        with ExitStack() as stack:
            import signal
            def interrupt(_signum, _frame):
                raise KeyboardInterrupt
            for name in ("SIGTERM", "SIGBREAK"):
                signum = getattr(signal, name, None)
                if signum is not None:
                    previous = signal.signal(signum, interrupt)
                    stack.callback(signal.signal, signum, previous)
            redis_url, chroma_port = args.redis_url, args.chroma_port
            if args.mode == "scripted" and not args.no_docker:
                from demo.isolated_services import IsolatedServices
                say("启动本次专属 Redis/Chroma；退出时只清理本次服务…")
                services = stack.enter_context(IsolatedServices(run_id))
                redis_url, chroma_port = services.redis_url, services.chroma_port
            elif args.mode == "real":
                ensure_containers(args.no_docker)
            write_fixture(fixture, scenarios)
            tokens, identities = make_credentials()
            ticket = launch_ticket()
            env = build_launch_env(args, fixture, identities, tokens, ticket, run_id,
                                   redis_url=redis_url, chroma_port=chroma_port)
            log = ROOT / "logs" / f"demo-{run_id}.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            handle = stack.enter_context(log.open("w", encoding="utf-8", buffering=1))
            command = ([sys.executable, "-B", "-m", "demo.scripted_runtime", "--port", str(args.port)]
                       if args.mode == "scripted" else
                       [sys.executable, "-m", "uvicorn", "api.main:app", "--host", "127.0.0.1",
                        "--port", str(args.port), "--log-level", "info"])
            proc = subprocess.Popen(command, cwd=str(ROOT), env=env, stdout=handle, stderr=subprocess.STDOUT)
            # Stop the API before closing logs or disposing its storage, including on Ctrl+C.
            def stop():
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=5)
            stack.callback(stop)
            if not wait_ready(base, proc):
                say("API 未就绪，请查看本次 logs/demo-<run_id>.log；未回退到其他服务或模型。")
                return 1
            demo_url, console_url = f"{base}/demo?t={ticket}", f"{base}/console?t={ticket}"
            say("用户端：" + demo_url)
            say("商家端：" + console_url)
            say("链接仅供本机使用；新会话不重置订单；按 Ctrl+C 停止。")
            if not args.no_browser:
                webbrowser.open(demo_url)
                if args.open_console:
                    webbrowser.open(console_url)
            while proc.poll() is None:
                time.sleep(.5)
            return proc.returncode or 0
    except KeyboardInterrupt:
        say("已停止 API 并清理本次拥有的服务。")
        return 0
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        say("演示启动失败：" + str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
