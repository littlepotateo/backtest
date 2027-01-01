"""The three Claude specialists. Each is a separate `claude -p` run that may only be given its own kind of work;
`ask` is the one way to start one. What none of them may ever use is in claude_code.NEVER."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

_NOTHING = "Read(./__none__)"

# name: (what it is told it is, the prefixes a tool it is given must start with)
AGENTS = {
    "research": ("You are the research specialist: you read papers and search for evidence. You do not write code or judge backtests.",
                 ("Read(./research/", "WebSearch", "ToolSearch", "mcp__")),
    "coding": ("You are the coding specialist: you write and describe strategy code. You do not search for evidence or run backtests.",
               ("Read(./research/", "Read(./strategies/")),
    "backtesting": ("You are the backtesting specialist: you read the results of backtests the program ran and report on them. "
                    "You do not write code or search for evidence.", ("Read(./runs/",)),
}


def ask(name: str, prompt: str, *, tools: list[str], run: Callable, cwd: Path, log: Callable[[str], None]) -> dict:
    role, allowed = AGENTS[name]
    wrong = [t for t in tools if t != _NOTHING and (".." in t or not t.startswith(allowed))]
    if wrong:
        raise ValueError(f"the {name} specialist may not be given {wrong}")
    label = name.capitalize()
    return run(f"{role}\n\n{prompt}", allowed_tools=tools, cwd=cwd, log=lambda s: log(f"[{label}] {s}"))
