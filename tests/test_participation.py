"""Participation cap: a fill is limited to a share of the previous bar's volume. The previous
bar is used because it was known when the order filled; the bar being filled is not."""

import pytest

from backtester.engine import CostModel, RunConfig
from backtester.engine import run_backtest
from tests.test_engine import Scripted

ZERO = CostModel.zero()


def run(strategy, data, **cfg):
    cfg.setdefault("costs", ZERO)
    return run_backtest(strategy, RunConfig(**cfg), data=data)


def with_volume(df, volumes):
    df = df.copy()
    df["volume"] = volumes
    return df


def test_the_fill_is_limited_to_a_share_of_the_previous_bar_volume(bars):
    data = {"A": with_volume(bars([100, 100, 100], opens=[100, 100, 100]), [1000, 1000, 1000])}
    r = run(Scripted(script={0: [("A", 1000)]}), data, participation_cap=0.1)
    assert r.fills.iloc[0]["qty"] == 100                                  # 10% of the 1000 before
    assert r.meta["warnings"]["orders_reduced_for_participation"] == 1


def test_without_a_cap_the_full_order_fills(bars):
    data = {"A": with_volume(bars([100, 100, 100], opens=[100, 100, 100]), [1000, 1000, 1000])}
    r = run(Scripted(script={0: [("A", 1000)]}), data)
    assert r.fills.iloc[0]["qty"] == 1000
    assert "orders_reduced_for_participation" not in r.meta["warnings"]


def test_the_cap_uses_the_previous_bar_not_the_bar_being_filled(bars):
    # the bar that fills has a huge volume; a cap that read it would allow 1e8 shares
    data = {"A": with_volume(bars([100, 100, 100], opens=[100, 100, 100]), [1000, 1e9, 1e9])}
    r = run(Scripted(script={0: [("A", 1000)]}), data, participation_cap=0.1)
    assert r.fills.iloc[0]["qty"] == 100


def test_a_cap_must_be_positive(bars):
    with pytest.raises(ValueError):
        run(Scripted(script={0: [("A", 1)]}), {"A": bars([1, 2, 3])}, participation_cap=0)
