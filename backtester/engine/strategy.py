"""The strategy interface.

A strategy sees the market only through `Context`, which exposes bars up to and
including the one that just closed. Orders placed in `on_bar` fill on the next bar.

The shape mirrors QuantConnect LEAN (`initialize` / `on_data`, `set_holdings`) so a
strategy can be translated mechanically.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

if TYPE_CHECKING:
    from backtester.engine.native import _Sim


class Strategy:
    name: str = ""
    universe: list[str] = []
    interval: str = "1d"
    params: dict = {}          # default parameters; override per run
    param_grid: dict = {}      # values to try per parameter, e.g. {"fast": [20, 50]}
    warmup_bars: int = 0       # bars of history wanted before the first tradable bar
    options_on: list[str] = []  # underlyings whose options the strategy trades
    returns: str = "total"      # "total" if the signal uses prices, "excess" if it uses returns above the risk-free rate

    @classmethod
    def history_needed(cls, params: dict) -> str | None:
        """The earliest date the strategy needs data from, given its parameters (None: no requirement beyond the run start)."""
        return None

    @classmethod
    def with_universe(cls, symbols: list[str]) -> type["Strategy"]:
        """The same strategy trading `symbols` instead of its own universe (the first symbol is the benchmark by default)."""
        if not symbols:
            raise ValueError("give at least one symbol")
        if cls.options_on:
            raise ValueError(f"{cls.__name__} trades options on {', '.join(cls.options_on)}, so its symbols cannot be changed here; "
                             "option pricing needs the volatility of those underlyings.")
        return type(cls.__name__, (cls,), {"universe": list(symbols), "__module__": cls.__module__})

    @classmethod
    def valid_params(cls, params: dict) -> bool:
        """Override to exclude meaningless combinations (e.g. fast >= slow)."""
        return True

    @classmethod
    def grid(cls) -> list[dict]:
        """Every valid parameter combination from `param_grid` (defaults for the rest)."""
        import itertools
        keys = list(cls.param_grid)
        combos = [dict(zip(keys, v)) for v in itertools.product(*(cls.param_grid[k] for k in keys))]
        out = [{**cls.params, **c} for c in combos] or [dict(cls.params)]
        return [p for p in out if cls.valid_params(p)]

    def __init__(self, **params):
        unknown = set(params) - set(type(self).params)
        if unknown:
            raise ValueError(f"unknown parameters for {type(self).__name__}: {sorted(unknown)}")
        self.params = {**type(self).params, **params}
        if not self.name:
            self.name = type(self).__name__

    def init(self, ctx: "Context") -> None:
        """Called once before the first bar."""

    def on_bar(self, ctx: "Context") -> None:
        """Called after each bar closes."""
        raise NotImplementedError


class OptionsApi:
    """Options access for a strategy (`ctx.options`). Prices are modelled, not quotes.
    Quantities are in contracts (100 shares each); orders fill at the next bar's open."""

    def __init__(self, sim: "_Sim"):
        self._sim = sim

    def _book(self):
        if self._sim.opt is None:
            raise RuntimeError("this strategy does not declare `options_on`")
        return self._sim.opt

    def select(self, symbol: str, right: str, dte: int, *, delta: float | None = None,
               strike: float | None = None, pct: float | None = None, min_dte: int = 1):
        """The listed contract nearest to `dte` days to expiry and to one of: `delta`
        (e.g. 0.30), `strike`, or `pct` of the current price (e.g. 1.05)."""
        model = self._book().model_for(symbol)
        return model.select(self._sim.now, self._sim.last_close[symbol], right, dte,
                            delta=delta, strike=strike, pct=pct, min_dte=min_dte)

    def price(self, contract) -> float:
        """Modelled mid price per share at the latest close."""
        return self._book().model(contract).value(contract, self._sim.last_close[contract.underlying], self._sim.now)

    def greeks(self, contract) -> dict:
        return self._book().model(contract).greeks(contract, self._sim.last_close[contract.underlying], self._sim.now)

    def days_left(self, contract) -> int:
        return (contract.expiry - self._sim.now.tz_convert(self._sim.config.timezone).date()).days

    def position(self, contract) -> float:
        return self._book().positions.get(contract, 0.0)

    def positions(self, symbol: str | None = None) -> dict:
        """Open option positions {contract: contracts}, optionally for one underlying."""
        return {c: q for c, q in self._book().positions.items() if symbol is None or c.underlying == symbol}

    def order(self, contract, contracts: float) -> None:
        """Buy (`contracts` > 0) or sell (< 0). Orders placed on the same bar fill
        together and are rejected together if the resulting book is not defined-risk."""
        self._book().place(contract, contracts)

    def close(self, contract) -> None:
        self.order(contract, -self.position(contract))

    def close_all(self, symbol: str | None = None) -> None:
        for c in list(self.positions(symbol)):
            self.close(c)


class Context:
    """What a strategy can see and do at the current bar."""

    def __init__(self, sim: "_Sim"):
        self._sim = sim
        self.options = OptionsApi(sim)

    # --- time -------------------------------------------------------------------
    @property
    def now(self) -> pd.Timestamp:
        """Start time (UTC) of the bar that just closed."""
        return self._sim.now

    @property
    def params(self) -> dict:
        return self._sim.strategy.params

    # --- market data (never beyond the current bar) -------------------------------
    def has_bar(self, symbol: str) -> bool:
        """True if `symbol` has a bar at the current time."""
        return self._sim.bar_now.get(symbol, False)

    def history(self, symbol: str, n: int | None = None) -> pd.DataFrame:
        """Bars for `symbol` up to and including the current one (the last `n` if given)."""
        j = self._sim.cursor.get(symbol, -1)
        df = self._sim.data[symbol]
        lo = 0 if n is None else max(0, j + 1 - n)
        return df.iloc[lo:j + 1]

    def closes(self, symbol: str, n: int | None = None) -> np.ndarray:
        """Closing prices up to and including the current bar, as an array."""
        j = self._sim.cursor.get(symbol, -1)
        arr = self._sim.arrays[symbol]["close"]
        lo = 0 if n is None else max(0, j + 1 - n)
        return arr[lo:j + 1]

    def returns(self, symbols: list[str] | None = None, n: int | None = None) -> pd.DataFrame:
        """Per-bar returns of several symbols, aligned by time, up to and including the
        current bar (the last `n` rows if given). Rows where any symbol has no bar are
        dropped."""
        symbols = list(symbols or self._sim.data)
        closes = pd.DataFrame({s: self.history(s)["close"] for s in symbols}).dropna()
        out = closes.pct_change().iloc[1:]
        return out if n is None else out.iloc[-n:]

    def price(self, symbol: str) -> float:
        """Latest known close for `symbol` (NaN if it has not traded yet)."""
        return self._sim.last_close.get(symbol, float("nan"))

    # --- session helpers (intraday) -------------------------------------------------
    def session_date(self, symbol: str):
        return self._sim.session_info(symbol, "date")

    def bars_into_session(self, symbol: str) -> int:
        """0 for the first bar of the trading day, 1 for the second, ..."""
        return int(self._sim.session_info(symbol, "into"))

    def bars_left_in_session(self, symbol: str) -> int:
        """Bars remaining before today's close after the current one, counted to the
        calendar close (RunConfig.session_close, 16:00 New York by default), not to the last
        bar in the data, so it never reveals a short day or a data cut. An order placed when
        this is 1 fills at the open of the last bar before the close."""
        return int(self._sim.session_info(symbol, "left"))

    # --- account ------------------------------------------------------------------
    @property
    def cash(self) -> float:
        return self._sim.cash

    @property
    def equity(self) -> float:
        return self._sim.equity()

    def position(self, symbol: str) -> float:
        """Shares held (negative when short)."""
        return self._sim.positions.get(symbol, 0.0)

    # --- orders (fill on the next bar) ----------------------------------------------
    def order(self, symbol: str, qty: float) -> None:
        """Buy (`qty` > 0) or sell (`qty` < 0) shares at the next bar."""
        self._sim.place(symbol, qty, "market", replace=False)

    def order_target(self, symbol: str, qty: float) -> None:
        """Trade so that the position becomes `qty` shares."""
        self._sim.place(symbol, qty - self.position(symbol), "target", replace=True)

    def rebalance(self, weights: dict) -> None:
        """Trade toward target weights ({symbol: fraction of equity}). Symbols in the
        universe that are not mentioned are sold. Sales fill before purchases."""
        self._sim.rebalance_calls += 1
        for symbol in self._sim.data:
            self.order_target_percent(symbol, float(weights.get(symbol, 0.0)))

    def record(self, name: str, value) -> None:
        """Save something for the run report (e.g. the weights chosen at a rebalance)."""
        self._sim.records.append({"time": self.now.isoformat(), "name": name, "value": value})

    def order_target_percent(self, symbol: str, pct: float) -> None:
        """Trade so that the position is `pct` of account equity (1.0 = fully invested,
        negative = short), sized at the latest close."""
        px = self.price(symbol)
        if not np.isfinite(px):
            return
        self.order_target(symbol, pct * self.equity / px)
