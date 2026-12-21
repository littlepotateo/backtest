"""The native bar-by-bar engine.

Per bar, in order:
  1. orders placed on the previous bar fill at this bar's open (plus slippage, commission);
  2. the account is marked at this bar's close;
  3. the strategy's `on_bar` runs, seeing bars up to and including this one, and may
     place orders for the next bar.
"""

from __future__ import annotations

import math
from collections import Counter

import numpy as np
import pandas as pd

from backtester.data.cache import INTERVAL_SECONDS, to_utc
from backtester.engine.result import (FILL_COLUMNS, ORDER_COLUMNS, TRADE_COLUMNS,
                                      RunConfig, RunResult)
from backtester.engine.strategy import Context, Strategy



def _session_close(day, config: RunConfig) -> pd.Timestamp:
    """The close of `day` (a date) as a timestamp in the run's timezone."""
    if config.session_close is None:
        return pd.Timestamp(f"{day} 00:00", tz=config.timezone) + pd.Timedelta(days=1)
    return pd.Timestamp(f"{day} {config.session_close}", tz=config.timezone)


class _Sim:
    """Mutable state of one run. Strategies reach it only through Context."""

    def __init__(self, strategy: Strategy, data: dict[str, pd.DataFrame], config: RunConfig):
        self.strategy, self.data, self.config = strategy, data, config
        self.arrays = {s: {c: df[c].to_numpy() for c in ("open", "high", "low", "close")}
                       for s, df in data.items()}
        self.cursor: dict[str, int] = {}
        self.bar_now: dict[str, bool] = {}
        self.last_close: dict[str, float] = {}
        self.now: pd.Timestamp | None = None
        self.cash = float(config.initial_cash)
        self.positions: dict[str, float] = {}
        self.avg_price: dict[str, float] = {}
        self.entry_time: dict[str, pd.Timestamp] = {}
        self.entry_cost_per_share: dict[str, float] = {}   # commission + slippage
        self.entry_fee_per_share: dict[str, float] = {}    # commission only
        self.pending: dict[str, float] = {}
        self.records: list[dict] = []
        self.rebalance_calls = 0
        self.waited: dict[str, int] = {}
        self.interest_earned = 0.0
        self.interest_paid = 0.0
        self._accrued_to = None
        self.orders: list[tuple] = []
        self.fills: list[tuple] = []
        self.trades: list[tuple] = []
        self.warnings: Counter = Counter()
        self.opt = None                      # OptionBook when the strategy trades options
        self.dividends = 0.0
        if config.participation_cap is not None and not config.participation_cap > 0:
            raise ValueError("participation_cap must be a positive share of volume, or None")
        self._sessions = {}
        step = INTERVAL_SECONDS.get(strategy.interval)
        if step is None:
            raise ValueError(f"unknown bar interval {strategy.interval!r}")
        for s, df in data.items():
            local = df.index.tz_convert(config.timezone)
            dates = pd.Series(local.date, index=df.index)
            grp = dates.groupby(dates)
            # "left" counts to the calendar close, not to the last bar in the data: the
            # data may end early (a cut, a half-day, a gap), and the strategy must not learn that.
            closes = {d: _session_close(d, config) for d in grp.groups}
            close_ns = np.array([closes[d].value for d in dates.to_numpy()])
            left = np.maximum((close_ns - df.index.as_unit("ns").asi8) // (step * 10**9) - 1, 0)
            self._sessions[s] = {"date": dates.to_numpy(),
                                 "into": grp.cumcount().to_numpy(),
                                 "left": left}

    # --- views -------------------------------------------------------------------
    def session_info(self, symbol: str, key: str):
        j = self.cursor.get(symbol, -1)
        if j < 0:
            raise ValueError(f"{symbol} has no bars yet")
        return self._sessions[symbol][key][j]

    def gross(self) -> float:
        return sum(abs(q) * self.last_close[s] for s, q in self.positions.items() if q)

    def equity(self) -> float:
        stock = sum(q * self.last_close[s] for s, q in self.positions.items() if q)
        return self.cash + stock + (self.opt.market_value() if self.opt else 0.0)

    def deliver(self, symbol: str, qty: float, price: float) -> None:
        """Shares changing hands through option assignment: no slippage, fee or limits."""
        self._fill(symbol, qty, price, free=True)

    def pay_dividends(self) -> None:
        for s, q in self.positions.items():
            if q and self.bar_now.get(s) and "dividend" in self.arrays[s]:
                d = float(self.arrays[s]["dividend"][self.cursor[s]])
                if d:
                    self.cash += q * d
                    self.dividends += q * d

    def accrue_interest(self, rates) -> None:
        """Once per calendar day: interest on idle cash, or on borrowed cash."""
        day = self.now.tz_convert(self.config.timezone).normalize().tz_localize(None)
        if self._accrued_to is None:
            self._accrued_to = day
            return
        days = (day - self._accrued_to).days
        if days <= 0:
            return
        self._accrued_to = day
        if rates is None:
            return
        i = rates.index.searchsorted(day, side="right") - 1
        if i < 0:
            return
        bench = float(rates.iloc[i])
        cfg = self.config
        if self.cash < 0:
            cost = -self.cash * (bench + cfg.margin_spread) * days / 365
            self.cash -= cost
            self.interest_paid += cost
        elif cfg.cash_interest:
            base = max(min(self.cash, self.equity()), 0.0)   # not on short-sale proceeds
            gain = base * max(bench - cfg.cash_spread, 0.0) * days / 365
            self.cash += gain
            self.interest_earned += gain

    # --- orders ------------------------------------------------------------------
    def place(self, symbol: str, qty: float, kind: str, replace: bool) -> None:
        if symbol not in self.data:
            raise KeyError(f"{symbol} is not in the strategy's universe")
        if not math.isfinite(qty):
            raise ValueError(f"order quantity for {symbol} is not a number")
        if not self.config.fractional_shares:
            qty = float(math.trunc(qty))
        qty = qty if replace else self.pending.get(symbol, 0.0) + qty
        if qty == 0:
            self.pending.pop(symbol, None)
            self.waited.pop(symbol, None)
            return
        self.pending[symbol] = qty
        self.waited.setdefault(symbol, 0)      # re-stating an order does not restart its wait
        self.orders.append((self.now, symbol, qty, kind))

    def fill_pending(self, price_field: str) -> None:
        ready = [s for s in self.pending if self.bar_now.get(s)]
        # orders that reduce a position go first, so sales fund purchases
        ready.sort(key=lambda s: abs(self.positions.get(s, 0.0) + self.pending[s])
                   >= abs(self.positions.get(s, 0.0)))
        for symbol in ready:
            if self.waited[symbol] < self.config.fill_delay_bars:
                self.waited[symbol] += 1
                continue
            qty = self.pending.pop(symbol)
            self.waited.pop(symbol, None)
            qty = self._participation_limit(symbol, qty)
            if qty == 0:
                continue
            raw = float(self.arrays[symbol][price_field][self.cursor[symbol]])
            self._fill(symbol, qty, raw)

    def _participation_limit(self, symbol: str, qty: float) -> float:
        """Reduce a fill to the participation cap, measured against the previous bar's volume."""
        cap = self.config.participation_cap
        if cap is None:
            return qty
        j = self.cursor[symbol]
        volume = self.arrays[symbol].get("volume")
        if volume is None or j < 1:
            return qty
        limit = cap * float(volume[j - 1])
        if not self.config.fractional_shares:
            limit = math.floor(limit + 1e-9)
        if abs(qty) > limit:
            self.warnings["orders_reduced_for_participation"] += 1
            return math.copysign(max(limit, 0.0), qty)
        return qty

    def _fill(self, symbol: str, qty: float, raw_price: float, free: bool = False) -> None:
        cfg, costs = self.config, self.config.costs
        pos = self.positions.get(symbol, 0.0)
        target = pos + qty
        if not free and not cfg.allow_short and target < 0:
            target = 0.0
            self.warnings["short_orders_blocked"] += 1
        side = 1 if target > pos else -1
        price = raw_price if free else costs.fill_price(raw_price, side)
        if not free and (abs(target) > abs(pos) or target * pos < 0):
            # the order adds exposure: keep gross exposure within the leverage limit
            others = self.gross() - abs(pos) * self.last_close.get(symbol, raw_price)
            equity = self.equity()
            est_fee = costs.commission(abs(target - pos), price)
            room = (cfg.max_leverage * (equity - est_fee) - others) / price
            limit = max(room, 0.0)
            if not cfg.fractional_shares:
                limit = float(math.floor(limit + 1e-9))
            if abs(target) > limit:
                # never force a position to grow; only stop it growing further
                capped = math.copysign(limit, target)
                target = capped if target * pos < 0 or abs(capped) >= abs(pos) else pos
                self.warnings["orders_reduced_for_buying_power"] += 1
        qty = target - pos
        if qty == 0:
            return
        fee = 0.0 if free else costs.commission(abs(qty), price) + costs.regulatory_fee(qty, price)
        slip = abs(qty) * abs(price - raw_price)
        self.cash -= qty * price + fee
        self.fills.append((self.now, symbol, qty, price, fee, slip))

        closing = min(abs(qty), abs(pos)) if pos * qty < 0 else 0.0
        opening = abs(qty) - closing
        fee_per_share = fee / abs(qty)
        slip_per_share = slip / abs(qty)
        if closing:
            direction = 1 if pos > 0 else -1
            entry = self.avg_price[symbol]
            entry_costs = self.entry_cost_per_share[symbol] * closing
            exit_costs = (fee_per_share + slip_per_share) * closing
            # prices already include slippage, so only commissions come off here
            pnl = direction * (price - entry) * closing \
                - fee_per_share * closing - self.entry_fee_per_share[symbol] * closing
            self.trades.append((symbol, "long" if direction > 0 else "short", closing,
                                self.entry_time[symbol], self.now, entry, price, pnl,
                                pnl / (entry * closing), entry_costs + exit_costs))
        new_pos = pos + qty
        if opening:
            if closing or pos == 0:      # fresh position (possibly after a reversal)
                self.avg_price[symbol] = price
                self.entry_time[symbol] = self.now
                self.entry_cost_per_share[symbol] = fee_per_share + slip_per_share
                self.entry_fee_per_share[symbol] = fee_per_share
            else:                         # adding to an existing position
                held = abs(pos)
                total = held + opening
                self.avg_price[symbol] = (self.avg_price[symbol] * held + price * opening) / total
                self.entry_cost_per_share[symbol] = (
                    self.entry_cost_per_share[symbol] * held
                    + (fee_per_share + slip_per_share) * opening) / total
                self.entry_fee_per_share[symbol] = (
                    self.entry_fee_per_share[symbol] * held + fee_per_share * opening) / total
        self.positions[symbol] = new_pos
        self.last_close.setdefault(symbol, raw_price)


class NativeBackend:
    name = "native"

    def run(self, strategy: Strategy, data: dict[str, pd.DataFrame], config: RunConfig,
            data_meta: dict | None = None, rates: pd.Series | None = None,
            option_models: dict | None = None) -> RunResult:
        """`rates` is an optional annual benchmark interest rate (decimal) by date.
        `option_models` maps underlying symbol to an OptionModel for options strategies."""
        if config.fill not in ("next_open", "close"):
            raise ValueError("fill must be 'next_open' or 'close'")
        missing = [s for s in strategy.universe if s not in data]
        if missing:
            raise ValueError(f"no data for: {missing}")
        data = {s: self._prepare(data[s], config) for s in strategy.universe}
        end = to_utc(config.end).normalize() + pd.Timedelta(days=1) if config.end else None
        if end is not None:
            data = {s: df[df.index < end] for s, df in data.items()}
        timeline = sorted(set().union(*[df.index for df in data.values()]))
        if not timeline:
            raise ValueError("no bars in the requested period")
        timeline = pd.DatetimeIndex(timeline)
        trade_start = to_utc(config.start) if config.start else timeline[0]
        index_of = {s: df.index.get_indexer(timeline) for s, df in data.items()}

        sim = _Sim(strategy, data, config)
        for s, df in data.items():
            if "dividend" in df.columns:
                sim.arrays[s]["dividend"] = df["dividend"].to_numpy()
            if "volume" in df.columns:
                sim.arrays[s]["volume"] = df["volume"].to_numpy(dtype=float)
        if option_models:
            from backtester.engine.options_book import OptionBook
            sim.opt = OptionBook(sim, option_models, config.option_fee_per_contract,
                                 config.option_fee_min_per_order)
        ctx = Context(sim)
        started = False
        times, equity, exposure = [], [], []
        for k, t in enumerate(timeline):
            sim.now = t
            for s in data:
                j = index_of[s][k]
                sim.bar_now[s] = j >= 0
                if j >= 0:
                    sim.cursor[s] = j
            if t < trade_start:
                for s in data:
                    if sim.bar_now[s]:
                        sim.last_close[s] = float(sim.arrays[s]["close"][sim.cursor[s]])
                continue
            if not started:
                strategy.init(ctx)
                started = True
            sim.accrue_interest(rates)
            sim.pay_dividends()                       # to holders of record at the prior close
            if config.fill == "next_open":
                sim.fill_pending("open")
                if sim.opt:
                    sim.opt.fill_pending()
            for s in data:
                if sim.bar_now[s]:
                    sim.last_close[s] = float(sim.arrays[s]["close"][sim.cursor[s]])
            if sim.opt:
                sim.opt.mark()
                sim.opt.settle_expired()
                upcoming = {}
                for s in data:
                    j = sim.cursor.get(s, -1) + 1
                    if "dividend" in sim.arrays[s] and 0 < j < len(sim.arrays[s]["dividend"]):
                        upcoming[s] = float(sim.arrays[s]["dividend"][j])
                sim.opt.early_assignment(upcoming)     # dividends are announced in advance
            strategy.on_bar(ctx)
            if config.fill == "close":
                sim.fill_pending("close")
            eq = sim.equity()
            times.append(t)
            equity.append(eq)
            exposure.append(sim.gross() / eq if eq > 0 else 0.0)
        if not times:
            raise ValueError("the start date is after the last available bar")

        idx = pd.DatetimeIndex(times, name="time")
        meta = {
            "backend": self.name,
            "strategy": strategy.name,
            "params": strategy.params,
            "universe": list(strategy.universe),
            "interval": strategy.interval,
            "config": config.to_dict(),
            "period": {"start": idx[0].isoformat(), "end": idx[-1].isoformat(), "bars": len(idx)},
            "data": data_meta or {},
            "open_positions": {s: q for s, q in sim.positions.items() if q},
            "unfilled_orders": dict(sim.pending),
            "warnings": dict(sim.warnings),
            "records": sim.records,
            "rebalance_calls": sim.rebalance_calls,
            "interest": {"earned": sim.interest_earned, "paid": sim.interest_paid},
            "dividends_received": sim.dividends,
            "options": self._option_meta(sim, option_models),
            "notes": self._notes(config, rates),
        }
        return RunResult(
            equity=pd.Series(equity, index=idx, name="equity"),
            gross_exposure=pd.Series(exposure, index=idx, name="gross_exposure"),
            fills=pd.DataFrame(sim.fills, columns=FILL_COLUMNS),
            trades=pd.DataFrame(sim.trades, columns=TRADE_COLUMNS),
            orders=pd.DataFrame(sim.orders, columns=ORDER_COLUMNS),
            meta=meta)

    @staticmethod
    def _prepare(df: pd.DataFrame, config: RunConfig) -> pd.DataFrame:
        if "adj_factor" not in df.columns:
            return df
        df = df.copy()
        if config.use_adjusted:
            for c in ("open", "high", "low", "close"):
                df[c] = df[c] * df["adj_factor"]
        elif config.pay_dividends:
            # a rise in the adjustment factor marks an ex-dividend date
            af = df["adj_factor"]
            step = 1 - af.shift(1) / af
            df["dividend"] = (df["close"].shift(1) * step).where(step > 1e-6, 0.0).fillna(0.0)
        return df

    @staticmethod
    def _option_meta(sim, models) -> dict | None:
        if not models:
            return None
        from dataclasses import asdict
        return {"pricing": "Black-Scholes-Merton on a parametric volatility surface (modelled, not quotes)",
                "fee_per_contract": sim.config.option_fee_per_contract,
                "open_positions": {str(c): q for c, q in sim.opt.positions.items()},
                "underlyings": {s: {"volatility_source": m.surface.source, "dividend_yield": "trailing one-year, by date" if hasattr(m.dividend_yield, "index") else m.dividend_yield,
                                    **asdict(m.surface.params)} for s, m in models.items()}}

    @staticmethod
    def _notes(config: RunConfig, rates=None) -> list[str]:
        notes = []
        if config.fill == "close":
            notes.append("Orders fill at the close of the bar that generated them. "
                         "This is optimistic; next-bar-open fills are the default.")
        if not config.costs.confirmed:
            notes.append("Commission rates are unconfirmed placeholders (config/costs.toml).")
        if config.fill_delay_bars:
            notes.append(f"Fills are delayed by {config.fill_delay_bars} extra bar(s).")
        if rates is None:
            notes.append("No interest-rate data: cash interest and margin interest are zero.")
        notes.append("Short borrow fees are not modelled.")
        if not config.use_adjusted and config.pay_dividends:
            notes.append("Prices are unadjusted; dividends are paid in cash on ex-dividend dates.")
        return notes
