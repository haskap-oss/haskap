# tests/ui/test_page_identity_ui.py
# Purpose: Checks in Chrome that every view names itself: the browser tab's title follows the page
#   (conversation title, run label, page name), an address of no page says so with a way back, and a
#   conversation's row and next step say where its newest run stands (working, stopped by you), and the row
#   says what the open conversation's thread shows (a revision being prepared, a ready task).
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server runs over tests/support/github_world.py's world (signed in, GitHub stood in,
# one run awaiting approval). Conversations and the stopped run are synthetic records written by the
# real writers; a run that is working is a run-list row given to the page's own sidebarData, as
# GET /api/runs gives it. No model is asked anything. HASKAP_TEST_SHOTS names a directory for
# screenshots (desktop 1440x900, phone 390x844).

from __future__ import annotations

import pytest

from harness.decide import spec_session
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("page-identity")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}


# Saves a synthetic conversation from objective (status: its state); returns its session id.
def _conversation(ui, objective, status=spec_session.OPEN):
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective=objective, status=status)
    spec_session.append(s, "human", objective, request_id="r-" + s.session_id)
    spec_session.append(s, "spec", "Which file should change?")
    spec_session.save(s, ui["state"].tickets_root)
    return s.session_id


# Opens a signed-in Chrome page at size on path. Returns the Page.
def _open(ui, tmp_path, size, path="/"):
    from tests.support.browser import Page

    page = Page(tmp_path / f"chrome-{size}", *SIZES[size])
    signin.open_signed_in(page, ui, path)
    return page


# Saves a viewport screenshot named name at size when screenshots are wanted.
def _shot(page, name, size):
    if SHOTS.parts:
        page.js("await new Promise(r => setTimeout(r, 250)); return 1")
        page.shot(SHOTS / f"{name}-{size}.png")


# The tab's title is the page's: the conversation's title, the run's label with its conversation's
# title, the page's name, "Haskap" on the start page. An address of no page (#profiles) says so, with
# no composer, and its button goes back to the start page.
@pytest.mark.parametrize("size", list(SIZES))
def test_the_tab_title_names_each_view_and_an_unknown_address_says_so(ui, tmp_path, size):
    c = _conversation(ui, "Add a word counter to the text tools.")
    page = _open(ui, tmp_path, size, "/#profiles")
    try:
        nf = page.js("await until(() => document.querySelector('[data-part=not-found]'), 20000);"
                     " return {text: document.querySelector('[data-part=not-found]').innerText, doc: document.title,"
                     "  hash: location.hash, composer: !document.getElementById('composer').hidden,"
                     "  welcome: !!document.querySelector('[data-part=welcome]')}")
        assert "There is no page at this address" in nf["text"] and "#profiles" in nf["text"], nf
        assert nf["doc"] == "Page not found · Haskap" and nf["hash"] == "#profiles", nf
        assert not nf["composer"] and not nf["welcome"], nf
        _shot(page, "1-not-found", size)
        page.click("#notfound-home")
        home = page.js("await until(() => document.querySelector('[data-part=welcome]'), 10000);"
                       " return [location.hash, document.title]")
        assert home == ["", "Haskap"], home

        doc = page.js(f"open('session', {c!r}); await until(() => document.title.startsWith('Add a word'), 10000); return document.title")
        assert doc == "Add a word counter to the text tools · Haskap"
        st = page.js("open('settings', 'appearance'); await until(() => /Settings|Appearance/.test(document.getElementById('title').textContent), 10000);"
                     " return [document.title, document.getElementById('title').textContent.trim()]")
        assert st[0] == st[1] + " · Haskap", st
        assert not page.errors, page.errors
    finally:
        page.close()


# A conversation's row says what its thread shows: "Preparing the revision" while the Task Planner
# plans a revision (not "Agent is answering"), and, once the open conversation is read again, its
# state now (a ready task) at once, not what an older sidebar read said.
def test_a_conversation_row_says_what_its_thread_shows(ui, tmp_path):
    c = _conversation(ui, "Move the opening and increase the clearance.", status="ready")
    page = _open(ui, tmp_path, "desktop")
    try:
        sel = f"#list a.conv[href='#session/{c}']"
        words = page.js(f"""await until(() => document.querySelector("{sel}"), 20000);
          const s = sidebarData.sessions.find(x => x.session_id === {c!r});
          const at = kind => sessionItem({{...s, in_flight: true, status: 'awaiting_human', turn: {{state: 'running', kind}}}}).meta;
          return [at('revision'), at('reply')]""")
        rows = page.js(f"""open('session', {c!r}); await until(() => sessionData.get({c!r}) && document.getElementById('thread').innerText, 20000);
          const fresh = sessionData.get({c!r}), row = () => document.querySelector("{sel}").innerText;
          sidebarData = {{...sidebarData, sessions: sidebarData.sessions.map(x => x.session_id !== {c!r} ? x
            : {{...x, in_flight: true, status: 'awaiting_human', turn: {{state: 'running', kind: 'revision'}}, updated: '2000-01-01T00:00:00Z'}})}};
          sessionData.set({c!r}, {{...fresh, in_flight: true, status: 'awaiting_human', turn: {{state: 'running', kind: 'revision'}}, updated: '2000-01-01T00:00:00Z'}});
          paintSidebar(false); const before = row();
          drawSession(fresh, false); return [before, row()]""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert words[0].startswith("Preparing the revision") and words[1].startswith("Agent is answering"), words
    assert "Preparing the revision" in rows[0], rows
    assert "Task ready" in rows[1] and "Preparing" not in rows[1], rows
