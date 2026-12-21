"""Turns target weights into whole-share orders and checks them against limits.

A plan is all or nothing: if any limit is broken, no order is returned, so a run never trades
part of a plan. Shares round toward zero, so a target is never exceeded.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from backtester.errors import CodedError


@dataclass(frozen=True)
class Limits:
    max_gross: float = 1.0               # gross target exposure as a multiple of equity
    max_order_value: float = 25_000.0    # largest single order, in account currency
    daily_loss_stop: float = 0.02        # no new orders after equity falls this far from the day's start


@dataclass(frozen=True)
class Order:
    symbol: str
    qty: int                             # signed: positive buys, negative sells
    price: float                         # the reference price the sizing used


def plan_orders(current: dict[str, int], targets: dict[str, float], prices: dict[str, float],
                equity: float, limits: Limits, *, kill_switch: bool = False,
                day_start_equity: float | None = None) -> list[Order]:
    """Orders that move `current` shares to the shares `targets` (weights of equity) imply.

    Raises CodedError with a code from docs/error-codes.md when a limit is broken.
    """
    if kill_switch:
        raise CodedError("The kill switch is on, so no orders are sent.", "BT-PAPER-001")
    if day_start_equity and equity < day_start_equity * (1 - limits.daily_loss_stop):
        raise CodedError("Equity is down more than the daily loss stop today, so no new orders.",
                         "BT-PAPER-002")

    wanted: dict[str, int] = {}
    for sym, weight in targets.items():
        if sym not in prices or not prices[sym] > 0:
            raise CodedError(f"No price for {sym}, so its order cannot be sized.", "BT-PAPER-005")
        shares = math.floor(abs(weight) * equity / prices[sym])
        wanted[sym] = shares if weight >= 0 else -shares

    gross = sum(abs(n) * prices[s] for s, n in wanted.items())
    if gross > limits.max_gross * equity:
        raise CodedError(f"The targets need {gross:,.0f} of exposure, above the limit of "
                         f"{limits.max_gross:g}x equity.", "BT-PAPER-004")

    orders = []
    for sym in sorted(set(wanted) | set(current)):
        qty = wanted.get(sym, 0) - current.get(sym, 0)
        if qty == 0:
            continue
        price = prices.get(sym)
        if price is None:
            raise CodedError(f"No price for {sym}, so its order cannot be sized.", "BT-PAPER-005")
        if abs(qty) * price > limits.max_order_value:
            raise CodedError(f"The order for {sym} is {abs(qty) * price:,.0f}, above the per-order "
                             f"cap of {limits.max_order_value:,.0f}.", "BT-PAPER-003")
        orders.append(Order(sym, qty, price))
    return orders
