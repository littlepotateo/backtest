"""The five-point robustness diagram: known scores, price perturbation, and the pages."""
import numpy as np
import pandas as pd
import pytest

from backtester import Strategy
from backtester.analysis.perturbation import agreement, perturbation_test
from backtester.engine import CostModel, RunConfig, Runner
from backtester.web.radar import radar


def bars(seed=0, n=300):
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    idx = pd.bdate_range("2025-01-06", periods=n, tz="UTC") + pd.Timedelta(hours=14, minutes=30)
    op = np.r_[close[0], close[:-1]]
    return pd.DataFrame({"open": op, "high": np.maximum(op, close), "low": np.minimum(op, close), "close": close,
                         "volume": 1e6, "adj_factor": 1.0}, index=idx.rename("time"))


class Hold(Strategy):
    universe = ["SPY"]

    def on_bar(self, ctx):
        if not ctx.position("SPY"):
            ctx.order_target_percent("SPY", 1.0)


class Knife(Strategy):
    """Long or flat on whether the last price's fifth decimal is even: any noise at all changes it."""
    universe = ["SPY"]

    def on_bar(self, ctx):
        ctx.order_target_percent("SPY", 0.5 if int(ctx.price("SPY") * 1e5) % 2 else 0.0)


def pfs(cls):
    return perturbation_test(Runner(cls, RunConfig(costs=CostModel.zero()), data={"SPY": bars()}), {})


def test_agreement_known_answers():
    a = np.array([1.0, 0.0, 1.0, 1.0])
    assert agreement(a, a) == 1 and agreement(a, -a) == 0 and agreement(np.zeros(4), np.zeros(4)) == 1
    assert agreement(a, np.array([1.0, 0.0, 0.0, 0.0])) == pytest.approx(0.5)


def test_holding_survives_noise_and_a_knife_edge_rule_does_not():
    assert pfs(Hold)["score"] > 0.98
    assert pfs(Knife)["score"] < 0.7
    assert pfs(Knife) == pfs(Knife)                                   # fixed seed


def equity(returns):
    idx = pd.bdate_range("2025-01-06", periods=len(returns))
    return pd.Series(100 * np.cumprod(1 + np.asarray(returns)), index=idx)


def test_scores_and_which_lines_are_met():
    rng = np.random.default_rng(0)
    r, other = rng.normal(0, 0.01, 200), rng.normal(0, 0.01, 200)
    v = {"overfitting": {"probabilistic_sharpe": 0.99}, "walkforward": {"windows_profitable": 0.75},
         "sensitivity": {"plateau_ratio": 1.4}, "perturbation": {"score": 0.5}}
    out = radar(v, equity(r), equity(other))
    scores = {a["key"]: a["score"] for a in out["axes"]}
    assert scores["predictive"] == 0.99 and scores["temporal"] == 0.75 and scores["parameters"] == 1.0
    assert scores["independence"] > 0.85 and out["measured"] == 5 and out["met"] == 4
    assert out["summary"] == "Falls short on perturbation."
    same = radar(v, equity(r), equity(r))
    assert {a["key"]: a["score"] for a in same["axes"]}["independence"] == pytest.approx(0, abs=1e-9)


def test_missing_measures_are_not_scored_as_zero():
    out = radar({"overfitting": {"probabilistic_sharpe": 0.99}}, equity([0.01, 0.0, 0.02]), None)
    assert out["measured"] == 1 and out["summary"].startswith("Not enough")
    assert [a["score"] for a in out["axes"][1:]] == [None] * 4
    assert radar(None, equity([0.01, 0.0]), None) is None

