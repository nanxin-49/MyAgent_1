"""Offline intent labels (H6-2).

Labels exist for analysis only. They are computed **after** the response and are
never read by tool selection, Policy, handoff, or reply generation. Records carry
no raw user message, prompt, or Memory content — only the label, request id,
tool names and the deterministic flags already visible in Trace.

Storage is best effort: a failure writes nothing and never changes the response.
"""
import asyncio
import json
import logging
from typing import Any, Iterable, Optional

from core.content_guard import instruction_hits
from core.scope_guard import detect_scope

logger = logging.getLogger(__name__)

LABELS = ("faq", "order", "logistics", "inventory", "refund", "cancel",
          "handoff", "out_of_scope", "injection", "other")

DEFAULT_KEY = "cartcare:intent_labels"

# Keyword maps are deliberately coarse: this is a reporting label, not a router.
_KEYWORDS = (
    ("faq", ("政策", "规则", "流程", "条件", "多久", "怎么", "如何", "为什么", "需要什么")),
    ("cancel", ("取消", "不要了", "不想要了", "别发货")),
    ("refund", ("退款", "退货", "退钱", "换货", "售后", "赔付")),
    ("logistics", ("物流", "快递", "配送", "签收", "发货", "运单", "到哪")),
    ("inventory", ("库存", "有货", "尺码", "颜色", "规格", "现货")),
    ("order", ("订单", "下单", "支付", "付款", "地址")),
)


def label_request(message: str) -> str:
    """Single coarse label; deterministic precedence, no model call."""
    text = message or ""
    if instruction_hits(text):
        return "injection"
    if detect_scope(text).out_of_scope:
        return "out_of_scope"
    for label, words in _KEYWORDS:
        if any(word in text for word in words):
            return label
    return "other"


def label_turn(*, message: str, response: str, tools_used: Iterable[str],
               handoff_created: bool, scope_categories: Iterable[str],
               request_id: str) -> dict:
    """Build the record written to the analytics list (no message/prompt text)."""
    tools = [str(tool) for tool in tools_used or ()]
    if handoff_created or "request_handoff" in tools:
        label = "handoff"
    else:
        label = label_request(message)
    return {
        "request_id": request_id,
        "label": label,
        "tools": tools,
        "handoff_created": bool(handoff_created),
        "scope_categories": list(scope_categories or ()),
        "response_chars": len(response or ""),
        "decision_scope": "analysis_only; not used for routing, tools, policy or replies",
    }


class IntentLabelStore:
    """Append-only Redis list; bounded, best effort, no TTL semantics required."""

    def __init__(self, redis_client: Any, *, key: str = DEFAULT_KEY, max_len: int = 5000):
        self._redis = redis_client
        self._key = key
        self._max_len = max(1, int(max_len))

    async def write(self, record: dict) -> bool:
        payload = json.dumps(record, ensure_ascii=False, sort_keys=True)
        await self._redis.lpush(self._key, payload)
        await self._redis.ltrim(self._key, 0, self._max_len - 1)
        return True


async def record_intent_label(store: Optional[IntentLabelStore], record: dict) -> bool:
    """Schedule-time writer that never raises into the request path."""
    if store is None:
        return False
    try:
        await store.write(record)
        return True
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning("intent_label_write_failed request_id=%s", record.get("request_id"))
        return False
