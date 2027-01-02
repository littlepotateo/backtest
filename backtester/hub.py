"""The hub: ordinary code that hands each step to one specialist and passes on only what the next one needs.

A pipeline on a paper: research, coding, the user approves the code, the program backtests it, backtesting reports.
Its state is kept with the paper, so the Research page can show where it is and why it stopped.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable

from backtester.claude_code import ClaudeError
from backtester.research import claude_jobs
from backtester.research.library import Library

JOB_LIMIT = 45 * 60            # seconds a backtest may take before the pipeline gives up waiting


class Hub:
    def __init__(self, root: Path, lib_dir: Path, cache_dir: Path, jobs):
        self.root, self.lib_dir, self.cache_dir, self.jobs = root, lib_dir, cache_dir, jobs
        self._busy: set[str] = set()
        self._lock = threading.Lock()

    def claim(self, pid: str) -> bool:
        """False when a pipeline step for this paper is already running."""
        with self._lock:
            if pid in self._busy:
                return False
            self._busy.add(pid)
            return True

    def _state(self, pid: str, step: str, **more) -> None:
        lib = Library(self.lib_dir)
        old = lib.get(pid).get("pipeline") or {}
        lib.set_pipeline(pid, {**old, "message": "", **more, "step": step})

    def _guard(self, pid: str, work: Callable[[], dict]) -> dict:
        try:
            return work()
        except Exception as e:
            self._state(pid, "stopped", message=str(e)[:600])
            raise
        finally:
            with self._lock:
                self._busy.discard(pid)

    def prepare(self, pid: str, log: Callable[[str], None]) -> dict:
        """Research, then coding; stops for the user's approval."""
        def work() -> dict:
            lib = Library(self.lib_dir)
            lib.set_pipeline(pid, {"step": "research", "message": ""})
            if not lib.get(pid).get("analysis"):
                claude_jobs.analyse_job(self.lib_dir, self.root, pid, log)
            p = lib.get(pid)
            done = {a["assumption"] for a in (p.get("research") or {}).get("answers", [])}
            open_ = [i for i, a in enumerate(p["analysis"].get("assumptions_needed") or []) if a not in done]
            if open_:
                claude_jobs.research_job(self.lib_dir, self.root, pid, open_, "", log)
            self._state(pid, "coding")
            out = claude_jobs.draft_job(self.lib_dir, self.root, self.cache_dir, pid, log)
            if not out["drafted"]:
                self._state(pid, "stopped", message=out["reason"])
                return out
            self._state(pid, "approval", draft=out["path"])
            log("[Hub] Waiting for your approval on the Strategies page. Nothing runs until then.")
            return out
        return self._guard(pid, work)

    def waiting_on(self, draft: str) -> str | None:
        """The paper whose pipeline is waiting for this draft to be approved."""
        for p in Library(self.lib_dir).list():
            state = p.get("pipeline") or {}
            if state.get("step") == "approval" and state.get("draft") == draft:
                return p["id"]
        return None

    def rejected(self, draft: str) -> None:
        pid = self.waiting_on(draft)
        if pid:
            self._state(pid, "stopped", message="You rejected the draft.")

    def finish(self, pid: str, strategy: str, log: Callable[[str], None]) -> dict:
        """After approval: the program backtests, then the backtesting specialist reports."""
        def work() -> dict:
            self._state(pid, "backtest")
            log("[Hub] The program is backtesting the approved strategy.")
            job = self.jobs.start({"strategy": strategy, "start": "", "end": "", "cash": "100000", "benchmark": "",
                                   "risk_free": "0.02", "cost_multiplier": "1"})
            deadline = time.monotonic() + JOB_LIMIT
            while (status := self.jobs.status(job))["status"] == "running":
                if time.monotonic() > deadline:
                    raise ClaudeError("The backtest is still running after 45 minutes; see it under Results.", "BT-CLAUDE-002")
                time.sleep(1)
            if status["status"] != "done":
                raise ClaudeError(f"The backtest did not finish: {status.get('message') or status['status']}", "BT-CLAUDE-002")
            self._state(pid, "review", run_id=status["run_id"])
            report = claude_jobs.review_job(self.root, status["run_id"], log)
            self._state(pid, "done", report=report)
            return {"run": status["run_id"]}
        return self._guard(pid, work)
