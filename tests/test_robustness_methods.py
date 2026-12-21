"""Robustness methods from docs/research note (2026-12-21): haircut Sharpe, plateau share,
purged walk-forward windows. Known answers are worked by hand or from the closed forms."""

import math

import numpy as np
import pandas as pd
import pytest
from scipy.stats import norm

from backtester import Strategy
from backtester.analysis import overfitting, walkforward
from backtester.analysis.walkforward import sensitivity


# --- multiple-testing adjustments ------------------------------------------------------

def test_bonferroni_multiplies_each_p_value_by_the_number_of_trials():
    adj = overfitting.adjusted_p_values(np.array([0.01, 0.2]), "bonferroni")
    assert adj == pytest.approx([0.02, 0.4])


def test_holm_is_a_step_down_adjustment_that_never_decreases_up_the_ranks():
    # sorted p 0.01, 0.02, 0.03 with m = 3: 0.03, max(0.03, 0.04), max(0.04, 0.03) = 0.04
    adj = overfitting.adjusted_p_values(np.array([0.03, 0.01, 0.02]), "holm")
    assert adj == pytest.approx([0.04, 0.03, 0.04])


def test_bhy_uses_the_harmonic_factor_c_of_m():
    # m = 3, c(3) = 1 + 1/2 + 1/3, m * c(m) = 5.5; all three adjusted values come to 5.5 * 0.01
    adj = overfitting.adjusted_p_values(np.array([0.01, 0.02, 0.03]), "bhy")
    assert adj == pytest.approx([0.055, 0.055, 0.055])


def test_a_single_trial_is_not_adjusted():
    for method in ("bonferroni", "holm", "bhy"):
        assert overfitting.adjusted_p_values(np.array([0.04]), method) == pytest.approx([0.04])


def test_adjusted_p_values_are_capped_at_one():
    assert overfitting.adjusted_p_values(np.array([0.5, 0.9]), "bonferroni") == pytest.approx([1.0, 1.0])


# --- haircut Sharpe --------------------------------------------------------------------

def _matrix(t_stats, n_obs=10_000, seed=0):
    """Daily-return columns whose t-stats (mean / std * sqrt(n)) are the given values."""
    rng = np.random.default_rng(seed)
    cols = {}
    for i, t in enumerate(t_stats):
        z = rng.standard_normal(n_obs)
        z = (z - z.mean()) / z.std(ddof=1)            # exactly zero mean, unit std
        cols[i] = z * 0.01 + t * 0.01 / math.sqrt(n_obs)   # mean = t*0.01/sqrt(n), std = 0.01
    return pd.DataFrame(cols)


def test_haircut_matches_the_hand_worked_bonferroni_answer():
    # t = 2.5758 gives two-sided p = 0.01. With 10 trials, Bonferroni gives p = 0.10, which
    # corresponds to t = 1.6449. The haircut is 1 - 1.6449 / 2.5758.
    t0 = norm.isf(0.005)
    m = _matrix([t0] + [0.0] * 9)
    out = overfitting.haircut_sharpe(m, chosen=0, method="bonferroni")
    expected_t = norm.isf(0.10 / 2)
    assert out["t_stat"] == pytest.approx(t0, rel=0.02)
    assert out["haircut_percent"] == pytest.approx(1 - expected_t / t0, abs=0.02)
    assert out["trials"] == 10


def test_a_strategy_with_no_positive_sharpe_gets_no_haircut_figure():
    m = _matrix([-1.0, 0.0])
    out = overfitting.haircut_sharpe(m, chosen=0, method="bonferroni")
    assert out["haircut_percent"] is None


def test_haircut_is_reported_for_each_method():
    m = _matrix([norm.isf(0.005), 0.5, 0.2])
    out = overfitting.haircut_sharpe(m, chosen=0)
    assert set(out["by_method"]) == {"bonferroni", "holm", "bhy"}
    # for the best model BHY multiplies by c(m) > 1, so it is the most conservative; Holm
    # equals Bonferroni for the top-ranked model
    hc = {k: v["haircut_percent"] for k, v in out["by_method"].items()}
    assert hc["bhy"] >= hc["bonferroni"] - 1e-9 >= hc["holm"] - 1e-9


# --- plateau share in sensitivity ------------------------------------------------------

class _Grid(Strategy):
    universe = ["A"]
    param_grid = {"n": [1, 2, 3, 4, 5]}


def _sens(values, best=2):
    table = pd.DataFrame({"config": range(len(values)), "sharpe": values})
    configs = [{"n": n} for n in range(1, len(values) + 1)]
    return sensitivity(_Grid, {"table": table, "configs": configs, "best": best})


def test_plateau_share_counts_neighbours_above_half_the_best():
    # best is 1.0 at index 2; neighbours 0.9 (index 1) and 0.2 (index 3): one of two is above 0.5
    out = _sens([0.1, 0.9, 1.0, 0.2, 0.1])
    assert out["share_of_neighbours_above_half_best"] == pytest.approx(0.5)
    out = _sens([0.1, 0.9, 1.0, 0.8, 0.1])
    assert out["share_of_neighbours_above_half_best"] == pytest.approx(1.0)


def test_plateau_share_is_none_when_the_best_is_not_positive():
    assert _sens([-0.1, -0.5, -0.2, -0.3, -0.4])["share_of_neighbours_above_half_best"] is None


# --- purged walk-forward windows -------------------------------------------------------

def test_purge_gap_moves_the_in_sample_end_back_before_each_out_of_sample_start():
    plain = walkforward.make_windows(1000, is_days=400, oos_days=100)
    purged = walkforward.make_windows(1000, is_days=400, oos_days=100, purge_days=20)
    assert len(plain) == len(purged)
    for (a0, a1, b0, b1), (c0, c1, d0, d1) in zip(plain, purged):
        assert (c0, d0, d1) == (a0, b0, b1)         # same out-of-sample span
        assert c1 == a1 - 20                        # in-sample ends 20 days early


def test_purge_cannot_remove_the_whole_in_sample_window():
    with pytest.raises(ValueError):
        walkforward.make_windows(1000, is_days=40, oos_days=100, purge_days=40)


def test_no_purge_is_the_default():
    assert walkforward.make_windows(1000, 400, 100) == walkforward.make_windows(1000, 400, 100, purge_days=0)
