"""Broker interface for the paper bridge. Only the dry-run broker exists so far: it records
the orders it would send and sends nothing."""

from __future__ import annotations

from typing import Protocol

from backtester.paper.orders import Order


class Broker(Protocol):
    def place(self, order: Order) -> dict: ...


class DryRunBroker:
    def __init__(self) -> None:
        self.sent: list[Order] = []
        self.results: list[dict] = []

    def place(self, order: Order) -> dict:
        self.sent.append(order)
        result = {"status": "dry_run", "symbol": order.symbol, "qty": order.qty}
        self.results.append(result)
        return result
