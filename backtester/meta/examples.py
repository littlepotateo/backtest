"""One example per position held (flat to flat, or to a reversal), and what was known when it was decided."""

from __future__ import annotations

import numpy as np
import pandas as pd

from backtester.engine.result import RunResult

COLUMNS = ["symbol", "side", "decided", "entry", "exit", "pnl", "label"]
HISTORY = 50          # bars needed before the inputs can be computed


def episodes(result: RunResult) -> pd.DataFrame:
    """Closed episodes in order of decision. One still open at the end of the data is left out."""
    same_bar = result.meta["config"]["fill"] == "close"
    rows = []
    for symbol, fills in result.fills.sort_values("time", kind="stable").groupby("symbol", sort=False):
        ordered = result.orders.loc[result.orders["symbol"] == symbol, "time"]
        trades = result.trades[result.trades["symbol"] == symbol]
        held, current = 0.0, None
        for fill in fills.itertuples():
            new = held + fill.qty
            if abs(new) < 1e-9:
                new = 0.0
            if current and (new == 0 or new * held < 0):
                pnl = float(trades.loc[trades["entry_time"] == current["entry"], "pnl"].sum())
                rows.append({**current, "exit": fill.time, "pnl": pnl, "label": int(pnl > 0)})
                current = None
            if new != 0 and (held == 0 or new * held < 0):
                before = ordered[ordered <= fill.time] if same_bar else ordered[ordered < fill.time]
                if len(before):
                    current = {"symbol": symbol, "side": 1 if new > 0 else -1, "decided": before.iloc[-1],
                               "entry": fill.time}
            held = new
    out = pd.DataFrame(rows, columns=COLUMNS)
    return out.sort_values(["decided", "symbol"], kind="stable").reset_index(drop=True)


def features(bars: pd.DataFrame, decided: pd.Timestamp, side: int, interval: str) -> dict | None:
    """Inputs from bars up to and including the decision bar; None without enough history."""
    past = bars.iloc[:bars.index.searchsorted(decided, side="right")].tail(HISTORY + 1)
    if len(past) < HISTORY:
        return None
    close = (past["close"] * past.get("adj_factor", 1.0)).to_numpy(dtype=float)
    volume = past["volume"].to_numpy(dtype=float)
    returns = np.diff(close[-21:]) / close[-21:-1]
    mean, std = close[-50:].mean(), close[-50:].std()
    average_volume = volume[-20:].mean()
    local = decided.tz_convert("America/New_York")
    minutes = local.hour * 60 + local.minute - 570
    return {"side": side, "ret_1": float(returns[-1]), "ret_20": float(close[-1] / close[-21] - 1),
            "vol_20": float(returns.std()), "dist_50": float((close[-1] - mean) / std) if std > 0 else 0.0,
            "volume_ratio": float(volume[-1] / average_volume) if average_volume > 0 else 1.0,
            "weekday": local.weekday(),
            "session_share": 0.0 if interval in ("1d", "1w") else float(np.clip(minutes / 390, 0, 1))}
