"""Forward tests on disk: forward/<id>/registration.json (written once), log.jsonl (only appended to) and the test's
own copy of the price data, so a forward test never overwrites the bars your backtests use."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path

import pandas as pd

from backtester.analysis.optimize import daily_returns
from backtester.cli import load_strategy_class
from backtester.engine.backend import RATE_SYMBOL
from backtester.engine.result import RunResult
from backtester.errors import CodedError
from backtester.forward.rules import default_rules, status
from backtester.web.checks import verdict_state
from backtester.web.strategy_store import runnable_file

SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,120}$")


def folder(root: Path, test_id: str) -> Path:
    d = Path(root) / "forward" / (test_id if SAFE_ID.match(test_id or "") else "")
    if not SAFE_ID.match(test_id or "") or not (d / "registration.json").is_file():
        raise CodedError(f"There is no forward test called {test_id!r}.", "BT-FWD-004")
    return d


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def engine_hash() -> str:
    """A short fingerprint of the engine, so a change to how orders fill is visible in the log."""
    h = hashlib.sha256()
    for f in sorted((Path(__file__).resolve().parent.parent / "engine").glob("*.py")):
        h.update(f.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()[:12]


def append(directory: Path, entry: dict) -> None:
    with open(directory / "log.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def read_log(directory: Path) -> list[dict]:
    path = directory / "log.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def start(root: Path, run_dir: Path, *, min_days: int = 63, now: pd.Timestamp,
          cache_dir: Path | None = None) -> str:
    """Freeze the strategy behind a saved, validated run and open a forward test for it."""
    root, run_dir = Path(root), Path(run_dir)
    if not (run_dir / "meta.json").is_file():
        raise CodedError(f"{run_dir} is not a saved run.", "BT-FWD-001")
    if not (run_dir / "validation.json").is_file():
        raise CodedError("This result has not been validated. Run `bt validate` (or Validate this result) first.", "BT-FWD-001")
    validation = json.loads((run_dir / "validation.json").read_text(encoding="utf-8"))
    state = verdict_state(validation)["state"]
    if state in ("failed", "unchecked"):
        raise CodedError("This result's verdict is Failed, so it cannot start a forward test. Fix the serious concerns first.",
                         "BT-FWD-001")
    result = RunResult.load(run_dir)
    meta = result.meta
    rel = str(meta.get("strategy_file") or "")
    path = runnable_file(root, rel)
    cls = load_strategy_class(path)
    if cls.options_on or meta.get("options"):
        raise CodedError("Forward tests do not cover option strategies yet: their prices are modelled, not real.", "BT-FWD-003")
    worst = ((validation.get("montecarlo") or {}).get("bootstrap") or {}).get("max_drawdown", {}).get("p95")
    if worst is None:
        raise CodedError("The validation has no Monte Carlo result to set the stop rule from. Validate again.", "BT-FWD-001")
    rules = default_rules(daily_returns(result), len(result.trades), worst, min_days)
    warnings = []
    if rules["min_trades"] < 10:
        warnings.append(f"Only about {rules['min_trades']} closed trade(s) are expected in {min_days} days, "
                        f"so this test will say little about the strategy.")
    if path.stat().st_mtime > (run_dir / "meta.json").stat().st_mtime + 1:
        warnings.append("The strategy file was saved after this backtest ran. The test follows the file as it is now.")

    base = f"{now.strftime('%Y%m%d-%H%M%S')}-{meta['strategy']}"
    base = re.sub(r"[^A-Za-z0-9_-]", "-", base)[:110]
    test_id, n = base, 1
    while (root / "forward" / test_id).exists():
        n += 1
        test_id = f"{base}-{n}"
    d = root / "forward" / test_id
    d.mkdir(parents=True)
    symbols = list(meta["universe"])
    for s in {*symbols, meta.get("benchmark") or symbols[0], RATE_SYMBOL}:
        src = Path(cache_dir or root / "data" / "cache") / s.upper()
        if src.is_dir():
            shutil.copytree(src, d / "data" / s.upper(), dirs_exist_ok=True)
    registration = {
        "id": test_id, "registered_at": now.isoformat(), "run": run_dir.name, "strategy": meta["strategy"],
        "strategy_file": rel, "sha256": file_hash(path), "params": meta["params"], "universe": symbols,
        "interval": meta["interval"], "config": meta["config"], "benchmark": meta.get("benchmark"),
        "rules": rules, "warnings": warnings, "engine": engine_hash(),
        "backtest": {"total_return": float(result.equity.iloc[-1] / meta["config"]["initial_cash"] - 1),
                     "days": int(len(daily_returns(result))), "trades": int(len(result.trades))},
    }
    (d / "registration.json").write_text(json.dumps(registration, indent=2), encoding="utf-8")
    return test_id


def load(root: Path, test_id: str) -> dict:
    d = folder(root, test_id)
    reg = json.loads((d / "registration.json").read_text(encoding="utf-8"))
    log = read_log(d)
    stopped = next((e["reason"] for e in log if e["kind"] == "stopped"), None)
    return {"id": test_id, "registration": reg, "entries": [e for e in log if e["kind"] == "bar"],
            "revisions": [e for e in log if e["kind"] == "revised"], "status": status(log, reg["rules"], stopped),
            "last_check": max((e["recorded_at"] for e in log), default=None)}


def list_tests(root: Path) -> list[dict]:
    base = Path(root) / "forward"
    if not base.is_dir():
        return []
    out = []
    for d in sorted(base.iterdir(), reverse=True):
        try:
            out.append(load(root, d.name))
        except (CodedError, ValueError, KeyError, OSError):
            continue
    return out


def stop(root: Path, test_id: str, now: pd.Timestamp) -> None:
    if load(root, test_id)["status"]["state"] != "Stopped":
        append(folder(root, test_id), {"kind": "stopped", "reason": "stopped by hand", "recorded_at": now.isoformat()})
