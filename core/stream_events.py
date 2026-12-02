"""Per-request progress events for the streaming endpoint (H6-4).

An event restates something the harness already recorded: the step index, model
usage, the tool that was selected, its parameter summary, the Policy decision and
the approval state. Prompts, model text, hidden reasoning and raw memory are never
copied into an event.

Delivery is defensive by design: a client that disconnected, or a sink that
raises, must never fail a business turn. Sink errors are swallowed here and the
turn continues with its normal result.
"""
import logging
from typing import Any, Awaitable, Callable, Dict, Optional

logger = logging.getLogger(__name__)

EventSink = Callable[[str, Dict[str, Any]], Awaitable[None]]

EVENT_VERSION = 1

REQUEST = "request"
STEP = "step"
TOOL = "tool"
POLICY = "policy"
APPROVAL = "approval"
ANSWER = "answer"
STOP = "stop"
FINAL = "final"
ERROR = "error"


async def emit(sink: Optional[EventSink], event: str, payload: Dict[str, Any]) -> None:
    """Deliver one event if a sink is attached; never raise into the caller."""
    if sink is None:
        return
    try:
        await sink(event, payload)
    except Exception:  # noqa: BLE001 - a lost client is not a turn failure
        logger.debug("stream_event_dropped event=%s", event)
