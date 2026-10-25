# tests/planning/test_browser_value_attr.py
# Purpose: Checks that browser assertions on a field's value attribute are inspected whether they
#   pass or fail, and that a hollow pass is not counted as evidence.
# Used by: pytest (scripts/run_tests.py collects it).
# A `[value...]` selector (`input[value='First note']`) matches the value attribute written in
# the page's HTML, not what the field holds once typed into or set by script, so a pass can be as
# empty as a failure. Every assertion on such a selector has the fields it is about looked at:
# * a field typed into by a step, or holding other than its attribute (set by script): a warning;
#   a pass is recorded `not_evidence` with the warning and is no evidence for a criterion
#   (harness.decide.completeness); a failure keeps its VALUE_ATTR_NOTE;
# * nothing typed and the attribute is what the field holds (a default in the markup), or no
#   text field at all (an option's or a checkbox's value): kept, and the record says why;
# * the replay without the model judges the same.
# Real sessions: a static page served by Haskap inside the browser sandbox, in headless Chrome.
# Run with HASKAP_BROWSER_TESTS=required HASKAP_SANDBOX_TESTS=required to fail instead of skip.

from __future__ import annotations

import contextlib
import json

import pytest

from harness.specialists import browser, browser_worker, launch

pytestmark = pytest.mark.browser

PAGE = """<!doctype html><html><body>
<input id="title" value="Untitled">
<input id="note-text"><button id="add">Add</button>
<ul id="list"></ul>
<input id="scripted" value="old">
<label><input type="checkbox" id="done" value="yes"> Done</label>
<script>
document.getElementById('scripted').value = 'new';
document.getElementById('add').onclick = () => {
  const t = document.getElementById('note-text');
  const li = document.createElement('li'); li.textContent = t.value;
  document.getElementById('list').append(li); t.value = '';
};
</script>
</body></html>"""

STEPS = [
    {"op": "goto", "path": "/"},
    # A default in the markup, nothing typed: a legitimate attribute check.
    {"op": "assert_count", "selector": "#title[value='Untitled']", "count": 1},
    {"op": "fill", "selector": "#note-text", "text": "First note"},
    {"op": "click", "selector": "#add"},
    # "The field was cleared", checked on the attribute: passes whatever the field holds.
    {"op": "assert_count", "selector": "input[value='First note']", "count": 0},
    # Set by script: the attribute still says "old".
    {"op": "assert_visible", "selector": "#scripted[value='new']"},
    {"op": "assert_visible", "selector": "#scripted[value='old']"},
    # Not a text field: the value attribute is the thing.
    {"op": "assert_visible", "selector": "input[type=checkbox][value=yes]"},
    # The same default check after the field was typed into: no longer shows anything.
    {"op": "fill", "selector": "#title", "text": "Changed"},
    {"op": "assert_visible", "selector": "#title[value='Untitled']"},
]


# Provides (candidate tree, launch record) for a static site holding PAGE, with a 1 second
# browser assertion wait. Skips without bubblewrap, Chrome and Playwright; gives the test its
# own TMPDIR and removes it afterwards.
@pytest.fixture
def site(tmp_path, monkeypatch):
    from tests.execution.test_webapp_build import _own_tmp
    from tests.planning.test_specialists import _need_browser

    _need_browser()
    gen = _own_tmp(monkeypatch)
    next(gen)
    monkeypatch.setenv("HASKAP_BROWSER_ASSERT_SECONDS", "1")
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


# Reduces a recorded assertion to what the value-attribute judgement decides.
# Returns: kind, selector, passed, verdict, not_evidence, note and inspected fields.
def _judged(a: dict) -> dict:
    v = a.get("value_attr") or {}
    return {"kind": a["kind"], "selector": a.get("selector"), "passed": a["passed"],
            "verdict": v.get("verdict"), "not_evidence": bool(a.get("not_evidence")),
            "note": a.get("note"), "fields": v.get("fields")}


# Runs STEPS in a real browser session on the candidate and closes it.
# Returns: the session's recorded assertions by id (A1, A2, ...).
# Side effects: starts the site and the browser; writes the session's artifacts under art.
def _session(tree, art, rec) -> dict:
    s = browser.open_session(tree, art, rec)
    try:
        for step in STEPS:
            s.request(step)
    finally:
        out = s.close()
    return {a["id"]: a for a in out["assertions"]}


# In a real session each value-attribute assertion gets the expected verdict (kept, or warning
# with not_evidence on a pass), and the model-free replay of steps.json judges all the same.
def test_value_attribute_assertions_are_judged_passed_or_failed_and_the_replay_agrees(site,
                                                                                       tmp_path):
    from harness.specialists import runners

    tree, rec = site
    got = _session(tree, tmp_path / "art", rec)
    a = {i: _judged(x) for i, x in got.items()}
    # A1: the markup's default, nothing typed: kept, counts, and says why.
    assert a["A1"]["passed"] and a["A1"]["verdict"] == "kept" and not a["A1"]["not_evidence"]
    assert got["A1"]["value_attr"]["why"] == browser_worker.VALUE_ATTR_KEPT and not a["A1"]["note"]
    # A2: the typed-then-cleared field, counted on the attribute: a hollow pass.
    assert a["A2"]["passed"] and a["A2"]["verdict"] == "warning" and a["A2"]["not_evidence"]
    assert a["A2"]["note"] == browser_worker.VALUE_ATTR_WARNING
    typed = [f for f in a["A2"]["fields"] if f["field"] == "input#note-text"]
    assert typed == [{"field": "input#note-text", "attribute": None, "current": "", "typed": True}]
    # A3/A4: set by script. The failure keeps its VALUE_ATTR_NOTE; the pass is hollow.
    assert not a["A3"]["passed"] and a["A3"]["verdict"] == "warning"
    assert a["A3"]["note"] == browser_worker.VALUE_ATTR_NOTE and not a["A3"]["not_evidence"]
    assert a["A4"]["passed"] and a["A4"]["not_evidence"]
    assert a["A4"]["fields"] == [{"field": "input#scripted", "attribute": "old", "current": "new",
                                  "typed": False}]
    # A5: a checkbox's value attribute is what it tests: kept.
    assert a["A5"]["passed"] and a["A5"]["verdict"] == "kept" and not a["A5"]["not_evidence"]
    assert got["A5"]["value_attr"]["why"] == browser_worker.VALUE_ATTR_NO_FIELD
    # A6: the A1 check after typing into the field: no longer evidence.
    assert a["A6"]["passed"] and a["A6"]["not_evidence"]
    # The model-free replay of the recorded steps judges every one the same.
    steps = json.loads((tmp_path / "art" / "steps.json").read_text())
    again = runners.replay(tree, tmp_path / "replay", rec, steps)["assertions"]
    assert [_judged(x) for x in again] == [a[i] for i in sorted(a, key=lambda k: int(k[1:]))]


# A SpecialistResult brief names a not_evidence pass as one that shows nothing, with the
# warning, and leaves out an ordinary passed assertion.
def test_a_hollow_pass_is_said_to_the_builders_and_reviewers_and_in_the_summary():
    from harness.specialists.runners import SpecialistResult

    r = SpecialistResult(stage="acceptance", role="browser_acceptance", profile="p",
                         candidate_id="candidate-a", revision="0" * 40, outcome="passed",
                         authority="blocking", summary="All 2 assertions held.",
                         assertions=[{"id": "A1", "kind": "assert_count", "passed": True,
                                      "selector": "input[value='x']", "not_evidence": True,
                                      "note": browser_worker.VALUE_ATTR_WARNING},
                                     {"id": "A2", "kind": "assert_value", "passed": True,
                                      "selector": "#t", "expected": "x", "actual": "x"}])
    brief = r.brief()
    assert "assertion A1 passed but shows nothing" in brief
    assert browser_worker.VALUE_ATTR_WARNING in brief and "A2" not in brief
