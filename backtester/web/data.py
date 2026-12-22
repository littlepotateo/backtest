"""Reading saved runs for the dashboard. Nothing here changes a run."""

from __future__ import annotations

import datetime as dt
import html
import json
import re
from pathlib import Path

import markdown
import pandas as pd

from backtester.analysis.metrics import daily_equity
from backtester.explain import explain, trust_level
from backtester.explain.report import RISK_TESTS
from backtester.outcome import verdict
from backtester.web.checks import verdict_state

SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
NY = "America/New_York"
OPTION_SYMBOL = re.compile(r"^(?P<u>\S+) (?P<e>\d{4}-\d{2}-\d{2}) (?P<r>[CP]) (?P<k>[\d.]+)$")


class NotFound(Exception):
    pass


def safe_run_dir(runs_dir: Path, run_id: str) -> Path:
    """The folder of a run, refusing anything that is not a plain folder name inside runs/."""
    if not SAFE_ID.match(run_id or ""):
        raise NotFound(run_id)
    d = (runs_dir / run_id).resolve()
    if d.parent != runs_dir.resolve() or not (d / "meta.json").exists():
        raise NotFound(run_id)
    return d


def render_markdown(text: str) -> str:
    """Markdown to HTML with any raw HTML in the source escaped."""
    return markdown.markdown(html.escape(text, quote=False), extensions=["tables"])


def _read_json(p: Path):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def summarise(d: Path) -> dict | None:
    meta, metrics = _read_json(d / "meta.json"), _read_json(d / "metrics.json")
    if meta is None or metrics is None:
        return None
    validation = _read_json(d / "validation.json")
    flags = validation["flags"] if validation else None
    trust = trust_level(flags)[0] if flags is not None else None
    state = verdict_state(validation)
    return {
        "state": state["state"], "word": state["word"],
        "id": d.name, "strategy": meta.get("strategy"), "universe": ", ".join(meta.get("universe", [])),
        "interval": meta.get("interval"), "params": meta.get("params", {}),
        "start": metrics["start"][:10], "end": metrics["end"][:10], "metrics": metrics,
        "backend": meta.get("backend"), "trust": trust,
        "high": sum(f["severity"] == "high" and f["test"] not in RISK_TESTS and f.get("kind", "finding") == "finding" for f in flags) if flags else None,
        "medium": sum(f["severity"] == "medium" and f["test"] not in RISK_TESTS for f in flags) if flags else None,
        "risk_warning": any(f["test"] in RISK_TESTS and f["severity"] in ("high", "medium") for f in flags) if flags else None,
        "validated": validation is not None, "has_options": bool(meta.get("options")),
        "sources": sorted({v.get("source", "?") for v in meta.get("data", {}).values()}),
    }


def list_runs(runs_dir: Path) -> list[dict]:
    if not runs_dir.exists():
        return []
    out = []
    for d in sorted(runs_dir.iterdir(), reverse=True):
        if not (d.is_dir() and SAFE_ID.match(d.name)):
            continue
        try:
            out.append(summarise(d))
        except Exception:                  # an unfinished or damaged run folder is left out of the list
            continue
    return [r for r in out if r]


def daily(equity: pd.Series, tz: str = NY) -> pd.Series:
    return daily_equity(equity, tz)


def benchmark_bars_equity(cache_root: Path, symbol: str | None, interval: str, index: pd.DatetimeIndex, initial: float) -> pd.Series | None:
    """Buy-and-hold of `symbol` at the run's own bar size, on the run's bars (for intraday charts). None when that
    bar size is not cached: the caller then uses the daily benchmark."""
    from backtester.data.cache import Cache
    if not symbol:
        return None
    cache = Cache(cache_root)
    if not cache.has(symbol, interval):
        return None
    b = cache.load(symbol, interval)
    px = (b["close"] * b["adj_factor"]).sort_index()
    px = px[~px.index.duplicated(keep="last")]
    if index.tz is not None and px.index.tz is None:
        px.index = px.index.tz_localize("UTC")
    aligned = px.reindex(index, method="ffill").dropna()
    if aligned.empty:
        return None
    return aligned / aligned.iloc[0] * initial


def benchmark_equity(cache_root: Path, symbol: str | None, index: pd.DatetimeIndex, initial: float) -> pd.Series | None:
    """Buy-and-hold of `symbol` (dividends reinvested) on the run's own days, starting at `initial`."""
    from backtester.data.cache import Cache
    if not symbol:
        return None
    cache = Cache(cache_root)
    if not cache.has(symbol, "1d"):
        return None
    b = cache.load(symbol, "1d")
    px = b["close"] * b["adj_factor"]
    px.index = px.index.tz_convert(NY).normalize().tz_localize(None)
    px = px[~px.index.duplicated(keep="last")].reindex(index, method="ffill").dropna()
    return None if px.empty else px / px.iloc[0] * initial


def monthly_table(eq: pd.Series, initial: float) -> dict:
    """Month-by-month returns, years as rows. Values are fractions."""
    me = eq.groupby([eq.index.year, eq.index.month]).last()
    prev = me.shift(1)
    prev.iloc[0] = initial
    ret = (me / prev - 1)
    years = sorted({y for y, _ in ret.index})
    rows = []
    for y in years:
        months = [float(ret[(y, m)]) if (y, m) in ret.index else None for m in range(1, 13)]
        year_end = eq[eq.index.year == y].iloc[-1]
        start = eq[eq.index.year < y].iloc[-1] if (eq.index.year < y).any() else initial
        rows.append({"year": y, "months": months, "total": float(year_end / start - 1)})
    return {"rows": rows}


def load_run(runs_dir: Path, run_id: str, cache_root: Path) -> dict:
    d = safe_run_dir(runs_dir, run_id)
    meta = _read_json(d / "meta.json")
    metrics = _read_json(d / "metrics.json")
    eq_df = pd.read_parquet(d / "equity.parquet")
    initial = float(meta.get("config", {}).get("initial_cash", eq_df["equity"].iloc[0]))
    raw = eq_df["equity"]
    eq = daily(raw, meta.get("config", {}).get("timezone", NY))
    bench = benchmark_equity(cache_root, meta.get("benchmark"), eq.index, initial)
    dd = eq / eq.cummax() - 1
    bdd = bench / bench.cummax() - 1 if bench is not None else None
    # The charts show the run's own resolution: intraday runs keep every bar (the daily figures above still feed the
    # metrics, the monthly table and the explanation).
    interval = meta.get("interval", "1d")
    if interval in INTRADAY_BARS:
        chart_eq = raw.copy()
        chart_bench = benchmark_bars_equity(cache_root, meta.get("benchmark"), interval, raw.index, initial)
        if chart_bench is None and bench is not None:          # bar size not cached: hold the daily benchmark through each day
            days = raw.index.tz_convert(NY).normalize().tz_localize(None)
            chart_bench = pd.Series(bench.reindex(days, method="ffill").to_numpy(), index=raw.index).dropna()
    else:
        chart_eq, chart_bench = eq, bench
    chart_dd = chart_eq / chart_eq.cummax() - 1
    chart_bdd = chart_bench / chart_bench.cummax() - 1 if chart_bench is not None else None
    validation = _read_json(d / "validation.json")
    flags = validation["flags"] if validation else []
    # Regenerated from the saved results, so it always matches the current wording and the page's other
    # numbers; a stored explanation.md may have been written by an older version of the explainer.
    if validation:
        explanation = explain(validation, meta)
    else:
        explanation = (d / "explanation.md").read_text(encoding="utf-8") if (d / "explanation.md").exists() else None
    narrative = (d / "narrative.md").read_text(encoding="utf-8") if (d / "narrative.md").exists() else None
    trades = pd.read_parquet(d / "trades.parquet")
    return {
        "id": run_id, "dir": d, "meta": meta, "metrics": metrics, "validation": validation, "flags": flags,
        "improvement": _read_json(d / "improvement.json"),
        "trust": trust_level(flags) if validation else None, "initial": initial,
        "evidence_flags": [f for f in flags if f["test"] not in RISK_TESTS and f.get("kind", "finding") == "finding"],
        "risk_flags": [f for f in flags if f["test"] in RISK_TESTS and f["severity"] in ("high", "medium")],
        "data_notes": [f for f in flags if f.get("kind", "finding") != "finding"],
        "verdict": verdict(metrics),
        "explanation_html": render_markdown(explanation) if explanation else None,
        "narrative_html": render_markdown(narrative) if narrative else None,
        "equity": eq, "bench": bench, "drawdown": dd, "bench_drawdown": bdd,
        "chart_equity": chart_eq, "chart_bench": chart_bench, "chart_drawdown": chart_dd, "chart_bench_drawdown": chart_bdd,
        "monthly": monthly_table(eq, initial), "trades": trades,
        "fills": pd.read_parquet(d / "fills.parquet"),
    }


INTRADAY_BARS = {"1m", "2m", "5m", "10m", "15m", "30m", "1h", "2h", "4h"}
MAX_BAR_POINTS = 60_000     # above this, the bar-level view is left out of the page (it would be too heavy to draw)
# Resolutions a run's charts can show, by the bar size the strategy trades. `rule` is how the series is summarised:
# None keeps every bar; "last" values for growth, "min" for drawdown (the worst fall in the period).
VIEW_TABLE = {
    "intraday": [("bars", "Bars", None, "5d"), ("daily", "Daily", "D", "all"), ("weekly", "Weekly", "W-FRI", "all")],
    "daily": [("daily", "Daily", None, "1y"), ("weekly", "Weekly", "W-FRI", "all"), ("monthly", "Monthly", "ME", "all")],
    "weekly": [("weekly", "Weekly", None, "all"), ("monthly", "Monthly", "ME", "all")],
}
RANGE_BUTTONS = {
    "bars": [("1 day", 1, "day"), ("5 days", 5, "day"), ("1 month", 1, "month")],
    "daily": [("1 month", 1, "month"), ("6 months", 6, "month"), ("1 year", 1, "year"), ("5 years", 5, "year")],
    "weekly": [("1 year", 1, "year"), ("5 years", 5, "year")],
    "monthly": [("1 year", 1, "year"), ("5 years", 5, "year")],
}


def _view_family(interval: str) -> str:
    if interval in INTRADAY_BARS:
        return "intraday"
    return "weekly" if interval == "1w" else "daily"


def _summarise(s: pd.Series, rule: str | None, how: str) -> pd.Series:
    """The series on the chosen resolution. Days, weeks and months follow New York trading time."""
    if rule is None:
        return s
    local = s.tz_convert(NY) if s.index.tz is not None else s
    grouped = local.resample(rule)
    out = grouped.min() if how == "min" else grouped.last()
    out.index = out.index.tz_localize(None) if out.index.tz is not None else out.index
    return out.dropna()


def thin_bars(s: pd.Series, max_points: int | None = None) -> tuple[pd.Series, int]:
    """Every n-th bar so a long intraday series stays drawable, always keeping the last bar. Returns (series, n)."""
    max_points = MAX_BAR_POINTS if max_points is None else max_points     # read at call time
    if len(s) <= max_points:
        return s, 1
    step = -(-len(s) // max_points)                          # ceiling division
    kept = s.iloc[::step]
    if kept.index[-1] != s.index[-1]:
        kept = pd.concat([kept, s.iloc[-1:]])
    return kept, step


def time_series_json(s: pd.Series | None, scale: float = 1.0, rule: str | None = None, how: str = "last") -> dict | None:
    """A series for the charts. Intraday bars keep their time of day (New York time); daily and longer series are dates.
    Bar-level series longer than MAX_BAR_POINTS are thinned (the chart says so)."""
    if s is None:
        return None
    s = _summarise(s, rule, how)
    if rule is None:
        s, _ = thin_bars(s)
    if s.index.tz is not None:
        s = s.copy()
        s.index = s.index.tz_convert(NY).tz_localize(None)
    has_time = any(t.hour or t.minute for t in s.index)
    fmt = "%Y-%m-%d %H:%M" if has_time else "%Y-%m-%d"
    return {"x": [t.strftime(fmt) for t in s.index], "y": [round(float(v) * scale, 6) for v in s.to_numpy()]}


def chart_views_json(eq: pd.Series, bench: pd.Series | None, dd: pd.Series | None, bdd: pd.Series | None, interval: str) -> dict:
    """Every resolution the run's growth and drawdown charts can show, the one that opens first, and the range buttons
    each one offers. A 5-minute strategy opens on its last five sessions at bar level; a daily strategy opens on its last
    year of daily values with weekly and monthly summaries one click away."""
    family = _view_family(interval)
    table = VIEW_TABLE[family]
    _, step = thin_bars(eq)
    views, order = {}, []
    for key, label, rule, default_range in table:
        views[key] = {
            "label": label, "default_range": default_range,
            "buttons": [{"label": b, "count": c, "step": st} for b, c, st in RANGE_BUTTONS[key]],
            "equity": time_series_json(eq, rule=rule), "benchmark": time_series_json(bench, rule=rule),
            "drawdown": time_series_json(dd, 100, rule=rule, how="min"), "bench_drawdown": time_series_json(bdd, 100, rule=rule, how="min"),
        }
        order.append({"key": key, "label": label if key != "bars" else (f"{interval} bars" if step == 1 else f"{interval} bars (1 in {step})")})
    first = views[order[0]["key"]]
    return {"views": views, "view_order": order, "default_view": order[0]["key"],
            "equity": first["equity"], "benchmark": first["benchmark"],          # the default view, as before
            "drawdown": first["drawdown"], "bench_drawdown": first["bench_drawdown"]}


def series_json(s: pd.Series | None, scale: float = 1.0) -> dict | None:
    if s is None:
        return None
    return {"x": [t.strftime("%Y-%m-%d") for t in s.index], "y": [round(float(v) * scale, 6) for v in s.to_numpy()]}


def option_positions(fills: pd.DataFrame, on: dt.date) -> dict:
    """Option positions {contract: contracts} open at the close of `on`, rebuilt from fills."""
    from backtester.options.chain import OptionContract
    held: dict = {}
    if fills.empty:
        return held
    times = pd.DatetimeIndex(fills["time"]).tz_convert(NY)
    for (_, row), t in zip(fills.iterrows(), times):
        m = OPTION_SYMBOL.match(str(row["symbol"]))
        if not m or t.date() > on:
            continue
        c = OptionContract(m["u"], dt.date.fromisoformat(m["e"]), float(m["k"]), m["r"])
        held[c] = held.get(c, 0.0) + float(row["qty"]) / 100
    return {c: q for c, q in held.items() if abs(q) > 1e-9 and c.expiry > on}


def option_dates(fills: pd.DataFrame, limit: int = 80) -> list[str]:
    """Fill dates on which an option position was open afterwards (newest first)."""
    if fills.empty:
        return []
    is_opt = fills["symbol"].astype(str).map(lambda x: bool(OPTION_SYMBOL.match(x)))
    days = sorted({t.date() for t in pd.DatetimeIndex(fills.loc[is_opt, "time"]).tz_convert(NY)})
    out = [d for d in days if option_positions(fills, d)]
    return [d.isoformat() for d in reversed(out)][:limit]
