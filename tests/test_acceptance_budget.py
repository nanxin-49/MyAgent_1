import asyncio
import json
from types import SimpleNamespace

import pytest


def test_acceptance_budget_counts_failures_restarts_and_stops_before_dispatch(tmp_path):
    from demo.acceptance_budget import Ledger
    path = tmp_path / 'usage.jsonl'
    ledger = Ledger(path, max_calls=2)
    first = ledger.reserve('deepseek-flash', 100)
    ledger.record_failure(first)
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
    with pytest.raises(RuntimeError, match='usage'):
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


@pytest.mark.parametrize('usage', [
    SimpleNamespace(input_tokens=False, output_tokens=1),
    SimpleNamespace(input_tokens=1, output_tokens=''),
    SimpleNamespace(input_tokens=1, output_tokens=1, cache_read_input_tokens=[]),
    SimpleNamespace(input_tokens=1, output_tokens=1, cache_creation_input_tokens=False),
    SimpleNamespace(input_tokens=-1, output_tokens=1),
    SimpleNamespace(input_tokens=1),
    SimpleNamespace(input_tokens=1_000_000, output_tokens=1, cache_read_input_tokens=1),
    SimpleNamespace(input_tokens=1, output_tokens=101),
])
def test_invalid_usage_rejects_current_tool_response_and_latches_across_clients(tmp_path, usage):
    from demo.acceptance_budget import Ledger, client_factory

    path = tmp_path / 'usage.jsonl'
    ledger = Ledger(path)
    calls = []

    class SDK:
        def __init__(self, **kwargs):
            self.messages = self

        async def create(self, **kwargs):
            calls.append(kwargs)
            await asyncio.sleep(0)
            return SimpleNamespace(usage=usage, content=[{'type': 'tool_use', 'name': 'request_refund'}])

    async def exercise():
        factory = client_factory(ledger, SDK)
        first, second = factory(), factory()
        results = await asyncio.gather(
            first.messages.create(model='deepseek-flash', max_tokens=100),
            second.messages.create(model='deepseek-flash', max_tokens=100),
            return_exceptions=True,
        )
        assert all(isinstance(result, RuntimeError) and 'usage' in str(result) for result in results)

    asyncio.run(exercise())
    assert len(calls) == 1
    assert [row['event'] for row in ledger.rows()] == ['reserve', 'failure']
    with pytest.raises(RuntimeError, match='usage'):
        Ledger(path).reserve('deepseek-flash', 100)


def test_missing_usage_failure_is_recorded_with_no_intermediate_completion(tmp_path):
    from demo.acceptance_budget import Ledger

    ledger = Ledger(tmp_path / 'usage.jsonl')
    ticket = ledger.reserve('deepseek-flash', 100)
    with pytest.raises(RuntimeError, match='Missing usage'):
        ledger.finish(ticket, None)
    assert ledger.rows()[-1] == {'event': 'failure', 'id': ticket, 'invalid_usage': True}


def test_unsettled_reservation_blocks_restart(tmp_path):
    from demo.acceptance_budget import Ledger

    path = tmp_path / 'usage.jsonl'
    Ledger(path).reserve('deepseek-flash', 100)
    with pytest.raises(RuntimeError, match='unsettled'):
        Ledger(path).reserve('deepseek-flash', 100)


def test_valid_usage_settles_zero_and_null_optional_counts(tmp_path):
    from demo.acceptance_budget import Ledger

    ledger = Ledger(tmp_path / 'usage.jsonl')
    ticket = ledger.reserve('deepseek-flash', 100)
    ledger.finish(ticket, SimpleNamespace(input_tokens=0, output_tokens=100,
                                          cache_creation_input_tokens=None, cache_read_input_tokens=10))
    row = ledger.rows()[-1]
    assert row['event'] == 'settle'
    assert row['usage'] == {'input_tokens': 0, 'output_tokens': 100,
                            'cache_creation_input_tokens': 0, 'cache_read_input_tokens': 10}
    assert row['usd_upper'] == pytest.approx(0.000123)
    assert ledger.reserve('deepseek-flash', 100) == 2


def test_failed_ledger_write_blocks_before_next_dispatch_and_after_restart(tmp_path, monkeypatch):
    from demo.acceptance_budget import Ledger

    path = tmp_path / 'usage.jsonl'
    ledger = Ledger(path)
    ticket = ledger.reserve('deepseek-flash', 100)

    def disk_error(_fd):
        raise OSError('disk unavailable')

    with monkeypatch.context() as disk:
        disk.setattr('demo.acceptance_budget.os.fsync', disk_error)
        with pytest.raises(RuntimeError, match='ledger write failed'):
            ledger.finish(ticket, None)
    with pytest.raises(RuntimeError, match='further dispatch stopped'):
        ledger.reserve('deepseek-flash', 100)
    with pytest.raises(RuntimeError, match='further dispatch stopped'):
        Ledger(path).reserve('deepseek-flash', 100)


def test_second_supervisor_cannot_claim_same_ledger(tmp_path):
    from demo.acceptance_budget import Ledger

    path = tmp_path / 'usage.jsonl'
    with Ledger(path).claim(), pytest.raises(FileExistsError):
        with Ledger(path).claim():
            pytest.fail('ledger claimed twice')
    with Ledger(path).claim():
        assert path.with_suffix('.jsonl.lock').is_file()
    assert not path.with_suffix('.jsonl.lock').exists()


def test_bad_rag_usage_aborts_remaining_tools_in_the_same_agent_turn(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    from agents.agent_orchestrator import Request
    from agents.support_agent import SupportRuntime
    from agents.tools import build_shared_rag_tools
    from demo.acceptance_budget import Ledger, client_factory
    from demo.scenarios_v2 import prepare
    from mcp.tool_manager import MCPToolManager
    from tests.auth_helpers import customer
    from tests.support.business import isolated_business

    now = datetime(2026, 11, 20, tzinfo=timezone.utc)
    data, scenes = prepare(now)
    refund = next(scene for scene in scenes if scene['id'] == 'refund_allow')
    tools, _, backend = isolated_business(data, now)
    ledger = Ledger(tmp_path / 'usage.jsonl')

    class SDK:
        def __init__(self, **kwargs):
            self.messages = self

        async def create(self, **kwargs):
            if 'tools' not in kwargs:
                return SimpleNamespace(usage=None)
            return SimpleNamespace(
                usage=SimpleNamespace(input_tokens=100, output_tokens=20),
                content=[
                    {'type': 'tool_use', 'name': 'search_knowledge_base', 'id': 'rag',
                     'input': {'query': '退款政策'}},
                    {'type': 'tool_use', 'id': 'write', **refund['tools'][0]},
                ],
            )

    factory = client_factory(ledger, SDK)
    monkeypatch.setattr('mcp.tool_manager.AsyncAnthropic', factory)
    rag = MCPToolManager('fake-key', model='deepseek-flash')
    runtime = SupportRuntime('fake-key', 'deepseek-flash', client=factory())
    runtime.set_shared_tools({**tools, **build_shared_rag_tools(rag)})
    result = asyncio.run(runtime.run(Request(message=refund['message'], user_id='customer-1',
                                             conv_id='usage', request_id='usage',
                                             principal=customer('customer-1'))))
    assert result.stop_reason == 'unrecoverable_error'
    assert 'request_refund' not in result.tools_used
    assert backend.calls == []
    assert [row['event'] for row in ledger.rows()] == ['reserve', 'settle', 'reserve', 'failure']


def test_reranker_does_not_fall_back_after_bad_usage(tmp_path, monkeypatch):
    from demo.acceptance_budget import Ledger, client_factory
    from mcp.tool_manager import MCPToolManager

    class SDK:
        def __init__(self, **kwargs):
            self.messages = self

        async def create(self, **kwargs):
            return SimpleNamespace(usage=None)

    factory = client_factory(Ledger(tmp_path / 'usage.jsonl'), SDK)
    monkeypatch.setattr('mcp.tool_manager.AsyncAnthropic', factory)
    manager = MCPToolManager('fake-key', model='deepseek-flash')
    with pytest.raises(RuntimeError, match='Missing usage'):
        asyncio.run(manager._rerank('query', ['first', 'second'], 1))
