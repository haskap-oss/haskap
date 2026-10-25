# tests/ui/test_clarification_ui.py
# Purpose: Checks in Chrome, desktop and phone, the clarification conversation Request changes opens
#   for feedback that names nothing to change: its title from the original conversation's, the change request quoted,
#   links back to the original conversation and the candidate's Review and Files tabs, the revision
#   history, Haskap's question with suggestions that fill the message box, the run's Approve tab
#   waiting for clarification with a link to it, and "Return to the review without changes", which
#   opens the Approve tab with the request closed and the candidate offered again.
# Used by: pytest (scripts/run_tests.py collects it).
# The real UI server runs over the published-run world (tests/support/github_world.py, signed in,
# GitHub stood in); the run belongs to a Task Planner conversation in a project. The Task Planner is
# the scripted stand-in of tests/github/test_revision_clarification.py: it is never called here.
# HASKAP_TEST_SHOTS names a directory for screenshots (desktop 1440x900, phone 390x844).

from __future__ import annotations

import pytest

from harness.github import auth
from harness.record import revision as rev
from tests.github.test_revision_clarification import (
    _clarifications,
    _conversation_run,
    _Planner,
    _request,
)
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.github_world import TOKEN
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("revision-clarification")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}

# What the clarification conversation's page shows.
SEEN = """await until(() => document.querySelector('[data-part=clarification]') && document.querySelector('[data-part=clar-suggestion]'), 30000);
  const q = s => document.querySelector(s);
  return {title: q('#title').innerText, card: q('[data-part=clarification]').innerText,
    original: q('[data-part=clar-original]').getAttribute('href'), review: q('[data-part=clar-review]').getAttribute('href'),
    files: q('[data-part=clar-files]').getAttribute('href'), quote: q('[data-part=clar-feedback]').innerText,
    suggestions: [...document.querySelectorAll('[data-part=clar-suggestion]')].map(b => b.innerText),
    thread: q('#thread').innerText, back: !!q('#clar-return'), box: !q('#box').hidden,
    overflow: document.documentElement.scrollWidth > innerWidth + 1};"""


# Saves a viewport screenshot named name at size, when screenshots are wanted.
def _shot(page, name, size):
    if SHOTS.parts:
        page.size(*SIZES[size])
        page.shot(SHOTS / f"{name}-{size}.png")


# The clarification conversation's page at each size: what it shows and links to, a suggestion
#   filling the message box, the Review link, the run's Approve tab waiting for clarification, and
#   Return to the review without changes ending on the Approve tab with the candidate offered again.
#   No model call is made.
@pytest.mark.parametrize("size", list(SIZES))
def test_the_clarification_conversation_page(ui, tmp_path, monkeypatch, size):
    from tests.support.browser import Page

    state = ui["state"]
    orig, _pid = _conversation_run(ui)
    planner = _Planner(state, monkeypatch)
    _request(ui, "This is bad.")
    [clar] = _clarifications(state)
    auth.save_token(TOKEN)
    page = Page(tmp_path / f"chrome-{size}", *SIZES[size])
    try:
        signin.open_signed_in(page, ui, f"/#session/{clar.session_id}")
        seen = page.js(SEEN)
        _shot(page, "1-clarification-conversation", size)
        history = page.js("""document.querySelector('[data-part=clar-history-toggle]').click();
          await until(() => !document.querySelector('[data-part=clar-history]').hidden, 5000);
          return document.querySelector('[data-part=clar-history]').innerText""")
        page.click("[data-part=clar-suggestion]")
        filled = page.js("return document.getElementById('input').value")
        _shot(page, "2-suggestion-chosen", size)
        page.click("[data-part=clar-review]")
        review = page.js("await until(() => location.hash === '#run/run-1/review', 15000); return location.hash")
        page.js("location.hash = '#run/run-1/approve'; return 1")
        waiting = page.js("""await until(() => document.querySelector('[data-part=revision-clarifying]') && document.getElementById('approve'), 30000);
          const q = s => document.querySelector(s);
          return {said: q('[data-part=revision-said]').innerText, link: q('[data-part=revision-clarification]').getAttribute('href'),
            approve: !!q('#approve'), overflow: document.documentElement.scrollWidth > innerWidth + 1}""")
        _shot(page, "3-run-waiting-for-clarification", size)
        page.js(f"location.hash = '#session/{clar.session_id}'; return 1")
        page.click("#clar-return")
        back = page.js("""await until(() => location.hash === '#run/run-1/approve'
            && (document.querySelector('[data-part=revision-state]') || {dataset: {}}).dataset.phase === 'withdrawn'
          && document.getElementById('approve'), 30000);
          const q = s => document.querySelector(s);
          return {said: q('[data-part=revision-said]').innerText, words: (q('[data-part=revision-withdrawn]') || {}).innerText || '',
            approve: !!q('#approve')}""")
        _shot(page, "4-returned-to-the-review", size)
        assert not page.errors, page.errors
    finally:
        page.close()
    # Titled "Changes to" the original conversation's title (harness.ui.run_naming).
    assert seen["title"] == 'Changes to "Make total() add the numbers only"', seen
    assert seen["original"] == f"#session/{orig}" and seen["review"] == "#run/run-1/review", seen
    assert seen["files"] == "#run/run-1/files" and seen["quote"] == "This is bad.", seen
    assert "Original conversation: Make total() add the numbers only" in seen["card"], seen
    assert rev.FIRST_QUESTION in seen["thread"] and 2 <= len(seen["suggestions"]) <= 4, seen
    assert seen["back"] and seen["box"] and not seen["overflow"], seen
    assert "Revision 1, waiting for clarification (this request)" in history, history
    assert filled == seen["suggestions"][0] and review == "#run/run-1/review"
    assert waiting["said"] == "Waiting for clarification.", waiting
    assert waiting["link"] == f"#session/{clar.session_id}" and waiting["approve"], waiting
    assert not waiting["overflow"], waiting
    assert back["said"] == "Closed without changes." and back["approve"], back
    assert "You returned to the review without changes." in back["words"], back
    assert planner.calls == []
