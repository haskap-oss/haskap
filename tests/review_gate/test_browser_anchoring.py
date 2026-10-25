# tests/review_gate/test_browser_anchoring.py
# Purpose: Checks that browser assertions are anchored to the task
#   (harness.specialists.anchoring): a failed assertion tied to no criterion, and both
#   members of a contradicting pair, are the checker's to settle in a correction turn
#   (correct it, or withdraw one tied to no criterion), the result stays incomplete
#   until settled, and assertions tied to a criterion still go to the builder and
#   cannot be withdrawn.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Real sessions: a static site served inside the browser sandbox and headless Chrome;
# the acceptance agent is replaced by its steps through the browser tool's executor,
# and its correction turn by a scripted answer. Synthetic pages and records only. The
# browser tests need HASKAP_BROWSER_TESTS=required and HASKAP_SANDBOX_TESTS=required.

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace

import pytest

from harness.agents.schemas import (
    BrowserAcceptanceOut,
    BrowserCheckOut,
    BrowserCorrectionItemOut,
    BrowserCorrectionOut,
    BrowserWithdrawalOut,
)
from harness.specialists import anchoring, launch, runners, selector_fix

PAGE = """<!doctype html><html><body>
<ul><li>Alpha note</li><li>Beta note</li></ul>
<p id="count">2 notes</p>
</body></html>"""
# What Flask's jsonify sends for a note with accented text: non-ASCII escaped.
API = '{"notes":[{"id":1,"slug":"creme-brulee","text":"Cr\\u00e8me Br\\u00fbl\\u00e9e!"}]}'
LITERAL = '"text":"Crème Brûlée!"'
ESCAPED = '"text":"Cr\\u00e8me Br\\u00fbl\\u00e9e!"'

STEPS = [{"op": "goto", "path": "/"},
         {"op": "assert_text", "selector": "#count", "text": "2 notes"},     # A1: AC1, holds
         {"op": "goto", "path": "/health"},
         {"op": "assert_text", "selector": "body", "text": "ok"},            # A2: guessed route
         {"op": "goto", "path": "/api.json"},
         {"op": "assert_text", "selector": "body", "text": LITERAL},         # A3: the literal
         {"op": "assert_text", "selector": "body", "text": ESCAPED}]         # A4: AC2, holds
TIES = [BrowserCheckOut(criterion="AC1", assertions=["A1"], outcome="checked"),
        BrowserCheckOut(criterion="AC2", assertions=["A4"], outcome="checked")]


# Stand-in browser acceptance specialist: profile browser-acceptance@1 with blocking
# authority, no model, a 120-second timeout.
class Spec:
    # The specialist's profile reference.
    class profile:
        ref = "browser-acceptance@1"

        # The profile's authority kind (blocking).
        class authority:
            kind = "blocking"
    model = None
    timeout_seconds = 120


# Returns a ticket with two criteria: the page shows the note count (AC1) and GET
# /api.json returns each note's text (AC2).
def _ticket():
    return SimpleNamespace(id="T-1", problem="Show notes with their slugs.",
                           definition_of_done="As the criteria say.",
                           acceptance_criteria=("The page says how many notes there are.",
                                                "GET /api.json returns each note's text."))


# Provides (candidate tree, resolved launch record) for PAGE and API served as a
# static site; requires a browser, uses the execution tests' own temporary root, and
# shortens HASKAP_BROWSER_ASSERT_SECONDS to 0.3.
@pytest.fixture
def site(tmp_path, monkeypatch):
    from tests.execution.test_webapp_build import _own_tmp
    from tests.planning.test_specialists import _need_browser

    _need_browser()
    gen = _own_tmp(monkeypatch)
    next(gen)
    monkeypatch.setenv("HASKAP_BROWSER_ASSERT_SECONDS", "0.3")
    tree = tmp_path / "candidate"
    (tree / "site").mkdir(parents=True)
    (tree / "site" / "index.html").write_text(PAGE)
    (tree / "site" / "api.json").write_text(API)
    rec = launch.resolve(tree, {"services": [{"name": "site", "runtime": "static",
                                              "working_directory": "site",
                                              "readiness_path": "/index.html"}], "open_path": "/"})
    try:
        yield tree, rec
    finally:
        with contextlib.suppress(StopIteration):
            next(gen)


# Returns a stand-in acceptance agent: for the session it runs `steps` through the
# real browser executor and answers `checks`; for the correction turn it answers
# `answer` (empty by default). Every message it receives is appended to `asked`.
def _agent(checks, answer=None, asked=None, steps=STEPS):
    # Stand-in traced call: answers the correction turn or runs the browser session.
    async def traced(**kw):
        from harness.agents.browser_tool import BrowserExecutor, HaskapBrowserAction

        if kw["response_schema"] is BrowserCorrectionOut:
            if asked is not None:
                asked.append(kw["message"])
            return answer or BrowserCorrectionOut(), None
        if asked is not None:
            asked.append(kw["message"])
        b = kw["browser"]
        ex = BrowserExecutor(b["app_dir"], b["artifacts"], b["app"], b["seconds"], b["viewport"])
        try:
            for step in steps:
                ex(HaskapBrowserAction(**step))
        finally:
            ex.close()
        return BrowserAcceptanceOut(checks=checks), None
    return traced


# Runs the real browser acceptance for candidate-a in round 2 with `traced`.
# Returns: the specialist result.
def _check(tmp, tree, app, traced):
    return asyncio.run(runners.browser_acceptance(
        traced=traced, ticket=_ticket(), candidate_id="candidate-a", revision="1" * 40,
        app_dir=tree, run_dir=tmp / "run", specialist=Spec, app=app, config=None,
        config_path=None, round_no=2))


# Returns the candidate standing the pipeline derives from this browser result alone
# (an otherwise passing, unreviewed build).
def _status(r):
    from harness.config import GateConfig
    from harness.models import BuildResult, Diff, SuiteResults
    from harness.pipeline import candidate_status

    b = BuildResult(builder_id="b", approach_id="A0", branch="br", model="m", family="f",
                    diff=Diff(patch="p", files=("a.py",), lines_changed=1),
                    test_results=SuiteResults(passed=True, command="t", summary="ok"),
                    worktree_path="/tmp/x")
    failures = [f"{r.label.lower()}: {r.summary}"] if r.blocking else []
    incomplete = [] if r.blocking or r.outcome == "passed" else [f"browser acceptance: {r.outcome}"]
    return candidate_status(b, None, GateConfig(), (), failures, incomplete)


# ------------------------------------------------------------------ units

# Checks that a literal and an escaped form, an HTML entity and its text, or two
# counts of the same elements are found as contradictions, while a page action between
# them, another selector, unrelated text, both holding, or a withdrawn one are not.
def test_contradicting_siblings_are_found_and_nothing_else_is():
    lit = {"id": "A7", "kind": "assert_text", "selector": "body", "expected": LITERAL,
           "passed": False, "matches": 1, "actual": API}
    esc = {"id": "A8", "kind": "assert_text", "selector": "body", "expected": ESCAPED,
           "passed": True, "matches": 1, "actual": API}
    steps = [{"op": "goto", "url": "u/api"}, {"op": "assert_text", "assertion": "A7", "url": "u/api"},
             {"op": "assert_text", "assertion": "A8", "url": "u/api"}]
    [c] = anchoring.contradictions([lit, esc], steps)
    assert c["ids"] == ["A7", "A8"] and "literally and escaped" in c["why"]
    # The same without recorded steps: the same page state is what both saw.
    assert anchoring.contradictions([lit, esc]) == [c]
    # An HTML entity is an escaped form too; two counts of the same elements exclude each other.
    ent = {**esc, "id": "A9", "expected": "Tom &amp; Jerry", "passed": False}
    amp = {**esc, "id": "A10", "expected": "Tom & Jerry"}
    assert anchoring.contradictions([ent, amp])
    n2 = {"id": "A11", "kind": "assert_count", "selector": "li", "expected": 2, "passed": True,
          "actual": 2}
    n3 = {**n2, "id": "A12", "expected": 3, "passed": False}
    assert anchoring.contradictions([n2, n3])[0]["ids"] == ["A11", "A12"]
    # Not a contradiction: a page action between them, another selector, an
    # unrelated text, or both holding.
    moved = [{"op": "assert_text", "assertion": "A7", "url": "u/api"}, {"op": "click"},
             {"op": "assert_text", "assertion": "A8", "url": "u/api"}]
    assert anchoring.contradictions([lit, esc], moved) == []
    assert anchoring.contradictions([lit, {**esc, "selector": "pre"}], steps) == []
    assert anchoring.contradictions([lit, {**esc, "expected": '"slug":"x"'}], steps) == []
    assert anchoring.contradictions([{**lit, "passed": True}, esc], steps) == []
    # A withdrawn one no longer stands, nor counts as held against a replay.
    assert anchoring.contradictions([{**lit, "withdrawn": {"reason": "r"}}, esc], steps) == []
    from harness.specialists import replay_agreement

    gone = {**esc, "withdrawn": {"reason": "r"}, "replay": {"by": "replay", "passed": False}}
    assert replay_agreement.disagreements([gone]) == []


# Checks that ties are read from every check, that no checks or checks naming no
# assertion give unknown ties (None), and that nothing is pending without known ties.
def test_ties_are_read_from_every_check_and_unknown_without_any():
    answer = {"checks": [{"criterion": "AC2", "assertions": ["A3"], "outcome": "not_checked"},
                         {"criterion": "AC3", "assertions": ["A6", "A8"], "outcome": "checked"}]}
    assert anchoring.tied(answer) == {"A3": ["AC2"], "A6": ["AC3"], "A8": ["AC3"]}
    # No checks recorded: nothing is taken as tied to no criterion.
    assert anchoring.tied(None) is None and anchoring.tied({"observations": []}) is None
    # Nor when no check names an assertion: an agent cannot clear a
    # candidate's failures by tying nothing.
    assert anchoring.tied({"checks": [{"criterion": "AC1", "assertions": []}]}) is None
    failing = [{"id": "A1", "kind": "assert_text", "passed": False, "matches": 1}]
    assert anchoring.pending(failing, None) == []
    assert [a["id"] for a in anchoring.pending(failing, {})] == ["A1"]


# Checks that needs_turn is true for a record with unsettled checker-side failures
# made before the anchoring turn, without writing to it, and false once the turn was
# given or when the failure is tied to a criterion.
def test_a_record_made_before_the_turn_needs_it_and_one_given_it_does_not():
    rec = {"outcome": "failed", "answer": {"checks": [
        {"criterion": "AC3", "assertions": ["A8"], "outcome": "checked"}]},
           "assertions": [
               {"id": "A7", "kind": "assert_text", "selector": "body", "expected": LITERAL,
                "passed": False, "matches": 1, "actual": API, "route": "builder"},
               {"id": "A8", "kind": "assert_text", "selector": "body", "expected": ESCAPED,
                "passed": True, "matches": 1, "actual": API},
               {"id": "A15", "kind": "assert_text", "selector": "body", "expected": "ok",
                "passed": False, "matches": 1, "actual": "Not Found", "route": "builder"}]}
    assert anchoring.needs_turn(rec)
    assert "contradiction" not in rec["assertions"][0], "needs_turn wrote to the record"
    given = {**rec, "assertions": [{**a, "anchor_turn": {"round": 2, "answered": "asked"}}
                                   for a in rec["assertions"]]}
    assert not anchoring.needs_turn(given)
    # A failure tied to a criterion is the builder's: nothing to give back.
    linked = {**rec, "answer": {"checks": [{"criterion": "AC5", "assertions": ["A7", "A8", "A15"],
                                            "outcome": "checked"}]},
              "assertions": [rec["assertions"][2]]}
    assert not anchoring.needs_turn(linked)


# ------------------------------------------------------------- real sessions

# Checks that an unlinked failure (A2) and a contradiction (A3 against A4) make the
# result incomplete and the checker's (no failed check, not eligible, nothing for the
# builder to change), and that the author was asked once with the rules.
def test_unlinked_and_contradicting_failures_go_to_the_checker_not_the_builder(site, tmp_path):
    tree, app = site
    asked: list[str] = []
    r = _check(tmp_path, tree, app, _agent(TIES, asked=asked))
    by = {a["id"]: a for a in r.assertions}
    assert by["A1"]["passed"] and by["A4"]["passed"]
    assert not by["A2"]["passed"] and by["A2"]["target"] == "found"
    assert not by["A3"]["passed"] and by["A3"]["target"] == "found"

    # The checker's, not the candidate's: incomplete, not failed, not a pass.
    assert r.outcome == "incomplete" and not r.blocking, r.summary
    assert r.classification == anchoring.CLASSIFICATION
    assert by["A2"]["route"] == by["A3"]["route"] == selector_fix.CHECKER
    assert by["A2"]["unlinked"] and by["A3"]["contradiction"]["with"] == "A4"
    assert "A2 is tied to no criterion" in r.summary, r.summary
    assert "A3 contradicts A4" in r.summary and "neither corrected nor withdrew" in r.summary
    # The pipeline: never a failed check, kept from approval as incomplete.
    st = _status(r)
    assert st.state != "failed_check" and not st.eligible, st
    assert "check incomplete: browser acceptance: incomplete" in st.reasons, st
    # The loop judge files it as the checker's, never the builder's repair.
    from harness.loop import judge

    hooks = SimpleNamespace(results={"candidate-a": [r]})
    assert judge.checker_side("required_check:browser_acceptance", hooks, "candidate-a")
    # The builder is told nothing to change.
    brief = r.brief()
    assert "the checker's to settle, not a change to make" in brief

    # The author was asked once, with the rules.
    [session, turn] = asked
    assert runners.ANCHOR_BRIEF in session
    assert anchoring.HEAD in turn and "A2: assert_text" in turn and "A3: assert_text" in turn
    assert "you tied it to no criterion" in turn and "it contradicts A4" in turn
    assert "A1:" not in turn.split(anchoring.HEAD)[1]
    assert "cannot be withdrawn" in turn


# Checks that withdrawing A2 and A3 with reasons passes the check, the summary, brief,
# evidence and reviewer block say they were withdrawn, and nothing counts against the
# candidate.
def test_withdrawn_unlinked_assertions_leave_a_pass_that_says_so(site, tmp_path):
    tree, app = site
    answer = BrowserCorrectionOut(withdrawn=[
        BrowserWithdrawalOut(assertion="A2", reason="the task names no /health route"),
        BrowserWithdrawalOut(assertion="A3", reason="the API escapes non-ASCII; A4 checks it")])
    r = _check(tmp_path, tree, app, _agent(TIES, answer))
    assert r.outcome == "passed" and not r.blocking, r.summary
    assert r.summary.startswith("2 of 4 assertions held, and the other 2 were withdrawn."), r.summary
    assert "A2 (the task names no /health route)" in r.summary
    assert "All 4" not in r.summary
    rows = [c for c in r.corrections if c["result"] == "withdrawn"]
    assert [c["assertion"] for c in rows] == ["A2", "A3"] and all(c["reason"] for c in rows)
    by = {a["id"]: a for a in r.assertions}
    assert by["A2"]["withdrawn"]["reason"] == "the task names no /health route"
    assert any("withdrawn by its author" in e for e in r.evidence)
    assert "assertion A2 withdrawn by its author" in r.brief()
    # A reviewer given this result reads them as withdrawn, not failed.
    from harness.specialists import review_evidence

    block = review_evidence.browser_block(r)
    assert "4 assertion(s): 2 held, 2 withdrawn." in block, block
    assert ("withdrawn by the acceptance agent, tied to no criterion (the task names no /health "
            "route): not counted") in block and "FAILED" not in block
    assert not any("browser" in x for x in _status(r).reasons)


# Checks that withdrawals or expected-value changes of assertions tied to a criterion
# are rejected, while withdrawing unlinked A3 ends the contradiction and A4's tied
# failure goes to the builder.
def test_only_an_unlinked_assertion_can_be_withdrawn(site, tmp_path):
    tree, app = site
    steps = [*STEPS[:5],
             {"op": "assert_text", "selector": "body", "text": ESCAPED},        # A3, holds
             {"op": "assert_text", "selector": "body", "text": LITERAL}]        # A4: AC2, fails
    answer = BrowserCorrectionOut(withdrawn=[
        BrowserWithdrawalOut(assertion="A4", reason="the literal is wrong"),
        BrowserWithdrawalOut(assertion="A1", reason="not needed"),
        BrowserWithdrawalOut(assertion="A3", reason="AC2 is checked by A4"),
        BrowserWithdrawalOut(assertion="A2", reason="no such route in the task")],
        corrections=[BrowserCorrectionItemOut(assertion="A4", selector="body", expected=ESCAPED,
                                              reason="the API escapes it")])
    r = _check(tmp_path, tree, app, _agent(TIES, answer, steps=steps))
    by = {a["id"]: a for a in r.assertions}
    rejected = {(c["assertion"], c["rejected"]) for c in r.corrections if c["result"] == "rejected"}
    assert ("A4", "it is tied to AC2: an assertion tied to a criterion cannot be withdrawn") \
        in rejected
    assert ("A4", "it changes the expected value of an assertion tied to AC2") in rejected
    assert ("A1", "it is tied to AC1: an assertion tied to a criterion cannot be withdrawn") \
        in rejected
    assert not by["A4"].get("withdrawn") and not by["A1"].get("withdrawn")
    assert by["A4"]["expected"] == LITERAL
    assert by["A3"]["withdrawn"] and by["A2"]["withdrawn"]
    # The contradiction is gone with A3; A4, tied to AC2, failing, is the candidate's.
    assert "contradiction" not in by["A4"]
    assert by["A4"]["route"] == selector_fix.BUILDER
    assert r.outcome == "failed" and r.blocking and r.classification == "application", r.summary
    assert _status(r).state == "failed_check"


# Checks that an unlinked assertion whose expected value is corrected is replayed by
# Haskap and holds, recorded as an anchoring correction, and not worded as a selector
# correction.
def test_an_unlinked_assertion_corrected_is_replayed_and_counts(site, tmp_path):
    tree, app = site
    answer = BrowserCorrectionOut(
        corrections=[BrowserCorrectionItemOut(assertion="A3", selector="body", expected=ESCAPED,
                                              reason="the API escapes non-ASCII text")],
        withdrawn=[BrowserWithdrawalOut(assertion="A2", reason="no such route in the task")])
    r = _check(tmp_path, tree, app, _agent(TIES, answer))
    by = {a["id"]: a for a in r.assertions}
    assert by["A3"]["passed"] and by["A3"]["expected"] == ESCAPED
    assert by["A3"]["corrected"]["expected_from"] == LITERAL
    [row] = [c for c in r.corrections if c.get("anchoring")]
    assert (row["result"], row["old_expected"], row["new_expected"], row["rerun_by"]) == \
        ("passed", LITERAL, ESCAPED, "haskap")
    assert r.outcome == "passed", r.summary
    assert "(A3) were corrected by their author and replayed by Haskap: A3 held" in r.summary
    # The selector turn's words do not claim it.
    assert "whose selector matched nothing" not in r.summary
    assert selector_fix.turn_of(r.assertions)["state"] == "none"
    assert anchoring.turn_of(r.assertions)["state"] == "asked"
    from harness.specialists import review_evidence

    block = review_evidence.browser_block(r)
    assert "its first expected value" in block and "matched nothing" not in block, block


# Checks that a failure tied to a criterion fails the check and goes to the builder,
# while the unlinked one beside it is the checker's and is the only one offered.
def test_a_failure_tied_to_a_criterion_still_goes_to_the_builder(site, tmp_path):
    tree, app = site
    steps = [{"op": "goto", "path": "/"},
             {"op": "assert_text", "selector": "#count", "text": "3 notes"},     # A1: AC1, fails
             {"op": "goto", "path": "/health"},
             {"op": "assert_text", "selector": "body", "text": "ok"}]            # A2: unlinked
    asked: list[str] = []
    r = _check(tmp_path, tree, app, _agent(TIES[:1], asked=asked, steps=steps))
    by = {a["id"]: a for a in r.assertions}
    assert by["A1"]["route"] == selector_fix.BUILDER and by["A2"]["route"] == selector_fix.CHECKER
    assert r.outcome == "failed" and r.blocking and r.classification == "application"
    assert r.summary.startswith("1 of 2 assertions failed (and 1 more the checker's to settle"), \
        r.summary
    brief = r.brief()
    assert "assertion A1 failed" in brief and "It is tied to no criterion" in brief
    assert _status(r).state == "failed_check"
    # Offered to the author: A2 only.
    assert "A1:" not in asked[-1].split(anchoring.HEAD)[1]
