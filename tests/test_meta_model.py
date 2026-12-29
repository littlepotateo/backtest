"""Fitting in time order, and the correlation indicator."""
import numpy as np
import pandas as pd

from backtester.meta.correlation import correlation_report
from backtester.meta.model import FEATURES, evaluate, folds


def synthetic(n=600, informative=True, seed=0):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2020-01-01", periods=n, freq="D", tz="UTC")
    eps = pd.DataFrame({f: rng.normal(size=n) for f in FEATURES})
    eps["symbol"], eps["decided"], eps["exit"] = "SPY", idx, idx + pd.Timedelta(days=3)
    eps["label"] = (eps["ret_1"] > 0).astype(int) if informative else rng.integers(0, 2, n)
    return eps


def test_no_training_episode_closes_after_its_test_fold_starts():
    eps = synthetic()
    made = folds(eps)
    assert len(made) == 5
    for train, test in made:
        assert eps["exit"].iloc[train].max() < eps["decided"].iloc[test].min()


def test_a_telling_input_is_found_and_noise_is_not():
    eps = synthetic()
    for name in ("logistic", "forest"):
        skip, per_fold = evaluate(eps, name)
        labels = eps.set_index(["symbol", "decided"])["label"]
        assert len(skip) > 150 and labels.loc[list(skip)].mean() < 0.1 and len(per_fold) == 5


def test_one_class_in_training_takes_every_trade():
    eps = synthetic()
    eps["label"] = 1
    skip, per_fold = evaluate(eps, "logistic")
    assert not skip and "one outcome" in per_fold[0]["note"]


def closes(x):
    idx = pd.bdate_range("2025-01-06", periods=len(x), tz="UTC")
    return pd.DataFrame({"close": 100 * np.exp(np.cumsum(x)), "adj_factor": 1.0}, index=idx)


def test_correlated_symbols_are_marked_and_counted_once():
    rng = np.random.default_rng(0)
    a, b = rng.normal(0, 0.01, 500), rng.normal(0, 0.01, 500)
    end = closes(a).index[-1] + pd.Timedelta(days=1)
    twin = correlation_report({"A": closes(a), "B": closes(a)}, end)
    assert round(twin["effective_symbols"], 6) == 1 and twin["pairs"][0][:2] == ["A", "B"]
    assert correlation_report({"A": closes(a), "B": closes(-a)}, end)["pairs"][0][2] < -0.9
    free = correlation_report({"A": closes(a), "B": closes(b)}, end)
    assert free["effective_symbols"] > 1.9 and not free["pairs"]
    cut = closes(a).index[250]
    changed = closes(np.r_[a[:251], b[251:]])
    assert correlation_report({"A": closes(a), "B": closes(a)}, cut) == correlation_report({"A": closes(a), "B": changed}, cut)
