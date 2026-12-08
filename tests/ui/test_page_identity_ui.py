# tests/ui/test_page_identity_ui.py
# Purpose: Checks in Chrome that every view names itself: the browser tab's title follows the page
#   (its name, "Haskap" on the start page), and an address of no page says so with a way back.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server runs over tests/support/github_world.py's world (signed in, GitHub stood in).
# No model is asked anything. HASKAP_TEST_SHOTS names a directory for screenshots (desktop
# 1440x900, phone 390x844).

from __future__ import annotations

import pytest

from tests.support import signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("page-identity")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}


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


# The tab's title is the page's: the page's name, "Haskap" on the start page. An address of no page
# (#profiles) says so, with no composer, and its button goes back to the start page.
@pytest.mark.parametrize("size", list(SIZES))
def test_the_tab_title_names_each_view_and_an_unknown_address_says_so(ui, tmp_path, size):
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

        st = page.js("open('settings', 'system'); await until(() => /Settings|System/.test(document.getElementById('title').textContent), 10000);"
                     " return [document.title, document.getElementById('title').textContent.trim()]")
        assert st[0] == st[1] + " · Haskap", st
        assert not page.errors, page.errors
    finally:
        page.close()
