"""A record of every order the bridge sends, one JSON object per line.

The record is what a later reconciliation compares with the backtest's trades, so an order is written
whether it succeeds or fails, and a failure stops the rest of the plan.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from backtester.errors import CodedError
from backtester.paper.orders import Order


class Ledger:
    def __init__(self, path) -> None:
        self.path = Path(path)

    def append(self, record: dict) -> dict:
        row = {"time": datetime.now(timezone.utc).isoformat(), **record}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, default=str) + "\n")
        return row

    def read(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()]


def send_orders(orders: list[Order], broker, ledger: Ledger, *, note: str = "") -> list[dict]:
    """Send each order in turn and record it. The first failure is recorded and raised, and the orders
    after it are not tried, so a plan is never half-sent without a record of where it stopped."""
    results = []
    for order in orders:
        base = {"symbol": order.symbol, "qty": order.qty, "reference_price": order.price, "note": note}
        try:
            result = broker.place(order)
        except CodedError as e:
            ledger.append({**base, "status": "failed", "code": e.code, "error": str(e)})
            raise
        ledger.append({**base, **result})
        results.append(result)
    return results
