"""How much pooled symbols move together."""

from __future__ import annotations

import numpy as np
import pandas as pd


def correlation_report(data: dict, before: pd.Timestamp, threshold: float = 0.7) -> dict:
    """Correlation of daily returns from dates before `before`; pairs at `threshold` or more either way; and the
    effective number of symbols, N squared over the sum of squared correlations."""
    series = {}
    for symbol, bars in data.items():
        close = (bars["close"] * bars.get("adj_factor", 1.0))[bars.index < before]
        close.index = close.index.tz_convert("America/New_York").normalize()
        series[symbol] = close.groupby(level=0).last().pct_change()
    matrix = pd.DataFrame(series).corr().fillna(0.0)
    names = list(matrix.columns)
    values = matrix.to_numpy().copy()
    np.fill_diagonal(values, 1.0)
    pairs = [[a, b, float(values[i, j])] for i, a in enumerate(names) for j, b in enumerate(names)
             if i < j and abs(values[i, j]) >= threshold - 1e-12]
    return {"symbols": names, "matrix": values.tolist(), "pairs": pairs,
            "effective_symbols": float(len(names) ** 2 / (values ** 2).sum()) if names else 0.0}
