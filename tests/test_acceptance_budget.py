import asyncio
import json
from types import SimpleNamespace

import pytest


def test_acceptance_budget_counts_failures_restarts_and_stops_before_dispatch(tmp_path):
    from demo.acceptance_budget import Ledger
    path = tmp_path / 'usage.jsonl'
    ledger = Ledger(path, max_calls=2)
    first = ledger.reserve('deepseek-flash', 100)
    ledger.finish(first, None)
    ledger = Ledger(path, max_calls=2)
    second = ledger.reserve('deepseek-flash', 100)
    ledger.finish(second, SimpleNamespace(input_tokens=10, output_tokens=5))
    with pytest.raises(RuntimeError, match='budget'):
        ledger.reserve('deepseek-flash', 100)
    assert len([json.loads(s) for s in path.read_text().splitlines() if json.loads(s)['event']=='reserve']) == 2


def test_acceptance_budget_reserves_context_ceiling_and_fails_closed(tmp_path):
    from demo.acceptance_budget import Ledger
    ledger = Ledger(tmp_path / 'usage.jsonl', max_usd=.2)
    with pytest.raises(RuntimeError, match='budget'):
        ledger.reserve('deepseek-flash', 100)
    with pytest.raises(ValueError):
        ledger.reserve('unpriced-model', 100)
    ledger = Ledger(tmp_path / 'other.jsonl')
    ticket = ledger.reserve('deepseek-flash', 100)
    ledger.finish(ticket, SimpleNamespace(input_tokens=None, output_tokens=1))
    with pytest.raises(RuntimeError, match='usage'):
        ledger.reserve('deepseek-flash', 100)


def test_sdk_wrapper_disables_retries_and_missing_usage_stops_next_dispatch(tmp_path):
    from demo.acceptance_budget import Ledger, client_factory
    calls = []
    class SDK:
        def __init__(self, **kwargs):
            assert kwargs['max_retries'] == 0
            assert kwargs['timeout'] == 30
            self.messages = self

        async def create(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(usage=None)

    async def exercise():
        client = client_factory(Ledger(tmp_path / 'sdk.jsonl'), SDK)()
        with pytest.raises(RuntimeError, match='Missing usage'):
            await client.messages.create(model='deepseek-flash', max_tokens=100)
        with pytest.raises(RuntimeError, match='usage'):
            await client.messages.create(model='deepseek-flash', max_tokens=100)
    asyncio.run(exercise())
    assert len(calls) == 1
