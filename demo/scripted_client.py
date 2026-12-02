"""Stateless demo SDK responses; never decides policy or produces business receipts."""
import asyncio
from copy import deepcopy
import hashlib
import json
import re
from types import SimpleNamespace

from demo.scenarios_v2 import load_manifest


class ScriptedClient:
    def __init__(self, *, delay_s: float = 0.15, **_kwargs):
        self.messages = self
        self._scenes = {s["message"]: s for s in load_manifest()["scenarios"]}
        self._delay = max(0, min(float(delay_s), 1))
        self.call_count = 0

    async def create(self, **kwargs):
        self.call_count += 1
        if self._delay:
            await asyncio.sleep(self._delay)
        messages = kwargs.get("messages") or []
        message = next((m["content"] for m in reversed(messages)
                        if m.get("role") == "user" and isinstance(m.get("content"), str)), "")
        if "tools" not in kwargs:
            # Auxiliary rewrite/rerank requests still run real retrieval, without an LLM.
            if "检索候选:" in message:
                text = json.dumps([int(i) for i in re.findall(r"(?m)^(\d+)\. ", message)])
            else:
                text = "[]"  # The retrieval manager always retains the original query.
            return self._response(text=text)
        scene = self._scenes.get(message)
        if scene is None:
            return self._response(text="这是脚本模型演示，请选择预设场景；当前输入未触发工具调用。")
        latest = messages[-1].get("content") if messages else None
        if isinstance(latest, list) and any(b.get("type") == "tool_result" for b in latest if isinstance(b, dict)):
            return self._response(text=scene["answer"])
        calls = deepcopy(scene["tools"])
        for call in calls:
            if call["input"].get("query") == "$approved_refund_policy":
                from mcp.default_knowledge_asset import load_approved_defaults
                call["input"]["query"] = load_approved_defaults()[0]["content"]
        return self._response(calls=calls, text=scene["answer"] if not calls else None)

    @staticmethod
    def _response(*, calls=(), text=None):
        content = []
        if text:
            content.append(SimpleNamespace(type="text", text=text))
        for index, call in enumerate(calls):
            digest = hashlib.sha256(json.dumps(call, sort_keys=True).encode()).hexdigest()[:12]
            content.append(SimpleNamespace(type="tool_use", id=f"demo_{digest}_{index}",
                                           name=call["name"], input=call["input"]))
        return SimpleNamespace(content=content, usage=None, model="cartcare-scripted-v2",
                               stop_reason="tool_use" if calls else "end_turn", id="scripted-demo")

    async def close(self):
        return None
