"""H6-1 smoke fixture: H2-3 orders with recent timestamps (refund window must be open).

Deterministic: reads evaluation/h2_3/fixture.json and rewrites created_at to a fixed
reference time near "now" so the live app's 7x24h rule accepts the test refund.
The output goes to data/eval/ (gitignored) and never overwrites H2-3 evidence.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "evaluation/h2_3/fixture.json"
OUT = ROOT / "data/eval/h61_smoke_fixture.json"


def main() -> None:
    fixture = json.loads(SOURCE.read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc).replace(microsecond=0)
    recent = (now - timedelta(hours=2)).isoformat().replace("+00:00", "Z")
    for order in fixture.get("orders", {}).values():
        order["created_at"] = recent
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(fixture, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)} with created_at={recent}")


if __name__ == "__main__":
    main()
