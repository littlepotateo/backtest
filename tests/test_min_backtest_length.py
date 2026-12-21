"""Minimum backtest length (Bailey, Borwein, Lopez de Prado & Zhu, "Pseudo-Mathematics and Financial
Charlatanism", 2014, Eq. 3.1 and 3.2). Known answers are the paper's own worked examples:
N = 10 trials over one year expect a luck-only Sharpe of 1.57; 5 years allow about 45 independent
trials before luck alone reaches a Sharpe of 1; 2 years allow about 7."""

import math

import numpy as np
import pytest

from backtester.analysis import overfitting


def test_luck_sharpe_matches_the_papers_example():
    assert overfitting.luck_sharpe(10, 1.0) == pytest.approx(1.57, abs=0.01)


def test_luck_sharpe_falls_with_the_square_root_of_the_years():
    assert overfitting.luck_sharpe(10, 4.0) == pytest.approx(overfitting.luck_sharpe(10, 1.0) / 2)


def test_five_years_allow_about_forty_five_independent_trials():
    assert overfitting.min_backtest_years(45, 1.0) == pytest.approx(5.0, abs=0.05)


def test_two_years_allow_about_seven_independent_trials():
    assert overfitting.min_backtest_years(7, 1.0) == pytest.approx(2.0, abs=0.1)


def test_min_years_is_below_the_papers_upper_bound_and_inverts_luck_sharpe():
    for n in (5, 45, 500):
        years = overfitting.min_backtest_years(n, 1.0)
        assert years < 2 * math.log(n)                                  # Eq. 3.2's bound at target 1
        assert overfitting.luck_sharpe(n, years) == pytest.approx(1.0)
    assert overfitting.min_backtest_years(45, 2.0) == pytest.approx(5.0 / 4, abs=0.02)   # years scale as 1 / target^2


def test_a_single_trial_needs_no_extra_history():
    assert overfitting.min_backtest_years(1, 1.0) == 0.0
    assert overfitting.luck_sharpe(1, 3.0) == 0.0


def test_a_target_sharpe_that_is_not_positive_is_refused():
    with pytest.raises(ValueError):
        overfitting.min_backtest_years(10, 0.0)


# --- the same question answered by simulation, at the strategy's own length ------------------

def _daily(n=1008, mean=0.0, seed=0):
    return np.random.default_rng(seed).normal(mean, 0.01, n)


def test_simulated_best_of_n_matches_the_closed_form_for_normal_returns():
    out = overfitting.best_of_n_luck(_daily(), n_trials=20, n_sims=300, seed=1)
    assert out["mean_sharpe_annual"] == pytest.approx(overfitting.luck_sharpe(20, 1008 / 252), rel=0.15)
    assert out["years"] == pytest.approx(4.0)


def test_one_trial_gives_the_ordinary_one_sided_p_value():
    # 4 years: the standard error of the annual Sharpe is 0.5, so an observed 1.0 is z = 2, p = 0.0228
    out = overfitting.best_of_n_luck(_daily(), n_trials=1, observed_sharpe_annual=1.0, n_sims=1000, seed=2)
    assert out["p_value"] == pytest.approx(0.0228, abs=0.02)


def test_a_search_over_many_trials_makes_the_same_sharpe_much_less_surprising():
    one = overfitting.best_of_n_luck(_daily(), 1, observed_sharpe_annual=1.0, n_sims=400, seed=3)["p_value"]
    fifty = overfitting.best_of_n_luck(_daily(), 50, observed_sharpe_annual=1.0, n_sims=400, seed=3)["p_value"]
    assert fifty > one + 0.3


def test_a_strong_edge_beats_the_best_of_many_random_trials():
    out = overfitting.best_of_n_luck(_daily(mean=0.0015), 20, observed_sharpe_annual=2.4, n_sims=300, seed=4)
    assert out["p_value"] < 0.05


def test_the_simulation_does_not_depend_on_the_strategys_own_mean():
    # luck is built from de-meaned returns, so a profitable series gives the same luck distribution
    a = overfitting.best_of_n_luck(_daily(mean=0.0), 10, n_sims=200, seed=5)["mean_sharpe_annual"]
    b = overfitting.best_of_n_luck(_daily(mean=0.002), 10, n_sims=200, seed=5)["mean_sharpe_annual"]
    assert a == pytest.approx(b, rel=0.02)
