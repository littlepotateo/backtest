"""The checklist and verdict shown on a result, worked out from its saved validation. Display only.

Failed: any serious finding. Caution: a moderate finding, or a test that did not run. Passed: every test ran and
none raised a serious or moderate finding. Data notes are about the price data, not the strategy, and do not count.
"""

from __future__ import annotations

# name shown, the flag's test name, whether the validation holds its result, the test that produces it
CHECKS = [
    ("Look-ahead", "look-ahead", lambda v: "checks" in v, "checks"),
    ("Performance", "performance", lambda v: True, None),
    ("Trades", "trades", lambda v: True, None),
    ("Walk-forward", "walk-forward", lambda v: "walkforward" in v, "walkforward"),
    ("Parameter stability", "sensitivity", lambda v: "sensitivity" in v, "sensitivity"),
    ("Significance", "significance", lambda v: "overfitting" in v, "overfitting"),
    ("Overfitting odds", "overfitting", lambda v: bool(v.get("overfitting", {}).get("pbo")), "overfitting"),
    ("Trading costs", "costs", lambda v: "costs" in v, "costs"),
    ("Monte Carlo", "monte-carlo", lambda v: "montecarlo" in v, "montecarlo"),
    ("Position size", "kelly", lambda v: "kelly" in v, "kelly"),
    ("Market conditions", "regimes", lambda v: "regimes" in v, "regimes"),
]
SEVERITY = {"high": 0, "medium": 1, "info": 2}
WORDS = {"fail": "Failed", "warn": "Caution", "pass": "Passed", "skip": "Not run"}
ORDER = {"fail": 0, "warn": 1, "pass": 2, "skip": 3}


def _skip_reason(v: dict, name: str, test: str | None) -> str:
    skipped = v.get("skipped", {})
    if test and test not in v.get("tests_run", []):
        return "not selected for this run"
    if name == "Overfitting odds" and "pbo" in skipped:
        return skipped["pbo"]
    return skipped.get(test) or "the strategy declares no parameter grid"


def _passed_detail(v: dict, name: str) -> str:
    if name == "Trading costs":
        levels = {r["cost_multiplier"]: r["total_return"] for r in v["costs"].get("levels", [])}
        if 2.0 in levels and 3.0 in levels:
            return f"Total return {levels[2.0]:.0%} at double costs, {levels[3.0]:.0%} at triple."
    return "No concern found."


def check_rows(validation: dict | None) -> list[dict]:
    if not validation:
        return []
    v = validation
    found: dict[str, list[dict]] = {}
    for f in v.get("flags", []):
        if f.get("kind", "finding") == "finding":
            found.setdefault(f["test"], []).append(f)
    known = list(CHECKS)
    if "option_pricing" in v:
        known.append(("Option pricing", "option pricing", lambda v: True, None))
    names = {key for _, key, _, _ in known}
    # A finding from a test this list does not know still has to be seen.
    known += [(key[:1].upper() + key[1:], key, lambda v: True, None) for key in found if key not in names]
    rows = []
    for name, key, ran, test in known:
        mine = sorted(found.get(key, []), key=lambda f: SEVERITY[f["severity"]])
        worst = mine[0]["severity"] if mine else None
        concerns = [f for f in mine if f["severity"] != "info"]
        if worst in ("high", "medium"):
            status = "fail" if worst == "high" else "warn"
            detail = concerns[0]["message"] + (f" (and {len(concerns) - 1} more)" if len(concerns) > 1 else "")
        elif not ran(v):
            status, why = "skip", _skip_reason(v, name, test)
            detail = why[:1].upper() + why[1:] + "."
        else:
            status, detail = "pass", mine[0]["message"] if mine else _passed_detail(v, name)
        rows.append({"name": name, "status": status, "result": WORDS[status], "detail": detail})
    return sorted(rows, key=lambda r: ORDER[r["status"]])


def verdict_state(validation: dict | None) -> dict:
    rows = check_rows(validation)
    tally = {s: sum(r["status"] == s for r in rows) for s in WORDS}
    if not validation:
        state, word, summary = "unchecked", "Not checked", "The robustness tests have not been run on this result."
    elif tally["fail"]:
        names = ", ".join(r["name"] for r in rows if r["status"] == "fail")
        state, word, summary = "failed", "Failed", f"Serious concern: {names}. Do not rely on these numbers."
    elif tally["warn"] or tally["skip"]:
        state, word = "caution", "Caution"
        summary = (f"Moderate concerns: {tally['warn']}. Tests not run: {tally['skip']}. "
                   "Read them before relying on this result.")
    else:
        state, word = "passed", "Passed"
        summary = "Every test ran and none raised a concern. This is still not a forecast."
    return {"state": state, "word": word, "summary": summary, "tally": tally, "rows": rows}
