"""The filtered account: the unfiltered run's intended positions, held at zero for skipped episodes, through the same
engine and costs. The strategy itself is not run again, so it cannot re-enter a trade it was denied."""

from __future__ import annotations

import numpy as np
import pandas as pd

from backtester.engine.backend import Runner
from backtester.engine.native import NativeBackend
from backtester.engine.result import RunResult
from backtester.engine.strategy import Strategy


def _plan(runner: Runner, base: RunResult, skip: set) -> dict:
    """{(bar, symbol): target weight} for every bar on which the unfiltered run placed an order."""
    same_bar = runner.config.fill == "close"
    plan = {}
    for symbol, orders in base.orders.groupby("symbol", sort=False):
        final = orders.groupby("time", sort=True)["qty"].last()        # the order left pending after the bar
        fills = base.fills[base.fills["symbol"] == symbol].sort_values("time", kind="stable")
        times, held = pd.DatetimeIndex(fills["time"]), np.cumsum(fills["qty"].to_numpy(dtype=float))
        close = NativeBackend._prepare(runner.data[symbol], runner.config)["close"]
        side, skipped = 0, False
        for t, qty in final.items():
            i = times.searchsorted(t, side="left" if same_bar else "right")
            position = float(held[i - 1]) if i else 0.0
            intended = position + float(qty)
            if abs(intended) < 1e-9:
                intended = 0.0
            new_side = int(np.sign(intended))
            if new_side != side:
                side, skipped = new_side, (symbol, t) in skip
            price = float(close[:t].iloc[-1])
            plan[(t, symbol)] = 0.0 if skipped else intended * price / float(base.equity[t])
    return plan


def replay(runner: Runner, base: RunResult, skip: set) -> RunResult:
    """`skip` holds (symbol, decision bar) of the episodes not to take."""
    plan = _plan(runner, base, skip)

    class Replay(Strategy):
        universe = list(runner.strategy_cls.universe)
        interval = runner.strategy_cls.interval

        def on_bar(self, ctx):
            for symbol in self.universe:
                weight = plan.get((ctx.now, symbol))
                if weight is None:
                    continue
                target = weight * ctx.equity / ctx.price(symbol)
                if abs(target - round(target)) < 1e-6:       # rounding error must not truncate a share away
                    target = round(target)
                ctx.order_target(symbol, target)

    Replay.__name__ = runner.strategy_cls.__name__
    return Runner(Replay, runner.config, data=runner.data, rates=runner.rates).run()
