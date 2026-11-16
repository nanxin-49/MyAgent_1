"""One-command local demo: containers, fixture, credentials, API, browser.

    uv run python scripts/start_demo.py

What it does, in order:

1. starts the ``redis`` / ``chromadb`` compose services (skip with ``--no-docker``);
2. regenerates the H5-3 demo fixture so the 7x24h refund windows are fresh;
3. mints ephemeral loopback Demo Auth credentials (printed once, never stored);
4. launches uvicorn with a server-owned identity on 127.0.0.1;
5. waits for ``/ready`` and opens ``/demo``;
6. shuts the server down on Ctrl+C.

The browser page asks for the three tokens; paste them from this terminal. Tokens
are ephemeral and only valid for this process.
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
from demo.prepare_h5_3 import DEFAULT_FIXTURE, DEFAULT_SCENARIOS, prepare as prepare_fixture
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
    scenarios.write_text(json.dumps(scenario_list, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8")
    say(f"      {fixture.relative_to(ROOT)}")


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
            if httpx.get(f"{base}/ready", timeout=3).status_code == 200:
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--no-docker", action="store_true", help="do not touch containers")
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser")
    parser.add_argument("--open-console", action="store_true",
                        help="also open the merchant console /console")
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument("--scenarios", type=Path, default=DEFAULT_SCENARIOS)
    args = parser.parse_args()

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    base = f"http://127.0.0.1:{args.port}"
    say("CartCare 本地演示")
    if port_in_use(args.port):
        say(f"端口 {args.port} 已被占用——多半是上一次的启动还在跑。")
        say("先停掉它（Ctrl+C 或关掉那个终端），或者换一个端口：")
        say(f"    uv run python scripts/start_demo.py --port {next_free_port(args.port + 1)}")
        return 2
    ensure_containers(args.no_docker)
    write_fixture(args.fixture, args.scenarios)

    say("[3/5] 生成一次性 Demo 凭据")
    tokens, identities = make_credentials()
    say("      不写入磁盘，进程退出即失效")

    say("[4/5] 启动 API")
    ticket = launch_ticket()
    env = server_env(args.fixture, identities,
                     extra={"CARTCARE_ACTION_PREFIX": "demo-local-actions",
                            "CARTCARE_CHECKPOINT_PREFIX": "demo-local-checkpoints",
                            "CARTCARE_DEMO_LAUNCH": json.dumps({"ticket": ticket,
                                                                "tokens": tokens})})
    log = ROOT / "logs" / f"start_demo-{time.strftime('%Y%m%d-%H%M%S')}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log_handle = log.open("w", encoding="utf-8", buffering=1)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "api.main:app",
         "--host", "127.0.0.1", "--port", str(args.port), "--log-level", "info"],
        cwd=str(ROOT), env=env, stdout=log_handle, stderr=subprocess.STDOUT)

    try:
        if not wait_ready(base, proc):
            say(f"      启动失败（退出码 {proc.poll()}），日志：{log}")
            for line in log_tail(log):
                say("      | " + line[-160:])
            say("      常见原因：Redis/Chroma 未起、端口被占、.env 缺少 ANTHROPIC_API_KEY")
            return 1
        say(f"      就绪：{base}")

        say("[5/5] 打开浏览器")
        # The fragment carries the credentials so the page can prefill them; it is
        # never sent to the server and the page strips it from the address bar.
        # Ticket in the query string: fragments get dropped by some openers, cookies
        # are not always persisted, but a query string always arrives. The server
        # inlines the credentials into the HTML when the ticket matches.
        launch_url = f"{base}/demo?t={ticket}"
        console_url = f"{base}/console?t={ticket}"
        if not args.no_browser:
            webbrowser.open(launch_url)
            if args.open_console:
                webbrowser.open(console_url)

        say()
        say("=" * 62)
        say(f"  用户端      {base}/demo")
        say("              带凭据的启动链接（浏览器没自动打开就手动粘这一行）：")
        say(f"              {launch_url}")
        say(f"  商家端      {base}/console")
        say(f"              {console_url}")
        say("              用 --open-console 可以启动时一起打开")
        say(f"  轨迹视图    {base}/trace/view")
        say(f"  API 文档    {base}/docs")
        say()
        say("  客户 token（配 user_id customer-1 / customer-2）")
        say(f"    {tokens['customer-1']}")
        say(f"    {tokens['customer-2']}")
        say("  审阅 token（Approve / Reject）")
        say(f"    {tokens['reviewer']}")
        say("  管理 token（Trace / trace view）")
        say(f"    {tokens['admin']}")
        say()
        say("  勾选「流式进度（/chat/stream）」可以看到逐条进度事件。")
        say("  按 Ctrl+C 停止服务。")
        say("=" * 62)
        say()

        while proc.poll() is None:
            time.sleep(0.5)
        say(f"服务已退出（退出码 {proc.returncode}），日志：{log}")
        for line in log_tail(log):
            say("  | " + line[-160:])
        return proc.returncode or 0
    except KeyboardInterrupt:
        say("\n停止服务…")
        return 0
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()
        log_handle.close()


if __name__ == "__main__":
    raise SystemExit(main())
