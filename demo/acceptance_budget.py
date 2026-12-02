"""Opt-in acceptance accounting; never imported by the production runtime.

DeepSeek Flash peak ceiling, checked 2026-12-02:
https://api-docs.deepseek.com/quick_start/pricing/
Reserve the entire 1M input ceiling at cache-miss price, plus requested output.
Settlement ignores cache/off-peak discounts. Failed dispatches retain the full
reservation. The launcher claims the ledger for one process at a time.
"""
import asyncio
import json
import os
from contextlib import contextmanager
from pathlib import Path

from anthropic import APIResponseValidationError

from core.model_observation import ModelAccountingError


class Ledger:
    def __init__(self, path, *, max_calls=30, max_usd=5):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.max_calls = min(max_calls, 30)
        self.max_usd = min(max_usd, 5)
        self._accounting_failed = False

    @contextmanager
    def claim(self):
        """Keep other launchers from dispatching against the same ledger."""
        lock = self.path.with_name(self.path.name + ".lock")
        lock.touch(exist_ok=False)
        try:
            yield
        finally:
            lock.unlink()

    def rows(self):
        try:
            return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines()]
        except FileNotFoundError:
            return []
        except (OSError, ValueError):
            self._accounting_failed = True
            raise ModelAccountingError("Acceptance ledger unreadable; further dispatch stopped") from None

    def append(self, row):
        try:
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
        except OSError:
            self._accounting_failed = True
            raise ModelAccountingError("Acceptance ledger write failed; further dispatch stopped") from None

    def reserve(self, model, max_tokens):
        if model != "deepseek-flash" or type(max_tokens) is not int or not 1 <= max_tokens <= 4096:
            raise ValueError("Unpriced model or unsupported output bound")
        if self._accounting_failed:
            raise ModelAccountingError("Acceptance accounting failed; further dispatch stopped")
        rows = self.rows()
        if any(row.get("invalid_usage") for row in rows):
            raise ModelAccountingError("Invalid usage; further dispatch stopped")
        charges = {row["id"]: row["usd_upper"] for row in rows if row["event"] == "reserve"}
        completed = set()
        for row in rows:
            if row["event"] in {"settle", "failure"}:
                completed.add(row["id"])
            if row["event"] == "settle":
                charges[row["id"]] = row["usd_upper"]
        if charges.keys() - completed:
            raise ModelAccountingError("Acceptance ledger has an unsettled reservation; further dispatch stopped")

        ceiling = .3 + max_tokens * 1.2 / 1_000_000
        if len(charges) >= self.max_calls or sum(charges.values()) + ceiling > self.max_usd:
            raise ModelAccountingError("Acceptance budget exhausted before dispatch")
        ticket = len(charges) + 1
        self.append({"event": "reserve", "id": ticket, "model": model,
                     "max_tokens": max_tokens, "usd_upper": ceiling})
        return ticket

    def record_failure(self, ticket):
        self.append({"event": "failure", "id": ticket})

    def reject_usage(self, ticket, reason="Invalid usage"):
        self.append({"event": "failure", "id": ticket, "invalid_usage": True})
        raise ModelAccountingError(f"{reason}; further dispatch stopped") from None

    def finish(self, ticket, usage):
        if usage is None:
            self.reject_usage(ticket, "Missing usage")
        required = ("input_tokens", "output_tokens")
        optional = ("cache_creation_input_tokens", "cache_read_input_tokens")
        try:
            counts = {key: getattr(usage, key, None) for key in required + optional}
        except Exception:
            self.reject_usage(ticket)
        for key in optional:
            if counts[key] is None:
                counts[key] = 0
        if any(type(value) is not int or value < 0 for value in counts.values()):
            self.reject_usage(ticket)

        reserved = next(row for row in self.rows() if row["event"] == "reserve" and row["id"] == ticket)
        input_tokens = sum(counts[key] for key in ("input_tokens", *optional))
        output_tokens = counts["output_tokens"]
        if input_tokens > 1_000_000 or output_tokens > reserved["max_tokens"]:
            self.reject_usage(ticket)
        amount = .3 * input_tokens / 1_000_000 + 1.2 * output_tokens / 1_000_000
        self.append({"event": "settle", "id": ticket, "usd_upper": amount, "usage": counts})


def client_factory(ledger, sdk):
    # Support and RAG share one dispatch slot, including usage validation.
    dispatch = asyncio.Lock()

    class BudgetClient:
        def __init__(self, **kwargs):
            self.client = sdk(**{**kwargs, "max_retries": 0, "timeout": 30})
            self.messages = self

        async def create(self, **kwargs):
            async with dispatch:
                ticket = ledger.reserve(kwargs["model"], kwargs.get("max_tokens", 0))
                try:
                    result = await self.client.messages.create(**kwargs)
                except asyncio.CancelledError:
                    ledger.record_failure(ticket)
                    raise
                except (APIResponseValidationError, json.JSONDecodeError, UnicodeDecodeError):
                    ledger.reject_usage(ticket)
                except Exception:
                    ledger.record_failure(ticket)
                    raise RuntimeError("Real model request failed; reservation retained") from None
                try:
                    usage = getattr(result, "usage", None)
                except Exception:
                    ledger.reject_usage(ticket)
                ledger.finish(ticket, usage)
                return result

        async def close(self):
            await self.client.close()

    return BudgetClient
