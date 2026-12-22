"""One check: fetch new bars, replay the frozen strategy from its start, and log what is new."""

from __future__ import annotations

import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable

import pandas as pd

from backtester.cli import load_strategy_class
from backtester.data import service
from backtester.data.cache import Cache
from backtester.data.yahoo import DataError
from backtester.engine.backend import RATE_SYMBOL, Runner, load_rates
from backtester.engine.costs import CostModel
from backtester.engine.result import RunConfig, RunResult
from backtester.errors import CodedError
from backtester.forward import store
from backtester.forward.rules import completed, on_time, tidy
from backtester.web.strategy_store import runnable_file

TOLERANCE = 0.02      # position weight, as a share of the account


def yahoo_update(registration: dict, log=lambda _: None) -> Callable[[Cache], None]:
    """Download the test's symbols again from the start of its copy. The whole history, not just the last week,
    because Yahoo rescales past adjusted prices at every dividend. Daily and weekly bars replace the copy (after a
    successful download); intraday bars are merged, because Yahoo keeps only recent days of them."""
    def update(cache: Cache) -> None:
        interval = registration["interval"]
        for s in dict.fromkeys([*registration["universe"], registration.get("benchmark") or registration["universe"][0]]):
            since = cache.meta(s, interval).get("start", "")[:10] or None
            if interval not in ("1d", "1w"):
                service.fetch_symbol(cache, s, interval, since, log)
                continue
            with tempfile.TemporaryDirectory() as tmp:
                fresh = Cache(tmp)
                service.fetch_symbol(fresh, s, interval, since, log)
                cache.save(s, interval, fresh.load(s, interval), source=fresh.meta(s, interval)["source"], merge=False)
        try:
            service.fetch_rates(cache, log=log)
        except DataError as e:                      # rates only affect interest on idle cash
            log(f"Interest rates were not updated: {e}")
    return update


@contextmanager
def _lock(directory: Path):
    path = directory / "lock"
    if path.exists() and time.time() - path.stat().st_mtime > 600:
        path.unlink()
    try:
        path.touch(exist_ok=False)
    except FileExistsError:
        raise CodedError("A check of this forward test is already running.", "BT-FWD-005")
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


def _entries(result: RunResult, data: dict, config: RunConfig) -> list[dict]:
    """One record per replayed bar: orders decided on it, position weights after it, and account value."""
    closes = {s: df["close"] * df["adj_factor"] if config.use_adjusted else df["close"] for s, df in data.items()}
    held: dict[str, float] = {}
    fills, orders = result.fills.sort_values("time", kind="stable"), result.orders
    out, i = [], 0
    for t, equity in result.equity.items():
        while i < len(fills) and fills["time"].iloc[i] <= t:
            row = fills.iloc[i]
            held[row["symbol"]] = held.get(row["symbol"], 0.0) + float(row["qty"])
            i += 1

        def weight(symbol, qty):
            px = closes[symbol][:t]
            return float(qty * px.iloc[-1] / equity) if len(px) and equity else 0.0

        out.append({
            "kind": "bar", "bar": t.isoformat(), "value": float(equity / config.initial_cash),
            "orders": [{"symbol": o.symbol, "qty": float(o.qty), "weight": weight(o.symbol, o.qty)}
                       for o in orders[orders["time"] == t].itertuples()],
            "weights": {s: weight(s, q) for s, q in held.items() if abs(q) > 1e-9},
            "trades": int((result.trades["exit_time"] <= t).sum()) if len(result.trades) else 0,
        })
    return out


def _differs(a: dict, b: dict) -> bool:
    """A changed decision: an order of real size in another direction, or a position weight moved by over 2 points.
    Rescaled prices change share counts, not these."""
    def side(e):
        return {o["symbol"]: o["qty"] > 0 for o in e["orders"] if abs(o["weight"]) > TOLERANCE}

    symbols = set(a["weights"]) | set(b["weights"])
    return side(a) != side(b) or any(abs(a["weights"].get(s, 0) - b["weights"].get(s, 0)) > TOLERANCE for s in symbols)


def check(root: Path, test_id: str, *, now: pd.Timestamp, update: Callable[[Cache], None] | None = None) -> dict:
    root = Path(root)
    directory = store.folder(root, test_id)
    with _lock(directory):
        added, revised = _check(root, directory, test_id, now, update)
    return {"added": added, "revised": revised, "status": store.load(root, test_id)["status"]}


def _check(root, directory, test_id, now, update) -> tuple[int, int]:
    test = store.load(root, test_id)
    reg = test["registration"]
    if test["status"]["state"] == "Stopped":
        return 0, 0
    path = root / reg["strategy_file"]
    if not path.is_file() or store.file_hash(path) != reg["sha256"]:
        store.append(directory, {"kind": "stopped", "recorded_at": now.isoformat(),
                                 "reason": "the strategy file changed, so it is no longer the strategy that was registered"})
        return 0, 0
    cls = load_strategy_class(runnable_file(root, reg["strategy_file"]))
    if list(cls.universe) != reg["universe"]:
        cls = cls.with_universe(reg["universe"])

    cache = Cache(directory / "data")
    (update or yahoo_update(reg))(cache)
    data = {s: completed(tidy(cache.load(s, reg["interval"]), reg["interval"]), reg["interval"], now) for s in reg["universe"]}
    started = pd.Timestamp(reg["registered_at"])
    if not any((df.index >= started).any() for df in data.values()):
        return 0, 0
    cfg = {**reg["config"], "costs": CostModel(**reg["config"]["costs"]), "start": reg["registered_at"], "end": None}
    config = RunConfig(**cfg)
    result = Runner(cls, config, data=data, rates=load_rates(cache) if cache.has(RATE_SYMBOL, "1d") else None
                    ).run(reg["params"])

    logged = {e["bar"]: e for e in test["entries"]}
    latest = {**logged, **{e["bar"]: e for e in test["revisions"]}}     # compare with the newest record of each bar
    added = revised = 0
    engine = store.engine_hash()
    for entry in _entries(result, data, config):
        stamp = {"recorded_at": now.isoformat(), "engine": engine}
        if entry["bar"] not in logged:
            store.append(directory, {**entry, **stamp,
                                     "on_time": on_time(pd.Timestamp(entry["bar"]), reg["interval"], now)})
            added += 1
        elif _differs(latest[entry["bar"]], entry):
            store.append(directory, {**entry, **stamp, "kind": "revised"})
            revised += 1
        if added and test["status"]["state"] != "Stopped":
            log = store.read_log(directory)
            if store.status(log, reg["rules"], None)["state"] == "Stopped":
                break                                # past the largest fall: record nothing after it
    return added, revised
