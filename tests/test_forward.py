"""Registering a forward test and replaying it on new bars. No network: the updater is a stand-in."""
import json
import shutil

import numpy as np
import pandas as pd
import pytest

from backtester import cli, paths
from backtester.analysis.findings import to_jsonable, validate
from backtester.cli import load_strategy_class
from backtester.data.cache import Cache
from backtester.data.yahoo import DataError
from backtester.engine import CostModel, RunConfig, Runner
from backtester.errors import CodedError
from backtester.forward import replay, store

STRATEGY = '''
from backtester import Strategy


class Flip(Strategy):
    universe = ["SPY"]
    params = {"n": 5}
    param_grid = {"n": [5, 10]}

    def on_bar(self, ctx):
        c = ctx.closes("SPY", self.params["n"])
        if len(c) == self.params["n"]:
            ctx.order_target_percent("SPY", 0.5 if c[-1] > c.mean() else 0.0)
'''


def frame(n=330):
    rng = np.random.default_rng(3)
    close = 100 * np.exp(np.cumsum(rng.normal(0.0004, 0.01, n)))
    idx = pd.bdate_range("2025-01-06", periods=n, tz="UTC") + pd.Timedelta(hours=14, minutes=30)
    op = np.r_[close[0], close[:-1]]
    return pd.DataFrame({"open": op, "high": np.maximum(op, close), "low": np.minimum(op, close), "close": close,
                         "volume": 1e6, "adj_factor": 1.0}, index=idx.rename("time"))


FULL = frame()
PAST = FULL.iloc[:300]
REGISTERED = PAST.index[-1] + pd.Timedelta(hours=8)          # the evening after the last known bar


def after(i):
    """The evening after the i-th new bar."""
    return FULL.index[299 + i] + pd.Timedelta(hours=8)


def feed(upto, scale=1.0):
    def update(cache):
        df = FULL.iloc[:300 + upto].copy()
        df["adj_factor"] = scale
        cache.save("SPY", "1d", df, source="test", merge=False)
    return update


def make_run(root, validated=True, source=STRATEGY, flags=()):
    (root / "strategies").mkdir(exist_ok=True)
    path = root / "strategies" / "flip.py"
    path.write_text(source, encoding="utf-8")
    cache = Cache(root / "data" / "cache")
    cache.save("SPY", "1d", PAST, source="test")
    runner = Runner(load_strategy_class(path), RunConfig(costs=CostModel.zero(), start=str(PAST.index[40].date())), cache=cache)
    result = runner.run()
    result.meta.update(strategy_file="strategies/flip.py", benchmark="SPY")
    d = result.save(root / "runs" / "r1")
    if validated:
        v = to_jsonable(validate(runner, None, benchmark_close=PAST["close"], n_paths=100))
        v["flags"] = list(flags)              # the verdict is tested elsewhere; here it is set by hand
        (d / "validation.json").write_text(json.dumps(v))
    return d


@pytest.fixture
def test_id(tmp_path):
    return store.start(tmp_path, make_run(tmp_path), min_days=10, now=REGISTERED)


def log_lines(root, test_id):
    return (root / "forward" / test_id / "log.jsonl").read_text().splitlines()


def test_start_freezes_the_strategy_and_its_rules(tmp_path, test_id):
    reg = store.load(tmp_path, test_id)["registration"]
    assert reg["strategy_file"] == "strategies/flip.py" and reg["params"] == {"n": 5} and len(reg["sha256"]) == 64
    assert reg["rules"]["min_days"] == 10 and reg["rules"]["max_fall"] > 0
    assert [t["id"] for t in store.list_tests(tmp_path)] == [test_id]
    assert store.load(tmp_path, test_id)["status"]["state"] == "Waiting"


def test_failed_and_unvalidated_runs_are_refused(tmp_path):
    with pytest.raises(CodedError, match="not been validated"):
        store.start(tmp_path, make_run(tmp_path, validated=False), now=REGISTERED)
    d = make_run(tmp_path, flags=[{"severity": "high", "kind": "finding", "test": "costs", "message": "bad"}])
    with pytest.raises(CodedError, match="Failed"):
        store.start(tmp_path, d, now=REGISTERED)


def test_option_strategies_are_refused(tmp_path):
    d = make_run(tmp_path)
    path = tmp_path / "strategies" / "flip.py"
    path.write_text(STRATEGY.replace('universe = ["SPY"]', 'universe = ["SPY"]\n    options_on = ["SPY"]'))
    with pytest.raises(CodedError, match="option"):
        store.start(tmp_path, d, now=REGISTERED)


def test_entries_match_a_plain_backtest_of_the_same_days(tmp_path, test_id):
    out = replay.check(tmp_path, test_id, now=after(12), update=feed(12))
    assert out["added"] == 12 and out["revised"] == 0
    entries = store.load(tmp_path, test_id)["entries"]
    cls = load_strategy_class(tmp_path / "strategies" / "flip.py")
    plain = Runner(cls, RunConfig(costs=CostModel.zero(), start=REGISTERED.isoformat()), data={"SPY": FULL.iloc[:312]}).run()
    assert [e["value"] for e in entries] == pytest.approx(list(plain.equity / 100_000))
    assert sum(len(e["orders"]) for e in entries) == len(plain.orders) > 0
    assert entries[-1]["on_time"] and not entries[0]["on_time"]           # a week away: only the last is on time


def test_the_same_check_twice_adds_nothing(tmp_path, test_id):
    replay.check(tmp_path, test_id, now=after(3), update=feed(3))
    before = log_lines(tmp_path, test_id)
    assert replay.check(tmp_path, test_id, now=after(3), update=feed(3))["added"] == 0
    assert log_lines(tmp_path, test_id) == before


def test_an_unfinished_bar_is_not_used(tmp_path, test_id):
    during = FULL.index[301] + pd.Timedelta(hours=1)                      # 10:30 New York on the second new day
    assert replay.check(tmp_path, test_id, now=during, update=feed(2))["added"] == 1


def test_a_failed_download_leaves_the_log_untouched(tmp_path, test_id):
    replay.check(tmp_path, test_id, now=after(2), update=feed(2))
    before = log_lines(tmp_path, test_id)

    def broken(cache):
        raise DataError("no network", "BT-NET-004")

    with pytest.raises(DataError):
        replay.check(tmp_path, test_id, now=after(5), update=broken)
    assert log_lines(tmp_path, test_id) == before


def test_rescaled_history_is_not_a_changed_decision(tmp_path, test_id):
    replay.check(tmp_path, test_id, now=after(5), update=feed(5))
    assert replay.check(tmp_path, test_id, now=after(6), update=feed(6, scale=0.99)) ["revised"] == 0


def test_a_changed_price_adds_a_revision_and_keeps_the_original(tmp_path, test_id):
    replay.check(tmp_path, test_id, now=after(8), update=feed(8))
    before = log_lines(tmp_path, test_id)

    def altered(cache):
        df = FULL.iloc[:308].copy()
        df.iloc[300:, df.columns.get_loc("close")] = df["close"].iloc[299] * np.linspace(1.2, 0.6, 8)
        cache.save("SPY", "1d", df, source="test", merge=False)

    assert replay.check(tmp_path, test_id, now=after(8), update=altered)["revised"] > 0
    after_lines = log_lines(tmp_path, test_id)
    assert after_lines[:len(before)] == before
    assert replay.check(tmp_path, test_id, now=after(8), update=altered)["revised"] == 0


def test_an_edited_strategy_stops_the_test(tmp_path, test_id):
    (tmp_path / "strategies" / "flip.py").write_text(STRATEGY + "\n# changed\n")
    out = replay.check(tmp_path, test_id, now=after(3), update=feed(3))
    assert out["status"]["state"] == "Stopped" and "changed" in out["status"]["reason"]
    assert replay.check(tmp_path, test_id, now=after(4), update=feed(4))["added"] == 0


def test_stop_by_hand(tmp_path, test_id):
    store.stop(tmp_path, test_id, now=after(1))
    assert store.load(tmp_path, test_id)["status"]["reason"] == "stopped by hand"


def test_bad_ids_are_refused(tmp_path):
    for bad in ("..", "a/b", "", "nope"):
        with pytest.raises(CodedError):
            store.load(tmp_path, bad)


# --- command line ---

def test_start_list_check_stop(tmp_path, monkeypatch, capsys):
    make_run(tmp_path)
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    clock = {"now": REGISTERED}
    monkeypatch.setattr(cli, "_now", lambda: clock["now"])
    monkeypatch.setattr(replay, "yahoo_update", lambda reg, log=None: feed(3))
    cache = ["--cache", str(tmp_path / "data" / "cache")]

    cli.main(cache + ["forward", "start", str(tmp_path / "runs" / "r1"), "--days", "10"])
    test_id = store.list_tests(tmp_path)[0]["id"]
    assert test_id in capsys.readouterr().out
    clock["now"] = after(3)
    cli.main(cache + ["forward", "check", "--all"])
    assert "3 new" in capsys.readouterr().out
    cli.main(cache + ["forward", "list"])
    assert "Running" in capsys.readouterr().out
    cli.main(cache + ["forward", "stop", test_id])
    assert store.load(tmp_path, test_id)["status"]["state"] == "Stopped"


def test_a_failing_check_exits_with_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    with pytest.raises(SystemExit) as e:
        cli.main(["forward", "check", "nope"])
    assert e.value.code not in (0, None)
