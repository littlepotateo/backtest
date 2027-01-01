# Strategy Backtester: user manual

This manual covers installing the backtester, getting data, running and testing a strategy, using the
dashboard, reading the results and fixing common errors. For the design see `docs/superpowers/specs/`;
for the research methods see `docs/research/`.

> Results are research, not investment advice. Option prices are modelled, not quotes. Costs follow the
> assumptions in `config/costs.toml`.

Commands below use `.venv/bin/` (macOS and Linux). On Windows, use `.venv\Scripts\` instead.

---

## 1. What the program does

You describe a strategy (in plain language, or from a research paper). The program:

1. loads price data (Yahoo Finance, Interactive Brokers exports, or your own CSV) into a local cache;
2. runs your strategy file bar by bar in a simulator that charges costs and cannot see the future;
3. saves the run (equity curve, fills, trades, metrics) under `runs/`;
4. optionally runs robustness tests (`bt validate`) and writes a plain-language `explanation.md`;
5. shows everything in a local dashboard (`bt serve`).

---

## 2. Installing

### Option A: browser only (recommended for most people)

- **Mac:** double-click `Start Backtester.command`.
- **Windows:** double-click `start.bat`.
- **Linux:** run `./start.sh`.

The first start creates `.venv`, installs the packages and opens the dashboard at
<http://127.0.0.1:8000>. Each start first updates the program from GitHub (`scripts/update.sh` or
`scripts/update.bat`). If an update is not possible, it says why and starts the code you already have.
To turn updates off, set `BACKTEST_NO_UPDATE=1`.

### Option B: terminal

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

Requires Python 3.11 or newer. The `bt` command is then available as `.venv/bin/bt`.

### Checking the installation

```bash
.venv/bin/bt doctor
```

`doctor` checks the Python version, folders, packages, cached data and the connection to Yahoo Finance and
OpenAlex. Run it first whenever a download fails.

---

## 3. Getting data

| Command | What it does |
|---|---|
| `bt fetch-yahoo SPY --start 2005-01-01` | Downloads daily bars for a symbol into the cache. `--interval` and `--end` are also available. |
| `bt fetch-rates` | Downloads the 13-week Treasury bill yield used for idle-cash and margin interest. |
| `bt import-csv SYMBOL INTERVAL FILE` | Loads bars from your own CSV. Use `--source` and `--adjusted` to describe the file, and `--utc-offset` for the file's clock (a MetaTrader broker on UTC+3 writes 12:35 for 09:35 UTC: pass 3). |
| `bt ingest-ibkr SYMBOL FILE...` | Loads Interactive Brokers price-history JSON files for a symbol. `--adjusted` sets the adjustment flag. |
| `bt compare-ibkr` | Compares an IBKR sample with the cached bars. |
| `bt data` | Lists the cached data sets. |
| `bt calibrate-options FILE` | Fits the volatility surface to a snapshot of option quotes, for option strategies. |

The cache is `data/cache/` (Parquet files). Downloads are kept there, so you only need to fetch once.

The Data page of the dashboard does the same downloads with buttons.

**Importing your own files.** Tab-separated exports (such as MetaTrader's, with `<DATE> <TIME> <OPEN>` headers), semicolon-separated and comma-separated CSVs all import. Separate date and time columns are joined, and zero real volume falls back to tick volume. The Data tab has a **time zone** field: enter the file's clock as hours from UTC (0 if the times are already UTC). The value is stored with the dataset. If a file is refused, the message lists the headers it found, so a mismatch is easy to see.

---

## 4. Writing a strategy

A strategy is a Python file. The `sma_cross.py` example in `strategies/examples/` is the smallest complete one:

```python
from backtester import Strategy

class SmaCross(Strategy):
    universe = ["SPY"]              # symbols the strategy trades
    interval = "1d"                 # bar size
    params = {"fast": 50, "slow": 200}
    param_grid = {"fast": [20, 50, 100], "slow": [100, 150, 200, 250]}

    @classmethod
    def valid_params(cls, params):
        return params["fast"] < params["slow"]

    def on_bar(self, ctx):
        symbol = self.universe[0]
        closes = ctx.closes(symbol, self.params["slow"])
        if len(closes) < self.params["slow"]:
            return
        ...
```

Key points:

- **`on_bar(ctx)`** runs once per bar. It may only use data through `ctx`; looking at anything later is a
  look-ahead, which `bt check` catches.
- **Reading data:** `ctx.closes(symbol, n)`, `ctx.history(symbol, n)`, `ctx.returns(symbols, n)`,
  `ctx.price(symbol)`, `ctx.now()`.
- **Trading:** `ctx.order(symbol, qty)`, `ctx.order_target(symbol, qty)`,
  `ctx.order_target_percent(symbol, pct)`, `ctx.rebalance({symbol: weight, ...})`.
- **Account:** `ctx.position(symbol)`, `ctx.cash()`, `ctx.equity()`.
- **Intraday:** `ctx.bars_into_session(symbol)`, `ctx.bars_left_in_session(symbol)`, `ctx.session_date(symbol)`. `bars_left_in_session` counts to the session close, 16:00 New York by default (`session_close` in `RunConfig`, not yet a command-line or dashboard setting; `None` means midnight). It comes from the calendar, not the data, so on a short day (for example an early close) it still counts to 16:00 and a rule that exits on the last bar will not fire; the 16:00 close is an assumption, not checked against an exchange calendar.
- **Participation cap:** `--participation-cap` on the command line (`participation_cap` in `RunConfig`; not yet a dashboard field) limits each fill to that share of the previous bar's volume (for example `0.05` for 5%). The default is no cap. An order above the cap is cut to it and the rest is dropped, so the strategy has to place again to trade more; a count of reduced orders appears in the run's warnings. The previous bar's volume is used because it was known when the order filled.
- **Options:** the `OptionsApi` on the context (`select`, `price`, `greeks`, `order`, `close`, `close_all`).
- **Logging a series:** `ctx.record(name, value)`.
- **Parameters:** `self.params` holds the current values; `param_grid` is what `bt optimize` searches.

Working examples: `strategies/examples/` (SMA cross, ETF allocation, Faber timing, opening-range breakout,
covered call, cash-secured put, iron condor). Two paper replications are in `strategies/intraday_momentum/`
and `strategies/regime_optimal/`; each has a `spec.md` that lists its assumptions.

---

### Strategies page

The **Strategies** page (top menu) lists every strategy you can backtest.

- **Add a strategy:** choose a Python (`.py`) file that defines one class inheriting from `Strategy`, with `universe` and `interval` set. Tick the trust box: the file runs on this computer with your permissions. The file is checked for structure and run once on its own data before it is added (no data is downloaded for you; if the data is missing, the file is still added and the page says it was checked for structure only). Your strategies go into `strategies/user/`.
- **Run the whole pipeline:** on a paper with text or an abstract. A hub (ordinary program code) hands each step to one of
  three separate Claude specialists: **research** (reads and searches), **coding** (writes the strategy), **backtesting**
  (reads results). Each is given only its own kind of work and none can run commands, write files or start helpers. It
  stops for you to read and approve the code on the Strategies page; the program then backtests it and the backtesting
  specialist reports on the card. Reload the Research page to see later steps. **Improve with Claude** uses the
  backtesting and coding specialists the same way.
- **Research the assumptions:** an analysed paper lists the choices a replicator must make. Tick the ones to research,
  optionally add a question, and press **Research these with Claude**. Claude reads the saved paper, searches Consensus and
  the web (it cannot see any backtest result), and recommends a choice for each, with its source (this paper, other
  research, common practice or Claude's judgement), confidence, links, and parameter values with a range to test. Claude reads
  search summaries, not the linked pages, so open a link before relying on an answer. A later draft uses these. Analysing the paper again discards them.
- **Drafts:** on the Research page, an analysed paper has a **Draft a strategy for review** button. Claude writes a strategy from the paper's rules into the drafts queue, with the choices the paper does not settle listed. Drafts also appear under "Drafts waiting for your review" here. The draft is only checked for structure when it is created; **Approve** runs it once on its data and moves it into your strategies, and a draft that fails stays in the queue with the reason. **Reject** deletes the draft after you confirm.
- **Descriptions:** **Describe with Claude** on any strategy writes a short description, the edge it aims at, and its risks, marked as AI-written with the date. Claude reads the strategy's code (and, from the Research page, the paper it is tested against) and cannot change any file; the text is saved in `data/strategy_descriptions.json`. A description you typed for an uploaded strategy is kept and shown above the AI one.
- **Checks run in the background:** **Add strategy** and **Approve** run the strategy once on its data (the dry run). Both show their progress on the page; a file that fails stays where it was, with the reason. The page refuses a file at once if its structure is wrong, or if it is not a pending draft.
- **Remove:** moves a strategy you added into `strategies/removed/`. Move the files back by hand to restore it. Shipped examples cannot be removed from the page.

---

## 5. Running a backtest

```bash
.venv/bin/bt run strategies/examples/sma_cross.py --start 2006-01-01
```

Common options (all commands that run a strategy accept them). Settings that cannot be used are refused before any data loads, with a message that names the setting (BT-RUN-002): an impossible date, a start after the end, an out-of-range amount, or an unknown parameter.

| `--symbol SYMBOL` | Trade these symbols instead of the strategy's own list (repeat, or separate with commas). Runs whose data does not reach back far enough are refused with the earliest usable start or training end. Option strategies cannot change their symbols. |

| Option | Meaning |
|---|---|
| `--start`, `--end` | Date range. |
| `--cash` | Starting cash. |
| `--param NAME=VALUE` | Override a strategy parameter (repeatable). |
| `--costs FILE` | Use a different cost file (default `config/costs.toml`). |
| `--cost-multiplier X` | Scale all costs by X, for a quick stress. |
| `--fill next_open` or `--fill close` | When an order fills. `next_open` (default) is the realistic choice. `close` fills at the same bar's close and is flagged. |
| `--max-leverage X` | Cap on gross exposure (default 1.0). |
| `--no-short` | Forbid short positions. |
| `--no-cash-interest` | Do not credit or charge interest on cash. |
| `--raw-prices` | Ignore dividend adjustment. |
| `--benchmark SYMBOL` | Compare against this symbol. |
| `--risk-free RATE` | Risk-free rate for the Sharpe ratio. |
| `--out DIR` | Where to save the run. |

After a run, notes are printed if a symbol in the list was never traded, or if a strategy built on excess returns is run on total-return prices.

Other commands:

- `bt check strategy.py` runs the look-ahead and data checks. Run it before trusting any result.
- `bt optimize strategy.py` tries every combination in `param_grid` and reports them.
- `bt validate strategy.py` runs the backtest plus the robustness tests and writes `validation.json` and
  `explanation.md`. Useful options: `--tests`, `--paths N` (Monte Carlo paths), `--synthetic N`,
  `--walk-forward rolling|anchored`, `--seed`.
- `bt explain runs/<folder>` rewrites `explanation.md` for a saved run.

Each run is saved in `runs/<timestamp>-<name>/`: `equity.parquet`, `fills.parquet`, `orders.parquet`,
`trades.parquet`, `metrics.json` and `meta.json`, plus `validation.json` and `explanation.md` for validated runs.

---

## 6. Reading the results

- **Total return and annualised return** versus the benchmark.
- **Sharpe and Sortino** — return per unit of risk. Compare against the benchmark, not against zero.
- **Max drawdown** — the worst fall from a peak. Read it alongside return.
- **Trades, win rate, profit factor** — for rebalanced portfolios, every partial sale counts as a trade, so
  these say little. Trust the return and drawdown figures.
- **Validation** — walk-forward results, Monte Carlo spread, Kelly fraction, overfitting statistics,
  regime breakdown, cost stress and the look-ahead check. A flag is a prompt to investigate, not a verdict.
- **Is the history long enough?** `bt validate` shows how many years of data are needed to rule out luck across the
  variants tried (the minimum backtest length), what a search of that size would reach by chance, and the trades and sessions
  behind the result. A short history is flagged, not failed; for an intraday strategy the flag suggests testing the same rule on
  daily or hourly bars over a longer history. This is a necessary condition, not proof the strategy is sound.
- **Option strategies** — the price sensitivity line in `bt validate` output tells you how much the modelled
  prices could move results.

Assumptions the program makes (read `config/costs.toml` and the README):

- Commission on US stocks and ETFs is zero (IBKR Lite, as stated by the account holder).
- Slippage is 1 basis point per fill. This is an assumption.
- Options cost USD 0.65 per contract. This is an assumption, not read from IBKR.
- Idle cash earns the 13-week Treasury bill yield minus 1%; borrowed cash pays it plus 2.5%.
- Short borrow fees are not modelled.

---

## Trade filter

A small model learns which of a frozen strategy's trades to skip. It places no orders.

```bash
pip install -e ".[model]"
```

```bash
bt filter train strategies/examples/sma_cross.py --symbol SPY --symbol QQQ --symbol IWM
```

```bash
bt filter final strategies/examples/sma_cross.py --symbol SPY --symbol QQQ --symbol IWM
```

- The first `train` freezes the strategy. Training only sees trades closed before that date; `final` only tests trades
  after it, needs 30 of them, and runs once. Editing the strategy starts a new date.
- It needs 200 closed trades to train. With several symbols it reports how correlated they are and how many
  independent ones they amount to.
- `train` results are for choosing a model. Only `final` uses data the strategy could not have seen.
- The label is only profit or loss, so a filter can hurt a strategy that lives on a few large wins.

## Five-point robustness diagram

On a validated result's Robustness tab, and on Compare for two results. Further out is better; the dashed line is what
each point should reach. The idea follows AlphaEval (KDD 2026), which scores sets of stock-ranking signals; these five
and their lines are our own adaptation for a single strategy.

| Point | Measure | Line |
|---|---|---|
| Skill beyond luck | probability the true Sharpe ratio is above zero | 95% |
| Stable over time | share of walk-forward windows that made money | 60% |
| Survives price noise | how closely positions match over 20 re-runs with noise of a tenth of a typical bar move | 80% |
| Not a lucky setting | neighbouring settings' score as a share of the best | 50% |
| Differs from the market | 1 minus the correlation of daily returns with the benchmark | 30% |

"Not measured" points are left out, not scored zero. Results validated before this diagram need validating again for the
price-noise point. It is not a verdict.

## 7. The dashboard

Start it with `bt serve` (or the launcher). Pages:

| Page | Use it to |
|---|---|
| Home (`/`) | See recent runs and status. |
| New backtest | Pick a strategy, set dates, parameters and costs, and run. |
| Runs | Browse saved runs, including recent runs that did not finish and why. Open one for charts (equity and drawdown, monthly returns), validation, the explanation and option surfaces. |
| Compare | Put two runs side by side. The strategy is always the blue series; the benchmark or second run is orange. |
| Re-run | Run a saved strategy again with changed settings. Only approved strategies can run (drafts never run until approved). |
| Forward test | Frozen strategies on new prices (see Forward test). |
| Data | Download prices and rates; see what is cached. |
| Research | Drop a PDF to analyse a paper; search OpenAlex or Consensus; see requests; browse the paper library (claims, status, linked runs). |
| Jobs | Watch a background download, run or analysis, and its activity log. |

**A result page.** A band at the top gives the verdict with a count of checks: **Failed** (any serious concern), **Caution** (a moderate concern, or a test that did not run), **Passed** (every test ran with no serious or moderate concern) or **Not checked** (not validated). Notes about the price data do not count. The verdict is a summary for reading, not a new test; the evidence rating beside it is unchanged. Below are tabs: Overview (statistics, charts, trust checks, latest trades), Monthly returns, Robustness, Trades, Explanation and, for options, Option surfaces.

**Light and dark.** The dashboard opens dark; **Light / dark** switches, and the browser remembers the choice.

**Charts.** The growth and drawdown charts show the resolution the strategy's data supports. Intraday strategies (for example 5-minute bars) show their bars with the time of day in New York time, opening on the last five sessions; choose Daily, Weekly or Monthly with the toggle above the chart. Daily strategies open on their last year, with weekly and monthly summaries. The range buttons above each chart set the view, and zooming one chart moves the other. Drawdown summaries show the worst fall in each period. For runs of more than 60,000 bars, the bar view is thinned (every nth bar, labelled on the toggle) so it stays drawable; use Daily for the whole period.

**Improve with Claude.** On a validated run, the **Improve with Claude** button asks Claude to review the run's results, flags, tests and costs with the strategy's code. The proposal (what is weak and why, the evidence, hypotheses, and the tests to confirm them on other data) is saved with the run. If Claude proposes an improved version, it is saved as a draft beside the original, on the Strategies page for review. The original is kept, and the draft does not run until you approve it.

The server listens on this computer only, and refuses form posts from other websites.

### Papers and Claude Code

If the `claude` program is installed and signed in, the Research page runs it in the background to analyse
dropped papers and to run Consensus searches. Claude gets read-only access to that one file or search and
no shell. Without it, the page shows a one-line instruction to paste into Claude Code instead.
To point the dashboard at a specific program, set `BACKTEST_CLAUDE` to its path.

---

## Forward test

Freezes a validated strategy and records what it decides on prices that did not exist when it was built. No broker, no money, no orders sent. Start it from a result that is not Failed, with **Start forward test** or:

```bash
bt forward start 20261220-144431-MyStrategy
```

Then check once a day after the US close (**Check now**, or `bt forward check --all`). To schedule it, use your project folder in place of the example. Mac or Linux (`crontab -e`), 06:30 local time Tuesday to Saturday (suits Asia; pick any time after the US close):

```bash
30 6 * * 2-6 cd ~/backtest && .venv/bin/bt forward check --all >> forward/check.log 2>&1
```

Windows:

```bash
schtasks /Create /SC DAILY /ST 06:30 /TN "Forward test" /TR "cmd /c cd /d C:\backtest && .venv\Scripts\bt forward check --all >> forward\check.log 2>&1"
```

- The rules (days and trades needed, largest fall, return floor) are set at the start and not edited. Editing the strategy file stops the test.
- "On time" means recorded before the next New York open; anything else is marked late. Intraday strategies are always checked after the day, so they are not tested for trading in time.
- The record lives in `forward/` on this computer only. Back it up if it matters.
- A few months cannot show that an edge is real.


## 8. Paper libraries and replications

```bash
.venv/bin/bt paper list
.venv/bin/bt paper add --title "..." --authors "..." --year 2026 --finding "..." --claim "..." --full-text
.venv/bin/bt paper status <id> "partly replicated"
.venv/bin/bt paper link <id> runs/<folder>
.venv/bin/bt paper compare <id>
```

Record claims as the paper states them, with page numbers, and mark `--full-text` only when they came from the
full text. Link a run to the claim it tests.

---

## 9. When something goes wrong

Every dashboard error ends with a code such as `BT-PDF-002`. `docs/error-codes.md` explains each code and what to do.

| Symptom | Try |
|---|---|
| Dashboard says "Internal server error" on start | Run `bt doctor`; restart with the launcher. Quote the `BT-HTTP-500` code and the terminal output. |
| Page shows a 404 or 405 error | The server is an older version than the page. Restart with the launcher. |
| A download fails | `bt doctor` checks the internet connection and the data sources. |
| `.venv/bin/python` not found on Windows | Use `.venv\Scripts\python`, or run the launcher, which creates `.venv`. |
| A PDF will not load | Codes `BT-PDF-001` to `BT-PDF-007` say why; the file may be damaged or password-protected. |
| The Claude analysis does not start | Check the `claude` program is installed and signed in; set `BACKTEST_CLAUDE` if it is elsewhere. |
| A result looks too good | Run `bt check`, then `bt validate`, and read the flags. Re-run with `--fill close` or higher `--cost-multiplier` as a stress. |

When asking for help, give the error code, the command you ran, and the terminal output.

---

## 10. Files and folders

| Path | Contents |
|---|---|
| `data/cache/` | Cached price data (Parquet). Generated; not in git. |
| `runs/` | Saved runs. Generated; not in git. |
| `research/` | Paper library and uploaded PDFs. |
| `config/costs.toml` | Commission, fee and slippage assumptions. |
| `config/` | Other settings, including option surface parameters. |
| `strategies/examples/` | Worked strategies. |
| `strategies/intraday_momentum/`, `strategies/regime_optimal/` | Paper replications, each with `spec.md`. |
| `docs/` | Research write-ups, replication results, error codes. |
| `settings.local.json` | Optional OpenAlex key. Git-ignored. Do not commit it. |

---

## 11. Limits

- Only data you have loaded is used. The engine does not fetch prices during a run.
- Results depend on the cost and fill assumptions above. Change them and the result changes.
- Option prices are modelled from a calibrated surface, not market quotes.
- Short borrow costs, market impact and tax are not modelled.
- Backtests of past data do not predict future results.
