"""Run charts show the resolution the data supports: intraday bars keep their time (New York), and daily runs get weekly
and monthly summaries; drawdown summaries keep the worst fall in each period."""

import numpy as np
import pandas as pd
import pytest

from backtester.web import data as D


def intraday(days=3, start="2026-11-16"):
    """5-minute UTC bars, 09:30 to 16:00 New York (14:30 to 21:00 UTC), on `days` weekdays."""
    stamps = [day + pd.Timedelta(hours=14, minutes=30) + pd.Timedelta(minutes=5 * k)
              for day in pd.bdate_range(start, periods=days, tz="UTC") for k in range(78)]
    idx = pd.DatetimeIndex(stamps)
    return pd.Series(100 + np.arange(len(idx), dtype=float), index=idx)


def daily(years=2):
    idx = pd.bdate_range("2024-01-02", periods=years * 252, tz="UTC")
    return pd.Series(np.linspace(100, 200, len(idx)), index=idx)


def test_intraday_bars_keep_their_time_in_new_york_time():
    eq = intraday()
    views = D.chart_views_json(eq, None, None, None, "5m")
    assert views["default_view"] == "bars" and [o["label"] for o in views["view_order"]] == ["5m bars", "Daily", "Weekly"]
    x = views["views"]["bars"]["equity"]["x"]
    assert x[0].endswith("09:35") or x[0].endswith("09:30")                  # 14:30 UTC is 09:30 EST in November
    assert len(set(x)) == len(x)                                           # every bar has its own time: nothing collapses onto a day
    assert views["views"]["bars"]["default_range"] == "5d"


def test_intraday_daily_summary_takes_the_last_bar_of_each_day():
    eq = intraday()
    views = D.chart_views_json(eq, None, None, None, "5m")
    daily_x = views["views"]["daily"]["equity"]["x"]
    assert len(daily_x) == 3 and all(len(s) == 10 for s in daily_x)       # one point per session, dated
    assert views["views"]["daily"]["equity"]["y"][0] == pytest.approx(eq[eq.index.date == eq.index[0].date()].iloc[-1])


def test_a_daily_strategy_opens_on_daily_values_with_weekly_and_monthly_summaries():
    eq = daily(years=2)
    views = D.chart_views_json(eq, None, None, None, "1d")
    assert views["default_view"] == "daily" and [o["label"] for o in views["view_order"]] == ["Daily", "Weekly", "Monthly"]
    assert views["views"]["daily"]["default_range"] == "1y"
    weekly = views["views"]["weekly"]["equity"]["x"]
    assert all(pd.Timestamp(s).day_name() == "Friday" for s in weekly)     # weeks end on Friday (New York)
    assert 100 < len(weekly) < 110
    monthly = views["views"]["monthly"]["equity"]
    assert len(monthly["x"]) == 24 and monthly["x"][0] == "2024-01-31"
    assert monthly["y"][-1] == pytest.approx(eq.iloc[-1], rel=1e-6)


def test_weekly_bars_open_on_weekly_values():
    eq = daily(years=1)
    views = D.chart_views_json(eq, None, None, None, "1w")
    assert views["default_view"] == "weekly" and [o["label"] for o in views["view_order"]] == ["Weekly", "Monthly"]


def test_the_drawdown_summary_keeps_the_worst_fall_in_each_period():
    idx = pd.bdate_range("2024-01-02", periods=10, tz="UTC")
    dd = pd.Series([0, -0.02, -0.10, -0.03, 0, 0, -0.01, -0.05, -0.02, 0], index=idx)
    views = D.chart_views_json(daily(1), None, dd, None, "1d")
    weekly_y = views["views"]["weekly"]["drawdown"]["y"]
    assert weekly_y[0] == pytest.approx(-10.0)                            # -0.10 is the worst fall that week, shown as a percentage
    assert min(views["views"]["weekly"]["drawdown"]["y"]) == pytest.approx(-10.0)


def test_a_very_long_bar_series_is_thinned_not_dropped_and_says_so():
    eq = intraday()
    old = D.MAX_BAR_POINTS
    try:
        D.MAX_BAR_POINTS = 100
        views = D.chart_views_json(eq, None, None, None, "5m")
    finally:
        D.MAX_BAR_POINTS = old
    bars = views["views"]["bars"]["equity"]
    assert "bars" in views["views"] and views["default_view"] == "bars"
    assert len(bars["x"]) <= 100 and bars["x"][-1] == eq.index[-1].tz_convert("America/New_York").strftime("%Y-%m-%d %H:%M")
    assert [o["label"] for o in views["view_order"]][0].startswith("5m bars (1 in ")


def test_thin_bars_keeps_the_last_bar_and_leaves_short_series_alone():
    short = intraday(days=1)
    assert D.thin_bars(short, 1000)[1] == 1 and len(D.thin_bars(short, 1000)[0]) == len(short)
    kept, step = D.thin_bars(intraday(days=3), 100)
    assert step == 3 and kept.index[-1] == intraday(days=3).index[-1] and len(kept) <= 100


def test_the_range_buttons_follow_the_resolution():
    views = D.chart_views_json(intraday(), None, None, None, "5m")
    labels = [b["label"] for b in views["views"]["bars"]["buttons"]]
    assert labels == ["1 day", "5 days", "1 month"]
    assert [b["label"] for b in D.chart_views_json(daily(), None, None, None, "1d")["views"]["monthly"]["buttons"]] == ["1 year", "5 years"]


def test_an_intraday_run_keeps_every_bar_for_the_charts_and_daily_figures_for_the_metrics(tmp_path):
    """Regression: load_run used to reduce every equity curve to one value a day before the charts saw it."""
    run = tmp_path / "runs" / "20261116-100000-Intraday"
    run.mkdir(parents=True)
    eq = intraday(days=2, start="2026-11-16")
    eq_df = pd.DataFrame({"equity": 100_000 * (eq / eq.iloc[0])})
    eq_df.to_parquet(run / "equity.parquet")
    pd.DataFrame(columns=["symbol", "qty", "time", "price"]).to_parquet(run / "fills.parquet")
    pd.DataFrame(columns=["symbol", "side", "qty", "entry_time", "exit_time", "entry_price", "exit_price", "pnl", "return"]).to_parquet(run / "trades.parquet")
    (run / "meta.json").write_text('{"strategy": "X", "interval": "5m", "universe": ["SPY"], "config": {"initial_cash": 100000}}')
    (run / "metrics.json").write_text('{"total_return": 0.0}')
    from backtester.web.data import load_run
    r = load_run(tmp_path / "runs", run.name, tmp_path / "cache")
    assert len(r["chart_equity"]) == len(eq)                                 # every bar is kept for the charts
    assert len(r["equity"]) <= 2                                              # the metrics and monthly table stay daily
    views = D.chart_views_json(r["chart_equity"], r["chart_bench"], r["chart_drawdown"], r["chart_bench_drawdown"], "5m")
    assert len(views["views"]["bars"]["equity"]["x"]) == len(eq)
