"""Opt-in acceptance accounting; never imported by the production runtime.

DeepSeek Flash peak ceiling, checked 2026-12-02:
https://api-docs.deepseek.com/quick_start/pricing/
Reserve the ENTIRE 1M context at cache-miss price, plus requested output.
Settlement deliberately ignores cache/off-peak discounts: a USD upper bound,
not the provider invoice. Failed dispatches retain their full reservation.
One process owns this append-only ledger; all clients in it share this object.
"""
import json
from pathlib import Path
from threading import RLock


class Ledger:
    def __init__(self, path, *, max_calls=30, max_usd=5):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.max_calls = min(max_calls, 30)
        self.max_usd = min(max_usd, 5)
        self.lock = RLock()

    def rows(self):
        return [json.loads(s) for s in self.path.read_text(encoding='utf-8').splitlines()] if self.path.exists() else []

    def append(self, row):
        with self.path.open('a', encoding='utf-8') as f:
            f.write(json.dumps(row) + '\n')
            f.flush()

    def reserve(self, model, max_tokens):
        if model != 'deepseek-flash' or type(max_tokens) is not int or not 1 <= max_tokens <= 4096:
            raise ValueError('Unpriced model or unsupported output bound')
        with self.lock:
            rows = self.rows()
            if any(r.get('invalid_usage') for r in rows):
                raise RuntimeError('Invalid usage; further dispatch stopped')
            reserves = {r['id']:r['usd_upper'] for r in rows if r['event']=='reserve'}
            for r in rows:
                if r['event']=='settle': reserves[r['id']] = r['usd_upper']
            ceiling = .3 + max_tokens * 1.2 / 1_000_000
            if len(reserves) >= self.max_calls or sum(reserves.values()) + ceiling > self.max_usd:
                raise RuntimeError('Acceptance budget exhausted before dispatch')
            ticket = len(reserves) + 1
            self.append({'event':'reserve','id':ticket,'model':model,'usd_upper':ceiling})
            return ticket

    def finish(self, ticket, usage):
        with self.lock:
            row = {'event':'failure','id':ticket}
            if usage is not None:
                counts = {key:getattr(usage,key,0) or 0 for key in
                          ('input_tokens','output_tokens','cache_creation_input_tokens','cache_read_input_tokens')}
                valid = all(type(v) is int and v >= 0 for v in counts.values())
                valid = valid and getattr(usage,'input_tokens',None) is not None and getattr(usage,'output_tokens',None) is not None
                valid = valid and sum(v for k,v in counts.items() if k!='output_tokens') <= 1_000_000
                if valid:
                    amount = (sum(v for k,v in counts.items() if k!='output_tokens')*.3 + counts['output_tokens']*1.2)/1_000_000
                    reserved = next(r['usd_upper'] for r in self.rows() if r['event']=='reserve' and r['id']==ticket)
                    valid = amount <= reserved
                    if valid: row.update(event='settle',usd_upper=amount,usage=counts)
                if not valid: row['invalid_usage'] = True
            self.append(row)


def client_factory(ledger, sdk):
    class BudgetClient:
        def __init__(self, **kwargs):
            self.client = sdk(**{**kwargs,'max_retries':0,'timeout':30})
            self.messages = self

        async def create(self, **kwargs):
            ticket = ledger.reserve(kwargs['model'], kwargs.get('max_tokens', 0))
            try:
                result = await self.client.messages.create(**kwargs)
            except Exception:
                ledger.finish(ticket, None)
                raise RuntimeError('Real model request failed; reservation retained') from None
            ledger.finish(ticket, getattr(result,'usage',None))
            if getattr(result,'usage',None) is None:
                # Missing usage stops the entire acceptance process, never assumes free.
                with ledger.lock: ledger.append({'event':'invalid_usage','id':ticket,'invalid_usage':True})
                raise RuntimeError('Missing usage; further dispatch stopped')
            return result

        async def close(self):
            await self.client.close()
    return BudgetClient
