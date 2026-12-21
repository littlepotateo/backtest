"""Only approved or shipped strategies run or have their code loaded from the dashboard. A draft waiting for review never
runs, from the job builder or from the coverage check, and the coverage check no longer runs on a GET."""

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backtester.web import strategy_store as store
from backtester.web.app import create_app
from backtester.web.jobs import BadRequest, Jobs

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def project(tmp_path):
    (tmp_path / "strategies" / "examples").mkdir(parents=True)
    (tmp_path / "strategies" / "pending").mkdir(parents=True)
    (tmp_path / "strategies" / "removed").mkdir(parents=True)
    shutil.copy(ROOT / "strategies" / "examples" / "sma_cross.py", tmp_path / "strategies" / "examples" / "sma_cross.py")
    for folder in ("pending", "removed"):
        shutil.copy(ROOT / "strategies" / "examples" / "sma_cross.py", tmp_path / "strategies" / folder / "draft.py")
    return tmp_path


def test_the_job_builder_refuses_a_draft_and_a_removed_file(project):
    j = Jobs(project, project / "runs", project / "cache")
    with pytest.raises(BadRequest, match="not approved yet"):
        j.command({"strategy": "strategies/pending/draft.py"})
    with pytest.raises(BadRequest, match="not approved yet"):
        j.command({"strategy": "strategies/removed/draft.py"})
    assert j.command({"strategy": "strategies/examples/sma_cross.py"})          # a shipped strategy still runs


def test_the_coverage_check_never_loads_a_draft_and_is_not_a_get(project):
    marker = project / "EXECUTED.txt"
    (project / "strategies" / "pending" / "draft.py").write_text(
        f"import pathlib\npathlib.Path({str(marker)!r}).write_text('ran')\n" + (ROOT / "strategies/examples/sma_cross.py").read_text())
    client = TestClient(create_app(project), raise_server_exceptions=False)
    r = client.post("/api/strategies/coverage", json={"path": "strategies/pending/draft.py"})
    assert r.status_code == 400 and r.json()["code"] == "BT-RUN-002"
    assert not marker.exists()                                                  # the draft's code did not run
    assert client.get("/api/strategies/coverage", params={"path": "strategies/examples/sma_cross.py"}).status_code == 405


def test_runnable_file_accepts_shipped_and_approved(project):
    assert store.runnable_file(project, "strategies/examples/sma_cross.py").name == "sma_cross.py"
    with pytest.raises(Exception, match="not approved yet"):
        store.runnable_file(project, "strategies/pending/draft.py")
