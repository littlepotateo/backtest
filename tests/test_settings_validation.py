"""Settings that cannot be used are refused before any data is loaded, with a message that names the setting and
BT-RUN-002, on the command line as on the dashboard. A start after the data ends says which date to choose."""

import json

import numpy as np
import pandas as pd
import pytest

from backtester import cli
from backtester.data.cache import Cache
from backtester.data.coverage import coverage
from backtester.engine.strategy import Strategy


@pytest.fixture
def cache_dir(tmp_path):
    n = 400
    closes = 100 + np.cumsum(np.full(n, 0.1))
    times = pd.date_range("2023-01-03 14:30", periods=n, freq="B", tz="UTC")
    payload = {"chart_step": 86400, "time": [t.strftime("%Y-%m-%dT%H:%M:%SZ") for t in times],
               "open": closes.tolist(), "close": closes.tolist(), "high": closes.tolist(), "low": closes.tolist(), "volume": [1000] * n}
    f = tmp_path / "spy.json"
    f.write_text(json.dumps(payload))
    d = tmp_path / "cache"
    cli.main(["--cache", str(d), "ingest-ibkr", "SPY", str(f)])
    return d


def run(cache_dir, tmp_path, capsys, *extra):
    with pytest.raises(SystemExit) as e:
        cli.main(["--cache", str(cache_dir), "run", "strategies/examples/sma_cross.py", "--out", str(tmp_path / "runs"),
                  "--costs", str(tmp_path / "none.toml"), *extra])
    out = capsys.readouterr().out
    return e.value.code, out


@pytest.mark.parametrize("extra, fragment", [
    (["--start", "2024-13-01"], "real date like 2020-01-31"),
    (["--start", "2024-01-05", "--end", "2024-01-02"], "is after the end date"),
    (["--cash", "-5"], "starting cash must be between"),
    (["--risk-free", "50"], "risk-free rate must be between"),
    (["--cost-multiplier", "99"], "cost multiplier must be between"),
    (["--participation-cap", "0"], "participation cap must be between"),
    (["--participation-cap", "5"], "participation cap must be between"),
    (["--benchmark", "bad!!"], "benchmark must be a ticker symbol"),
    (["--param", "fasst=10"], "unknown parameters for SmaCross"),
])
def test_an_unusable_setting_is_refused_with_its_name(cache_dir, tmp_path, capsys, extra, fragment):
    code, out = run(cache_dir, tmp_path, capsys, *extra)
    assert code == 1
    assert "RESULT: The settings cannot be used [BT-RUN-002]" in out and fragment in out
    assert "Error completing the analysis" not in out                       # not blamed on the strategy's code


def test_a_start_after_the_data_ends_says_the_last_date_to_start_from(cache_dir):
    cls = type("S", (Strategy,), {"universe": ["SPY"], "interval": "1d"})
    c = coverage(cls, {}, ["SPY"], "1d", "2030-01-02", Cache(cache_dir))
    assert not c["ok"] and "data ends" in c["problems"][0] and "before the run's start 2030-01-02" in c["problems"][0]


def test_an_end_before_the_start_is_reported_by_the_coverage_check(cache_dir):
    cls = type("S", (Strategy,), {"universe": ["SPY"], "interval": "1d"})
    c = coverage(cls, {}, ["SPY"], "1d", "2023-06-01", Cache(cache_dir), end="2023-01-15")
    assert not c["ok"] and any("is before the start date" in p for p in c["problems"])


def test_a_valid_run_still_passes_the_checks(cache_dir, tmp_path, capsys):
    cli.main(["--cache", str(cache_dir), "run", "strategies/examples/sma_cross.py", "--start", "2023-03-01", "--end", "2024-03-01",
              "--param", "fast=10", "--param", "slow=30", "--out", str(tmp_path / "runs"), "--costs", str(tmp_path / "none.toml")])
    assert "Total return" in capsys.readouterr().out
