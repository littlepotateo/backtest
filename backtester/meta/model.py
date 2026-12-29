"""Fit on earlier episodes, predict later ones. Settings are fixed here so there is nothing to tune."""

from __future__ import annotations

import numpy as np
import pandas as pd

from backtester.errors import CodedError

FEATURES = ["side", "ret_1", "ret_20", "vol_20", "dist_50", "volume_ratio", "weekday", "session_share"]
MODELS = ("logistic", "forest")


def _make(name: str):
    try:
        from sklearn.ensemble import RandomForestClassifier
        from sklearn.linear_model import LogisticRegression
        from sklearn.pipeline import make_pipeline
        from sklearn.preprocessing import StandardScaler
    except ImportError:
        raise CodedError("scikit-learn is not installed. Run: pip install -e \".[model]\"", "BT-FLT-006")
    if name == "logistic":
        return make_pipeline(StandardScaler(), LogisticRegression(max_iter=1000))
    return RandomForestClassifier(n_estimators=200, max_depth=4, min_samples_leaf=10, random_state=0)


def folds(eps: pd.DataFrame, n: int = 5) -> list[tuple[np.ndarray, np.ndarray]]:
    """(train, test) row numbers of episodes sorted by decision. Training holds only what had closed before the test
    fold's first decision, so no outcome leaks backwards."""
    out = []
    for test in np.array_split(np.arange(len(eps)), n + 1)[1:]:
        train = np.flatnonzero((eps["exit"] < eps["decided"].iloc[test[0]]).to_numpy())
        out.append((train, test))
    return out


def predict_skips(train: pd.DataFrame, test: pd.DataFrame, name: str) -> tuple[set, str]:
    """(symbol, decided) of the test episodes to skip: predicted chance below the training win rate.
    An episode without inputs is always taken."""
    train, test = train.dropna(subset=FEATURES), test.dropna(subset=FEATURES)
    if len(train) < 20 or train["label"].nunique() < 2:
        return set(), "training had too few episodes or only one outcome, so every trade was taken"
    if not len(test):
        return set(), ""
    model = _make(name).fit(train[FEATURES].to_numpy(float), train["label"].to_numpy(int))
    chance = model.predict_proba(test[FEATURES].to_numpy(float))[:, 1]
    low = test[chance < train["label"].mean()]
    return set(zip(low["symbol"], low["decided"])), ""


def evaluate(eps: pd.DataFrame, name: str, n: int = 5) -> tuple[set, list[dict]]:
    skip, per_fold = set(), []
    for train, test in folds(eps, n):
        out, note = predict_skips(eps.iloc[train], eps.iloc[test], name)
        skip |= out
        per_fold.append({"train": int(len(train)), "test": int(len(test)), "skipped": len(out), "note": note})
    return skip, per_fold
