"""Downloading, importing, updating and removing market data. Used by both the `bt`
command and the dashboard, so they behave the same way. Every function reports progress
through `log` and raises DataError (with a plain message) on failure."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Callable

import pandas as pd

from backtester.data.cache import INTERVAL_SECONDS, Cache, from_csv, normalise_bars
from backtester.data.ibkr import parse_ibkr_history
from backtester.data.yahoo import INTRADAY_LIMIT_DAYS, DataError, clamp_start, fetch_yahoo

RATE_SYMBOL = "^IRX"
NON_PRICE = {RATE_SYMBOL}                 # series that may be zero or negative
SYMBOL = re.compile(r"^[A-Za-z0-9^.=-]{1,15}$")
Log = Callable[[str], None]


def _quiet(_: str) -> None:
    return None


def clean_symbols(text: str) -> list[str]:
    """'spy, qqq  ^vix' -> ['SPY', 'QQQ', '^VIX'] (rejects anything that is not a plain ticker)."""
    out = []
    for raw in re.split(r"[\s,;]+", text or ""):
        if not raw:
            continue
        if not SYMBOL.match(raw):
            raise DataError(f"'{raw}' does not look like a ticker symbol.", "BT-DATA-004")
        if raw.upper() not in out:
            out.append(raw.upper())
    if not out:
        raise DataError("Enter at least one symbol, for example SPY.", "BT-DATA-004")
    if len(out) > 40:
        raise DataError("Fetch at most 40 symbols at a time.", "BT-DATA-005")
    return out


def fetch_symbol(cache: Cache, symbol: str, interval: str = "1d", start: str | None = None,
                 log: Log = _quiet) -> dict:
    """Download one symbol from Yahoo into the cache. Returns a summary.

    Yahoo rebases its whole history after a dividend (adj_factor) or a split (prices), so daily and weekly data is
    downloaded again from the cached start and replaces the file; stitching new rows onto old ones would leave a false
    return at the join. Intraday bars are merged, because Yahoo keeps only the recent ones."""
    symbol = symbol.upper()
    replace = interval not in INTRADAY_LIMIT_DAYS
    old = None
    if replace and cache.has(symbol, interval) and cache.meta(symbol, interval).get("source") == "yahoo":
        old = cache.load(symbol, interval).index
        start = min(start or "1990-01-01", str(old[0].date()), key=pd.Timestamp)
    start, note = clamp_start(interval, start)
    log(f"Downloading {symbol} ({interval}) from Yahoo Finance…")
    if note:
        log(note)
    bars = fetch_yahoo(symbol, interval, start or "1990-01-01", allow_nonpositive=symbol in NON_PRICE)
    slack = pd.Timedelta(days=7)
    if old is not None and (bars.index[0] > old[0] + slack or bars.index[-1] < old[-1] - slack):
        raise DataError(f"Yahoo sent only {bars.index[0].date()} to {bars.index[-1].date()} for {symbol}, less than the "
                        f"cached {old[0].date()} to {old[-1].date()}. The cached data was kept unchanged. Try again later; "
                        "if it persists, delete the dataset and download it again.", "BT-DATA-014")
    saved = cache.save(symbol, interval, bars, source="yahoo", merge=not replace,
                       adjusted="not a price" if symbol in NON_PRICE else "split-adjusted; adj_factor adds dividends",
                       allow_nonpositive=symbol in NON_PRICE)
    msg = (f"{symbol} {interval}: {len(saved):,} bars cached "
           f"({saved.index[0].date()} to {saved.index[-1].date()})")
    log(msg)
    return {"symbol": symbol, "interval": interval, "bars": int(len(saved)),
            "start": str(saved.index[0].date()), "end": str(saved.index[-1].date()), "message": msg}


def fetch_rates(cache: Cache, start: str = "1990-01-01", log: Log = _quiet) -> dict:
    r = fetch_symbol(cache, RATE_SYMBOL, "1d", start, log)
    latest = float(cache.load(RATE_SYMBOL, "1d")["close"].iloc[-1])
    r["message"] = f"13-week Treasury bill yield: {r['bars']:,} days cached ({r['start']} to {r['end']}), latest {latest:.2f}%"
    log(r["message"])
    return r


def fetch_many(cache: Cache, symbols: list[str], interval: str = "1d", start: str | None = None,
               log: Log = _quiet) -> dict:
    """Fetch several symbols, carrying on past failures. Returns {'done': [...], 'failed': [(symbol, message)]}."""
    done, failed = [], []
    for s in symbols:
        try:
            done.append(fetch_symbol(cache, s, interval, start, log))
        except DataError as e:
            log(f"{s}: FAILED. {e}")
            failed.append((s, str(e)))
    return {"done": done, "failed": failed}


def update_all(cache: Cache, log: Log = _quiet) -> dict:
    """Bring every cached Yahoo dataset up to date. Intraday data is re-downloaded from a week before its last bar;
    daily and weekly data in full (see fetch_symbol)."""
    done, failed = [], []
    items = [m for m in cache.list() if m.get("source") == "yahoo"]
    if not items:
        log("Nothing to update: no Yahoo datasets are cached yet.")
    for m in items:
        try:
            start = (pd.Timestamp(m["end"]) - pd.Timedelta(days=7)).strftime("%Y-%m-%d")
            done.append(fetch_symbol(cache, m["symbol"], m["interval"], start, log))
        except DataError as e:
            log(f"{m['symbol']}: FAILED. {e}")
            failed.append((m["symbol"], str(e)))
    return {"done": done, "failed": failed}


def import_file(cache: Cache, filename: str, content: bytes, symbol: str | None = None,
                interval: str | None = None, log: Log = _quiet, utc_offset_hours: float = 0.0) -> dict:
    """Import prices from a dropped file: a CSV with date/open/high/low/close[/volume], or the JSON the
    Interactive Brokers connector returns. The symbol comes from the form or the file name (SPY.csv)."""
    name = Path(filename).name
    stem = re.sub(r"[^A-Za-z0-9^.=-]+", "", Path(name).stem.split("_")[0].split("-")[0]).upper()
    symbol = (symbol or stem or "").upper()
    if not SYMBOL.match(symbol):
        raise DataError(f"Could not tell which symbol {name} holds. Enter the symbol and import again.", "BT-DATA-006")
    suffix = Path(name).suffix.lower()
    log(f"Reading {name} as {symbol}…")
    try:
        if suffix == ".json":
            bars, found = parse_ibkr_history(json.loads(content.decode("utf-8")))
            interval, source = interval or found, "ibkr"
        elif suffix in (".csv", ".txt"):
            tmp = cache.root / f".import-{symbol}.csv"
            cache.root.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(content)
            try:
                bars = from_csv(tmp, utc_offset_hours)
            finally:
                tmp.unlink(missing_ok=True)
            interval, source = interval or _guess_interval(bars), "csv"
        else:
            raise DataError(f"{name}: only .csv and .json price files can be imported.", "BT-DATA-007")
    except (ValueError, KeyError, json.JSONDecodeError, UnicodeDecodeError) as e:
        raise DataError(f"{name} could not be read as price data: {e}", "BT-DATA-008")
    if interval not in INTERVAL_SECONDS:
        raise DataError(f"Unknown bar size {interval!r}.", "BT-DATA-003")
    notes = {"times_utc_offset_hours": float(utc_offset_hours)} if source == "csv" else None
    saved = cache.save(symbol, interval, bars, source=source, notes=notes)
    offset = f", times read as UTC{utc_offset_hours:+g}" if source == "csv" and utc_offset_hours else ""
    msg = (f"{symbol} {interval}: {len(saved):,} bars from {name} "
           f"({saved.index[0].date()} to {saved.index[-1].date()}){offset}")
    log(msg)
    return {"symbol": symbol, "interval": interval, "bars": int(len(saved)), "source": source, "message": msg}


def _guess_interval(bars: pd.DataFrame) -> str:
    gap = bars.index.to_series().diff().dropna().median()
    secs = gap.total_seconds() if pd.notna(gap) else 86400
    best = min(INTERVAL_SECONDS, key=lambda k: abs(INTERVAL_SECONDS[k] - secs))
    return best if abs(INTERVAL_SECONDS[best] - secs) < INTERVAL_SECONDS[best] * 0.3 else "1d"


def delete_dataset(cache: Cache, symbol: str, interval: str) -> None:
    p = cache._path(symbol, interval)
    if not p.exists():
        raise DataError(f"{symbol} {interval} is not cached.", "BT-DATA-009")
    p.unlink()
    p.with_suffix(".json").unlink(missing_ok=True)
    try:
        p.parent.rmdir()
    except OSError:
        pass


def dataset_table(cache: Cache) -> list[dict]:
    """Cached datasets for display, with how old each is."""
    today = pd.Timestamp.now(tz="UTC").normalize().tz_localize(None)
    rows = []
    for m in cache.list():
        try:
            end = pd.Timestamp(m["end"][:10])
            age = int((today - end).days)
        except (ValueError, TypeError):
            continue                       # metadata with an unreadable date: left out of the table
        rows.append({**m, "start": m["start"][:10], "end": m["end"][:10], "age_days": age,
                     "stale": age > (5 if m["interval"] == "1d" else 3),
                     "kind": "rate" if m["symbol"] in NON_PRICE else "index" if m["symbol"].startswith("^") else "prices"})
    return sorted(rows, key=lambda r: (r["kind"] != "prices", r["symbol"], r["interval"]))
