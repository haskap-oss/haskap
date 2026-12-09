# tests/github/test_github_disconnect_ui.py
# Purpose: Checks in a browser that after Disconnect GitHub nothing on the page still reads
#   as connected, and the repository chosen before is no longer chosen for new work.
# Used by: pytest (scripts/run_tests.py collects it).
# The real UI over the GitHub stand-in (tests/support/github_world.py), at desktop and phone
#   sizes. HASKAP_TEST_SHOTS=<dir> keeps screenshots of the states before and after
#   (stand-in GitHub, fake token and account).

from __future__ import annotations

import pytest

from tests.support import signin
from tests.support.browser import CHROME
from tests.support.github_world import FULL, TOKEN, get, post
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("github-disconnect-ui")
SIZES = {"desktop": (1280, 860), "phone": (390, 844)}

SIDEBAR = ("const t = document.getElementById('target');"
           " return {name: document.getElementById('target-name').textContent,"
           " who: document.getElementById('gh').textContent, state: document.getElementById('gh').dataset.state,"
           " label: t.getAttribute('aria-label'), side: document.querySelector('[data-part=side-foot]').innerText,"
           " welcome: (document.querySelector('[data-part=welcome]') || {innerText: ''}).innerText}")


# Saves a screenshot of page as name in the shots folder when one is set, after fonts load.
def _shot(page, name: str) -> None:
    if SHOTS.parts:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.js("await document.fonts.ready; await new Promise(r => setTimeout(r, 150)); return 1")
        page.shot(SHOTS / name)


# On the phone size, opens the menu so the sidebar with the repository is visible.
def _show_sidebar(page, size: str) -> None:
    if size == "phone" and not page.js("return !!document.getElementById('target').offsetParent"):
        page.click("#menu")
        page.js("await until(() => document.getElementById('target').offsetParent); return 1")


# Checks that disconnecting from the GitHub sheet shows a notice that the token copy was
#   deleted with a link to GitHub's token settings, leaves no account name or chosen
#   repository on the page.
@pytest.mark.parametrize("size", list(SIZES))
def test_disconnecting_updates_the_page_at_once(ui, tmp_path, size):
    from tests.support.browser import Page

    post(ui, "/api/github/connect", {"token": TOKEN})
    _, chose = post(ui, "/api/github/select", {"full_name": FULL})
    assert chose["ok"], chose
    page = Page(tmp_path / "chrome", *SIZES[size])
    try:
        signin.open_signed_in(page, ui)
        page.js("await until(() => document.getElementById('gh').dataset.state === 'connected'"
                " && (document.querySelector('[data-part=first-run-step][data-key=\"2\"]') || {dataset: {}}).dataset.state === 'done'); return 1")
        _show_sidebar(page, size)
        before = page.js(SIDEBAR)
        _shot(page, f"{size}-1-connected.png")

        # Disconnect from the GitHub sheet, as a person does.
        page.click("#target")
        page.click("[data-part=github-disconnect]")
        page.js("await until(() => document.querySelector('[data-part=github-disconnected]')); return 1")
        notice = page.js("return document.querySelector('[data-part=github-disconnected]').innerText")
        link = page.js("return document.querySelector('[data-part=github-disconnected] a').href")
        _shot(page, f"{size}-2-disconnected-notice.png")
        page.js("[...document.querySelectorAll('[data-part=github-disconnected] button')]"
                ".find(b => b.textContent === 'Done').click();"
                " await until(() => !document.querySelector('[data-part=github-disconnected]')); return 1")
        _show_sidebar(page, size)
        after = page.js(SIDEBAR)
        _shot(page, f"{size}-3-not-connected.png")

        assert not page.errors, page.errors
    finally:
        page.close()

    assert before["state"] == "connected" and before["who"] == "GitHub @octo"
    assert before["name"] == f"{FULL} · main"
    assert "Haskap deleted its copy of the token" in notice and FULL in notice
    assert link.startswith("https://github.com/settings/tokens")
    # Not connected, and no repository chosen for new work: the clone chosen
    # before no longer shows, and nothing says @octo anywhere.
    assert after["state"] == "not-connected" and after["who"] == "GitHub not connected"
    assert after["name"] == "Choose a repository"
    assert "@octo" not in after["side"] + after["label"] + after["welcome"]
    assert FULL not in after["side"]
    assert get(ui, "/api/github")["connected"] is False


# Before GitHub is connected, Connect GitHub has the token field and "How do I get a token?",
#   and no other way in (no local checkout). Opened with a real click, the help links to GitHub's
#   new token page with Haskap's name and access filled in, and to the classic token page.
@pytest.mark.parametrize("size", list(SIZES))
def test_connect_github_says_how_to_get_a_token(ui, tmp_path, size):
    from harness.ui import server
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome", *SIZES[size])
    try:
        signin.open_signed_in(page, ui)
        page.js("await until(() => ghLoaded && metaLoaded); return 1")
        _show_sidebar(page, size)
        page.click("#target")
        page.js("await until(() => document.querySelector('.modal.github [data-part=github-token-help]')); return 1")
        buttons = page.js("return [...document.querySelectorAll('.modal.github button')].map(b => b.textContent)")
        page.click("[data-part=github-token-help] summary")
        page.js("await until(() => document.querySelector('[data-part=github-token-help]').open); return 1")
        help_ = page.js("const h = document.querySelector('[data-part=github-token-help]'), r = h.getBoundingClientRect();"
                        " return {text: h.innerText, links: [...h.querySelectorAll('a')].map(a => [a.textContent, a.href, a.target]),"
                        " right: r.right, width: innerWidth, wide: document.documentElement.scrollWidth > innerWidth}")
        _shot(page, f"{size}-0-connect-github-token-help.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert buttons == ["Connect", "Close"], buttons
    assert "Generate token" in help_["text"] and "Repository access" in help_["text"], help_
    assert help_["links"] == [["GitHub’s new token page", server.GITHUB_NEW_TOKEN, "_blank"],
                              ["classic token", server.GITHUB_NEW_CLASSIC_TOKEN, "_blank"]], help_["links"]
    assert "contents=write" in server.GITHUB_NEW_TOKEN and "pull_requests=write" in server.GITHUB_NEW_TOKEN
    assert help_["right"] <= help_["width"] and not help_["wide"], help_
