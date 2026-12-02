"""One versioned source for demo messages, scripted SDK calls and fresh orders."""
from copy import deepcopy
from datetime import datetime, timedelta
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "demo/static/scenarios-v2.json"
VERSION = "cartcare-demo-v2"


def load_manifest() -> dict:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if manifest.get("version") != VERSION:
        raise ValueError("Unsupported demo scenario version")
    scenes = manifest["scenarios"]
    if len({s["id"] for s in scenes}) != len(scenes) or len({s["message"] for s in scenes}) != len(scenes):
        raise ValueError("Demo IDs and messages must be unique")
    return manifest


def prepare(now: datetime) -> tuple[dict, list[dict]]:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("as-of time must include timezone")
    data = json.loads((ROOT / "providers/fixtures/business_provider_data.json").read_text(encoding="utf-8"))
    scenes = load_manifest()["scenarios"]
    seen = set(data["orders"])
    for scene in scenes:
        for spec in scene["orders"]:
            if spec["order_id"] in seen:
                raise ValueError("Each demo order must belong to exactly one scenario")
            seen.add(spec["order_id"])
            order = deepcopy(data["orders"]["ORD-1001"])
            order.update(spec, created_at=(now - timedelta(days=2)).isoformat())
            order["items"][0]["unit_price"] = spec["total_amount"]
            data["orders"][spec["order_id"]] = order
            shipment = deepcopy(data["shipments"]["ORD-1001"])
            shipment.update(order_id=spec["order_id"], shipment_id="SHP-" + spec["order_id"],
                            customer_id=spec["customer_id"], updated_at=now.isoformat(),
                            estimated_delivery=(now + timedelta(days=1)).date().isoformat())
            data["shipments"][spec["order_id"]] = shipment
    return data, scenes
