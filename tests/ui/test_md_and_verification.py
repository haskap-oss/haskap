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

