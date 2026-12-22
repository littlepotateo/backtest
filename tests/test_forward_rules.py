"""Known answers for the forward-test rules."""
import pandas as pd
import pytest

from backtester.errors import CodedError
from backtester.forward.rules import completed, default_rules, on_time, status, tidy


def ny(text):
    return pd.Timestamp(text, tz="America/New_York").tz_convert("UTC")


def bars(*times):
    return pd.DataFrame({"close": 1.0}, index=pd.DatetimeIndex([ny(t) for t in times]))


def test_a_daily_bar_counts_only_after_the_close():
    df = bars("2026-12-17 09:30", "2026-12-18 09:30")
    assert len(completed(df, "1d", ny("2026-12-18 15:59"))) == 1
    assert len(completed(df, "1d", ny("2026-12-18 16:01"))) == 2


def test_an_intraday_bar_counts_after_its_interval():
    df = bars("2026-12-18 09:30", "2026-12-18 09:35")
    assert len(completed(df, "5m", ny("2026-12-18 09:39"))) == 1
    assert len(completed(df, "5m", ny("2026-12-18 09:40"))) == 2


def test_a_weekly_bar_counts_after_friday():
    df = bars("2026-12-14 09:30")
    assert completed(df, "1w", ny("2026-12-17 17:00")).empty
    assert len(completed(df, "1w", ny("2026-12-18 16:00"))) == 1


def test_friday_is_on_time_until_monday_morning():
    friday = ny("2026-12-18 09:30")
    assert on_time(friday, "1d", ny("2026-12-21 09:29"))
    assert not on_time(friday, "1d", ny("2026-12-21 09:31"))
    assert not on_time(friday, "5m", ny("2026-12-18 09:36"))


def test_default_rules():
    r = default_rules(pd.Series([0.0] * 80), trades=76, mc_worst_fall=-0.12)
    assert r == {"min_days": 63, "min_trades": 60, "max_fall": 0.12, "return_floor": 0.0}
    assert default_rules(pd.Series([0.0] * 80), trades=0, mc_worst_fall=-0.1)["min_trades"] == 1


def test_a_short_backtest_is_refused():
    with pytest.raises(CodedError, match="40 trading days"):
        default_rules(pd.Series([0.0] * 40), trades=38, mc_worst_fall=-0.1)


RULES = {"min_days": 2, "min_trades": 1, "max_fall": 0.10, "return_floor": -0.02}


def entry(day, value, trades):
    return {"kind": "bar", "bar": ny(f"2026-12-{day} 09:30").isoformat(), "value": value, "trades": trades}


def test_status():
    assert status([], RULES, None)["state"] == "Waiting"
    assert status([entry(14, 1.0, 0)], RULES, None)["state"] == "Running"
    s = status([entry(14, 1.0, 0), entry(15, 1.01, 1)], RULES, None)
    assert (s["state"], s["days"], s["trades"]) == ("Ready for review", 2, 1) and "within" in s["reason"]
    assert "below" in status([entry(14, 1.0, 0), entry(15, 0.95, 1)], RULES, None)["reason"]
    fallen = status([entry(14, 1.2, 0), entry(15, 1.07, 0), entry(16, 1.2, 0)], RULES, None)
    assert fallen["state"] == "Stopped" and "fell" in fallen["reason"]
    assert status([entry(14, 1.0, 0)], RULES, "stopped by hand")["state"] == "Stopped"


def test_a_bar_stamped_with_the_date_only_keeps_that_date():
    df = pd.DataFrame({"close": 1.0}, index=pd.DatetimeIndex(["2026-12-18 00:00"], tz="UTC"))
    assert completed(df, "1d", ny("2026-12-18 15:00")).empty


def test_a_daily_bar_keeps_one_stamp_however_the_source_stamps_it():
    df = bars("2026-12-18 09:30", "2026-12-18 16:00")
    out = tidy(df, "1d")
    assert list(out.index) == [ny("2026-12-18 09:30")]
    assert list(tidy(bars("2026-12-18 16:00"), "1w").index) == [ny("2026-12-14 09:30")]


def test_a_still_forming_intraday_bar_is_dropped():
    df = bars("2026-12-18 09:30", "2026-12-18 09:33:17")
    assert list(tidy(df, "5m").index) == [ny("2026-12-18 09:30")]
