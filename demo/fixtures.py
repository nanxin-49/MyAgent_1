"""Fresh simulated business data for the application demo, independent of experiments."""
from copy import deepcopy
from datetime import datetime, timedelta
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "providers/fixtures/business_provider_data.json"
SCENARIOS = ROOT / "demo/static/scenarios.json"

# Stable demo identifiers are used by the customer page and regression tests.
ORDERS = {
    "ORD-T09-ORDER": ("shipped", "129.90"),
    "ORD-T09-LOGISTICS": ("shipped", "129.90"),
    "ORD-T09-REFUND-ALLOW": ("shipped", "129.90"),
    "ORD-T09-REFUND-APPROVAL": ("shipped", "800.00"),
    "ORD-T09-REFUND-DENY": ("cancelled", "129.90"),
    "ORD-T09-CANCEL": ("pending", "129.90"),
    "ORD-T09-OWNERSHIP": ("pending", "129.90"),
}


def prepare(now: datetime) -> tuple[dict, list[dict]]:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("as-of time must include timezone")
    data = json.loads(SOURCE.read_text(encoding="utf-8"))
    for order_id, (status, amount) in ORDERS.items():
        order = deepcopy(data["orders"]["ORD-1001"])
        order.update(order_id=order_id, created_at=(now - timedelta(days=2)).isoformat(),
                     status=status, total_amount=amount)
        order["items"][0]["unit_price"] = amount
        data["orders"][order_id] = order
        if order_id in {"ORD-T09-ORDER", "ORD-T09-LOGISTICS"}:
            shipment = deepcopy(data["shipments"]["ORD-1001"])
            shipment.update(shipment_id=f"SHP-{order_id}", order_id=order_id,
                            updated_at=now.isoformat())
            data["shipments"][order_id] = shipment
    return data, json.loads(SCENARIOS.read_text(encoding="utf-8"))
