# tests/ui/test_md_and_verification.py
# Purpose: Checks two page behaviours in Chrome: identifiers and paths in agent answers
#   are never emphasis, and the setup page's Verification section keeps the check's
#   answer once it has one.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Agent answers (md() in harness/ui/index.html): an identifier with double underscores
# or a file path is never emphasis. "notes_app/__init__.py", "my_var_name" and
# "src/*.py" read as written, while **bold**, *em*, _em_ and a sentence's __strong__
# still render (CommonMark's intraword rule for underscores; a delimiter touching a
# path's "/", "\" or ".ext" is part of the path).
# The team review's Verification section: once the check has answered, the page shows
# its answer, never "Checking how the tests will run…", however long the check took and
# however the page was reached.
# The setup page runs on the journey stand-ins (the journey fixture of
# tests/conftest.py); the verification check is the real one, slowed down. With
# HASKAP_BROWSER_TESTS=required a missing Chrome is an error instead of a skip.

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from tests.support import signin
from tests.support.browser import CHROME, Page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

# text -> what the page draws: (strong texts, em texts, the paragraph's text)
CASES = [
    ("Edit notes_app/__init__.py and notes_app/models.py.", [], [],
     "Edit notes_app/__init__.py and notes_app/models.py."),
    ("__init__.py holds the app factory.", [], [], "__init__.py holds the app factory."),
    ("The __init__ method and __name__ guard.", [], [], "The __init__ method and __name__ guard."),
    ("Set my_var_name and MAX_RETRY_COUNT here.", [], [], "Set my_var_name and MAX_RETRY_COUNT here."),
    ("Run every src/*.py and tests/*.py file.", [], [], "Run every src/*.py and tests/*.py file."),
    ("On Windows: C:\\app\\__main__.py starts it.", [], [], "On Windows: C:\\app\\__main__.py starts it."),
    ("This is **important** and *subtle*.", ["important"], ["subtle"], "This is important and subtle."),
    ("An _emphasised_ word and __strong words__ too.", ["strong words"], ["emphasised"],
     "An emphasised word and strong words too."),
    ("Code stays: `__init__.py` and `a*b*c`.", [], [], "Code stays: __init__.py and a*b*c."),
    ("Match src/*test* only.", [], [], "Match src/*test* only."),
    ("Use snake_case_ names.", [], [], "Use snake_case_ names."),
]


# md() renders each text of CASES with exactly the expected strong and em texts and the
# expected plain text.
def test_identifiers_and_paths_in_an_answer_are_never_emphasis(tmp_path):
    from harness.config import load_config
    from harness.ui import server

    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": tmp_path / "runs"})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=1000, height=800)
    try:
        signin.open_signed_in(page, base, "/", session=signin.owner_session(base))
        got = page.js(f"""await until(() => typeof md === 'function');
            return {json.dumps([c[0] for c in CASES])}.map(t => {{ const d = md(t);
              return [[...d.querySelectorAll('strong')].map(e => e.textContent), [...d.querySelectorAll('em')].map(e => e.textContent),
                d.textContent]; }})""")
        assert page.errors == [], page.errors
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    for (text, strong, em, shown), (s, e, t) in zip(CASES, got):
        assert (s, e, t) == (strong, em, shown), text


# ------------------------------------------------------------------ verification
TICKET = """---
id: T-1
title: Fix pagination
expected_files: [src/paginate.py]
acceptance_criteria:
  - id: AC-1
    text: total_pages rounds up
---
src/paginate.py:total_pages floors where it must round up.
"""


# Writes the ticket TICKET and a ready setup session for it under the UI's tickets
# folder.
# Returns: the session id.
def _session(ui) -> str:
    from harness.decide import spec_session

    tickets = Path(ui["state"].tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    (tickets / "0001-T-1.md").write_text(TICKET)
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="fix pagination", status="ready")
    s.ticket_path = str(tickets / "0001-T-1.md")
    spec_session.save(s, tickets)
    return s.session_id


WATCH = """
window.__ver = [];
const seen = () => { const v = document.querySelectorAll('#verification');
  window.__ver.push([performance.now(), v.length, v.length ? v[v.length - 1].textContent : '']); };
setInterval(seen, 50); seen(); return 1"""


# With the check answering at once or after 2 seconds, the single Verification section
# shows the answer and never goes back to "Checking", including after a repaint.
@pytest.mark.parametrize("delay", [0.0, 2.0])
def test_the_verification_section_shows_the_checks_answer_once_it_has_one(journey, tmp_path, monkeypatch, delay):
    state = journey["state"]
    real = state.verification
    answered = []

    # The real verification check, delayed by delay seconds, recording when it answered.
    def slow(session):
        time.sleep(delay)
        out = real(session)
        answered.append(time.monotonic())
        return out

    monkeypatch.setattr(state, "verification", slow)
    sid = _session(journey)
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=1280, height=900)
    try:
        signin.open_signed_in(page, journey, "/")
        page.js(WATCH)
        page.js(f"location.hash = '#setup/{sid}'; return 1")
        page.js("await until(() => { const v = [...document.querySelectorAll('#verification')]; return v.length && v.every(x => /Tests run with/.test(x.textContent)); }, 60000);"
                " await new Promise(r => setTimeout(r, 1500)); return 1", timeout=90)
        seen = page.js("return {log: window.__ver, now: document.getElementById('verification').textContent,"
                       " count: document.querySelectorAll('#verification').length}")
        # Drawn again (a repaint), it shows the answer it has at once, not "Checking".
        page.js("window.__ver = []; render(); await until(() => document.getElementById('start'), 30000);"
                " await new Promise(r => setTimeout(r, 300)); return 1", timeout=60)
        again = page.js("return window.__ver")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert answered, "the check was asked"
    assert seen["count"] == 1, seen["count"]
    assert "Checking how the tests will run" not in seen["now"] and "Tests run with" in seen["now"], seen["now"]
    # After it first showed the answer, it never went back to "Checking".
    first = next(i for i, x in enumerate(seen["log"]) if "Tests run with" in x[2])
    assert not any("Checking how the tests will run" in x[2] for x in seen["log"][first:]), seen["log"][first:]
    shown = [x for x in again if x[1]]
    assert shown and not any("Checking how the tests will run" in x[2] for x in shown), again
    assert all(x[1] == 1 for x in shown), again


# When the page is drawn again while the check is still running, the first answer is
# shown in the section now on the page without waiting for the second, held ask.
def test_an_answer_that_arrives_after_a_repaint_shows_on_the_page(journey, tmp_path, monkeypatch):
    state = journey["state"]
    real = state.verification
    asked, release = [], threading.Event()

    # The real verification check: the first ask answers after 2 seconds, the second is
    # held until the test releases it.
    def slow(session):
        # The first ask answers after 2 s; the second, slower one is held until
        # the test ends: the answer shown must not wait for it.
        asked.append(1)
        if len(asked) == 1:
            time.sleep(2.0)
        elif len(asked) == 2:
            release.wait(60)
        return real(session)

    monkeypatch.setattr(state, "verification", slow)
    sid = _session(journey)
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=1280, height=900)
    try:
        signin.open_signed_in(page, journey, "/")
        page.js(f"location.hash = '#setup/{sid}'; await until(() => document.getElementById('verification'), 30000);"
                " await new Promise(r => setTimeout(r, 500)); render();"
                " await until(() => document.getElementById('start'), 30000); return 1", timeout=60)
        assert "Checking how the tests will run" in page.js("return document.getElementById('verification').textContent")
        shown = page.js("await until(() => /Tests run with/.test(document.getElementById('verification').textContent), 15000);"
                        " return document.querySelectorAll('#verification').length", timeout=40)
        held = len(asked) >= 2 and not release.is_set()
        assert page.errors == [], page.errors
    finally:
        release.set()
        page.close()
    assert shown == 1
    assert held, "the answer showed while the second ask was still held"
