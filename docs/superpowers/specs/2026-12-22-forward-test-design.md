# Forward test: daily replay

Approach approved by the account holder on 2026-12-22. This document is for review before building.

## Intent
A stage between a good backtest and broker paper trading. The strategy is frozen, then judged on prices that did not
exist when it was built. No broker, no money, no orders sent anywhere.

## Approaches
1. **Daily replay (chosen):** each check re-runs the frozen strategy from its start date on fresh data, through the
   same engine as the backtest, and appends what is new to a log.
2. Live process keeping its own positions: a second engine that can drift from the backtest.
3. Manual re-runs: no record of when a signal appeared.

## Rules
- **Entry:** from a saved, validated run whose verdict is not Failed. Option strategies are refused in this version
  (their prices are modelled, so a forward record would not be evidence).
- **Frozen:** strategy file (by SHA-256), parameters, universe, bar size and run settings, costs included. A changed
  file stops the test ("code changed"). A changed engine version is recorded and shown, and does not stop it.
- **Pass and stop rules**, fixed at registration and never edited:

  | Rule | Default |
  |---|---|
  | Minimum trading days | 63 (about three months) |
  | Minimum closed trades | the backtest's trade rate over those days, at least 1 |
  | Largest fall before it stops | the backtest's Monte Carlo 1-in-20 worst fall |
  | Return floor at review | 5th percentile of block-resampled backtest returns over the minimum days |

  A backtest shorter than the minimum days is refused; choose fewer days. Fewer than 10 expected trades is warned
  about at registration: the test will say little.
- **Only completed bars.** A daily bar counts after 16:00 New York on its date; an intraday bar after its interval ends.
- **On time.** A daily entry is on time if it was recorded before 09:30 New York on the next weekday. There is no
  holiday calendar, so this can only call an on-time record late, never the reverse. Every other entry is
  "recorded late". Intraday entries are always "after the day".
- **The log is append-only:** one entry per completed bar with the orders decided on it, position weights and account
  value. If a later replay disagrees with a logged entry (revised prices, dividend adjustment) by order direction or
  by more than 2 points of position weight, a "revised" entry is added; the original stays.
- **Status:** Waiting (no completed bar yet), Running, Ready for review (days and trades met; within or below range),
  Stopped (largest fall, code changed, or by hand). Nothing is promoted automatically.

## Where
- `forward/<id>/` in the project folder, git-ignored: `registration.json` and `log.jsonl`. It exists only on the
  computer that runs it; back it up if the record matters.
- Commands: `bt forward start <run folder>`, `bt forward check [--all]`, `bt forward list`, `bt forward stop <id>`.
- Dashboard: a "Forward test" page (list and detail, forward against backtest), "Start forward test" on a result,
  "Check now".
- Scheduling: the manual gives the Task Scheduler and cron lines. Nothing is installed automatically.

## Non-goals
Broker connection, order sending, live prices, a holiday calendar, the holdout vault (parked).

## Limits to report
- Intraday strategies are tested on unseen prices, not on whether they could have traded in time.
- Yahoo keeps about 59 days of 5 to 30 minute bars, so those need a check at least every eight weeks.
- A few months cannot show that an edge is real.
