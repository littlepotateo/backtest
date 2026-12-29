"""Train on what happened before the freeze date; test once on what happened after it."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from backtester import paths
from backtester.analysis.optimize import daily_returns
from backtester.cli import load_strategy_class, resolve_strategy, strategy_label
from backtester.data.cache import Cache
from backtester.engine.backend import Runner, load_rates
from backtester.engine.costs import CostModel
from backtester.engine.result import RunConfig
from backtester.errors import CodedError
from backtester.forward import store as forward_store
from backtester.forward.rules import completed, tidy
from backtester.meta.correlation import correlation_report
from backtester.meta.examples import episodes, features
from backtester.meta.model import FEATURES, MODELS, evaluate, predict_skips
from backtester.meta.replay import replay
from backtester.web.checks import verdict_state

MIN_EPISODES = 200
MIN_FINAL = 30
MARGIN = 0.2


class _Setup:
    """The strategy, its data and where its records live. The key includes the file's hash: an edit is a new strategy."""

    def __init__(self, strategy, symbols, params, root, cache_dir):
        self.root = Path(root or paths.ROOT)
        self.path = Path(resolve_strategy(strategy))
        self.cls = load_strategy_class(self.path)
        if self.cls.options_on:
            raise CodedError("Option strategies are not covered by the trade filter.", "BT-FLT-002")
        self.params = {**self.cls.params, **(params or {})}
        symbols = [s.upper() for s in symbols or []]
        self.symbols = sorted(set(symbols)) or list(self.cls.universe)
        # named symbols are run one at a time and pooled; otherwise the strategy's own portfolio is one unit
        self.units = [[s] for s in self.symbols] if symbols else [list(self.cls.universe)]
        self.sha = forward_store.file_hash(self.path)
        self.cache = Cache(cache_dir or self.root / "data" / "cache")
        given = json.dumps(self.params, sort_keys=True)      # resolved, so naming a default changes nothing
        short = hashlib.sha256((self.sha + given).encode()).hexdigest()[:12]
        self.folder = self.root / "filters" / f"{self.cls.__name__}-{self.cls.interval}-{'-'.join(self.symbols)[:60]}-{short}"

    def data(self, unit, until: pd.Timestamp) -> dict:
        """Bars that had finished by `until`."""
        out = {}
        for s in unit:
            bars = completed(tidy(self.cache.load(s, self.cls.interval), self.cls.interval), self.cls.interval, until)
            if not len(bars):
                raise CodedError(f"There are no {self.cls.interval} bars for {s} before {until.date()}.", "BT-FLT-001")
            out[s] = bars
        return out

    def runner(self, unit, until, start: str | None = None) -> Runner:
        cls = self.cls if list(self.cls.universe) == unit else self.cls.with_universe(unit)
        config = RunConfig(costs=CostModel.from_toml(paths.COSTS), start=start)
        rates = load_rates(self.cache)
        if rates is not None:
            rates = rates[rates.index <= until.tz_convert("America/New_York").normalize().tz_localize(None)]
        return Runner(cls, config, data=self.data(unit, until), rates=rates)

    def examples(self, until, start: str | None = None):
        """(episodes with their inputs, [(runner, unfiltered run), ...])."""
        frames, runs = [], []
        for unit in self.units:
            runner = self.runner(unit, until, start)
            base = runner.run(self.params)
            eps = episodes(base)
            rows = [features(runner.data[e.symbol], e.decided, e.side, self.cls.interval) or {} for e in eps.itertuples()]
            inputs = pd.DataFrame(rows, columns=FEATURES, index=eps.index).drop(columns="side")
            frames.append(eps.join(inputs))
            runs.append((runner, base))
        pooled = pd.concat(frames, ignore_index=True)
        return pooled.sort_values(["decided", "symbol"], kind="stable").reset_index(drop=True), runs


def _combined(results, since: pd.Timestamp) -> dict:
    """The accounts averaged with equal weight, from `since`."""
    r = pd.concat([daily_returns(x) for x in results], axis=1).fillna(0.0).mean(axis=1)
    day = since.tz_convert("America/New_York").normalize()
    index = pd.DatetimeIndex(r.index)
    day = day.tz_localize(None) if index.tz is None else day.tz_convert(index.tz)
    r = r[index >= day]
    wealth = np.cumprod(1 + r.to_numpy())
    sd = float(r.std()) if len(r) > 1 else 0.0
    return {"sharpe": float(r.mean() / sd * np.sqrt(252)) if sd > 0 else 0.0,
            "total_return": float(wealth[-1] - 1) if len(wealth) else 0.0,
            "worst_fall": float((wealth / np.maximum.accumulate(np.maximum(wealth, 1.0)) - 1).min()) if len(wealth) else 0.0}


def _compare(runs, skip: set, eps: pd.DataFrame, since: pd.Timestamp) -> dict:
    plain = _combined([base for _, base in runs], since)
    filtered = _combined([replay(runner, base, skip) for runner, base in runs], since)
    skipped = eps[[key in skip for key in zip(eps["symbol"], eps["decided"])]]
    return {"unfiltered": plain, "filtered": filtered, "gain": filtered["sharpe"] - plain["sharpe"],
            "skipped": int(len(skipped)), "skipped_winners": int(skipped["label"].sum())}


def _earlier_forward_date(setup: _Setup) -> str | None:
    dates = []
    for test in forward_store.list_tests(setup.root):
        reg = test["registration"]
        if (reg.get("sha256") == setup.sha and reg.get("params") == setup.params and reg.get("interval") == setup.cls.interval
                and sorted(reg.get("universe", [])) == setup.symbols):
            dates.append(reg["registered_at"])
    return min(dates, key=pd.Timestamp) if dates else None


def _validated(setup: _Setup) -> bool:
    label = strategy_label(str(setup.path))
    for meta in (setup.root / "runs").glob("*/meta.json"):
        try:
            if json.loads(meta.read_text(encoding="utf-8")).get("strategy_file") != label:
                continue
            validation = json.loads((meta.parent / "validation.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if verdict_state(validation)["state"] in ("passed", "caution"):
            return True
    return False


def _trials(folder: Path) -> list[dict]:
    path = folder / "trials.jsonl"
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()] if path.exists() else []


def train(strategy, *, root=None, now: pd.Timestamp, symbols=None, params=None, margin: float | None = None,
          cache_dir=None) -> dict:
    setup = _Setup(strategy, symbols, params, root, cache_dir)
    path = setup.folder / "registration.json"
    if path.exists():
        reg = json.loads(path.read_text(encoding="utf-8"))
    else:
        reg = {"frozen_at": _earlier_forward_date(setup) or now.isoformat(), "sha256": setup.sha, "params": setup.params,
               "interval": setup.cls.interval, "symbols": setup.symbols,
               "margin": MARGIN if margin is None else float(margin)}
    frozen = pd.Timestamp(reg["frozen_at"])
    eps, runs = setup.examples(frozen)
    if len(eps) < MIN_EPISODES:
        raise CodedError(f"Only {len(eps)} closed trades before {frozen.date()}; a filter needs at least {MIN_EPISODES}. "
                         f"Use a longer history or pool more symbols (--symbol).", "BT-FLT-001")
    models = {}
    for name in MODELS:
        skip, per_fold = evaluate(eps, name)
        first_test = eps["decided"].iloc[len(np.array_split(np.arange(len(eps)), len(per_fold) + 1)[0])]
        models[name] = {**_compare(runs, skip, eps, first_test), "folds": per_fold}
    best = max(MODELS, key=lambda n: models[n]["gain"])
    correlation = None
    if len(setup.symbols) > 1:
        data = {}
        for unit in setup.units:
            data.update(setup.data(unit, frozen))
        correlation = correlation_report(data, frozen)
    setup.folder.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(json.dumps(reg, indent=2), encoding="utf-8")
    with open(setup.folder / "trials.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": now.isoformat(), "best": best, "episodes": len(eps), "models": models,
                            "correlation": correlation}) + "\n")
    out = {"frozen_at": reg["frozen_at"], "margin": reg["margin"], "episodes": int(len(eps)), "models": models,
           "best": best, "passed": bool(models[best]["gain"] >= reg["margin"]), "trials": len(_trials(setup.folder)),
           "correlation": correlation, "warnings": []}
    if correlation:
        out["scaled_episodes"] = int(len(eps) * correlation["effective_symbols"] / len(setup.symbols))
    if not _validated(setup):
        out["warnings"].append("This strategy has no validated result that passed. A filter cannot rescue a weak strategy.")
    return out


def final(strategy, *, root=None, now: pd.Timestamp, symbols=None, params=None, cache_dir=None) -> dict:
    setup = _Setup(strategy, symbols, params, root, cache_dir)
    trials = _trials(setup.folder)
    if not trials:
        raise CodedError("Train a filter for this strategy, settings and symbols first. An edited strategy is a new one.",
                         "BT-FLT-003")
    record = setup.folder / "final.json"
    if record.exists():
        raise CodedError(f"The final test has already run for this strategy; see {record}.", "BT-FLT-004")
    reg = json.loads((setup.folder / "registration.json").read_text(encoding="utf-8"))
    frozen = pd.Timestamp(reg["frozen_at"])
    if not any((bars.index >= frozen).any() for unit in setup.units for bars in setup.data(unit, now).values()):
        newer = pd.DataFrame(columns=["decided"])
    else:
        newer, runs = setup.examples(now, start=reg["frozen_at"])
        newer = newer[newer["decided"] >= frozen] if len(newer) else newer
    if len(newer) < MIN_FINAL:
        raise CodedError(f"{len(newer)} of {MIN_FINAL} trades closed since the freeze date ({frozen.date()}). "
                         f"Download newer prices later and try again.", "BT-FLT-005")
    past, _ = setup.examples(frozen)
    name = trials[-1]["best"]
    skip, note = predict_skips(past, newer, name)
    result = _compare(runs, skip, newer, frozen)
    out = {"at": now.isoformat(), "frozen_at": reg["frozen_at"], "model": name, "episodes": int(len(newer)),
           "margin": reg["margin"], "passed": bool(result["gain"] >= reg["margin"]), "note": note,
           "training_runs": len(trials), **result}
    record.write_text(json.dumps(out, indent=2), encoding="utf-8")
    return out
