# Dashboard Redesign Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans.

**Goal:** Trading-desk dashboard with an inspection-style verdict on each result.

**Architecture:** A pure function turns a saved validation into check rows and a verdict; templates render it.
Tabs are progressive enhancement: without the script every section shows.

**Tech Stack:** FastAPI, Jinja2, Plotly (from the installed package), plain CSS and JavaScript.

**Spec:** docs/superpowers/specs/2026-12-22-dashboard-redesign-design.md

## Global Constraints
- Strategy is chart series 1 (blue), benchmark series 2 (orange); validated for light and dark.
- No JavaScript build, no new dependency. `pytest` passes before each commit.
- Look at every changed page in a browser before calling it done.

## Review Focus
- A finding whose test name the checklist does not know: it must still appear and still fail the verdict.
- A run never validated: "Not checked", never "Passed".
- A hidden tab's chart drawn at zero width: it must resize when the tab opens.
- A stored light-theme choice: no dark flash, and charts use the light colours.
- A long strategy name or a narrow window: no sideways page scroll.

### Task 1: Check rows and verdict
**Files:** Create `backtester/web/checks.py`, `tests/test_web_checks.py`.
**Produces:** `check_rows(validation: dict | None) -> list[dict]` (`name`, `status` in fail|warn|pass|skip, `result`, `detail`);
`verdict_state(validation) -> dict` (`state` in failed|caution|passed|unchecked, `word`, `summary`, `tally` {fail,warn,pass,skip}, `rows`).
- [ ] Failing tests for each verdict rule and each review-focus line; then implement; run; commit.

### Task 2: Shell and theme
**Files:** Modify `templates/base.html`, `static/style.css`, `static/app.js`.
- [ ] Tests: the theme is set in `<head>` before the stylesheet paints; "New backtest" is the header button.
- [ ] Dark by default, `data-theme="light"` for light; `tokens().dark` follows the attribute. Run the palette validator on both surfaces.

### Task 3: Results page
**Files:** Modify `templates/run.html`, `web/app.py` (pass `verdict_state`, benchmark statistics), `static/app.js` (tabs), `static/style.css`.
- [ ] Tests: the verdict band precedes the charts; tabs overview, monthly, robustness, trades, explanation; surfaces tab only for option runs; unvalidated run says "Not checked".
- [ ] Implement, keep every existing section, id and button.

### Task 4: Lists, manual, browser check
**Files:** Modify `web/data.py` (`list_runs` adds `verdict`), `templates/home.html`, `templates/runs.html`, `docs/user-manual.md`.
- [ ] Tests: both lists show the verdict word. Then screenshot every page, dark and light, wide and narrow.
