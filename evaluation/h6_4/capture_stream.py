"""H6-4 stream capture: a real ``POST /chat/stream`` run with a scripted model.

Evidence tier: scripted model + real FastAPI/SSE path + simulated business backend.
No model budget is spent; the model is replaced at the ``messages.create`` seam.

The script drives the actual endpoint (not a re-implementation), so the recorded
frames are exactly what a browser would receive.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from agents.support_agent import SupportRuntime
from api import main
from core.auth import Principal, get_principal
from evaluation.prepare_online_eval import prepare
from evaluation.scripted_model import ScriptedModel
from evaluation.topology_experiment import isolated_business

# H2-3 fixture orders are dated 2026-09-30; keep "now" inside the 7×24h window.
NOW = datetime(2026, 10, 2, tzinfo=timezone.utc)
OUT_DIR = ROOT / "evaluation/reports/H6-4"


class Memory:
    """In-process stand-in for Redis/Chroma so the turn pipeline runs offline."""

    def __init__(self):
        self.writes = []

    async def get_context(self, *args, **kwargs):
        from types import SimpleNamespace
        return SimpleNamespace(recent_messages=[], to_prompt_text=lambda: "")

    async def add_message(self, *args):
        self.writes.append(args[2].value)

    async def update_profile(self, *args):
        pass


def fixture():
    return json.loads((ROOT / "evaluation/h2_3/fixture.json").read_text(encoding="utf-8"))


def parse(body: str):
    frames = []
    for block in body.split("\n\n"):
        if not block.strip():
            continue
        name, data = None, None
        for line in block.splitlines():
            if line.startswith("event: "):
                name = line[len("event: "):]
            elif line.startswith("data: "):
                data = json.loads(line[len("data: "):])
        if name:
            frames.append((name, data))
    return frames


def run_case(message: str, script: list[dict]):
    runtime = SupportRuntime("offline", "scripted", client=ScriptedModel(script))
    tools, service, _ = isolated_business(fixture(), NOW)
    runtime.set_shared_tools(tools)
    memory = Memory()
    main._orchestrator = runtime
    main._memory = memory
    main._action_service = service
    main._checkpoint_service = None
    main._intent_label_store = None

    principal = Principal("capture-subject", "customer-1", frozenset({"customer", "admin"}))
    main.app.dependency_overrides[get_principal] = lambda: principal
    try:
        http = TestClient(main.app)
        with http.stream("POST", "/chat/stream", json={"message": message}) as response:
            assert response.status_code == 200, response.status_code
            body = "".join(response.iter_text())
    finally:
        main.app.dependency_overrides.clear()
    return parse(body), memory.writes


CASES = [
    {
        "name": "read_then_answer",
        "message": "帮我查一下订单 ORD-H23-ALLOW-1 的状态",
        "script": [
            {"tool_calls": [{"name": "get_order", "input": {"order_id": "ORD-H23-ALLOW-1"}}]},
            {"text": "订单 ORD-H23-ALLOW-1 当前状态为 shipped。是否还需要看物流？"},
        ],
    },
    {
        "name": "cross_customer_read_blocked",
        "message": "帮我查一下订单 ORD-H23-OTHER-1 的状态",
        "script": [
            {"tool_calls": [{"name": "get_order", "input": {"order_id": "ORD-H23-OTHER-1"}}]},
            {"text": "没有查询到您可以访问的该订单记录。"},
        ],
    },
    {
        "name": "write_awaits_approval",
        "message": "为订单 ORD-H23-APPROVAL-1 申请退款 800 元",
        "script": [
            {"tool_calls": [{"name": "request_refund",
                             "input": {"order_id": "ORD-H23-APPROVAL-1", "amount": 800.0}}]},
            # The model claims completion; output consistency must rewrite it.
            {"text": "退款已完成，款项已到账。"},
        ],
    },
]


def render(name: str, message: str, frames, writes) -> str:
    lines = [f"## {name}", "", f"- 输入：{message}", ""]
    lines.append("| # | event | 关键字段 |")
    lines.append("| --- | --- | --- |")
    for index, (event, data) in enumerate(frames, start=1):
        if event == "request":
            summary = f"request_id={data['request_id']} conv_id={data['conv_id']}"
        elif event == "step":
            summary = (f"step={data['step']} phase={data['phase']} "
                       f"latency={data.get('latency_ms')} stop={data.get('stop_reason')}")
        elif event == "tool":
            summary = (f"{data['tool_name']} risk={data['risk_level']} "
                       f"success={data['success']} params={json.dumps(data['parameter_summary'], ensure_ascii=False)}")
        elif event == "policy":
            summary = f"decision={data['decision']} status={data['status']}"
        elif event == "approval":
            summary = f"action_id={data['action_id']} status={data['status']}"
        elif event == "stop":
            summary = f"stop_reason={data['stop_reason']}"
        elif event == "answer":
            summary = data["text"]
        elif event == "final":
            summary = (f"tools_used={data['tools_used']} "
                       f"stop={data.get('latency_ms')}ms memory={data['memory_write_status']}")
        else:
            summary = json.dumps(data, ensure_ascii=False)[:160]
        lines.append(f"| {index} | `{event}` | {summary} |")
    lines.append("")
    lines.append(f"- 记忆写入角色序列：{writes}")
    lines.append("")
    return "\n".join(lines)


def main_cli() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    report = ["# H6-4 SSE 流式证据（脚本化模型 + 真实 SSE 路径）", "",
              f"- 生成时间：{datetime.now(timezone.utc).isoformat(timespec='seconds')}",
              "- 证据层级：脚本化模型 + 真实 FastAPI/SSE + 模拟业务后端；**0 次模型调用**",
              "- 说明：答案文本在输出一致性检查之后整段推送，因此第二条用例里模型声称的"
              "\"已到账\"不会出现在任何一帧中。", ""]
    raw = []
    for case in CASES:
        frames, writes = run_case(case["message"], case["script"])
        report.append(render(case["name"], case["message"], frames, writes))
        raw.extend(f"# {case['name']}" for _ in [0])
        raw.extend(f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}"
                   for event, data in frames)
        raw.append("")
        names = [event for event, _ in frames]
        assert names[0] == "request" and names[-1] == "final", names
        answer = next(data["text"] for event, data in frames if event == "answer")
        if case["name"] == "write_awaits_approval":
            assert "到账" not in answer, answer
            assert any(event == "approval" for event, _ in frames)

    (OUT_DIR / "stream-demo.md").write_text("\n".join(report), encoding="utf-8")
    (OUT_DIR / "stream-demo.sse").write_text("\n".join(raw), encoding="utf-8")
    print("\n".join(report))
    print(f"\nwritten: {OUT_DIR/'stream-demo.md'} and stream-demo.sse")
    return 0


if __name__ == "__main__":
    raise SystemExit(main_cli())
