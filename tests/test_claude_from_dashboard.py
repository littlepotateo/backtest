"""The dashboard runs Claude Code itself (`claude -p`): paper analysis after upload, and Consensus search, with no pull request or paste step."""

import json
import re
import stat
import sys
import time
from pathlib import Path

import pytest
from backtester import agents
from fastapi.testclient import TestClient

from backtester import claude_code, settings
from backtester.claude_code import ClaudeError, extract_json
from backtester.research import Library
from backtester.research.requests import Requests
from backtester.web.app import create_app
from tests.test_web_stage8 import PAPER

FAKE = Path(__file__).parent / "fake_claude.py"


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("BACKTEST_HOME", str(tmp_path))
    from backtester import paths
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    return tmp_path


@pytest.fixture
def fake(tmp_path, monkeypatch):
    exe = tmp_path / "bin" / "claude"
    exe.parent.mkdir()
    exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"\n')
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("BACKTEST_CLAUDE", str(exe))
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(tmp_path / "calls.log"))
    return exe


@pytest.fixture
def client(project):
    return TestClient(create_app(project), raise_server_exceptions=False)


def wait(client, task_id, seconds=20):
    for _ in range(int(seconds / 0.1)):
        t = client.get(f"/api/tasks/{task_id}").json()
        if t["status"] != "running":
            return t
        time.sleep(0.1)
    raise AssertionError("task did not finish")


def calls(project):
    return [json.loads(x) for x in (project / "calls.log").read_text().splitlines()]


def test_status_reports_whether_claude_code_is_on_this_computer(client, fake, monkeypatch):
    s = client.get("/api/claude/status").json()
    assert s["available"] is True and s["path"] == str(fake)
    monkeypatch.setenv("BACKTEST_CLAUDE", "/nonexistent/claude")
    s = client.get("/api/claude/status").json()
    assert s["available"] is False and "code.claude.com" in s["help"]


def test_extract_json_handles_fences_and_chatter():
    assert extract_json('{"a": 1}') == {"a": 1}
    assert extract_json('Here:\n```json\n{"a": {"b": "}"}}\n```\nthanks') == {"a": {"b": "}"}}
    with pytest.raises(ClaudeError) as e:
        extract_json("no json here")
    assert e.value.code == "BT-CLAUDE-005"


def test_uploaded_paper_is_analysed_and_saved(client, fake, project):
    up = client.post("/api/papers/upload", files=[("files", ("m.pdf", PAPER, "application/pdf"))]).json()["results"][0]
    pid = up["id"]
    t = wait(client, client.post(f"/api/papers/{pid}/analyse").json()["task_id"])
    assert t["status"] == "done", t
    p = Library(project / "research" / "library").get(pid)
    assert p["analysis"]["strategy_family"] == "trend following" and p["analysis"]["replication_difficulty"] == "easy"
    assert p["claims"] == ["Timing cut drawdowns to under 10%"] and p["claims_from_full_text"] is True
    assert "10-month moving average" in (project / "research" / "library" / f"{pid}.md").read_text(encoding="utf-8")
    page = client.get("/research/library").text
    assert "Claude's analysis (" in page and "Hold the asset when price is above its 10-month average" in page and "Analyse again with Claude" in page
    # Claude gets only a read permission for that one file, no shell, no writing, and the prompt comes on stdin
    args = calls(project)[0]["args"]
    allowed = args[args.index("--allowedTools") + 1:]
    assert allowed == [f"Read(./research/library/files/{pid}.txt)"]
    assert "--permission-mode" in args and args[args.index("--permission-mode") + 1] == "dontAsk" and "Bash" not in args[args.index("--allowedTools") + 1:]


def test_analysis_never_overwrites_claims_the_user_typed(client, fake, project):
    lib = Library(project / "research" / "library")
    pid = lib.add("Typed Paper", year=2020, finding="abstract text here", claims=["my own note"])
    t = wait(client, client.post(f"/api/papers/{pid}/analyse").json()["task_id"])
    assert t["status"] == "done"
    p = lib.get(pid)
    assert p["claims"] == ["my own note"] and p["analysis"]["claimed_results"] == ["Timing cut drawdowns to under 10%"]
    assert p["claims_from_full_text"] is False and p["analysis"]["from_full_text"] is False        # abstract only


def test_a_paper_with_nothing_to_read_is_refused_with_a_code(client, fake, project):
    pid = Library(project / "research" / "library").add("Empty", year=2020)
    t = wait(client, client.post(f"/api/papers/{pid}/analyse").json()["task_id"])
    assert t["status"] == "failed" and t["code"] == "BT-CLAUDE-005" and "Drop its PDF" in t["error"]


def test_search_saves_papers_and_finishes_the_request(client, fake, project):
    made = client.post("/api/claude/search", json={"query": "trend following", "notes": "after 2010"}).json()
    assert made["claude"] is True
    t = wait(client, made["task_id"])
    assert t["status"] == "done", t
    lib = Library(project / "research" / "library")
    titles = {p["title"]: p for p in lib.list()}
    assert set(titles) == {"Trend Following: A Test ﬁlter", "Second paper"}                  # the empty title and the non-object were skipped
    assert titles["Second paper"]["url"] == "" and titles["Second paper"]["year"] == 2019            # a non-https link is dropped
    req = Requests(project / "research" / "library").get(made["request"]["id"])
    assert req["status"] == "done" and len(req["papers"]) == 2 and "Replicate the first" in req["summary"]
    html = client.get("/research/requests").text
    assert "Done" in html and "Second paper" in html
    prompt_args = calls(project)[0]["args"]
    allowed = prompt_args[prompt_args.index("--allowedTools") + 1:]
    assert allowed == ["mcp__Consensus", "mcp__claude_ai_Consensus", "ToolSearch"]


def test_a_connector_named_differently_is_allowed_after_one_denial_and_remembered(client, fake, project, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE", "denied")
    t = wait(client, client.post("/api/claude/search", json={"query": "trend following"}).json()["task_id"])
    assert t["status"] == "done", t
    assert "mcp__claude_ai_Consensus__search" in settings.get("claude_extra_tools")
    assert len(calls(project)) == 2
    # the next search allows it from the start
    wait(client, client.post("/api/claude/search", json={"query": "momentum"}).json()["task_id"])
    third = calls(project)[2]["args"]
    assert "mcp__claude_ai_Consensus__search" in third[third.index("--allowedTools") + 1:]


@pytest.mark.parametrize("mode,code", [("no_consensus", "BT-CLAUDE-004"), ("auth", "BT-CLAUDE-003"), ("bad_json", "BT-CLAUDE-005"), ("crash", "BT-CLAUDE-002")])
def test_failures_have_codes_and_leave_the_request_waiting(client, fake, project, monkeypatch, mode, code):
    monkeypatch.setenv("FAKE_CLAUDE", mode)
    made = client.post("/api/claude/search", json={"query": "trend following"}).json()
    t = wait(client, made["task_id"])
    assert t["status"] == "failed" and t["code"] == code, t
    assert Requests(project / "research" / "library").get(made["request"]["id"])["status"] == "pending"
    assert Library(project / "research" / "library").list() == []


def test_a_job_that_takes_too_long_is_stopped(client, fake, project, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE", "slow")
    monkeypatch.setattr(claude_code, "DEFAULT_TIMEOUT", 1)
    t = wait(client, client.post("/api/claude/search", json={"query": "trend following"}).json()["task_id"])
    assert t["status"] == "failed" and t["code"] == "BT-CLAUDE-002" and "stopped" in t["error"]


def test_without_claude_code_the_search_falls_back_to_the_pasted_line(client, project, monkeypatch):
    monkeypatch.setenv("BACKTEST_CLAUDE", "/nonexistent/claude")
    made = client.post("/api/claude/search", json={"query": "trend following"}).json()
    assert made["claude"] is False and "paper-search request" in made["request"]["instruction"] and "code.claude.com" in made["help"]
    r = client.post("/api/papers/x-2020/analyse")
    assert r.status_code == 404                                           # unknown paper
    pid = Library(project / "research" / "library").add("P", year=2020, finding="f")
    r = client.post(f"/api/papers/{pid}/analyse")
    assert r.status_code == 400 and r.json()["code"] == "BT-CLAUDE-001"


def test_invalid_request_text_is_refused_before_anything_runs(client, fake, project):
    r = client.post("/api/claude/search", json={"query": "x"})
    assert r.status_code == 400 and r.json()["code"] == "BT-REQ-001" and not (project / "calls.log").exists()


def test_page_has_the_controls(client):
    html = client.get("/research").text
    assert "auto-analyse" in html and "claude-activity" in html and "claude-status" in html


def analysed_paper(client, project):
    from backtester.research.library import Library
    lib = Library(project / "research" / "library")
    pid = lib.add("Timing", abstract="A moving-average rule.")
    lib.set_analysis(pid, {"summary": "s", "assumptions_needed": ["Which cash rate to use", "Which day to rebalance"]},
                     from_full_text=False)
    return lib, pid


def test_assumptions_are_researched_and_saved_with_checked_sources(client, fake, project):
    lib, pid = analysed_paper(client, project)
    r = client.post(f"/api/papers/{pid}/research", json={"items": [0, 1], "question": "what suits SPY?"})
    assert wait(client, r.json()["task_id"])["status"] == "done"
    res = lib.get(pid)["research"]
    assert [a["assumption"] for a in res["answers"]] == ["Which cash rate to use", "Which day to rebalance"]
    first, second = res["answers"]
    assert first["source"] == "research" and first["links"] == ["https://example.org/a"]
    assert second["source"] == "judgement" and second["links"] == []       # claimed research, but no usable link
    assert res["parameters"] == [{"name": "lookback", "value": 10, "test": [8, 10, 12], "source": "practice",
                                  "for": "Which day to rebalance"}]
    args = calls(project)[-1]["args"]
    allowed = args[args.index("--allowedTools") + 1:]
    assert "WebSearch" in allowed and "mcp__Consensus" in allowed
    assert not any(t in ("WebFetch", "Bash", "Write", "Read") for t in allowed)
    page = client.get("/research").text
    assert "Research these with Claude" in page and "Recommended parameters" in page and "https://example.org/a" in page


def test_researching_one_again_keeps_the_other_and_reanalysis_discards_all(client, fake, project):
    lib, pid = analysed_paper(client, project)
    for items in ([0, 1], [0]):
        wait(client, client.post(f"/api/papers/{pid}/research", json={"items": items}).json()["task_id"])
    assert len(lib.get(pid)["research"]["answers"]) == 2 and len(lib.get(pid)["research"]["parameters"]) == 1
    lib.set_analysis(pid, {"summary": "new"}, from_full_text=False)
    assert "research" not in lib.get(pid)


@pytest.mark.parametrize("items", [[], [7], ["0"], None])
def test_research_needs_a_real_assumption_chosen(client, fake, project, items):
    lib, pid = analysed_paper(client, project)
    assert client.post(f"/api/papers/{pid}/research", json={"items": items}).status_code == 400


def test_a_draft_is_told_the_researched_choices(client, fake, project):
    from backtester.research.claude_jobs import draft_prompt
    lib, pid = analysed_paper(client, project)
    wait(client, client.post(f"/api/papers/{pid}/research", json={"items": [0, 1]}).json()["task_id"])
    p = lib.get(pid)
    prompt = draft_prompt(p, None, p["analysis"])
    assert "Use the 3-month bill" in prompt and "lookback = 10" in prompt and "[8, 10, 12]" in prompt


# The hub and its three specialists: who may use what, and the pipeline with its approval stop.

def noop_run(prompt, **k):
    return {"prompt": prompt, **k}


def ask(name, tools):
    return agents.ask(name, "do it", tools=tools, run=noop_run, cwd=Path("."), log=lambda s: None)


def test_each_specialist_is_held_to_its_own_kind_of_work():
    assert "research specialist" in ask("research", ["WebSearch", "mcp__Consensus", "ToolSearch", "Read(./research/library/a.txt)"])["prompt"]
    ask("coding", ["Read(./strategies/user/a.py)", "Read(./research/library/a.txt)"])
    ask("backtesting", ["Read(./runs/x/metrics.json)", "Read(./__none__)"])
    for name, tool in [("coding", "WebSearch"), ("backtesting", "mcp__Consensus"), ("backtesting", "Read(./strategies/a.py)"),
                       ("research", "Read(./runs/x/metrics.json)"), ("research", "Bash"), ("coding", "Read(./strategies/../secrets)")]:
        with pytest.raises(ValueError):
            ask(name, [tool])


def test_log_lines_name_the_specialist():
    lines = []
    agents.ask("coding", "p", tools=[], run=lambda p, **k: k["log"]("Reading"), cwd=Path("."), log=lines.append)
    assert lines == ["[Coding] Reading"]


def paper(project):
    lib = Library(project / "research" / "library")
    return lib, lib.add("Timing", abstract="Hold SPY above its average.")


def run_pipeline(client, pid):
    return wait(client, client.post(f"/api/papers/{pid}/pipeline").json()["task_id"])


def test_pipeline_researches_then_codes_then_waits_for_approval(client, fake, project):
    lib, pid = paper(project)
    task = run_pipeline(client, pid)
    assert task["status"] == "done"
    state = lib.get(pid)["pipeline"]
    assert state["step"] == "approval" and state["draft"].startswith("strategies/pending/")
    assert (project / state["draft"]).exists() and not list(project.glob("runs/*"))          # nothing ran
    heads = [c["prompt_head"] for c in calls(project)]
    assert ["research specialist" in h for h in heads] == [True, True, False] and "coding specialist" in heads[-1]
    for c in calls(project):
        args = c["args"]
        assert "Agent" in args[args.index("--disallowedTools") + 1:args.index("--allowedTools")]
    assert any(line.startswith("[Research]") for line in task["log"]) and any(line.startswith("[Coding]") for line in task["log"])
    page = client.get("/research").text
    assert "Run the whole pipeline" in page and "Waiting for your approval" in page


def test_rejecting_the_draft_stops_the_pipeline(client, fake, project):
    lib, pid = paper(project)
    run_pipeline(client, pid)
    client.post("/api/strategies/reject", json={"path": lib.get(pid)["pipeline"]["draft"], "confirm": True})
    assert lib.get(pid)["pipeline"]["step"] == "stopped"


def test_a_failed_specialist_stops_the_pipeline_with_the_reason(client, fake, project, monkeypatch):
    lib, pid = paper(project)
    monkeypatch.setenv("FAKE_CLAUDE", "auth")
    assert run_pipeline(client, pid)["status"] == "failed"
    state = lib.get(pid)["pipeline"]
    assert state["step"] == "stopped" and "signed in" in state["message"]


def test_after_approval_the_program_backtests_and_the_backtesting_specialist_reports(client, fake, project, monkeypatch):
    from backtester.web import strategy_store as store
    from backtester.web.jobs import Jobs
    lib, pid = paper(project)
    run_pipeline(client, pid)
    draft = lib.get(pid)["pipeline"]["draft"]
    monkeypatch.setattr(store, "dry_run", lambda *a, **k: None)
    run = project / "runs" / "20270101-000000-T"
    run.mkdir(parents=True)
    for f in ("metrics.json", "validation.json", "meta.json"):
        (run / f).write_text("{}")
    started = []
    monkeypatch.setattr(Jobs, "start", lambda self, form: started.append(form) or "abc123abc123")
    monkeypatch.setattr(Jobs, "status", lambda self, job: {"status": "done", "run_id": run.name})
    wait(client, client.post("/api/strategies/approve", json={"path": draft}).json()["task_id"])
    for _ in range(100):
        state = lib.get(pid)["pipeline"]
        if state["step"] in ("done", "stopped"):
            break
        time.sleep(0.1)
    assert state["step"] == "done" and state["run_id"] == run.name and started[0]["strategy"] == draft.replace("pending", "user")
    assert state["report"]["weaknesses"][0]["issue"] == "Few trades"
    assert "backtesting specialist" in calls(project)[-1]["prompt_head"]
    assert "Few trades" in client.get("/research").text


def test_the_drafting_instructions_use_the_context_as_it_really_is():
    from backtester.engine.strategy import Context
    from backtester.research.claude_jobs import draft_prompt
    prompt = draft_prompt({"title": "t"}, None, {})
    named = re.findall(r"ctx\.(\w+)(\()?", prompt)
    assert {"now", "closes", "cash", "equity"} <= {n for n, _ in named}
    for name, called in named:
        assert bool(called) != isinstance(getattr(Context, name), property), f"ctx.{name} is shown the wrong way"


def test_parameters_are_kept_few():
    from backtester.research.claude_jobs import draft_prompt, research_prompt
    assert "at most two" in draft_prompt({"title": "t"}, None, {})
    assert "not trading costs or position size" in research_prompt({"title": "t"}, None, ["a"], "")
