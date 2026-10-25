# tests/planning/test_browser_assertions.py
# Purpose: Checks that browser assertions are judged as Playwright's `expect` judges them, in a
#   live session and in the model-free replay.
# Used by: pytest (scripts/run_tests.py collects it).
# Visibility and text are judged on the visible matches, so a hidden first match (the <option> of
# a closed select, a hidden edit form) does not hide a visible element with the same text or
# label. Every assertion retries until what it expects holds, up to a bounded timeout
# (`browser_worker.ASSERT_TIMEOUT_S`, 5 s, or HASKAP_BROWSER_ASSERT_SECONDS), and records its
# attempts, elapsed time and timeout. What never holds (a count that never reaches its target,
# absent text, an element that is only ever hidden) still fails, at the timeout. The replay
# without the model (`runners.replay`) runs the same worker and judges a recorded step list the
# same way. Real sessions: a static page served by Haskap's own file server inside the browser
# sandbox, and headless Chrome (HASKAP_BROWSER_TESTS=required HASKAP_SANDBOX_TESTS=required).

from __future__ import annotations

import contextlib
import json
from pathlib import Path

import pytest

from harness.specialists import browser, launch

pytestmark = pytest.mark.browser

PAGE = """<!doctype html><html><body>
<label>Status <select id="status"><option>Open</option><option>Done</option></select></label>
<form id="edit" style="display:none"><label>Title <input id="edit-title"></label></form>
<form id="create"><label>Title <input id="new-title"></label></form>
<h2 id="done">Done</h2>
<p id="ghost" style="display:none">Only hidden</p>
<ul id="books"><li>Mobile Book</li><li>Paper Book</li></ul>
<button id="delete" type="button" onclick="later(() => {
  for (const li of [...document.querySelectorAll('#books li')]) if (li.textContent === 'Mobile Book') li.remove(); })">Delete</button>
<button id="save" type="button" onclick="later(() => {
  document.getElementById('msg').textContent = '  Book\\n     saved  ';
  document.getElementById('toast').style.display = 'block'; })">Save</button>
<p id="msg"></p>
<div id="toast" style="display:none">Saved</div>
<script>function later(f){ setTimeout(f, 1200); }</script>
</body></html>"""


# Provides (tree, launch record) for a candidate tree whose static "site" service serves PAGE.
# Skips (or fails, when browser tests are required) without bubblewrap, Chrome and Playwright;
# gives the test its own $TMPDIR and removes it afterwards; clears HASKAP_BROWSER_ASSERT_SECONDS.
@pytest.fixture
def site(tmp_path, monkeypatch):
    from tests.execution.test_webapp_build import _own_tmp
    from tests.planning.test_specialists import _need_browser

    _need_browser()
    gen = _own_tmp(monkeypatch)
    next(gen)
    monkeypatch.delenv("HASKAP_BROWSER_ASSERT_SECONDS", raising=False)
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


# Sends one assertion request to the session.
# Returns: The "assertion" record from the reply.
def _a(s, **req) -> dict:
    return s.request(req)["assertion"]


# Hidden first matches do not hide visible ones; a count, text or toast changed 1.2 s after a
# click passes after several attempts; a count that never holds fails at the 5 s default.
def test_visible_matches_and_a_page_still_settling_are_judged_as_expect_does(site, tmp_path):
    tree, rec = site
    s = browser.open_session(tree, tmp_path / "art", rec)
    try:
        s.request({"op": "goto", "path": "/"})
        # The first match of text=Done is the closed select's hidden <option>;
        # the heading is on screen. Nothing changes, so the first look holds.
        vis = _a(s, op="assert_visible", selector="text=Done")
        assert vis["passed"] and vis["attempts"] == 1 and vis["matches"] >= 2, vis
        txt = _a(s, op="assert_text", selector="text=Done", text="Done")
        assert txt["passed"] and txt["actual"] == "Done", txt
        # The hidden edit form's Title input comes first; the create form's is visible.
        title = _a(s, op="assert_visible", selector="label:has-text('Title') input")
        assert title["passed"] and title["matches"] == 2, title
        # Taken right after the click, while the change is still to come (1.2 s).
        s.request({"op": "click", "selector": "#delete"})
        gone = _a(s, op="assert_count", selector="text=Mobile Book", count=0)
        assert gone["passed"] and gone["actual"] == 0 and gone["attempts"] > 1, gone
        assert 900 <= gone["elapsed_ms"] < 5000 and gone["timeout_s"] == 5.0, gone
        s.request({"op": "click", "selector": "#save"})
        saved = _a(s, op="assert_text", selector="#msg", text="Book saved")
        assert saved["passed"] and saved["actual"] == "Book saved" and saved["attempts"] > 1, saved
        toast = _a(s, op="assert_visible", selector="#toast")
        assert toast["passed"], toast
        # A count that never reaches its target fails, at the default timeout.
        never = _a(s, op="assert_count", selector="#books li", count=5)
        assert not never["passed"] and never["actual"] == 1, never
        assert never["elapsed_ms"] >= 4900 and never["attempts"] > 10 and never["timeout_s"] == 5.0, never
    finally:
        out = s.close()
    kept = {a["id"]: a for a in out["assertions"]}
    assert kept[gone["id"]]["attempts"] == gone["attempts"] and "elapsed_ms" in kept[never["id"]]


# With HASKAP_BROWSER_ASSERT_SECONDS=1.5, wrong text, absent text, a hidden element (also by its
# text) and a missing element all fail; the wrong text fails at the 1.5 s timeout and the missing
# element after more than one attempt.
def test_what_never_holds_fails_at_the_timeout_the_environment_sets(site, tmp_path, monkeypatch):
    tree, rec = site
    monkeypatch.setenv("HASKAP_BROWSER_ASSERT_SECONDS", "1.5")
    s = browser.open_session(tree, tmp_path / "art", rec)
    try:
        s.request({"op": "goto", "path": "/"})
        other = _a(s, op="assert_text", selector="#done", text="Not there")
        assert not other["passed"] and other["actual"] == "Done", other
        assert other["timeout_s"] == 1.5 and 1400 <= other["elapsed_ms"] < 4000, other
        absent = _a(s, op="assert_text", selector="text=Nowhere on this page", text="Nowhere")
        assert not absent["passed"] and absent["actual"] == "", absent
        hidden = _a(s, op="assert_visible", selector="#ghost")
        assert not hidden["passed"] and hidden["actual"] == "not visible" and hidden["matches"] == 1
        hidden_text = _a(s, op="assert_text", selector="#ghost", text="Only hidden")
        assert not hidden_text["passed"], "text is judged on what is visible"
        none = _a(s, op="assert_visible", selector="#no-such-thing")
        assert not none["passed"] and none["matches"] == 0 and none["attempts"] > 1, none
    finally:
        s.close()


# `runners.replay` of the session's recorded steps.json gives the same verdicts, actual values and
# timeout per assertion, and waits for the delayed delete as the session did.
def test_the_replay_without_the_model_judges_a_recorded_step_list_the_same(site, tmp_path, monkeypatch):
    from harness.specialists import runners

    tree, rec = site
    monkeypatch.setenv("HASKAP_BROWSER_ASSERT_SECONDS", "1.5")
    s = browser.open_session(tree, tmp_path / "art", rec)
    for step in ({"op": "goto", "path": "/"}, {"op": "click", "selector": "#delete"},
                 {"op": "assert_count", "selector": "text=Mobile Book", "count": 0},
                 {"op": "assert_visible", "selector": "text=Done"},
                 {"op": "assert_count", "selector": "#books li", "count": 5},
                 {"op": "assert_text", "selector": "#done", "text": "Not there"}):
        s.request(step)
    first = {a["id"]: a for a in s.close()["assertions"]}
    steps = json.loads((tmp_path / "art" / "steps.json").read_text())
    again = {a["id"]: a for a in runners.replay(tree, tmp_path / "replay", rec, steps)["assertions"]}
    assert {k: a["passed"] for k, a in again.items()} == {k: a["passed"] for k, a in first.items()} \
        == {"A1": True, "A2": True, "A3": False, "A4": False}, (first, again)
    judged = ("kind", "selector", "expected", "actual", "passed", "timeout_s")
    assert [{k: a.get(k) for k in judged} for a in again.values()] \
        == [{k: a.get(k) for k in judged} for a in first.values()], (first, again)
    # The replay waited for the delete as the session did, and gave the
    # failing ones their whole timeout before failing them.
    assert again["A1"]["attempts"] > 1 and again["A1"]["actual"] == 0, again["A1"]
    assert again["A3"]["actual"] == 1 and again["A3"]["elapsed_ms"] >= 1400, again["A3"]
    assert Path(tmp_path / "replay" / "steps.json").exists()
