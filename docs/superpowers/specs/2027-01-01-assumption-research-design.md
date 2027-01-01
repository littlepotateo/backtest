# Research the assumptions: design (short)

## Intent
From a paper's open choices to researched answers and parameter values, so a replicator does not guess them.
Approved by the user on 2027-01-01 ("Build as described").

## What they get
Under "Assumptions a replicator must make": tick the assumptions (all by default), optionally add a question, and Claude
answers each with a choice, why, alternatives, confidence and a source label (this paper, other research, common practice,
Claude's judgement) with links. Below, recommended parameters with values to test. "Draft a strategy" uses them.

## Approaches
- Paper, paper search and web search (chosen): covers practical details; web sources are weaker, which the labels show.
- Paper and paper search only: more reliable, but many practical choices would be judgement.

## Rules
- Values are never chosen from a backtest: the job can read the saved paper and nothing else on the computer.
- Web search only, no page fetching. Replies are checked in Python; only https links are kept; "other research" without a
  link is relabelled as judgement.
- Analysing the paper again discards the research (the assumptions may differ).
- Nothing runs: a draft still needs approval.
