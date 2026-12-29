"""`bt filter`: the freeze date, the trade floor, the trial log and the one final test."""
import json

import numpy as np
import pandas as pd
import pytest

from backtester import cli, paths
from backtester.data.cache import Cache
from backtester.errors import CodedError
from backtester.meta import run

STRATEGY = '''
from backtester import Strategy


class Daily(Strategy):
    universe = ["SPY"]

    def on_bar(self, ctx):
        s = self.universe[0]
        c = ctx.closes(s, 2)
        if len(c) == 2:
            ctx.order_target_percent(s, 0.5 if c[-1] > c[-2] else 0.0)
'''


def frame(n=1600, seed=5):
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0.0002, 0.01, n)))
    idx = pd.bdate_range("2019-01-07", periods=n, tz="UTC") + pd.Timedelta(hours=14, minutes=30)
    op = np.r_[close[0], close[:-1]]
    return pd.DataFrame({"open": op, "high": np.maximum(op, close), "low": np.minimum(op, close), "close": close,
                         "volume": 1e6 * rng.uniform(0.5, 1.5, n), "adj_factor": 1.0}, index=idx.rename("time"))


FULL = frame()
FROZEN = FULL.index[1300] + pd.Timedelta(hours=8)
LATER = FULL.index[-1] + pd.Timedelta(hours=8)


@pytest.fixture
def project(tmp_path):
    (tmp_path / "strategies").mkdir()
    (tmp_path / "strategies" / "daily.py").write_text(STRATEGY, encoding="utf-8")
    save(tmp_path, FULL)
    return tmp_path


def save(root, df, symbol="SPY"):
    Cache(root / "data" / "cache").save(symbol, "1d", df, source="test", merge=False)


def train(root, now=FROZEN, **kw):
    return run.train(root / "strategies" / "daily.py", root=root, now=now, **kw)


def final(root, now=LATER):
    return run.final(root / "strategies" / "daily.py", root=root, now=now)


def test_training_freezes_the_strategy_logs_each_run_and_keeps_the_margin(project):
    first = train(project, margin=0.3)
    assert first["frozen_at"] == FROZEN.isoformat() and first["margin"] == 0.3 and first["trials"] == 1
    assert first["episodes"] >= 200 and set(first["models"]) == {"logistic", "forest"}
    again = train(project, now=LATER, margin=0.05)
    assert again["frozen_at"] == FROZEN.isoformat() and again["margin"] == 0.3 and again["trials"] == 2


def test_prices_after_the_freeze_date_change_nothing_in_training(project):
    first = train(project)
    changed = FULL.copy()
    changed.iloc[1301:, :4] = changed.iloc[1301:, :4] * 1.5
    save(project, changed)
    again = train(project, now=LATER)
    assert again["models"] == first["models"] and again["episodes"] == first["episodes"]


def test_too_few_trades_are_refused_and_nothing_is_frozen(project):
    save(project, FULL.iloc[:300])
    with pytest.raises(CodedError, match="200"):
        train(project)
    assert not list((project / "filters").glob("*/registration.json"))


def test_option_strategies_are_refused(project):
    path = project / "strategies" / "daily.py"
    path.write_text(STRATEGY.replace('universe = ["SPY"]', 'universe = ["SPY"]\n    options_on = ["SPY"]'))
    with pytest.raises(CodedError, match="Option"):
        train(project)


def test_the_final_test_waits_for_new_trades_and_runs_once(project):
    with pytest.raises(CodedError, match="Train"):
        final(project)
    train(project)
    with pytest.raises(CodedError, match="of 30"):
        final(project, now=FROZEN + pd.Timedelta(days=20))
    out = final(project)
    assert out["episodes"] >= 30 and isinstance(out["passed"], bool) and out["model"] in ("logistic", "forest")
    with pytest.raises(CodedError, match="already"):
        final(project)


def test_an_interrupted_final_test_does_not_use_up_the_attempt(project, monkeypatch):
    train(project)

    def broken(*a, **k):
        raise RuntimeError("stopped")

    with monkeypatch.context() as m:
        m.setattr(run, "replay", broken)
        with pytest.raises(RuntimeError):
            final(project)
    assert final(project)["episodes"] >= 30


def test_an_edited_strategy_gets_a_new_date(project):
    train(project)
    path = project / "strategies" / "daily.py"
    path.write_text(STRATEGY + "\n# edited\n")
    with pytest.raises(CodedError, match="Train"):
        final(project)
    assert train(project, now=LATER)["frozen_at"] == LATER.isoformat()


def test_an_earlier_forward_test_sets_the_date(project):
    path = project / "strategies" / "daily.py"
    earlier = (FROZEN - pd.Timedelta(days=30)).isoformat()
    folder = project / "forward" / "t1"
    folder.mkdir(parents=True)
    from backtester.forward.store import file_hash
    (folder / "registration.json").write_text(json.dumps({
        "registered_at": earlier, "sha256": file_hash(path), "params": {}, "interval": "1d", "universe": ["SPY"],
        "rules": {"min_days": 63, "min_trades": 1, "max_fall": 0.2, "return_floor": 0.0}}))
    assert train(project)["frozen_at"] == earlier


def test_pooled_symbols_report_correlation(project):
    save(project, FULL, "QQQ")
    out = train(project, symbols=["SPY", "QQQ"])
    assert out["correlation"]["pairs"][0][:2] == ["QQQ", "SPY"] and out["correlation"]["effective_symbols"] == pytest.approx(1)


def test_command_line(project, monkeypatch, capsys):
    monkeypatch.setattr(paths, "ROOT", project)
    monkeypatch.setattr(cli, "_now", lambda: FROZEN)
    args = ["--cache", str(project / "data" / "cache"), "filter"]
    cli.main(args + ["train", str(project / "strategies" / "daily.py")])
    text = capsys.readouterr().out
    assert "Frozen" in text and "forest" in text and "Training runs so far: 1" in text and "no validated result" in text
    monkeypatch.setattr(cli, "_now", lambda: LATER)
    cli.main(args + ["final", str(project / "strategies" / "daily.py")])
    assert "Final test" in capsys.readouterr().out


def test_spelling_out_a_default_setting_is_not_a_second_attempt(project):
    path = project / "strategies" / "daily.py"
    path.write_text(STRATEGY.replace('universe = ["SPY"]', 'universe = ["SPY"]\n    params = {"n": 2}'))
    train(project)
    final(project)
    with pytest.raises(CodedError, match="already"):
        run.final(path, root=project, now=LATER, params={"n": 2})


def test_only_an_unfinished_bar_since_the_freeze_date_is_zero_trades(project):
    train(project, now=FROZEN)
    save(project, FULL.iloc[:1302])
    with pytest.raises(CodedError, match="0 of 30"):
        final(project, now=FULL.index[1301] + pd.Timedelta(minutes=5))
