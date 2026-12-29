# Trade Filter Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans.

**Goal:** `bt filter train|final`, a take-or-skip model on a frozen strategy's trades.

**Architecture:** `backtester/meta/` builds episodes from a `RunResult`, fits in time order, and replays weights
through the existing engine. Records are plain files.

**Tech Stack:** pandas, the native engine, scikit-learn (optional extra `model`).

**Spec:** docs/superpowers/specs/2026-12-29-trade-filter-design.md

## Global Constraints
- Tests first with known answers; `pytest` passes before each commit; no network in tests.
- No look-ahead: an input uses nothing after its decision bar.
- Training ends at the freeze date, final test needs 30 newer episodes, 5 folds, floor 200 episodes, margin 0.2, fixed random seed 0.
- Errors are `BT-FLT-00n`, listed in docs/error-codes.md.

## Review Focus
- A reversal (long straight to short) is two episodes.
- An input computed on truncated data equals the same input computed on the full data.
- A fold whose training labels are all one class takes every trade and says so.
- A failed or interrupted final test does not use up the one attempt; a completed one does.
- Changing data after the freeze date changes nothing that `train` prints.

### Task 1: Episodes and inputs
**Files:** Create `backtester/meta/__init__.py`, `examples.py`; `tests/test_meta_examples.py`.
**Produces:** `episodes(result: RunResult, data: dict) -> DataFrame` (`symbol, side, decided, entry, exit, pnl, label`);
`features(bars: DataFrame, decided: Timestamp, side: int, interval: str) -> dict | None`.
- [ ] Hand-made fills give known episodes, labels and a reversal; truncation test; short history returns None.

### Task 2: Replay
**Files:** Create `backtester/meta/replay.py`; `tests/test_meta_replay.py`.
**Produces:** `replay(runner: Runner, base: RunResult, skip: set[tuple[str, Timestamp]]) -> RunResult`, `skip`
keyed by (symbol, decided).
- [ ] Skipping nothing reproduces equity and fills exactly; skipping one episode leaves no position during it and no
  later re-entry until the next episode.

### Task 3: Fit and judge
**Files:** Create `backtester/meta/model.py`; modify `pyproject.toml`; `tests/test_meta_model.py`.
**Produces:** `folds(eps: DataFrame, n: int = 5) -> list[tuple[ndarray, ndarray]]`;
`evaluate(eps, model_name: str) -> (skip: set, per_fold: list[dict])`.
- [ ] No training episode closes after its test fold's first entry; on synthetic episodes where one input decides the
  label, skipped episodes are over 90% losers; on random labels the Sharpe gain stays below the margin.

### Task 4: Correlation indicator
**Files:** Create `backtester/meta/correlation.py`; `tests/test_meta_correlation.py`.
**Produces:** `correlation_report(data: dict, before: Timestamp, threshold: float = 0.7) -> dict` with `matrix, pairs,
effective_symbols`.
- [ ] Two identical series give 1 effective symbol and one pair; a mirrored series is a pair; independent series give
  about N and no pair; changing data after `before` changes nothing.

### Task 5: Command line and records
**Files:** Create `backtester/meta/run.py`; modify `backtester/cli.py`, `.gitignore`, `docs/error-codes.md`,
`docs/user-manual.md`; `tests/test_meta_cli.py`.
**Produces:** `train(strategy, symbols, margin, root, now) -> dict`; `final(strategy, symbols, root, now) -> dict`.
- [ ] Refuses under 200 episodes and option strategies; freeze date and margin fixed by the first run (an earlier
  forward test's date wins); trials counted; final refused under 30 newer episodes and on a second request; an edited
  strategy gets a new date; the after-freeze test from the review focus.
