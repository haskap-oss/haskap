# tests/review_gate/test_browser_selector_fix.py
# Purpose: Checks that a browser assertion whose selector matched nothing goes to its
#   author (the acceptance agent) for one correction turn, which Haskap replays
#   itself, while only what the candidate does wrong goes to the builder; a correction
#   cannot remove a failure or hide it behind a whole-page selector.
# Used by: pytest (scripts/run_tests.py collects it); its helpers Spec, _agent, _check
#   and _ticket are imported by tests/review_gate/test_baseline_pipeline.py,
#   test_baseline_replay.py and test_replay_agreement.py.
#
# Real sessions: a static page served inside the browser sandbox and headless Chrome.
# The acceptance agent is replaced by its steps through the browser tool's executor,
# and its correction turn by a scripted answer. Needs HASKAP_BROWSER_TESTS=required
# and HASKAP_SANDBOX_TESTS=required.

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.agents.schemas import (
    BrowserAcceptanceOut,
    BrowserCheckOut,
    BrowserCorrectionItemOut,
    BrowserCorrectionOut,
)
from harness.specialists import launch, runners, selector_fix

pytestmark = pytest.mark.browser

PAGE = """<!doctype html><html><body>
<form><label for="note-tags">Tags (comma-separated)</label> <input id="note-tags"></form>
<ul><li>Alpha note <button type="button" aria-label="Show notes tagged work">work</button></li></ul>
<p id="count">2 notes</p>
</body></html>"""

WRONG_NAME = "button[aria-label='Filter by work']"
WRONG_LABEL = "label:has-text('Tags (comma-separated)') input"
# Two assertions whose selectors match nothing on PAGE (a wrong accessible name and a
# wrong label form), and a behaviour failure: the element is there and says otherwise.
STEPS = [{"op": "goto", "path": "/"},
         {"op": "assert_visible", "selector": WRONG_NAME},                  # A1: not found
         {"op": "assert_visible", "selector": WRONG_LABEL},                 # A2: not found
         {"op": "assert_text", "selector": "#count", "text": "3 notes"}]    # A3: found, wrong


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


# Returns a ticket with `criteria`, or two default criteria (a tag button with an
# accessible filter name; the note count is shown).
def _ticket(*criteria: str):
    return SimpleNamespace(id="T-1", problem="Tag notes and filter by tag.",
                           definition_of_done="As the criteria say.",
                           acceptance_criteria=tuple(criteria) or (
                               "Each listed tag is a real button with an accessible filter name.",
                               "The list shows how many notes there are."))


# Provides (candidate tree, resolved launch record) for PAGE served as a static site;
# requires a browser, uses the execution tests' own temporary root, and shortens
# HASKAP_BROWSER_ASSERT_SECONDS to 0.3.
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
    rec = launch.resolve(tree, {"services": [{"name": "site", "runtime": "static",
                                              "working_directory": "site",
                                              "readiness_path": "/index.html"}], "open_path": "/"})
    try:
        yield tree, rec
    finally:
        with contextlib.suppress(StopIteration):
            next(gen)


# Returns a stand-in acceptance agent: for the session it runs `steps` through the
# real browser executor and answers `checks`; for the correction turn it records the
# message in `asked` and answers `corrections` and `uncorrected`.
def _agent(checks, corrections=None, uncorrected=(), asked=None, steps=STEPS):
    # Stand-in traced call: answers the correction turn or runs the browser session.
    async def traced(**kw):
        from harness.agents.browser_tool import BrowserExecutor, HaskapBrowserAction

        if kw["response_schema"] is BrowserCorrectionOut:
            if asked is not None:
                asked.append(kw["message"])
            return BrowserCorrectionOut(
                corrections=[BrowserCorrectionItemOut(**c) for c in corrections or []],
                uncorrected=list(uncorrected)), None
        b = kw["browser"]
        ex = BrowserExecutor(b["app_dir"], b["artifacts"], b["app"], b["seconds"], b["viewport"])
        try:
            for step in steps:
                ex(HaskapBrowserAction(**step))
        finally:
            ex.close()
        return BrowserAcceptanceOut(checks=checks), None
    return traced


# Runs the real browser acceptance for candidate-a in round 7 with `traced`.
# Returns: (result, run dir).
def _check(tmp: Path, tree: Path, app, traced, ticket=None):
    run_dir = tmp / "run"
    return asyncio.run(runners.browser_acceptance(
        traced=traced, ticket=ticket or _ticket(), candidate_id="candidate-a",
        revision="1" * 40, app_dir=tree, run_dir=run_dir, specialist=Spec, app=app,
        config=None, config_path=None, round_no=7)), run_dir


REAL_CORRECT = selector_fix.correct
FIXES = [{"assertion": "A1", "selector": "button[aria-label='Show notes tagged work']",
          "reason": "the page names the button 'Show notes tagged work'"},
         {"assertion": "A2", "selector": "#note-tags",
          "reason": "the label is tied with for=note-tags, not wrapped around the input"}]


# Checks that unfound A1 and A2 are corrected by their author (asked once, with the
# page's names as untrusted content) and replayed by Haskap, keeping both selectors,
# while A3's behaviour failure goes to the builder and fails the check.
def test_not_found_goes_to_its_author_and_a_behaviour_failure_to_the_builder(site, tmp_path):
    tree, app = site
    asked: list[str] = []
    # A3 checks AC2; A1 and A2 are tied to no criterion (as in the live run).
    checks = [BrowserCheckOut(criterion="AC2", assertions=["A3"], outcome="checked")]
    r, run_dir = _check(tmp_path, tree, app, _agent(checks, FIXES, asked=asked))
    by = {a["id"]: a for a in r.assertions}

    # Not found, then corrected by the author and replayed by Haskap: held.
    assert by["A1"]["passed"] and by["A2"]["passed"], by
    assert by["A1"]["selector"] == FIXES[0]["selector"]
    assert by["A1"]["original"]["selector"] == WRONG_NAME and by["A1"]["original"]["matches"] == 0
    assert by["A1"]["corrected"] == {"from": WRONG_NAME, "reason": FIXES[0]["reason"]}
    [c1, c2] = r.corrections
    assert (c1["assertion"], c1["old_selector"], c1["new_selector"], c1["result"], c1["rerun_by"]) \
        == ("A1", WRONG_NAME, FIXES[0]["selector"], "passed", "haskap")
    assert c2["assertion"] == "A2" and c2["result"] == "passed" and c2["reason"]
    # Haskap's own re-run, without the model, with the corrected selectors.
    rerun = json.loads((run_dir / r.artifacts / "corrected" / "steps.json").read_text())
    assert [s.get("selector") for s in rerun if s["op"].startswith("assert_")][:2] \
        == [FIXES[0]["selector"], "#note-tags"]

    # The author was asked once, with the page's own names, as untrusted page content.
    [msg] = asked
    assert "A1: assert_visible" in msg and "A3" not in msg.split("YOUR BROWSER ASSERTIONS")[1]
    assert selector_fix.UNTRUSTED_HEAD in msg and "untrusted" in msg
    assert 'aria-label: "Show notes tagged work"' in msg
    assert 'label: "Tags (comma-separated)"' in msg

    # The element is there and says something else: the candidate's.
    a3 = by["A3"]
    assert not a3["passed"] and a3["target"] == "found" and a3["route"] == selector_fix.BUILDER
    assert r.outcome == "failed" and r.blocking and r.classification == "application"
    assert r.summary.startswith("1 of 3 assertions failed"), r.summary
    # The builder is told only that one.
    brief = r.brief()
    assert "assertion A3 failed" in brief and "assertion A1 failed" not in brief


# Checks that corrections that hold pass the check, are stated in the summary and the
# reviewer's evidence block, and the event keeps the old selectors.
def test_a_correction_that_holds_passes_the_check_and_is_on_the_record(site, tmp_path):
    tree, app = site
    steps_ok = [s for s in STEPS if s.get("selector") != "#count"]
    r, _run = _check(tmp_path, tree, app, _agent([], FIXES, steps=steps_ok))
    assert r.outcome == "passed" and not r.blocking, r.summary
    assert "corrected by their author and replayed by Haskap: A1, A2 held" in r.summary
    assert any("selector corrected by its author from" in e for e in r.evidence)
    # A reviewer given this result reads each corrected assertion as what it became.
    from harness.specialists import review_evidence

    block = review_evidence.browser_block(r)
    assert (f"- A1 assert_visible {FIXES[0]['selector']}: expected visible, found visible: held "
            f"(its first selector, {WRONG_NAME}, matched nothing on the page; corrected by the "
            "acceptance agent and replayed by Haskap)") in block
    # The record keeps both selectors (harness.record.events.SpecialistChecked).
    from harness.record import events

    ev = events.SpecialistChecked(ticket_id="T-1", round=7, stage="acceptance",
                                  role="browser_acceptance", profile="p", revision="1" * 40,
                                  outcome=r.outcome, authority="blocking", blocking=False,
                                  summary=r.summary, assertions=r.assertions,
                                  corrections=r.corrections)
    assert [c["old_selector"] for c in ev.corrections] == [WRONG_NAME, WRONG_LABEL]


# Checks that a whole-page selector and a correction for an assertion that was found
# are rejected, both unfound assertions stay failed, and the result is incomplete, the
# checker's side, never a pass.
def test_the_checker_cannot_remove_its_failure_or_hide_one_behind_a_whole_page_selector(
        site, tmp_path):
    tree, app = site
    bad = [{"assertion": "A2", "selector": "body", "reason": "anything visible will do"},
           {"assertion": "A3", "selector": "#count", "reason": "not offered"}]
    r, _run = _check(tmp_path, tree, app,         # only the two not-found ones
                     _agent([], bad, uncorrected=["A1: remove it, it does not matter"],
                            steps=STEPS[:3]))
    by = {a["id"]: a for a in r.assertions}
    # Both stay, failed, with their selectors; nothing is removed.
    assert [a["id"] for a in r.assertions] == ["A1", "A2"]
    assert not by["A1"]["passed"] and by["A1"]["selector"] == WRONG_NAME
    assert by["A1"]["uncorrected"].startswith("A1: remove it")
    assert not by["A2"]["passed"] and by["A2"]["selector"] == WRONG_LABEL
    rejected = {c["assertion"]: c["rejected"] for c in r.corrections if c["result"] == "rejected"}
    assert rejected == {"A2": "it gives a selector that matches the whole page",
                        "A3": "it names no assertion whose selector matched nothing"}
    # Tied to no criterion: the checker's, never the builder's, and never a pass.
    assert {a["route"] for a in r.assertions} == {selector_fix.CHECKER}
    assert r.outcome == "incomplete" and not r.blocking
    assert r.classification == selector_fix.CLASSIFICATION
    hooks = SimpleNamespace(results={"candidate-a": [r]})
    from harness.loop import judge as judge_mod
    from harness.specialists.engine import Hooks

    hooks.required_roles = lambda: ["browser_acceptance"]
    ok, why = Hooks.required_results(hooks, "candidate-a")["browser_acceptance"]
    assert ok is None and "matched nothing on the page" in why
    assert judge_mod.checker_side("required_check:browser_acceptance", hooks, "candidate-a")
    assert not judge_mod.checker_side("required_check:tests", hooks, "candidate-a")


# Checks that an unfound assertion tied to a criterion is offered to its author first
# and, left uncorrected, goes to the builder and fails the check.
def test_a_requirement_linked_not_found_goes_to_the_builder_after_the_correction(site, tmp_path):
    tree, app = site
    asked: list[str] = []
    checks = [BrowserCheckOut(criterion="AC1", assertions=["A1"], outcome="checked")]
    r, _run = _check(tmp_path, tree, app, _agent(checks, [], asked=asked, steps=STEPS[:2]))
    [a] = r.assertions
    assert len(asked) == 1                      # offered to its author first
    assert not a["passed"] and a["route"] == selector_fix.BUILDER and a["criteria"] == ["AC1"]
    assert r.outcome == "failed" and r.blocking


# Checks that an unfound name the criterion itself quotes goes straight to the builder
# with no correction turn.
def test_a_name_the_criterion_quotes_and_the_page_lacks_is_the_candidate_s_at_once(
        site, tmp_path):
    tree, app = site
    asked: list[str] = []
    checks = [BrowserCheckOut(criterion="AC1", assertions=["A1"], outcome="checked")]
    t = _ticket("Each tag button's accessible name is 'Filter by work' for the work tag.")
    r, _run = _check(tmp_path, tree, app, _agent(checks, FIXES, asked=asked, steps=STEPS[:2]),
                     ticket=t)
    [a] = r.assertions
    assert asked == []                          # no correction turn: the task names it
    assert a["named_by"] == {"criterion": "AC1", "name": "Filter by work"}
    assert not a["passed"] and a["route"] == selector_fix.BUILDER
    assert r.outcome == "failed" and r.blocking and not r.corrections


# Checks that a session recorded without a correction turn, when taken up, gets its
# author's one turn with page names from a fresh replay, and the result then passes.
def test_a_session_recorded_before_the_turn_is_given_it_when_taken_up(site, tmp_path, monkeypatch):
    tree, app = site

    # Stand-in selector_fix.correct: gives no turn and drops the page names.
    async def before(base, **_kw):       # the build before this one: no turn at all
        for a in base.assertions:
            if not a.get("passed"):
                a.pop("page_names", None)
    monkeypatch.setattr(selector_fix, "correct", before)
    old, run_dir = _check(tmp_path, tree, app, _agent([], steps=STEPS[:3]))
    monkeypatch.setattr(selector_fix, "correct", REAL_CORRECT)
    assert old.outcome == "failed" and old.blocking and not old.corrections
    assert not any(a.get("page_names") for a in old.assertions)
    asked: list[str] = []
    ran = asyncio.run(runners.correct_recorded(
        old, traced=_agent([], FIXES, asked=asked), ticket=_ticket(), specialist=Spec,
        app_dir=tree, run_dir=run_dir, app=app, config=None, config_path=None, round_no=7))
    assert ran and len(asked) == 1 and 'aria-label: "Show notes tagged work"' in asked[0]
    assert old.outcome == "passed" and not old.blocking, old.summary
    assert [c["result"] for c in old.corrections] == ["passed", "passed"]
    assert any("were given to their author in this run (one call)" in e for e in old.evidence)


# Checks that with A1 corrected, A2 uncorrected and A3 failing on behaviour, the check
# fails on A3 and the brief names A2 as the checker's to correct.
def test_a_mix_sends_only_the_behaviour_failure_to_the_builder(site, tmp_path):
    tree, app = site
    checks = [BrowserCheckOut(criterion="AC2", assertions=["A3"], outcome="checked")]
    r, _run = _check(tmp_path, tree, app, _agent(checks, FIXES[:1]))
    by = {a["id"]: a for a in r.assertions}
    assert by["A1"]["passed"] and not by["A2"]["passed"] and not by["A3"]["passed"]
    assert by["A2"]["route"] == selector_fix.CHECKER and by["A3"]["route"] == selector_fix.BUILDER
    assert r.outcome == "failed" and r.blocking
    assert r.summary.startswith("1 of 3 assertions failed (and 1 more, A2, whose selectors matched "
                                "nothing on the page and are tied to no criterion: the checker's, "
                                "not sent to the builder)"), r.summary
    brief = r.brief()
    assert "assertion A3 failed" in brief
    assert "assertion A2 failed" in brief and "the checker's to correct, not a change to make" in brief
