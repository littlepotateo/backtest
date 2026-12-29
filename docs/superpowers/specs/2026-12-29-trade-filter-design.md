# Trade filter: a model that decides take or skip

Design approved in conversation by the account holder on 2026-12-29, with the final test on data newer than the strategy
(changed the same day from a locked-away last 20%, which the strategy itself may have seen).
This document is for review before building.

## Intent
A frozen strategy still chooses when and which way. A small model learns, from the strategy's own past trades, which
entries to skip. Research only: no broker, no orders.

## Definitions
- **Example (episode):** one position from flat to flat, or to a reversal, in one symbol. An episode still open at the
  end of the data is dropped.
- **Label:** 1 if the episode's closed trades sum to a profit after costs, else 0. Size of profit is ignored.
- **Inputs,** from bars up to and including the decision bar: side; 1-bar and 20-bar return; 20-bar volatility;
  distance from the 50-bar average in standard deviations; volume over its 20-bar average; weekday; share of the session
  elapsed (intraday only). An entry without enough history for them is always taken.

## How the filtered account is run
The strategy is run once unfiltered. The filtered run replays its intended position weights, holding zero for skipped
episodes, through the same engine and costs. The strategy therefore never sees that a trade was skipped, so it cannot
simply re-enter on the next bar. Taking every trade must reproduce the unfiltered run exactly.

## Freeze date and data split
- The first `bt filter train` **freezes** the strategy: the date, the file's SHA-256, parameters, bar size and symbols.
  If a forward test with the same file and parameters was registered earlier, its date is used instead.
- Training and model choice use only episodes that closed **before** the freeze date.
- Those are tested forward in 5 folds: train on episodes that closed before the test fold's first entry, predict the
  fold. An entry is taken when the predicted probability is at least the training win rate.
- The **final test** uses only entries decided **after** the freeze date, so on data that did not exist when the
  strategy and the filter's training data were fixed. The account starts flat at the freeze date.
- Editing the strategy file or its parameters is a new strategy with a new, later freeze date.

## Correlation indicator
Shown by `bt filter train` whenever there are two or more symbols, and saved with the run:
- the correlation of daily returns between every pair, from dates before the freeze date only;
- pairs at **0.7** or more (either sign) marked as correlated;
- an **effective number of symbols**, N² divided by the sum of all squared correlations (1 when all move together,
  N when none do), and the pooled episode count scaled by that share.

It informs only: the floor of 200 still counts actual episodes. The scaled count is a rough guide.

## Rules
- Fewer than **200** development episodes: refuse. A floor chosen here, not proof that 200 is enough.
- **Models:** logistic regression and a random forest, with fixed settings written in the code.
- **Pass margin,** fixed at the first training of a strategy and never edited: filtered minus unfiltered Sharpe over the
  tested folds of at least **0.2** (`--margin` sets another on the first run only).
- **Every training run is logged** and the count is shown.
- **Final test:** refused until **30** episodes have been decided after the freeze date (a thin sample, chosen here);
  it says how many there are so far. Then it runs once per frozen strategy, records the answer, and refuses a second
  request, including after the filter's inputs or models change.
- Several symbols (`--symbol`, repeated) are run one at a time, their episodes pooled, and the accounts averaged with
  equal weight.

## Where
`backtester/meta/`; records in `filters/<key>/` (git-ignored; one per strategy, bar size, symbol set and file hash): `registration.json`, `trials.jsonl`, `final.json`.
Commands: `bt filter train <strategy.py>`, `bt filter final <strategy.py>`. scikit-learn moves to an optional extra
named `model`.

## Non-goals
Position sizing, a dashboard page, option strategies, using a filter in the forward test, automatic retraining.

## Limits to report
- A strategy that trades a few times a month needs about a year before the final test can run.
- Deleting `filters/` moves the freeze date to today (or to a matching forward test's date) and loses the record of
  earlier attempts. With a forward test, that would allow the final test again.
- Thirty trades cannot show a 0.2 Sharpe difference reliably. The final answer is weak evidence, and says so.
- Strategies whose decisions depend on their own account value are only approximated by the replay.
- Pooled symbols move together, so 200 pooled episodes carry less information than 200 independent ones.
- The command warns, and does not refuse, when the strategy has no validated result that passed.
