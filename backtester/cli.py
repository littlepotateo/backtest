"""`bt` command line."""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from backtester import paths
from backtester.errors import CodedError
from backtester.analysis.metrics import compute_metrics
from backtester.data.cache import Cache, from_csv, to_utc
from backtester.data.ibkr import parse_ibkr_history
from backtester.engine.backend import Runner
from backtester.engine.costs import CostModel
from backtester.engine.result import RunConfig
from backtester.engine.strategy import Strategy


def resolve_strategy(path: str | Path) -> Path:
    """A strategy file given relative to the current folder or to the project folder."""
    p = Path(path)
    if not p.exists() and (paths.ROOT / p).exists():
        p = paths.ROOT / p
    return p


def strategy_label(path: str | Path) -> str:
    """The path as saved with a run: relative to the project folder when inside it."""
    p = resolve_strategy(path).resolve()
    try:
        return str(p.relative_to(paths.ROOT))
    except ValueError:
        return str(p)


def load_strategy_class(path: str | Path) -> type[Strategy]:
    path = resolve_strategy(path)
    spec = importlib.util.spec_from_file_location(f"strategy_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    found = [v for v in vars(module).values()
             if isinstance(v, type) and issubclass(v, Strategy) and v is not Strategy
             and v.__module__ == module.__name__]
    if len(found) != 1:
        raise SystemExit(f"{path} must define exactly one Strategy subclass (found {len(found)})")
    return found[0]


def _parse_params(items: list[str]) -> dict:
    out = {}
    for item in items or []:
        key, _, raw = item.partition("=")
        words = {"true": True, "false": False, "none": None}
        if raw.lower() in words:                       # Python-style words, any case
            out[key] = words[raw.lower()]
            continue
        try:
            out[key] = json.loads(raw)
        except json.JSONDecodeError:
            out[key] = raw
    return out


def _pct(x):
    return "n/a" if x is None else f"{x * 100:,.2f}%"


def _num(x, digits=2):
    return "n/a" if x is None else f"{x:,.{digits}f}"


def format_summary(meta: dict, m: dict) -> str:
    lines = [
        f"{meta['strategy']}  {meta['params']}",
        f"{', '.join(meta['universe'])} · {meta['interval']} bars · "
        f"{m['start'][:10]} to {m['end'][:10]} ({m['trading_days']} trading days)",
        "",
        f"  Total return        {_pct(m['total_return'])}",
        f"  Annual return       {_pct(m['cagr'])}",
        f"  Volatility          {_pct(m['volatility'])}",
        f"  Sharpe              {_num(m['sharpe'])}",
        f"  Sortino             {_num(m['sortino'])}",
        f"  Max drawdown        {_pct(m['max_drawdown'])}  (longest {m['longest_drawdown_days']} days)",
        f"  Trades              {m['trades']}  (win rate {_pct(m['win_rate'])}, "
        f"profit factor {_num(m['profit_factor'])})",
        f"  Time in market      {_pct(m['time_in_market'])}",
        f"  Costs               ${_num(m['total_commission'])} commission, "
        f"${_num(m['total_slippage'])} slippage",
    ]
    if "benchmark_total_return" in m:
        lines += [f"  Benchmark           {_pct(m['benchmark_total_return'])} total, "
                  f"{_pct(m['benchmark_max_drawdown'])} max drawdown",
                  f"  Beta / alpha        {_num(m['beta'])} / {_pct(m['alpha_annual'])} per year"]
    sources = {s: d.get("source", "?") for s, d in meta.get("data", {}).items()}
    if sources:
        lines += ["", "  Data: " + ", ".join(f"{s} ({src})" for s, src in sources.items())]
    for w, n in meta.get("warnings", {}).items():
        lines.append(f"  Warning: {w.replace('_', ' ')} × {n}")
    for note in meta.get("notes", []):
        lines.append(f"  Note: {note}")
    return "\n".join(lines)


def cmd_data(args):
    rows = Cache(args.cache).list()
    if not rows:
        print("cache is empty")
    for r in rows:
        print(f"{r['symbol']:<8}{r['interval']:<5}{r['bars']:>8} bars  "
              f"{r['start'][:10]} to {r['end'][:10]}  source={r['source']}  adjusted={r['adjusted']}")


def cmd_ingest_ibkr(args):
    cache = Cache(args.cache)
    for f in args.files:
        bars, interval = parse_ibkr_history(Path(f))
        saved = cache.save(args.symbol, interval, bars, source="ibkr", adjusted=args.adjusted)
        print(f"{args.symbol.upper()} {interval}: +{len(bars)} bars from {f}, {len(saved)} cached")


def cmd_fetch_yahoo(args):
    from backtester.data import service
    from backtester.data.yahoo import DataError
    cache = Cache(args.cache)
    print(f"Saving to {cache.root}")
    try:
        service.fetch_symbol(cache, args.symbol, args.interval, args.start, log=print)
    except DataError:
        raise                                            # main() prints the plain-language outcome and the code


def cmd_fetch_rates(args):
    from backtester.data import service
    from backtester.data.yahoo import DataError
    cache = Cache(args.cache)
    print(f"Saving to {cache.root}")
    try:
        service.fetch_rates(cache, args.start, log=print)
    except DataError:
        raise                                            # main() prints the plain-language outcome and the code


def cmd_doctor(args):
    from backtester.diagnostics import print_report
    raise SystemExit(0 if print_report(Cache(args.cache)) else 1)


def cmd_calibrate_options(args):
    import numpy as np

    from backtester.engine.backend import load_rates
    from backtester.options.calibrate import calibrate, save_params
    from backtester.options.surface import VOL_INDEX, realised_vol
    snap = json.loads(Path(args.file).read_text(encoding="utf-8"))
    cache, sym = Cache(args.cache), snap["symbol"].upper()
    day = to_utc(snap["date"]) + pd.Timedelta(days=1)
    index = VOL_INDEX.get(sym)
    if index and cache.has(index, "1d"):
        series, src = cache.load(index, "1d")["close"] / 100, index
    else:
        series, src = realised_vol(cache.load(sym, "1d")["close"]) * 1.2, "21-day realised volatility x 1.2"
    level = float(series[series.index < day].dropna().iloc[-1])
    rates = load_rates(cache)
    rate = float(rates[rates.index <= snap["date"]].iloc[-1]) if rates is not None else 0.0
    bars = cache.load(sym, "1d")
    years = (bars.index[-1] - bars.index[0]).days / 365.25
    q = max(float(np.log(bars["adj_factor"].iloc[-1] / bars["adj_factor"].iloc[0]) / years), 0.0)
    rep = calibrate(snap, level, rate, q)
    rep["level_source"] = src
    print(f"{sym} on {rep['date']}: spot {rep['spot']}, level {level:.4f} from {src}, "
          f"rate {rate:.2%}, dividend yield {q:.2%}")
    print(f"  quotes: {rep['quote_source']}")
    for row in rep["table"]:
        print(f"  {row['expiry']} {row['right']} {row['strike']:>6g}  market {row['market_mid']:>7.2f}  "
              f"model {row['model_price']:>7.2f}  ({row['price_error_pct']:+.1f}%)  "
              f"vol {row['market_iv']:.3f} vs {row['model_iv']:.3f}")
    p = rep["params"]
    print(f"  fitted: ratio {p['ratio']:.3f}, skew {p['skew']:.3f}, curvature {p['curvature']:.3f}, "
          f"term {p['term']:.3f}, half-spread {p['half_spread']:.2%}")
    print(f"  price error: mean {rep['mean_abs_price_error_pct']:.1f}%, worst {rep['max_abs_price_error_pct']:.1f}%")
    if not args.dry_run:
        save_params(sym, rep, args.config)
        out = Path(args.file).with_suffix(".report.json")
        out.write_text(json.dumps(rep, indent=2), encoding="utf-8")
        print(f"  saved to {args.config} and {out}")


def cmd_import_csv(args):
    offset = getattr(args, "utc_offset", 0.0) or 0.0
    saved = Cache(args.cache).save(args.symbol, args.interval, from_csv(args.file, offset),
                                   source=args.source, adjusted=args.adjusted,
                                   notes={"times_utc_offset_hours": float(offset)})
    print(f"{args.symbol.upper()} {args.interval}: {len(saved)} bars cached")


def _symbol_list(values) -> list[str]:
    """--symbol values, each either one symbol or a comma-separated list, as upper-case tickers."""
    out = []
    for v in values or []:
        out += [s.strip().upper() for s in v.split(",") if s.strip()]
    return out


# The same bounds the dashboard's form enforces, so the command line and the dashboard refuse the same settings.
SETTING_LIMITS = {"cash": (1_000, 1e10, "starting cash"), "cost_multiplier": (0, 20, "cost multiplier"),
                  "risk_free": (-0.05, 0.5, "risk-free rate"), "paths": (100, 20_000, "Monte Carlo paths"),
                  "synthetic": (0, 500, "synthetic histories"), "participation_cap": (0.0001, 1.0, "participation cap")}


def _check_settings(args) -> None:
    """Refuse settings that cannot be used, before any data is loaded, with a message that names the setting."""
    import datetime as dt
    for name in ("start", "end"):
        value = getattr(args, name, None)
        if value:
            try:
                dt.date.fromisoformat(value)
            except ValueError:
                raise CodedError(f"The {name} date must be a real date like 2020-01-31 (got {value!r}).", "BT-RUN-002")
    if getattr(args, "start", None) and getattr(args, "end", None) and args.start > args.end:
        raise CodedError(f"The start date {args.start} is after the end date {args.end}.", "BT-RUN-002")
    for attr, (low, high, label) in SETTING_LIMITS.items():
        value = getattr(args, attr, None)
        if value is not None and not low <= float(value) <= high:
            raise CodedError(f"The {label} must be between {low:g} and {high:g} (got {value:g}).", "BT-RUN-002")
    benchmark = getattr(args, "benchmark", None)
    if benchmark and not re.match(r"^[A-Za-z0-9^.-]{1,12}$", benchmark):
        raise CodedError(f"The benchmark must be a ticker symbol (got {benchmark!r}).", "BT-RUN-002")


def _setup(args):
    """Strategy class, parameters, runner (data loaded) and benchmark series from run options."""
    from backtester.data.coverage import coverage
    _check_settings(args)
    cls = load_strategy_class(args.strategy)
    params = _parse_params(args.param)
    try:
        cls(**params)                               # validates parameter names early
    except ValueError as e:
        raise CodedError(str(e), "BT-RUN-002")
    symbols = _symbol_list(getattr(args, "symbol", None))
    if symbols:
        try:
            cls = cls.with_universe(symbols)
        except ValueError as e:
            raise CodedError(str(e), "BT-RUN-002")
    cache = Cache(args.cache)
    cov = coverage(cls, params, list(cls.universe), cls.interval, args.start, cache, options=bool(cls.options_on),
                   end=getattr(args, "end", None))
    if not cov["ok"]:
        raise CodedError(cov["problems"][0], "BT-RUN-002")
    costs = CostModel.from_toml(args.costs).scaled(args.cost_multiplier)
    config = RunConfig(start=args.start, end=args.end, initial_cash=args.cash, costs=costs,
                       fill=args.fill, max_leverage=args.max_leverage,
                       allow_short=not args.no_short, use_adjusted=not args.raw_prices,
                       cash_interest=not args.no_cash_interest,
                       participation_cap=getattr(args, "participation_cap", None))
    runner = Runner(cls, config, cache=cache, backend=args.backend)
    bench_symbol = args.benchmark or cls.universe[0]
    benchmark = None
    if cache.has(bench_symbol, cls.interval):
        b = cache.load(bench_symbol, cls.interval, end=args.end)
        benchmark = (b["close"] * b["adj_factor"]) if config.use_adjusted else b["close"]
    return cls, params, runner, benchmark, bench_symbol


def _from(benchmark, start):
    return None if benchmark is None else benchmark[benchmark.index >= start]


def _save_run(args, result, metrics, bench_symbol, benchmark):
    result.meta["benchmark"] = bench_symbol if benchmark is not None else None
    result.meta["strategy_file"] = strategy_label(args.strategy)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    out = result.save(Path(args.out) / f"{stamp}-{result.meta['strategy']}")
    (out / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    return out


def _run_notes(args, cls, result) -> list[str]:
    """Plain notes about a run that finished but may not mean what it appears to (printed, not errors)."""
    notes = []
    fills = result.fills
    traded = set(fills["symbol"]) if fills is not None and len(fills) and "symbol" in fills else set()
    idle = [s for s in cls.universe if s not in traded]
    if idle and len(cls.universe) > 1:
        notes.append(f"{', '.join(idle)} {'was' if len(idle) == 1 else 'were'} in the universe but the strategy placed no orders in "
                     f"{'it' if len(idle) == 1 else 'them'}.")
    if getattr(cls, "returns", "total") == "excess" and getattr(args, "symbol", None):
        notes.append("This strategy's signal uses excess returns; these prices are total returns, so the numbers are not "
                     "comparable with the paper.")
    return notes


def _print_notes(notes: list[str]) -> None:
    for n in notes:
        print(f"\n  Note: {n}")


def cmd_run(args):
    cls, params, runner, benchmark, bench_symbol = _setup(args)
    result = runner.run(params)
    metrics = compute_metrics(result, args.risk_free, _from(benchmark, result.equity.index[0]))
    out = _save_run(args, result, metrics, bench_symbol, benchmark)
    print(format_summary(result.meta, metrics))
    _print_notes(_run_notes(args, cls, result))
    print(f"\n  Saved to {out}")


def cmd_optimize(args):
    from backtester.analysis.optimize import grid_search
    cls, _, runner, _, _ = _setup(args)
    res = grid_search(runner, ledger=resolve_strategy(args.strategy).with_suffix(".trials.jsonl"))
    table = res["table"].sort_values("sharpe", ascending=False)
    print(f"{cls.__name__}: {len(table)} configurations\n")
    print(table.to_string(index=False, float_format=lambda x: f"{x:.3f}"))
    print("\nThe best row is the best in hindsight. Use `bt validate` to see whether it holds up.")


def cmd_check(args):
    from backtester.analysis import checks
    cls, params, runner, _, _ = _setup(args)
    look = checks.lookahead_test(runner, {**cls.params, **params})
    print("Look-ahead test: " + ("passed" if look["passed"] else "FAILED"))
    for c in look["cuts"]:
        print(f"  data cut at {c['cutoff'][:10]}: {c['orders_checked']} orders, "
              f"{'identical' if c['identical'] else 'DIFFERENT'}")
    if look["problem"]:
        print(f"  first difference: {look['problem']}")
    for s, d in checks.data_quality(runner.data, cls.interval).items():
        print(f"Data {s}: {d['bars']} bars, {d['start'][:10]} to {d['end'][:10]}, "
              f"longest gap {d['longest_gap_days']} days" + "".join(f"\n  issue: {i}" for i in d["issues"]))
    if not look["passed"]:
        raise SystemExit(1)


def format_validation(v: dict) -> str:
    lines = []
    wf = v.get("walkforward")
    if wf:
        lines += [f"  Walk-forward ({wf['mode']}, {len(wf['windows'])} windows of {wf['oos_days']} days, "
                  f"{wf['is_days']} in-sample)",
                  f"    out-of-sample: {_pct(wf['oos_annual_return'])} a year, Sharpe {_num(wf['oos_sharpe'])}; "
                  f"in-sample average: {_pct(wf['is_annual_return_mean'])}, Sharpe {_num(wf['is_sharpe_mean'])}",
                  f"    efficiency {_num(wf['wfe_return'])} (return), {_num(wf['wfe_sharpe'])} (Sharpe); "
                  f"{_pct(wf['windows_profitable'])} of windows profitable"]
    io = v.get("in_out_of_sample")
    if io:
        lines.append(f"  In/out-of-sample split at {io['split_date']}: Sharpe {_num(io['is_sharpe'])} "
                     f"-> {_num(io['oos_sharpe'])} with {io['params']}")
    s = v.get("sensitivity")
    if s:
        lines.append(f"  Sensitivity: best {s['best_params']} (Sharpe {_num(s['best'])}), neighbours at "
                     f"{_pct(s['plateau_ratio'])} of best, {_pct(s['share_of_grid_positive'])} of grid positive")
    mc = v.get("montecarlo")
    if mc:
        b = mc["bootstrap"]
        lines += [f"  Monte Carlo ({b['paths']} resampled histories, blocks of ~{b['mean_block_days']:.0f} days)",
                  f"    total return 5th/50th/95th percentile: {_pct(b['total_return']['p5'])} / "
                  f"{_pct(b['total_return']['p50'])} / {_pct(b['total_return']['p95'])}",
                  f"    max drawdown median {_pct(b['max_drawdown']['p50'])}, 1-in-20 {_pct(b['max_drawdown']['p95'])} "
                  f"(backtest {_pct(mc['backtest_max_drawdown'])}); chance of loss {_pct(b['probability_of_loss'])}"]
        if "reshuffle" in mc:
            lines.append(f"    reshuffled trade order: 1-in-20 drawdown {_pct(mc['reshuffle']['max_drawdown']['p95'])}; "
                         f"skipping 10% of trades: 5th percentile return {_pct(mc['skip']['total_return']['p5'])}")
    sy = v.get("synthetic")
    if sy:
        lines.append(f"  Synthetic price histories ({sy['paths']} re-runs): total return 5th/50th/95th "
                     f"{_pct(sy['total_return']['p5'])} / {_pct(sy['total_return']['p50'])} / "
                     f"{_pct(sy['total_return']['p95'])}; chance of loss {_pct(sy['probability_of_loss'])}")
    k = v.get("kelly")
    if k and k.get("edge"):
        lines.append(f"  Kelly: growth-optimal size {_num(k['point_estimate'])}x the backtested size "
                     f"(resampled range {_num(k['bootstrap']['p5'])}x to {_num(k['bootstrap']['p95'])}x); "
                     f"suggested {_num(k['recommended'])}x"
                     + (" (limited by the leverage cap)" if k.get("leverage_cap_multiple") is not None
                        and k["recommended"] >= k["leverage_cap_multiple"] - 1e-9 else ""))
    o = v.get("overfitting")
    if o:
        lines.append(f"  Probability true Sharpe > 0: {_pct(o['probabilistic_sharpe'])}")
        if "deflated_sharpe_effective_trials" in o:
            d, raw = o["deflated_sharpe_effective_trials"], o["deflated_sharpe_raw_trials"]
            lines.append(f"    after {raw['n_trials']:.0f} variants tried (~{d['n_trials']:.1f} independent): "
                         f"{_pct(d['probability'])} (raw count: {_pct(raw['probability'])})")
        if "haircut_sharpe" in o:
            h = o["haircut_sharpe"]
            adj = h["by_method"]
            lines.append(f"    haircut Sharpe over {h['trials']} configurations: {h['sharpe_annual']:.2f} raw, "
                         f"{adj['bonferroni']['adjusted_sharpe_annual']:.2f} after Bonferroni, "
                         f"{adj['holm']['adjusted_sharpe_annual']:.2f} after Holm, "
                         f"{adj['bhy']['adjusted_sharpe_annual']:.2f} after BHY")
        if "min_backtest_length" in o:
            mb = o["min_backtest_length"]
            need = f"{mb['min_years']:.1f} years needed" if mb["min_years"] is not None else "no minimum (no positive Sharpe)"
            lines.append(f"    history: {mb['years']:.1f} years, {need} to rule out luck across "
                         f"~{mb['independent_trials']:.0f} independent variants (luck alone reaches Sharpe "
                         f"{mb['luck_sharpe_annual']:.2f}); {mb['trades']} trades over {mb['sessions']} sessions")
            lines.append(f"    best of {mb['luck_search']['n_trials']} no-skill variants matches this Sharpe in "
                         f"{_pct(mb['luck_search']['p_value'])} of simulations")
        if "pbo" in o:
            lines.append(f"    probability of backtest overfitting: {_pct(o['pbo']['pbo'])}")
        if "spa" in o:
            lines.append(f"    best of grid versus holding cash, allowing for selection: p = {_num(o['spa']['p_value'])}")
        if "p_value" in o["permutation"]:
            lines.append(f"    timing permutation p = {_num(o['permutation']['p_value'])}"
                         + (f"; random-entry p = {_num(o['random_entry']['p_value'])}" if "p_value" in o["random_entry"] else ""))
    rg = v.get("regimes")
    if rg:
        parts = [f"{r['regime']} {_pct(r['total_return'])} total ({_pct(r['share_of_time'])} of time)"
                 for r in rg["trend"] if r["regime"] != "unknown"]
        lines.append("  Regimes (benchmark trend): " + "; ".join(parts))
    cs = v.get("costs")
    if cs:
        lv = "; ".join(f"{row['cost_multiplier']:g}x {_pct(row['total_return'])}" for row in cs["levels"])
        lines.append(f"  Cost stress, total return: {lv}; fills delayed one bar {_pct(cs['delayed_fill']['total_return'])}")
        if cs.get("break_even_multiplier"):
            lines.append(f"    break-even at about {_num(cs['break_even_multiplier'], 1)}x assumed costs "
                         f"({_num(cs['break_even_cost_bps_per_fill'], 1)} basis points per fill)")
    op = v.get("option_pricing")
    if op:
        lines.append("  Option-pricing sensitivity, total return: "
                     + "; ".join(f"{c['case']} {_pct(c['total_return'])}" for c in op["cases"]))
    lines.append("")
    if v["flags"]:
        lines.append("  Flags")
        lines += [f"    [{f['severity']}] {f['message']}" for f in v["flags"]]
    else:
        lines.append("  No flags raised.")
    return "\n".join(lines)


def cmd_validate(args):
    from backtester.analysis.findings import CHEAP_TESTS, to_jsonable, validate
    cls, params, runner, benchmark, bench_symbol = _setup(args)
    tests = args.tests.split(",") if args.tests else list(CHEAP_TESTS)
    if args.synthetic and "synthetic" not in tests:
        tests.append("synthetic")
    result = runner.run({**cls.params, **params})
    cache = Cache(args.cache)
    regime_close = None
    if cache.has(bench_symbol, "1d"):
        d = cache.load(bench_symbol, "1d", end=args.end)
        regime_close = d["close"] * d["adj_factor"]
    elif benchmark is not None:
        regime_close = benchmark
    v = validate(runner, params, tests, benchmark_close=_from(benchmark, result.equity.index[0]),
                 regime_close=regime_close,
                 ledger=resolve_strategy(args.strategy).with_suffix(".trials.jsonl"), n_paths=args.paths,
                 synthetic_paths=args.synthetic or 200, seed=args.seed, risk_free_rate=args.risk_free,
                 wf_mode=args.walk_forward)
    out = _save_run(args, result, v["metrics"], bench_symbol, benchmark)
    saved = to_jsonable(v)
    (out / "validation.json").write_text(json.dumps(saved, indent=2, default=str), encoding="utf-8")
    from backtester.explain import explain
    (out / "explanation.md").write_text(explain(saved, result.meta), encoding="utf-8")
    print(format_summary(result.meta, v["metrics"]))
    _print_notes(_run_notes(args, cls, result))
    print()
    print(format_validation(v))
    print(f"\n  Saved to {out} (explanation.md written; add narrative.md for a fuller write-up)")


def cmd_explain(args):
    from backtester.explain import explain
    d = Path(args.run)
    v = json.loads((d / "validation.json").read_text(encoding="utf-8"))
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    text = explain(v, meta)
    (d / "explanation.md").write_text(text, encoding="utf-8")
    print(text)


def cmd_paper(args):
    from backtester.research import Library
    from backtester.research.requests import Requests
    lib, reqs = Library(args.library), Requests(args.library)
    if args.action == "add":
        if args.request:
            try:
                reqs.get(args.request)
            except KeyError:
                raise SystemExit(f"error: there is no search request {args.request}. List pending ones with: bt paper requests")
        if not args.title:
            raise SystemExit("error: --title is required")
        pid = lib.add(args.title, authors=args.authors, year=args.year, venue=args.venue, url=args.url,
                      consensus_id=args.consensus_id, finding=args.finding, claims=args.claim or None,
                      full_text=args.full_text)
        if args.request:
            reqs.attach_paper(args.request, pid)
        print(f"saved {pid}")
    elif args.action == "requests":
        pending = reqs.pending()
        for r in pending:
            print(f"{r['id']}  {r['query']}" + (f"  (guidance: {r['notes']})" if r["notes"] else ""))
        if not pending:
            print("No pending search requests.")
    elif args.action == "request-done":
        try:
            r = reqs.complete(args.id, args.summary)
        except KeyError:
            raise SystemExit(f"error: there is no search request {args.id}")
        print(f"request {r['id']} done with {len(r['papers'])} paper(s)")
    elif args.action == "list":
        for p in lib.list():
            print(f"{p['id']:<58}{p['status']:<18}{len(p['runs'])} run(s)  {p['title']}")
    elif args.action == "status":
        lib.set_status(args.id, args.value)
        print(f"{args.id}: {args.value}")
    elif args.action == "link":
        e = lib.link_run(args.id, args.value)
        print(f"linked {e['run']} ({e['strategy']}, {e['period']})")
    elif args.action == "compare":
        print(lib.compare(args.id))


def cmd_serve(args):
    import socket
    import threading
    import time
    import webbrowser

    import uvicorn

    from backtester.web.app import create_app
    url = f"http://{args.host}:{args.port}"
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        if probe.connect_ex((args.host, args.port)) == 0:
            if args.open:
                webbrowser.open(url)
            raise SystemExit(f"Something is already running at {url}. If that is the dashboard, just open that address "
                             f"(it is opening now if you used --open). To start a second one, use --port with another number.")
    print(f"Dashboard at {url}  (this computer only; press Ctrl+C to stop)")

    def open_when_ready():
        for _ in range(50):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                if s.connect_ex((args.host, args.port)) == 0:
                    webbrowser.open(url)
                    return
            time.sleep(0.2)
    if args.open:
        threading.Thread(target=open_when_ready, daemon=True).start()
    uvicorn.run(create_app(args.root), host=args.host, port=args.port, log_level="warning")


def cmd_compare_ibkr(args):
    import numpy as np
    cache = Cache(args.cache)
    ib, interval = parse_ibkr_history(Path(args.file))
    ref = cache.load(args.symbol, interval).reindex(ib.index)
    matched = ref["close"].notna()
    if not matched.any():
        raise SystemExit("no overlapping bars between the IBKR sample and the cache")
    diff = (ib.loc[matched, ["open", "high", "low", "close"]] / ref.loc[matched, ["open", "high", "low", "close"]] - 1).abs()
    report = {"bars_compared": int(matched.sum()), "bars_in_sample": int(len(ib)),
              "start": ib.index[0].isoformat(), "end": ib.index[-1].isoformat(),
              "max_relative_difference": {k: float(v) for k, v in diff.max().items()},
              "volume_ratio_ibkr_to_cache": float(np.nanmedian(ib.loc[matched, "volume"] / ref.loc[matched, "volume"]))}
    meta_path = cache._path(args.symbol, interval).with_suffix(".json")
    meta = cache.meta(args.symbol, interval)
    meta["ibkr_check"] = report
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"{args.symbol.upper()} {interval}: {report['bars_compared']} of {report['bars_in_sample']} bars compared "
          f"against {meta.get('source', '?')}")
    for k, val in report["max_relative_difference"].items():
        print(f"  largest {k} difference: {val * 100:.4f}%")
    print(f"  IBKR volume is {report['volume_ratio_ibkr_to_cache']:.0%} of the cached volume (median)")


def _now():
    import pandas as pd
    return pd.Timestamp.now("UTC")


def _describe_test(test: dict) -> str:
    s = test["status"]
    return f"{test['id']}: {s['state']} ({s['reason']})"


def cmd_forward(args):
    from backtester.forward import replay, store
    root = paths.ROOT
    if args.action == "start":
        run = Path(args.run)
        if not run.is_dir():
            run = Path(root) / "runs" / args.run
        test_id = store.start(root, run, min_days=args.days, now=_now(), cache_dir=Path(args.cache))
        test = store.load(root, test_id)
        rules = test["registration"]["rules"]
        print(f"Forward test started: {test_id}")
        print(f"  Review after {rules['min_days']} trading days and {rules['min_trades']} closed trades.")
        print(f"  Stops if the account falls {rules['max_fall']:.1%}. Return floor at review: {rules['return_floor']:.1%}.")
        _print_notes(test["registration"]["warnings"])
    elif args.action == "list":
        tests = store.list_tests(root)
        print("\n".join(_describe_test(t) for t in tests) if tests else "No forward tests yet.")
    elif args.action == "stop":
        store.stop(root, args.id, _now())
        print(_describe_test(store.load(root, args.id)))
    else:
        if not args.id and not args.all:
            raise CodedError("Name a forward test, or use --all.", "BT-FWD-004")
        ids = [args.id] if args.id else [t["id"] for t in store.list_tests(root) if t["status"]["state"] != "Stopped"]
        failed = False
        for test_id in ids:
            try:
                out = replay.check(root, test_id, now=_now())
                print(f"{test_id}: {out['added']} new, {out['revised']} revised. "
                      f"{out['status']['state']} ({out['status']['reason']})")
            except CodedError as e:                      # one bad download must not stop the other tests
                failed = True
                print(f"{test_id}: FAILED [{e.code}] {e}", file=sys.stderr)
            except Exception as e:                       # e.g. the strategy's own code raising on new data
                failed = True
                print(f"{test_id}: FAILED {type(e).__name__}: {e}", file=sys.stderr)
        if failed:
            raise SystemExit(1)
        if not ids:
            print("No running forward tests.")


def _account(label: str, a: dict) -> str:
    return f"    {label:<11} Sharpe {a['sharpe']:.2f}, return {_pct(a['total_return'])}, worst fall {_pct(a['worst_fall'])}"


def _print_comparison(name: str, r: dict) -> None:
    print(f"  {name}: Sharpe gain {r['gain']:+.2f}, skipped {r['skipped']} trades ({r['skipped_winners']} of them winners)")
    print(_account("every trade", r["unfiltered"]))
    print(_account("filtered", r["filtered"]))


def cmd_filter(args):
    from backtester.meta import run
    common = {"root": paths.ROOT, "now": _now(), "cache_dir": Path(args.cache), "params": _parse_params(args.param),
              "symbols": _symbol_list(args.symbol)}
    if args.action == "train":
        out = run.train(args.strategy, margin=args.margin, **common)
        print(f"Frozen on {out['frozen_at'][:10]}. {out['episodes']} closed trades before that date.")
        if out["correlation"]:
            c = out["correlation"]
            print(f"  Correlation: {len(c['symbols'])} symbols behave like {c['effective_symbols']:.1f} independent ones "
                  f"(roughly {out['scaled_episodes']} independent trades).")
            for a, b, value in c["pairs"]:
                print(f"    {a} and {b} move together: {value:+.2f}")
        print("Tested on later trades the model had not seen (this is for choosing, not the final test):")
        for name, result in out["models"].items():
            _print_comparison(name, result)
        verdict = "meets" if out["passed"] else "does not meet"
        print(f"  Best: {out['best']}, which {verdict} the pass margin of {out['margin']:+.2f} set at the first run.")
        print(f"  Training runs so far: {out['trials']}. The more you try, the less a good number means.")
        _print_notes(out["warnings"])
    else:
        out = run.final(args.strategy, **common)
        print(f"Final test on {out['episodes']} trades since {out['frozen_at'][:10]}: "
              f"{'PASSED' if out['passed'] else 'NOT PASSED'} (margin {out['margin']:+.2f}).")
        _print_comparison(out["model"], out)
        _print_notes([n for n in (out["note"], "So few trades are weak evidence either way.") if n])


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):      # a redirected or legacy console (Windows) must not fail on letters like the fi ligature
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser(prog="bt", description="Strategy backtester")
    p.add_argument("--cache", default=paths.CACHE, help="bar cache folder (default: the project folder's data/cache)")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("data", help="list cached bars").set_defaults(func=cmd_data)

    s = sub.add_parser("ingest-ibkr", help="load Interactive Brokers price-history JSON files")
    s.add_argument("symbol")
    s.add_argument("files", nargs="+")
    s.add_argument("--adjusted", default="unknown")
    s.set_defaults(func=cmd_ingest_ibkr)

    s = sub.add_parser("fetch-yahoo", help="download bars from Yahoo Finance")
    s.add_argument("symbol")
    s.add_argument("--interval", default="1d")
    s.add_argument("--start")
    s.add_argument("--end")
    s.set_defaults(func=cmd_fetch_yahoo)

    s = sub.add_parser("fetch-rates", help="download the Treasury bill yield used for cash and margin interest")
    s.add_argument("--start", default="1990-01-01")
    s.set_defaults(func=cmd_fetch_rates)

    s = sub.add_parser("calibrate-options", help="fit the volatility surface to a snapshot of option quotes")
    s.add_argument("file")
    s.add_argument("--config", default=paths.SURFACE)
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(func=cmd_calibrate_options)

    s = sub.add_parser("import-csv", help="load bars from a CSV file")
    s.add_argument("symbol")
    s.add_argument("interval")
    s.add_argument("file")
    s.add_argument("--source", default="csv")
    s.add_argument("--adjusted", default="unknown")
    s.add_argument("--utc-offset", type=float, default=0.0,
                   help="the file's clock relative to UTC in hours (a broker on UTC+3 writes 12:35 for 09:35 UTC: pass 3)")
    s.set_defaults(func=cmd_import_csv)

    def run_options(s):
        s.add_argument("strategy", help="path to a strategy .py file")
        s.add_argument("--start")
        s.add_argument("--end")
        s.add_argument("--cash", type=float, default=100_000)
        s.add_argument("--param", action="append", metavar="NAME=VALUE")
        s.add_argument("--costs", default=paths.COSTS)
        s.add_argument("--cost-multiplier", type=float, default=1.0)
        s.add_argument("--fill", choices=["next_open", "close"], default="next_open")
        s.add_argument("--max-leverage", type=float, default=1.0)
        s.add_argument("--participation-cap", type=float, default=None, metavar="SHARE",
                       help="limit each fill to this share of the previous bar's volume, e.g. 0.05 (default: no cap)")
        s.add_argument("--no-short", action="store_true")
        s.add_argument("--no-cash-interest", action="store_true")
        s.add_argument("--raw-prices", action="store_true", help="ignore dividend adjustment")
        s.add_argument("--symbol", action="append", metavar="SYMBOL",
                       help="trade these symbols instead of the strategy's own list (repeat, or comma-separate)")
        s.add_argument("--benchmark", help="symbol for buy-and-hold comparison (default: first in universe)")
        s.add_argument("--risk-free", type=float, default=0.0, help="annual risk-free rate, e.g. 0.04")
        s.add_argument("--backend", default="native")
        s.add_argument("--out", default=paths.RUNS)

    fwd = sub.add_parser("forward", help="forward test a frozen strategy on new prices (no broker)")
    actions = fwd.add_subparsers(dest="action", required=True)
    a = actions.add_parser("start", help="start a forward test from a saved, validated run")
    a.add_argument("run", help="run folder, or its name under runs/")
    a.add_argument("--days", type=int, default=63, help="trading days before review (default 63)")
    a = actions.add_parser("check", help="download new prices and log what the strategy decided")
    a.add_argument("id", nargs="?")
    a.add_argument("--all", action="store_true")
    actions.add_parser("list", help="list forward tests")
    actions.add_parser("stop", help="stop a forward test").add_argument("id")
    fwd.set_defaults(func=cmd_forward)

    flt = sub.add_parser("filter", help="train a model that skips some of a frozen strategy's trades (research only)")
    actions = flt.add_subparsers(dest="action", required=True)
    for action, text in (("train", "compare models on history before the freeze date"),
                         ("final", "test once on trades after the freeze date")):
        a = actions.add_parser(action, help=text)
        a.add_argument("strategy", help="path to a strategy .py file")
        a.add_argument("--symbol", action="append", metavar="SYMBOL", help="pool these symbols, one at a time")
        a.add_argument("--param", action="append", metavar="NAME=VALUE")
        if action == "train":
            a.add_argument("--margin", type=float, help="Sharpe gain needed to pass (first run only, default 0.2)")
    flt.set_defaults(func=cmd_filter)

    s = sub.add_parser("run", help="run a backtest")
    run_options(s)
    s.set_defaults(func=cmd_run)

    s = sub.add_parser("check", help="look-ahead and data checks")
    run_options(s)
    s.set_defaults(func=cmd_check)

    s = sub.add_parser("optimize", help="try every combination in the strategy's parameter grid")
    run_options(s)
    s.set_defaults(func=cmd_optimize)

    s = sub.add_parser("validate", help="run a backtest plus the robustness tests")
    run_options(s)
    s.add_argument("--tests", help="comma-separated: checks,optimize,walkforward,sensitivity,"
                                   "montecarlo,kelly,overfitting,regimes,costs,synthetic")
    s.add_argument("--paths", type=int, default=5000, help="Monte Carlo paths")
    s.add_argument("--synthetic", type=int, default=0, metavar="N",
                   help="also re-run on N synthetic price histories (slow)")
    s.add_argument("--walk-forward", choices=["rolling", "anchored"], default="rolling")
    s.add_argument("--seed", type=int, default=0)
    s.set_defaults(func=cmd_validate)

    s = sub.add_parser("explain", help="write explanation.md for a saved validated run")
    s.add_argument("run", help="run folder under runs/")
    s.set_defaults(func=cmd_explain)

    s = sub.add_parser("paper", help="research-paper library: add, list, status, link, compare, requests, request-done")
    s.add_argument("action", choices=["add", "list", "status", "link", "compare", "requests", "request-done"])
    s.add_argument("id", nargs="?", help="paper id (status, link, compare)")
    s.add_argument("value", nargs="?", help="status name (status) or run folder (link)")
    s.add_argument("--library", default=paths.LIBRARY)
    s.add_argument("--title")
    s.add_argument("--authors", default="")
    s.add_argument("--year", type=int)
    s.add_argument("--venue", default="")
    s.add_argument("--url", default="")
    s.add_argument("--consensus-id", default="")
    s.add_argument("--finding", default="")
    s.add_argument("--claim", action="append", help="a result the paper reports, as the paper states it")
    s.add_argument("--full-text", action="store_true", help="claims were read from the full text, not the abstract")
    s.add_argument("--request", help="search request id (from the dashboard) this paper answers (add)")
    s.add_argument("--summary", default="", help="what the search found, one or two sentences (request-done)")
    s.set_defaults(func=cmd_paper)

    s = sub.add_parser("doctor", help="check the installation, folders and internet connection")
    s.set_defaults(func=cmd_doctor)

    s = sub.add_parser("serve", help="start the local dashboard")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--open", action="store_true", help="open the dashboard in the browser once it is ready")
    s.add_argument("--root", default=paths.in_root("."), help="project folder holding runs/, data/ and research/")
    s.set_defaults(func=cmd_serve)

    s = sub.add_parser("compare-ibkr", help="compare an IBKR price-history sample with cached bars")
    s.add_argument("symbol")
    s.add_argument("file")
    s.set_defaults(func=cmd_compare_ibkr)

    args = p.parse_args(argv)
    from backtester import outcome
    try:
        args.func(args)
    except SystemExit as e:
        if isinstance(e.code, str):                       # raise SystemExit("error: ...") is a settings problem
            outcome.emit(outcome.failure("input_error", e.code.removeprefix("error: "),
                                         "Change the setting named above and run again."))
        raise
    except KeyboardInterrupt:
        raise
    except Exception as e:
        from backtester.errors import CodedError
        if not isinstance(e, CodedError):                # expected errors have a plain message; others keep the traceback
            traceback.print_exc()                        # kept in the job log under "technical details"
        outcome.emit(outcome.from_exception(e, getattr(args, "strategy", None)))


if __name__ == "__main__":
    sys.exit(main())
