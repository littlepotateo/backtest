"""Five measures of a result on one diagram. The five and their lines are a choice made here, loosely after AlphaEval
(KDD 2026); the diagram summarises, it does not replace the verdict."""

from __future__ import annotations

import pandas as pd

# key, label, line to reach, what the number is
AXES = [
    ("predictive", "Skill beyond luck", 0.95, "Probability that the true Sharpe ratio is above zero."),
    ("temporal", "Stable over time", 0.60, "Share of walk-forward windows that made money."),
    ("perturbation", "Survives price noise", 0.80, "How closely positions match after small random price changes."),
    ("parameters", "Not a lucky setting", 0.50, "Neighbouring settings' score as a share of the best."),
    ("independence", "Differs from the market", 0.30, "1 minus the correlation of daily returns with the benchmark."),
]
SHORT = {"predictive": "skill beyond luck", "temporal": "stability over time", "perturbation": "perturbation",
         "parameters": "parameter settings", "independence": "independence from the market"}
NEEDED = 4        # fewer measured than this and no overall reading is given


def _clip(x):
    return None if x is None or pd.isna(x) else float(min(max(x, 0.0), 1.0))


def _independence(equity: pd.Series, bench: pd.Series | None):
    if bench is None:
        return None
    r = pd.concat([equity.pct_change(), bench.pct_change()], axis=1).dropna()
    if len(r) < 20 or (r.std() == 0).any():
        return None
    return 1 - abs(float(r.corr().iloc[0, 1]))


def radar(validation: dict | None, equity: pd.Series, bench: pd.Series | None) -> dict | None:
    if not validation:
        return None
    part = lambda name, key: (validation.get(name) or {}).get(key)      # noqa: E731
    values = {"predictive": part("overfitting", "probabilistic_sharpe"),
              "temporal": part("walkforward", "windows_profitable"),
              "perturbation": part("perturbation", "score"),
              "parameters": part("sensitivity", "plateau_ratio"),
              "independence": _independence(equity, bench)}
    axes = [{"key": k, "label": label, "line": line, "help": text, "score": _clip(values[k])}
            for k, label, line, text in AXES]
    measured = [a for a in axes if a["score"] is not None]
    short = [a for a in measured if a["score"] < a["line"]]
    met = len(measured) - len(short)
    if short:
        summary = f"Falls short on {', '.join(SHORT[a['key']] for a in short)}."
    else:
        summary = "Reaches every line it was measured on."
    if len(measured) < NEEDED:
        summary = f"Not enough measured for an overall reading ({len(measured)} of 5). " + (summary if short else "")
    return {"axes": axes, "measured": len(measured), "met": met, "summary": summary.strip()}
