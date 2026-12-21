"""RunConfig and RunResult: the only things downstream code depends on.

Every execution backend (the native engine now, LEAN later) turns a strategy and a
RunConfig into a RunResult. Metrics, validation tests, explanations and the dashboard
read RunResult and nothing else.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

import pandas as pd

from backtester.engine.costs import CostModel

FILL_COLUMNS = ["time", "symbol", "qty", "price", "commission", "slippage_cost"]
TRADE_COLUMNS = ["symbol", "side", "qty", "entry_time", "exit_time", "entry_price",
                 "exit_price", "pnl", "return", "costs"]
ORDER_COLUMNS = ["time", "symbol", "qty", "kind"]


@dataclass
class RunConfig:
    start: str | None = None          # first date the strategy may trade
    end: str | None = None
    initial_cash: float = 100_000.0
    costs: CostModel = field(default_factory=CostModel)
    fill: str = "next_open"           # "next_open" (default) or "close" (same-bar, flagged)
    max_leverage: float = 1.0         # gross exposure limit as a multiple of equity
    allow_short: bool = True
    fractional_shares: bool = False
    use_adjusted: bool = True         # scale prices by adj_factor (total-return approximation)
    timezone: str = "America/New_York"
    # Local time of the session close in `timezone`, which sets `bars_left_in_session`.
    # It comes from the calendar, never from the data, so a strategy cannot see a short
    # day or a data cut before it happens. None means midnight (24-hour markets).
    # 16:00 New York is an assumption for US equities and ETFs (no early-close calendar).
    session_close: str | None = "16:00"
    # Largest fill as a share of the previous bar's volume (None: no cap). Each order is
    # reduced to the cap and the rest is dropped, so a strategy must place again to trade more.
    participation_cap: float | None = None
    fill_delay_bars: int = 0          # extra bars an order waits before filling (stress test)
    cash_interest: bool = True        # idle cash earns benchmark - cash_spread (IBKR Lite)
    cash_spread: float = 0.01
    margin_spread: float = 0.025      # borrowed cash pays benchmark + margin_spread
    pay_dividends: bool = True        # with unadjusted prices, pay dividends in cash
    option_fee_per_contract: float = 0.65   # IBKR Fixed, as accepted by the account holder
    option_fee_min_per_order: float = 1.0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class RunResult:
    equity: pd.Series                 # account value at each bar close, UTC index
    gross_exposure: pd.Series         # gross position value / equity at each bar close
    fills: pd.DataFrame
    trades: pd.DataFrame              # closed round trips (one row per closing fill)
    orders: pd.DataFrame
    meta: dict

    def save(self, directory: str | Path) -> Path:
        d = Path(directory)
        d.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({"equity": self.equity, "gross_exposure": self.gross_exposure}) \
            .to_parquet(d / "equity.parquet")
        self.fills.to_parquet(d / "fills.parquet")
        self.trades.to_parquet(d / "trades.parquet")
        self.orders.to_parquet(d / "orders.parquet")
        (d / "meta.json").write_text(json.dumps(self.meta, indent=2, default=str), encoding="utf-8")
        return d

    @classmethod
    def load(cls, directory: str | Path) -> "RunResult":
        d = Path(directory)
        eq = pd.read_parquet(d / "equity.parquet")
        return cls(equity=eq["equity"], gross_exposure=eq["gross_exposure"],
                   fills=pd.read_parquet(d / "fills.parquet"),
                   trades=pd.read_parquet(d / "trades.parquet"),
                   orders=pd.read_parquet(d / "orders.parquet"),
                   meta=json.loads((d / "meta.json").read_text(encoding="utf-8")))
