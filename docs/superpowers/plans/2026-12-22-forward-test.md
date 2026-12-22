# Forward Test Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans.

**Goal:** Freeze a validated strategy and record what it decides on new prices.

**Architecture:** `backtester/forward/` holds pure rules, a file store and one `check` that replays with the existing
`Runner`. The command line and dashboard call it.

**Tech Stack:** pandas, the native engine, argparse, FastAPI and Jinja2.

**Spec:** docs/superpowers/specs/2026-12-22-forward-test-design.md

## Global Constraints
- Tests first with known answers; `pytest` passes before each commit. No network in tests.
- No look-ahead: the strategy sees data only through `ctx`; only completed bars reach the engine.
- `registration.json` is written once; `log.jsonl` is only appended to.
- No new dependency. Errors carry a code `BT-FWD-00n` listed in docs/error-codes.md.

## Review Focus
- A check run during market hours must not use today's unfinished bar.
- Two checks in a row add nothing the second time.
- A check after a week away adds one entry per missed bar, none of them "on time" except possibly the last.
- A download failure leaves the log untouched and says why.
- A dividend that rescales adjusted history must not read as a changed decision.

### Task 1: Rules
**Files:** Create `backtester/forward/__init__.py`, `rules.py`; `tests/test_forward_rules.py`.
**Produces:**
`completed(bars: DataFrame, interval: str, now: Timestamp) -> DataFrame`;
`on_time(bar: Timestamp, interval: str, recorded_at: Timestamp) -> bool`;
`default_rules(daily_returns: Series, trades: int, mc_worst_fall: float, min_days: int = 63, seed: int = 0) -> dict`
with keys `min_days, min_trades, max_fall, return_floor`;
`status(entries: list[dict], rules: dict, stopped: str | None) -> dict` with `state, reason, days, trades, total_return`.
- [ ] Tests: 15:59 excludes today and 16:01 includes it; Friday bar on time Monday 09:29, late 09:31; 63 flat days give
  floor 0.0; 38 trades in 40 days give min_trades 60 for 63; short backtest raises; a fall past max_fall is Stopped.

### Task 2: Register and check
**Files:** Create `backtester/forward/store.py`, `replay.py`; `tests/test_forward.py`; modify `.gitignore`.
**Consumes:** Task 1, `Runner(cls, config, data=..., rates=...)`, `verdict_state`, `load_strategy_class`.
**Produces:**
`start(root: Path, run_dir: Path, *, min_days: int = 63, now: Timestamp) -> str`;
`check(root: Path, test_id: str, *, now: Timestamp, update: Callable[[Cache], None]) -> dict` returning
`{added: int, revised: int, status: dict}`; `load(root, test_id) -> {registration, entries}`; `list_tests(root)`;
`stop(root, test_id, now)`.
Replay from the registration time; weights come from cumulative fills times that bar's close over equity.
- [ ] Tests: Failed, unvalidated and option runs refused; one test per review-focus line; edited strategy file stops
  the test; entries match a plain backtest of the same days.

### Task 3: Command line
**Files:** Modify `backtester/cli.py`, `docs/error-codes.md`, `docs/user-manual.md`; `tests/test_forward_cli.py`.
- [ ] `bt forward start|check|list|stop`, with `update_all`'s downloader injected for tests; manual has the Task
  Scheduler and cron lines.

### Task 4: Dashboard
**Files:** Create `templates/forward.html`, `forward_test.html`; modify `web/app.py`, `web/routes.py`,
`templates/base.html`, `templates/run.html`, `static/app.js`; `tests/test_web_forward.py`.
- [ ] Nav item; "Start forward test" only on eligible results; list, detail (rules, status, forward against backtest
  chart in series 1 and 2, log with late and revised marks), "Check now", "Stop". Look at each page in a browser.
