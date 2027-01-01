"""Do the positions survive small noise in the prices? (After AlphaEval's Perturbation Fidelity Score, KDD 2026, which
correlates cross-sectional rankings; a single strategy has positions, so those are compared instead.)"""

from __future__ import annotations

import numpy as np

from backtester.engine.backend import Runner
from backtester.engine.result import RunResult

NOISE = 0.1       # noise per bar, as a share of the typical bar-to-bar move (an assumption)
PATHS = 20


def agreement(a: np.ndarray, b: np.ndarray) -> float:
    """1 when two position series are identical, 0 when opposite: 1 - sum|a-b| / sum(|a|+|b|)."""
    total = np.abs(a).sum() + np.abs(b).sum()
    return float(1 - np.abs(a - b).sum() / total) if total else 1.0


def _weights(result: RunResult, data: dict) -> np.ndarray:
    """Signed position of every symbol at every bar, as a share of the account (at unperturbed prices)."""
    out = []
    for symbol, bars in data.items():
        fills = result.fills[result.fills["symbol"] == symbol]
        held = fills.groupby("time")["qty"].sum().reindex(result.equity.index, fill_value=0.0).cumsum()
        close = (bars["close"] * bars.get("adj_factor", 1.0)).reindex(result.equity.index).ffill().fillna(0.0)
        out.append((held * close / result.equity).to_numpy())
    return np.concatenate(out)


def perturbation_test(runner: Runner, params: dict, paths: int = PATHS, noise: float = NOISE, seed: int = 0) -> dict:
    rng = np.random.default_rng(seed)
    base = _weights(runner.run(params), runner.data)
    scores = []
    for _ in range(paths):
        noisy = {}
        for symbol, bars in runner.data.items():
            size = noise * float(bars["close"].pct_change().std())
            # one factor per bar for all four prices, so each bar stays consistent
            factor = np.exp(rng.normal(0.0, size, len(bars)))
            noisy[symbol] = bars.assign(**{c: bars[c] * factor for c in ("open", "high", "low", "close")})
        scores.append(agreement(base, _weights(runner.run(params, data=noisy), runner.data)))
    return {"score": float(np.median(scores)), "worst": float(min(scores)), "paths": paths, "noise": noise, "seed": seed}
