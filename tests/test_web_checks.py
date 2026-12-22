"""The verdict shown on a result: which checks failed, which passed and which never ran."""

from backtester.analysis.findings import CHEAP_TESTS
from backtester.web.checks import check_rows, verdict_state


def flag(severity, test, message="m", kind="finding"):
    return {"severity": severity, "test": test, "message": message, "kind": kind}


def full(flags=(), **extra):
    """A validation in which every test ran."""
    v = {"tests_run": list(CHEAP_TESTS), "skipped": {}, "flags": list(flags),
         "checks": {"lookahead": {"passed": True}}, "walkforward": {}, "sensitivity": {}, "montecarlo": {},
         "kelly": {}, "overfitting": {"pbo": {"pbo": 0.1}}, "regimes": {}, "costs": {}}
    v.update(extra)
    return v


def row(v, name):
    return next(r for r in check_rows(v) if r["name"] == name)


def test_everything_ran_and_nothing_flagged_is_passed():
    s = verdict_state(full())
    assert s["state"] == "passed" and s["word"] == "Passed"
    assert s["tally"]["fail"] == s["tally"]["warn"] == s["tally"]["skip"] == 0 and s["tally"]["pass"] == len(s["rows"])


def test_a_serious_finding_fails_and_is_listed_first():
    s = verdict_state(full([flag("high", "look-ahead", "uses the future")]))
    assert s["state"] == "failed" and s["rows"][0]["name"] == "Look-ahead"
    assert s["rows"][0]["status"] == "fail" and s["rows"][0]["detail"] == "uses the future"
    assert "Look-ahead" in s["summary"]


def test_a_moderate_finding_is_caution():
    s = verdict_state(full([flag("medium", "costs")]))
    assert s["state"] == "caution" and s["tally"]["warn"] == 1


def test_a_skipped_test_is_caution_with_its_reason():
    v = full(skipped={"walkforward": "not enough data for walk-forward windows"})
    del v["walkforward"]
    assert verdict_state(v)["state"] == "caution"
    r = row(v, "Walk-forward")
    assert r["status"] == "skip" and r["detail"] == "Not enough data for walk-forward windows."


def test_skipped_overfitting_odds_is_counted():
    v = full(skipped={"pbo": "needs at least 10 configurations (have 3)"}, overfitting={})
    assert row(v, "Overfitting odds")["status"] == "skip" and verdict_state(v)["state"] == "caution"


def test_a_test_not_selected_counts_as_not_run():
    v = full(tests_run=["checks"])
    del v["costs"]
    assert row(v, "Trading costs")["status"] == "skip" and row(v, "Trading costs")["detail"] == "Not selected for this run."


def test_info_findings_and_data_notes_do_not_lower_the_verdict():
    s = verdict_state(full([flag("info", "performance"), flag("medium", "data", kind="data_note")]))
    assert s["state"] == "passed"


def test_an_unknown_test_name_is_still_shown_and_still_fails():
    s = verdict_state(full([flag("high", "something new", "odd")]))
    assert s["state"] == "failed" and any(r["name"] == "Something new" and r["status"] == "fail" for r in s["rows"])


def test_more_than_one_finding_in_a_check_is_counted():
    r = row(full([flag("medium", "trades", "a"), flag("high", "trades", "b")]), "Trades")
    assert r["status"] == "fail" and r["detail"] == "b (and 1 more)"


def test_a_run_never_validated_is_not_checked():
    s = verdict_state(None)
    assert s["state"] == "unchecked" and s["word"] == "Not checked" and s["rows"] == []
