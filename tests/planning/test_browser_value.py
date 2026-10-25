# tests/planning/test_browser_value.py
# Purpose: Checks the browser assertion on a form field's current value, the note on failures of
#   value-attribute selectors, and the model-free replay of value assertions.
# Used by: pytest (scripts/run_tests.py collects it); its `site` fixture and STEPS are also
#   imported by tests/execution/test_browser_steps.py.
# `assert_value` reads what an input, textarea or select holds now (typed by the user or set by
# script), as Playwright's toHaveValue does: exactly (every space counts; a whitespace-only value is
# a value) or by `contains`, with the same waiting and visible-match rules as the other
# assertions. A failed assertion whose selector is on the value attribute (`[value=`) carries a
# note saying so; the selector is kept as the model gave it. The replay without the model judges a
# recorded value assertion the same way. Real sessions: a static page served by Haskap's own file
# server inside the browser sandbox, and headless Chrome. HASKAP_BROWSER_TESTS=required and
# HASKAP_SANDBOX_TESTS=required turn a missing browser or sandbox into a failure, not a skip.

from __future__ import annotations

import contextlib
import json

import pytest

from harness.specialists import browser, browser_worker, launch

pytestmark = pytest.mark.browser

PAGE = """<!doctype html><html><body>
<h1 id="head">Notes</h1>
<label>Title <input id="hidden-title" style="display:none" value="Old title"></label>
<label>Title <input id="scripted"></label>
<input id="typed">
<input id="blank">
<input id="draft" value="unsaved draft">
<textarea id="body"></textarea>
<select id="state"><option value="open">Open</option><option value="done">Done</option></select>
<script>setTimeout(() => { document.getElementById('scripted').value = 'First note'; }, 700);</script>
</body></html>"""


# Provides (tree, rec): a candidate tree serving PAGE as a static site and its launch record,
# with a 1.5 s assertion timeout and the test's own TMPDIR (removed after). Skips without
# bubblewrap, Chrome and Playwright (fails instead when HASKAP_BROWSER_TESTS=required).
@pytest.fixture
def site(tmp_path, monkeypatch):
    from tests.execution.test_webapp_build import _own_tmp
    from tests.planning.test_specialists import _need_browser

    _need_browser()
    gen = _own_tmp(monkeypatch)
    next(gen)
    monkeypatch.setenv("HASKAP_BROWSER_ASSERT_SECONDS", "1.5")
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


# Sends one browser request to session `s`.
# Returns: the request's assertion record.
def _a(s, **req) -> dict:
    return s.request(req)["assertion"]


# Fill and value-assertion steps for the replay test: A1 to A3 pass; A4 (an exact value that is
# only part of the field), A5 and A6 (selectors on the value attribute) fail.
STEPS = [{"op": "goto", "path": "/"},
         {"op": "fill", "selector": "#typed", "text": "ABC 123"},
         {"op": "fill", "selector": "#blank", "text": "   "},
         {"op": "fill", "selector": "#draft", "text": ""},
         {"op": "assert_value", "selector": "label:has-text('Title') input", "value": "First note"},
         {"op": "assert_value", "selector": "#typed", "contains": "ABC"},
         {"op": "assert_value", "selector": "#blank", "value": "   "},
         {"op": "assert_value", "selector": "#typed", "value": "ABC"},
         {"op": "assert_visible", "selector": "input[value='First note']"},
         {"op": "assert_count", "selector": "input[value='unsaved draft']", "count": 0}]


# Covers assert_value on one live session: a script-set field waited for, hidden matches ignored,
# contains versus exact, whitespace, cleared fields, textarea, select and refusals, plus the
# value-attribute note on assert_visible and assert_count, all kept in the closed session's record.
def test_a_fields_current_value_is_asserted_and_the_attribute_trap_is_named(site, tmp_path):
    tree, rec = site
    s = browser.open_session(tree, tmp_path / "art", rec)
    try:
        s.request({"op": "goto", "path": "/"})
        # Set by script 0.7 s after load, with no value attribute; the first
        # Title input is hidden and holds something else.
        scripted = _a(s, op="assert_value", selector="label:has-text('Title') input",
                      value="First note")
        assert scripted["passed"] and scripted["actual"] == "First note", scripted
        assert scripted["attempts"] > 1 and scripted["matches"] == 2 and scripted["match"] == "exact"
        hidden = _a(s, op="assert_value", selector="label:has-text('Title') input", value="Old title")
        assert not hidden["passed"] and hidden["values"] == ["First note"], hidden
        # The attribute selector on the same field: no match, and said why.
        attr = _a(s, op="assert_visible", selector="input[value='First note']")
        assert not attr["passed"] and attr["matches"] == 0, attr
        assert attr["note"] == browser_worker.VALUE_ATTR_NOTE
        # Typed by the user.
        s.request({"op": "fill", "selector": "#typed", "text": "ABC 123"})
        part = _a(s, op="assert_value", selector="#typed", contains="ABC")
        assert part["passed"] and part["actual"] == "ABC 123" and part["match"] == "contains", part
        wrong = _a(s, op="assert_value", selector="#typed", value="ABC")
        assert not wrong["passed"] and wrong["expected"] == "ABC" and wrong["actual"] == "ABC 123"
        assert wrong["elapsed_ms"] >= 1400 and wrong["timeout_s"] == 1.5 and "note" not in wrong
        # Whitespace-only: a value of its own, compared exactly.
        s.request({"op": "fill", "selector": "#blank", "text": "   "})
        spaces = _a(s, op="assert_value", selector="#blank", value="   ")
        assert spaces["passed"] and spaces["actual"] == "   ", spaces
        empty = _a(s, op="assert_value", selector="#blank", value="")
        assert not empty["passed"] and empty["actual"] == "   " and "spacing" in empty["note"]
        spaced = _a(s, op="assert_value", selector="#scripted", value="First  note")
        assert not spaced["passed"] and "spacing" in spaced["note"], spaced
        # The attribute keeps the page's HTML value after the user cleared the field.
        s.request({"op": "fill", "selector": "#draft", "text": ""})
        cleared = _a(s, op="assert_value", selector="#draft", value="")
        assert cleared["passed"], cleared
        stale = _a(s, op="assert_count", selector="input[value='unsaved draft']", count=0)
        assert not stale["passed"] and stale["actual"] == 1 and stale["note"] == browser_worker.VALUE_ATTR_NOTE
        # Textarea and select.
        s.request({"op": "fill", "selector": "#body", "text": "line one\nline two"})
        assert _a(s, op="assert_value", selector="#body", value="line one\nline two")["passed"]
        s.request({"op": "select", "selector": "#state", "value": "done"})
        assert _a(s, op="assert_value", selector="#state", value="done")["passed"]
        assert not _a(s, op="assert_value", selector="#state", value="open")["passed"]
        # Not a form field; no visible match; neither or both of value/contains.
        heading = _a(s, op="assert_value", selector="#head", value="Notes")
        assert not heading["passed"] and "assert_text" in heading["note"], heading
        none = _a(s, op="assert_value", selector="#nothing", value="x")
        assert not none["passed"] and none["actual"] == "no visible match" and "note" not in none
        bad = s.request({"op": "assert_value", "selector": "#typed"})
        assert not bad["ok"] and not bad["assertion"]["passed"], bad
        # A failure on another selector carries no attribute note.
        other = _a(s, op="assert_visible", selector="#nothing")
        assert not other["passed"] and "note" not in other
    finally:
        out = s.close()
    kept = {a["id"]: a for a in out["assertions"]}
    assert kept[attr["id"]]["note"] == browser_worker.VALUE_ATTR_NOTE
    assert kept[scripted["id"]]["passed"] and not kept[wrong["id"]]["passed"]


# The brief a failed browser acceptance gives the builder and reviewer carries the
# value-attribute note with the failure.
def test_the_failure_detail_others_read_names_the_attribute_trap():
    from harness.specialists.runners import SpecialistResult

    r = SpecialistResult(stage="acceptance", role="browser_acceptance", profile="p",
                         candidate_id="candidate-a", revision="0" * 40, outcome="failed",
                         authority="blocking", summary="1 of 2 assertions failed",
                         assertions=[{"id": "A1", "kind": "assert_visible", "passed": False,
                                      "selector": "input[value='x']", "expected": "visible",
                                      "actual": "not visible", "note": browser_worker.VALUE_ATTR_NOTE},
                                     {"id": "A2", "kind": "assert_value", "passed": True,
                                      "selector": "#t", "expected": "x", "actual": "x"}])
    assert browser_worker.VALUE_ATTR_NOTE in r.brief()


# Replaying a session's recorded steps without the model gives the same verdicts, actual values
# and notes for the value and value-attribute assertions as the live session.
def test_the_replay_without_the_model_judges_value_assertions_the_same(site, tmp_path):
    from harness.specialists import runners

    tree, rec = site
    s = browser.open_session(tree, tmp_path / "art", rec)
    for step in STEPS:
        s.request(step)
    first = {a["id"]: a for a in s.close()["assertions"]}
    steps = json.loads((tmp_path / "art" / "steps.json").read_text())
    assert [st["op"] for st in steps] == [st["op"] for st in STEPS]
    again = {a["id"]: a for a in runners.replay(tree, tmp_path / "replay", rec, steps)["assertions"]}
    assert {k: a["passed"] for k, a in again.items()} == {k: a["passed"] for k, a in first.items()} \
        == {"A1": True, "A2": True, "A3": True, "A4": False, "A5": False, "A6": False}, (first, again)
    judged = ("kind", "selector", "expected", "actual", "passed", "match", "note", "timeout_s")
    assert [{k: a.get(k) for k in judged} for a in again.values()] \
        == [{k: a.get(k) for k in judged} for a in first.values()], (first, again)
    assert again["A1"]["actual"] == "First note" and again["A3"]["actual"] == "   "
    assert again["A5"]["note"] == again["A6"]["note"] == browser_worker.VALUE_ATTR_NOTE


# assert_value is declared everywhere the other assertions are: the browser tool's action model
# and description, the worker's ACTIONS, the browser-acceptance profile's instructions, and the
# acceptance scope's "field value checks" count.
def test_the_value_assertion_is_declared_where_the_others_are():
    from harness.agents.browser_tool import _DESCRIPTION, HaskapBrowserAction
    from harness.catalog import catalog
    from harness.ui import specialist_scope

    act = HaskapBrowserAction(op="assert_value", selector="#t", value="   ")
    assert act.model_dump(mode="json")["value"] == "   "
    assert "assert_value" in browser_worker.ACTIONS and "assert_value(" in _DESCRIPTION
    assert "assert_value" in catalog().profiles["browser-acceptance"].instructions
    got = specialist_scope.acceptance([{"id": "A1", "kind": "assert_value", "passed": True},
                                       {"id": "A2", "kind": "assert_value", "passed": True}], {})
    assert ["field value checks", 2] in got["kinds"], got
