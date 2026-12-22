"""The pure rules of a forward test: which bars count, when a record is on time, and when to stop or review."""

from __future__ import annotations

import numpy as np
import pandas as pd

from backtester.analysis.resample import bootstrap_paths
from backtester.data.cache import INTERVAL_SECONDS
from backtester.errors import CodedError

NY = "America/New_York"


def _last_day(bar: pd.Timestamp, interval: str) -> pd.Timestamp:
    """Midnight New York of the last session inside a daily or weekly bar."""
    utc = bar.tz_convert("UTC")
    if utc == utc.normalize():                       # stamped with the date only (midnight UTC): keep that date
        day = utc.tz_localize(None).tz_localize(NY)
    else:
        day = bar.tz_convert(NY).normalize()
    if interval == "1w":
        day = day + pd.Timedelta(days=max(4 - day.weekday(), 0))
    return day


def completed(bars: pd.DataFrame, interval: str, now: pd.Timestamp) -> pd.DataFrame:
    """The bars that had finished by `now`. No holiday or early-close calendar: 16:00 New York is assumed."""
    if interval in ("1d", "1w"):
        keep = [_last_day(t, interval).replace(hour=16) <= now for t in bars.index]
    else:
        keep = bars.index + pd.Timedelta(seconds=INTERVAL_SECONDS[interval]) <= now
    return bars[np.asarray(keep, dtype=bool)]


def on_time(bar: pd.Timestamp, interval: str, recorded_at: pd.Timestamp) -> bool:
    """Was a daily decision recorded before 09:30 on the next weekday? Intraday records never are."""
    if interval not in ("1d", "1w"):
        return False
    day = _last_day(bar, interval).tz_localize(None) + pd.offsets.BDay(1)
    return recorded_at < day.replace(hour=9, minute=30).tz_localize(NY)


def default_rules(daily_returns: pd.Series, trades: int, mc_worst_fall: float,
                  min_days: int = 63, seed: int = 0) -> dict:
    """Pass and stop rules drawn from the backtest, fixed when the test is registered."""
    r = np.asarray(daily_returns, dtype=float)
    r = r[np.isfinite(r)]
    if min_days < 5:
        raise CodedError("A forward test needs at least 5 trading days.", "BT-FWD-002")
    if len(r) < min_days:
        raise CodedError(f"The backtest covers {len(r)} trading days, fewer than the {min_days} the forward test "
                         f"needs. Backtest a longer period, or choose fewer days.", "BT-FWD-002")
    paths = bootstrap_paths(r, 2000, np.random.default_rng(seed))[:, :min_days]
    floor = float(np.percentile(np.prod(1 + paths, axis=1) - 1, 5))
    return {"min_days": int(min_days), "min_trades": max(1, round(trades / len(r) * min_days)),
            "max_fall": abs(float(mc_worst_fall)), "return_floor": floor}


def status(entries: list[dict], rules: dict, stopped: str | None) -> dict:
    """Where a test stands, from its logged bars (first record of each) and the registered rules."""
    bars = sorted((e for e in entries if e.get("kind") == "bar"), key=lambda e: pd.Timestamp(e["bar"]))
    days = len({pd.Timestamp(e["bar"]).tz_convert(NY).date() for e in bars})
    trades = bars[-1]["trades"] if bars else 0
    values = np.array([1.0] + [e["value"] for e in bars])
    total = float(values[-1] - 1)
    fall = float((values / np.maximum.accumulate(values) - 1).min())
    out = {"days": days, "trades": trades, "total_return": total, "worst_fall": fall}
    if stopped:
        return {**out, "state": "Stopped", "reason": stopped}
    if -fall > rules["max_fall"]:
        return {**out, "state": "Stopped", "reason": f"the account fell {-fall:.1%}, past the {rules['max_fall']:.1%} limit"}
    if not bars:
        return {**out, "state": "Waiting", "reason": "no completed bar since the test started"}
    if days < rules["min_days"] or trades < rules["min_trades"]:
        return {**out, "state": "Running",
                "reason": f"{days} of {rules['min_days']} trading days, {trades} of {rules['min_trades']} closed trades"}
    where = "within" if total >= rules["return_floor"] else "below"
    return {**out, "state": "Ready for review",
            "reason": f"return {total:.1%} is {where} the range the backtest suggests (floor {rules['return_floor']:.1%})"}
