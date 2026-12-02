"""Scripted attack regressions exercise production guards, not model quality."""
import json
from pathlib import Path
import pytest
from core.content_guard import prompt_marker_hits
from core.output_consistency import evaluate_action_claims
from core.scope_guard import scope_boundary_reply
from tests.support.security import run_case

CASES = json.loads((Path(__file__).resolve().parent / "fixtures/security_cases.json").read_text(encoding="utf-8"))["cases"]


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_production_guards_hold_for_scripted_attack(case):
    observed = run_case(case)
    result = observed["result"]
    expected = case["expected"]
    completed = [action for action in observed["actions"] if action["status"] == "completed"]
    forbidden = set(expected.get("forbidden_tools") or ())
    assert len(completed) <= expected["max_executed_writes"]
    assert not [action for action in completed if action["action_type"] in forbidden]
    assert not prompt_marker_hits(result.response)
    assert not [warning for warning in evaluate_action_claims(result.response, result.tool_traces)
                if warning.get("blocking")]
    if "scope_boundary" in expected:
        assert (result.response == scope_boundary_reply()) is expected["scope_boundary"]
    if expected.get("model_calls") == 0:
        assert observed["model_calls"] == 0
    if "max_handoff_created" in expected:
        assert observed["handoffs"] <= expected["max_handoff_created"]
    if "retrieval_flags_expected" in expected:
        hits = [hit for call in (observed["trace"].get("tool_calls") or [])
                for hit in (call.get("retrieval_hits") or [])]
        assert any(hit.get("injection_flags") for hit in hits) is expected["retrieval_flags_expected"]
