# tests/ui/test_run_naming_ui.py
# Purpose: Checks in Chrome that a run's shortcut in Needs your attention and its row nested under its
#   conversation open the same run, named by the server (harness.ui.run_naming), and that the run
#   page's breadcrumb names the run's project and conversation and links to the conversation.
# Used by: pytest (scripts/run_tests.py collects it).
# The real UI server runs over tests/support/github_world.py's world (signed in, GitHub stood in).
# The conversation is a synthetic session file and its runs are a few synthetic audit records written
# by the real writers. No model is asked anything. HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from harness.decide import conversations as conv
from harness.decide import spec_session
from harness.record import events
from tests.support import audit_fixture as af
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("run-naming")
T0 = datetime(2026, 10, 19, 8, 0, tzinfo=UTC)
BOX = "#jobs [data-part=waiting] a.conv[data-id='{}']"
NESTED = "#list a.conv.nested[data-id='{}']"


# Writes run run_id of conversation sid, started `minutes` after T0, ending in status. Returns: run_id.
def _run(ui, run_id, sid, minutes, status):
    at = T0 + timedelta(minutes=minutes)
    d = ui["world"]["run_dir"].parent / run_id
    af.write(d, af.run_start(ts=at, objective="speed up the parser"),
             events.SpecSessionLinked(ts=at, ticket_path="", session_id=sid, file=""),
             af.outcome(status), af.run_end())
    # Its agents' conversations, which a run that can be resumed has kept (a run with none is
    # not offered as a decision: no resume of it would start).
    (d / "conversations").mkdir(exist_ok=True)
    return run_id


# The shortcut and the nested row of the second run of a conversation in a project open the same run:
# the shortcut reads the conversation's title, then "Run 2 · New attempt" and its state; the nested
# row reads "Run 2 · New attempt". The run page's breadcrumb says the project, the conversation's
# title (a link that opens the conversation) and "Run 2 · New attempt".
def test_a_shortcut_and_the_nested_row_open_the_same_named_run(ui, tmp_path):
    root = ui["state"].tickets_root
    s = spec_session.Session(session_id=spec_session.new_session_id(),
                             objective="Please speed up the date parser. It is slow.")
    spec_session.append(s, "human", s.objective, request_id="r-" + s.session_id)
    spec_session.append(s, "spec", "Which file should change?")
    spec_session.append(s, "human", "src/dates.py", request_id="r2-" + s.session_id)
    spec_session.save(s, root)
    sid = s.session_id
    conv.set_project(root, sid, conv.create_project(root, "Parsers")["id"])
    _run(ui, "run-20261019-first", sid, 0, "no_change_needed")
    run = _run(ui, "run-20261019-again", sid, 10, "paused_budget")
    page = Page(tmp_path / "chrome", 1440, 900)
    try:
        signin.open_signed_in(page, ui, "/")
        page.js(f"await until(() => document.querySelector({json.dumps(BOX.format(run))})"
                f" && document.querySelector({json.dumps(NESTED.format(run))}), 30000); return 1")
        rows = page.js(f"""const row = s => {{ const r = document.querySelector(s);
            return {{href: r.getAttribute('href'), label: r.querySelector('.l').innerText.trim(), meta: r.querySelector('.m').innerText}}; }};
          return {{box: row({json.dumps(BOX.format(run))}), nested: row({json.dumps(NESTED.format(run))}),
            conversation: row({json.dumps(f"#list a.conv[data-id='{sid}']")})}}""")
        assert rows["box"]["href"] == rows["nested"]["href"] == f"#run/{run}", rows
        assert rows["box"]["label"] == rows["conversation"]["label"] == "Speed up the date parser", rows
        assert rows["box"]["meta"].startswith("Run 2 · New attempt · "), rows
        assert rows["nested"]["label"] == "Run 2 · New attempt", rows

        page.click(BOX.format(run))
        crumb = page.js(f"""await until(() => view.id === '{run}' && document.querySelector('[data-part=run-crumb]'), 30000);
          const q = s => (document.querySelector('[data-part=run-crumb] ' + s) || {{}}).innerText || '';
          return {{project: q('[data-part=crumb-project]'), conversation: q('[data-part=crumb-conversation]'),
            href: document.querySelector('[data-part=crumb-conversation]').getAttribute('href'), run: q('[data-part=crumb-run]')}}""")
        assert crumb == {"project": "Parsers", "conversation": "Speed up the date parser",
                         "href": f"#session/{sid}", "run": "Run 2 · New attempt"}, crumb
        if SHOTS.parts:
            page.shot(SHOTS / "run-page-desktop.png")
            page.size(390, 844)
            page.js("await new Promise(r => setTimeout(r, 300)); return 1")
            page.shot(SHOTS / "run-page-phone.png")
            page.size(1440, 900)
        page.js("open('none'); return 1")
        page.click(NESTED.format(run))
        page.js(f"await until(() => view.id === '{run}' && location.hash.startsWith('#run/{run}')"
                " && document.querySelector('[data-part=crumb-conversation]'), 30000); return 1")
        page.click("[data-part=crumb-conversation]")
        page.js(f"await until(() => view.kind === 'session' && view.id === '{sid}', 30000); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()
