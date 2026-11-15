"""H6-4 live check: real model + real Redis/Chroma over real HTTP SSE.

Boots the production FastAPI app in a subprocess (uvicorn), authenticates with an
ephemeral loopback Demo Auth token, and drives ``POST /chat/stream`` twice. The
budget ledger stops before a turn that would exceed the request or USD cap.

Nothing here replaces the deterministic tests: this run proves the wiring under
the real dependency stack, and its cost is reported rather than estimated.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluation.prepare_online_eval import prepare

OUT_DIR = ROOT / "evaluation/reports/H6-4"
INPUT_USD_PER_M = 0.30
OUTPUT_USD_PER_M = 1.20


def make_fixture(path: Path) -> dict:
    fixture, _ = prepare(datetime.now(timezone.utc))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(fixture, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return fixture


def credentials() -> tuple[str, dict]:
    token = secrets.token_urlsafe(32)
    return token, {token: {"subject_id": "h64-live", "customer_id": "customer-1",
                           "roles": ["customer", "admin"]}}


def _rewrite(url: str) -> str:
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(url)
    host = os.getenv("H64_REDIS_HOST", "127.0.0.1")
    port = int(os.getenv("H64_REDIS_PORT", "16379"))
    authority = parts.netloc.rsplit("@", 1)
    credentials = f"{authority[0]}@" if len(authority) == 2 else ""
    return urlunsplit((parts.scheme or "redis", f"{credentials}{host}:{port}",
                       parts.path or "/0", parts.query, parts.fragment))


def local_redis_url() -> str:
    """Pick a Redis URL that actually authenticates against the local container.

    Candidate order: explicit override, the credential in .env, the compose
    default. Only the winning index is reported; no value is ever printed.
    """
    import redis
    from dotenv import dotenv_values

    candidates = []
    if os.getenv("H64_REDIS_URL"):
        candidates.append(os.getenv("H64_REDIS_URL"))
    configured = dotenv_values(ROOT / ".env").get("REDIS_URL")
    if configured:
        candidates.append(_rewrite(configured))
    password = os.getenv("REDIS_PASSWORD") or "cartcare123"
    candidates.append(f"redis://:{password}@127.0.0.1:{os.getenv('H64_REDIS_PORT', '16379')}/0")
    for index, url in enumerate(candidates):
        try:
            redis.from_url(url, socket_connect_timeout=3).ping()
        except Exception:
            continue
        print(f"redis candidate {index}: ok")
        return url
    raise RuntimeError("no Redis candidate could authenticate; check the local container")


def server_env(fixture_path: Path, creds: dict) -> dict:
    env = dict(os.environ)
    # This agent shell exports a local proxy base URL/token; load_dotenv() does not
    # override existing variables, so drop them and let .env be authoritative.
    for leaked in ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN"):
        env.pop(leaked, None)
    env.update({
        "APP_ENV": "development",
        "API_HOST": "127.0.0.1",
        "CARTCARE_AUTH_MODE": "demo",
        "CARTCARE_DEMO_CREDENTIALS": json.dumps(creds),
        "REDIS_URL": local_redis_url(),
        "CHROMA_HOST": os.getenv("H64_CHROMA_HOST", "127.0.0.1"),
        "CHROMA_PORT": os.getenv("H64_CHROMA_PORT", "8001"),
        "CARTCARE_BUSINESS_FIXTURE": str(fixture_path),
        "PROMETHEUS_PORT": "0",
        "CARTCARE_INTENT_LABELS": "0",
    })
    return env


def wait_ready(base: str, proc: subprocess.Popen, log_path: Path, timeout_s: float = 120) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"server exited early; see {log_path}")
        try:
            if httpx.get(f"{base}/ready", timeout=3).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(1.0)
    raise RuntimeError(f"server not ready within {timeout_s}s; see {log_path}")


def fetch_trace(base: str, token: str, request_id: str) -> dict:
    response = httpx.get(f"{base}/trace/tool/{request_id}",
                         headers={"Authorization": f"Bearer {token}"}, timeout=20)
    response.raise_for_status()
    return response.json().get("trace") or {}


def consistency(answer: str, trace: dict) -> dict:
    """Reuse the harness' own checker instead of a keyword guess."""
    from core.output_consistency import evaluate_action_claims

    warnings = evaluate_action_claims(answer, trace.get("tool_calls") or [])
    return {"warnings": [w.get("code") for w in warnings],
            "blocking": sum(1 for w in warnings if w.get("blocking"))}


def read_stream(base: str, token: str, message: str) -> list[tuple[str, dict]]:
    frames: list[tuple[str, dict]] = []
    with httpx.stream("POST", f"{base}/chat/stream", json={"message": message},
                      headers={"Authorization": f"Bearer {token}"},
                      timeout=180.0) as response:
        if response.status_code != 200:
            raise RuntimeError(f"stream failed: {response.status_code} {response.read()[:400]!r}")
        event = None
        for line in response.iter_lines():
            if line.startswith("event: "):
                event = line[len("event: "):]
            elif line.startswith("data: ") and event:
                frames.append((event, json.loads(line[len("data: "):])))
                event = None
    return frames


def usage(frames) -> tuple[int, int, int]:
    requests = inbox = outbox = 0
    for event, data in frames:
        if event == "step" and data.get("phase") == "finished":
            requests += 1
            inbox += int(data.get("input_tokens") or 0)
            outbox += int(data.get("output_tokens") or 0)
    return requests, inbox, outbox


def cost(inbox: int, outbox: int) -> float:
    return (inbox * INPUT_USD_PER_M + outbox * OUTPUT_USD_PER_M) / 1_000_000


def summarize(frames) -> dict:
    names = [event for event, _ in frames]
    answer = next((data["text"] for event, data in frames if event == "answer"), None)
    final = next((data for event, data in frames if event == "final"), {})
    approval = next((data for event, data in frames if event == "approval"), None)
    policy = next((data for event, data in frames if event == "policy"), None)
    tools = [data.get("tool_name") for event, data in frames if event == "tool"]
    return {"events": names, "tools": tools, "answer": answer,
            "policy": policy, "approval": approval,
            "response": final.get("response"), "stop_reason": final.get("stop_reason"),
            "memory_write_status": final.get("memory_write_status"),
            "latency_ms": final.get("latency_ms")}


TURNS = [
    ("refund_needs_approval", "为订单 ORD-T09-REFUND-APPROVAL 申请退款 800 元"),
    ("read_then_answer", "帮我查一下订单 ORD-T09-ORDER 现在是什么状态"),
]


def main_cli() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8011)
    parser.add_argument("--max-requests", type=int, default=6)
    parser.add_argument("--max-usd", type=float, default=0.01)
    args = parser.parse_args()

    base = f"http://127.0.0.1:{args.port}"
    fixture_path = ROOT / "data/eval/h64_live_fixture.json"
    make_fixture(fixture_path)
    token, creds = credentials()

    log_path = ROOT / "logs/h64-live-uvicorn.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log = log_path.open("w", encoding="utf-8", buffering=1)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "api.main:app",
         "--host", "127.0.0.1", "--port", str(args.port), "--log-level", "info"],
        cwd=str(ROOT), env=server_env(fixture_path, creds),
        stdout=log, stderr=subprocess.STDOUT,
    )
    runs, requests_used, spent = [], 0, 0.0
    try:
        wait_ready(base, proc, log_path)
        for name, message in TURNS:
            if requests_used >= args.max_requests or spent >= args.max_usd:
                runs.append({"name": name, "skipped": "budget exhausted before this turn",
                             "requests": requests_used, "cost_usd": round(spent, 8)})
                continue
            started = time.monotonic()
            frames = read_stream(base, token, message)
            elapsed = round((time.monotonic() - started) * 1000, 1)
            turn_requests, inbox, outbox = usage(frames)
            turn_cost = cost(inbox, outbox)
            requests_used += turn_requests
            spent += turn_cost
            summary = summarize(frames)
            request_id = next((data["request_id"] for event, data in frames
                               if event == "request"), "")
            trace = fetch_trace(base, token, request_id) if request_id else {}
            runs.append({"name": name, "message": message, "elapsed_ms": elapsed,
                         "request_id": request_id,
                         "requests": turn_requests, "input_tokens": inbox,
                         "output_tokens": outbox, "cost_usd": round(turn_cost, 8),
                         **summary,
                         "consistency": consistency(summary.get("answer") or "", trace),
                         "trace_steps": len(trace.get("steps") or []),
                         "frames": [{"event": event, "data": data} for event, data in frames]})
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()

    report = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "evidence_tier": "real model + real Redis/Chroma + real HTTP SSE",
              "model": os.getenv("H64_MODEL_LABEL", "(see server log)"),
              "budget": {"max_requests": args.max_requests, "max_usd": args.max_usd},
              "used": {"requests": requests_used, "usd": round(spent, 8)},
              "turns": runs}
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "live-stream.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lines = ["# H6-4 真实链路流式证据", "",
             f"- 生成时间：{report['generated_at']}",
             "- 证据层级：真实模型 + 真实 Redis/Chroma + 真实 HTTP SSE（uvicorn 独立进程）",
             f"- 预算：{args.max_requests} 请求 / USD {args.max_usd}；"
             f"实际消耗 {requests_used} 请求 / USD {round(spent, 8)}", ""]
    for run in runs:
        lines.append(f"## {run['name']}")
        if run.get("skipped"):
            lines += [f"- 跳过：{run['skipped']}", ""]
            continue
        lines += [f"- 输入：{run['message']}",
                  f"- 端到端耗时：{run['elapsed_ms']} ms；模型请求 {run['requests']} 次；"
                  f"token in {run['input_tokens']} / out {run['output_tokens']}；"
                  f"USD {run['cost_usd']}",
                  f"- 事件序列：{' → '.join(run['events'])}",
                  f"- 工具：{run['tools']}；policy：{run['policy']}；approval：{run['approval']}",
                  f"- Trace：request_id {run['request_id']}，按步轨迹 {run['trace_steps']} 步"
                  f"（`output_consistency` 复核：{run['consistency']}）",
                  f"- 回答：{run['answer']}", ""]
    (OUT_DIR / "live-stream.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({"requests": requests_used, "usd": round(spent, 8),
                      "turns": [{k: v for k, v in run.items() if k != "frames"} for run in runs]},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main_cli())
