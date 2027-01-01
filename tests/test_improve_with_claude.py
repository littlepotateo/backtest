"""Improve with Claude: a validated run is diagnosed from its own results, the proposal is saved beside the run, and any
improved version is a draft for review that does not run. The original strategy file is never changed."""

import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backtester import claude_code
from backtester.claude_code import ClaudeError
from backtester.web import strategy_store as store
from backtester.web import tasks as T
from backtester.web import routes as R
from backtester.research import claude_jobs
from backtester.web.app import create_app

ROOT = Path(__file__).resolve().parent.parent
RUN = "20261201-100000-SmaCross"

IMPROVED = '''from backtester import Strategy


class SmaCrossV2(Strategy):
    """Moving-average crossover with a longer confirmation window."""
    universe = ["SPY"]
    interval = "1d"
    params = {"fast": 50, "slow": 200}

    def on_bar(self, ctx):
        ctx.closes("SPY", self.params["slow"])
'''


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / "strategies" / "examples").mkdir(parents=True)
    shutil.copy(ROOT / "strategies" / "examples" / "sma_cross.py", tmp_path / "strategies" / "examples" / "sma_cross.py")
    run = tmp_path / "runs" / RUN
    run.mkdir(parents=True)
    (run / "meta.json").write_text(json.dumps({"strategy": "SmaCross", "strategy_file": "strategies/examples/sma_cross.py",
                                               "benchmark": "SPY", "config": {"initial_cash": 100000, "start": "2016-01-04"},
                                               "period": {"start": "2016-01-04T14:30:00+00:00"}}))
    (run / "metrics.json").write_text(json.dumps({"total_return": 0.1, "trades": 4}))
    (run / "validation.json").write_text(json.dumps({"flags": [{"severity": "high", "test": "trades", "message": "Only 4 closed trades."}]}))
    (run / "explanation.md").write_text("The strategy made 10%.")
    monkeypatch.setattr(store, "dry_run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("a draft must not run")))
    return tmp_path


def fake_claude(monkeypatch, reply, seen=None):
    def run(prompt, *, allowed_tools, cwd, log=None, **k):
        if seen is not None:
            seen.setdefault("calls", []).append((prompt, allowed_tools))
        return {"text": json.dumps(reply), "denied": []}
    monkeypatch.setattr(claude_jobs, "run_claude", run)


DIAG = [{"issue": "Too few trades to judge", "cause": "too few trades", "evidence": "validation.json: Only 4 closed trades"}]
HYP = [{"change": "Lengthen the confirmation window", "why": "fewer, slower signals", "test": "walk-forward on later years"}]


def test_a_proposal_is_saved_beside_the_run_and_the_draft_is_not_run(project, monkeypatch):
    original = (project / "strategies" / "examples" / "sma_cross.py").read_bytes()
    seen = {}
    fake_claude(monkeypatch, {"diagnosis": DIAG, "hypotheses": HYP, "tests_to_confirm": ["Holds on 2015-2020"],
                              "draft": {"name": "sma_cross_v2", "description": "Slower crossover.", "edge": "Trends persist.",
                                        "assumptions": ["slow=200 kept"], "code": "```python\n" + IMPROVED + "```"}}, seen)
    out = claude_jobs.improve_job(project, RUN, project / "data" / "cache", lambda s: None)
    assert out["drafted"] is True and out["draft"]["path"] == "strategies/pending/sma_cross_v2.py"
    run = project / "runs" / RUN
    imp = json.loads((run / "improvement.json").read_text())
    assert imp["diagnosis"][0]["issue"] == "Too few trades to judge" and imp["draft"]["name"] == "sma_cross_v2"
    assert "Claude's improvement proposal" in (run / "improvement.md").read_text()
    meta = json.loads((project / "strategies" / "pending" / "sma_cross_v2.meta.json").read_text())
    assert meta["improves"] == RUN and meta["status"] == "pending"
    assert (project / "strategies" / "examples" / "sma_cross.py").read_bytes() == original       # original untouched
    (diagnose, sees_results), (write, sees_code) = seen["calls"]            # backtesting diagnoses, coding writes
    assert "backtesting specialist" in diagnose and "coding specialist" in write
    assert sees_results == [f"Read(./runs/{RUN}/{f})" for f in ("metrics.json", "validation.json", "explanation.md", "meta.json")]
    assert sees_code == ["Read(./strategies/examples/sma_cross.py)"] and "Too few trades to judge" in write
    assert "Never justify a change by the in-sample return" in diagnose


def test_no_change_is_saved_as_no_change_without_a_draft(project, monkeypatch):
    fake_claude(monkeypatch, {"diagnosis": [], "hypotheses": [], "tests_to_confirm": [], "draft": None,
                              "no_change_reason": "The result is consistent with the evidence; nothing to change."})
    out = claude_jobs.improve_job(project, RUN, project / "data" / "cache", lambda s: None)
    assert out["drafted"] is False
    assert not (project / "strategies" / "pending").exists()
    imp = json.loads((project / "runs" / RUN / "improvement.json").read_text())
    assert imp["draft"] is None and "nothing to change" in imp["no_change_reason"]


def test_a_reply_with_nothing_usable_saves_nothing(project, monkeypatch):
    fake_claude(monkeypatch, {"diagnosis": [], "draft": None})
    with pytest.raises(ClaudeError, match="nothing was saved"):
        claude_jobs.improve_job(project, RUN, project / "data" / "cache", lambda s: None)
    assert not (project / "runs" / RUN / "improvement.json").exists()


def test_a_draft_that_fails_the_structure_check_saves_nothing(project, monkeypatch):
    fake_claude(monkeypatch, {"diagnosis": DIAG, "draft": {"name": "bad_one", "code": "class Bad(Strategy:\n"}})
    with pytest.raises(ClaudeError, match="structure check") as e:
        claude_jobs.improve_job(project, RUN, project / "data" / "cache", lambda s: None)
    assert e.value.code == "BT-RUN-002"
    assert not (project / "runs" / RUN / "improvement.json").exists()


def test_an_unvalidated_run_is_not_improved(project, monkeypatch):
    (project / "runs" / RUN / "validation.json").unlink()
    fake_claude(monkeypatch, {"diagnosis": DIAG})
    with pytest.raises(ClaudeError, match="Validate this strategy first"):
        claude_jobs.improve_job(project, RUN, project / "data" / "cache", lambda s: None)


def test_the_route_refuses_unknown_and_unvalidated_runs(project, monkeypatch):
    client = TestClient(create_app(project), raise_server_exceptions=False)
    r = client.post("/api/runs/no-such-run/improve")
    assert r.status_code == 404
    r = client.post("/api/runs/../etc/improve")
    assert r.status_code == 404
    (project / "runs" / RUN / "validation.json").unlink()
    r = client.post(f"/api/runs/{RUN}/improve")
    assert r.status_code == 400 and r.json()["code"] == "BT-RUN-002"


def test_the_route_says_when_claude_is_missing(project, monkeypatch):
    monkeypatch.setattr(claude_code, "find_claude", lambda: None)
    client = TestClient(create_app(project), raise_server_exceptions=False)
    r = client.post(f"/api/runs/{RUN}/improve")
    assert r.json()["code"] == "BT-CLAUDE-001"


class FakeJobs:
    def __init__(self):
        self.forms = []

    def start(self, form):
        self.forms.append(form)
        return "abc123def456"


def test_the_proposal_records_the_original_settings(project, monkeypatch):
    fake_claude(monkeypatch, {"diagnosis": DIAG, "hypotheses": HYP, "draft": None, "no_change_reason": "fine"})
    claude_jobs.improve_job(project, RUN, project / "data" / "cache", lambda s: None)
    settings = json.loads((project / "runs" / RUN / "improvement.json").read_text())["settings"]
    assert settings["cash"] == 100000 and settings["benchmark"] == "SPY" and settings["start"] == "2016-01-04"


def test_an_approved_draft_is_validated_with_the_original_settings_and_the_job_is_recorded(project, monkeypatch):
    monkeypatch.setattr(store, "dry_run", lambda *a, **k: {"ok": True, "warning": None})   # approval is the one time it runs
    fake_claude(monkeypatch, {"diagnosis": DIAG, "draft": {"name": "sma_cross_v2", "code": IMPROVED, "description": "d",
                                                             "edge": "e", "assumptions": []}})
    claude_jobs.improve_job(project, RUN, project / "data" / "cache", lambda s: None)
    store.approve(project, "strategies/pending/sma_cross_v2.py", project / "data" / "cache")
    jobs = FakeJobs()
    job = claude_jobs.link_approved_draft(project, jobs, "strategies/user/sma_cross_v2.py")
    assert job == "abc123def456"
    form = jobs.forms[0]
    assert form["strategy"] == "strategies/user/sma_cross_v2.py" and form["benchmark"] == "SPY" and float(form["cash"]) == 100000
    imp = json.loads((project / "runs" / RUN / "improvement.json").read_text())
    assert imp["draft_validation"]["job"] == job and imp["draft_validation"]["draft"] == "strategies/user/sma_cross_v2.py"


def test_a_draft_that_did_not_come_from_a_run_is_not_linked(project):
    (project / "strategies" / "user").mkdir(parents=True, exist_ok=True)
    shutil.copy(project / "strategies" / "examples" / "sma_cross.py", project / "strategies" / "user" / "plain.py")
    jobs = FakeJobs()
    assert claude_jobs.link_approved_draft(project, jobs, "strategies/user/plain.py") is None and jobs.forms == []
