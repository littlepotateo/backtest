"""Trades grouped into episodes, their inputs, and the replay that skips some of them."""
import numpy as np
import pandas as pd
import pytest

from backtester import Strategy
from backtester.engine import CostModel, RunConfig, Runner
from backtester.meta.examples import episodes, features
from backtester.meta.replay import replay


def bars(close):
    close = np.asarray(close, dtype=float)
    idx = pd.bdate_range("2025-01-06", periods=len(close), tz="UTC") + pd.Timedelta(hours=14, minutes=30)
    op = np.r_[close[0], close[:-1]]
    return pd.DataFrame({"open": op, "high": np.maximum(op, close), "low": np.minimum(op, close), "close": close,
                         "volume": 1e6, "adj_factor": 1.0}, index=idx.rename("time"))


class Scripted(Strategy):
    """Target position by bar number: long, add, flat, long, reverse to short, flat, then long and still open."""
    universe = ["SPY"]
    plan = {1: 100, 2: 150, 4: 0, 6: 100, 8: -100, 10: 0, 12: 100}

    def on_bar(self, ctx):
        n = len(ctx.closes("SPY")) - 1
        if n in self.plan:
            ctx.order_target("SPY", self.plan[n])


def run(data, cls=Scripted):
    runner = Runner(cls, RunConfig(costs=CostModel.zero()), data={"SPY": data})
    return runner, runner.run()


UP = bars(np.arange(100, 115))


def test_episodes_run_from_flat_to_flat_or_reversal():
    _, result = run(UP)
    eps = episodes(result)
    assert list(eps["side"]) == [1, 1, -1]                       # the open long at the end is dropped
    assert list(eps["decided"]) == [UP.index[1], UP.index[6], UP.index[8]]
    assert list(eps["entry"]) == [UP.index[2], UP.index[7], UP.index[9]]
    assert list(eps["exit"]) == [UP.index[5], UP.index[9], UP.index[11]]
    assert list(eps["label"]) == [1, 1, 0]                        # rising prices: the short loses
    assert eps["pnl"].sum() == pytest.approx(result.trades["pnl"].sum())


def test_inputs_use_nothing_after_the_decision_bar():
    rng = np.random.default_rng(1)
    data = bars(100 * np.exp(np.cumsum(rng.normal(0, 0.01, 80))))
    t = data.index[60]
    assert features(data, t, 1, "1d") == features(data.iloc[:61], t, 1, "1d")
    assert features(data, data.index[30], 1, "1d") is None
    assert features(data, t, -1, "1d")["side"] == -1


def test_taking_every_trade_reproduces_the_run():
    rng = np.random.default_rng(2)
    runner, base = run(bars(100 * np.exp(np.cumsum(rng.normal(0, 0.02, 15)))))
    same = replay(runner, base, set())
    assert list(same.equity) == list(base.equity)
    pd.testing.assert_frame_equal(same.fills, base.fills)


def test_a_skipped_trade_is_not_re_entered():
    runner, base = run(UP)
    first = episodes(base).iloc[0]
    out = replay(runner, base, {("SPY", first["decided"])})
    assert not ((out.fills["time"] >= first["entry"]) & (out.fills["time"] <= first["exit"])).any()
    assert list(episodes(out)["decided"]) == [UP.index[6], UP.index[8]]


def test_skipping_one_side_of_a_reversal_keeps_the_other():
    runner, base = run(UP)
    out = replay(runner, base, {("SPY", UP.index[6])})            # skip the long that reverses into the short
    assert list(episodes(out)["side"]) == [1, -1]
