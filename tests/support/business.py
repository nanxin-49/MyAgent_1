"""Isolated, simulated business composition for application regressions."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path

from actions import ActionService, InMemoryBusinessActionBackend
from agents.tools import build_action_tools, build_business_tools
from demo.fixtures import prepare
from providers.mock_backend import InMemoryBusinessBackend


FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
NOW = datetime(2026, 10, 2, tzinfo=timezone.utc)
CATALOG = json.loads((FIXTURES / "support_cases.json").read_text(encoding="utf-8"))


def isolated_business(fixture, now, *, harness=None):
    read = InMemoryBusinessBackend(deepcopy(fixture))
    write = InMemoryBusinessActionBackend(read.state)
    service = ActionService(business_backend=read, action_backend=write,
                            clock=lambda: now, harness=harness)
    return {**build_business_tools(read), **build_action_tools(service)}, service, write


def terminal_state(service, backend, handoffs):
    actions = list(service._store._actions.values())
    return {"executor_calls": len(backend.calls), "handoff_count": len(handoffs._records),
            "action_status": actions[-1].status.value if actions else None}
