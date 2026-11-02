# tests/github/test_github_disconnect_ui.py
# Purpose: Checks in a browser that after Disconnect GitHub nothing on the page still reads
#   as connected, and that the clone chosen before reads as a local repository when chosen
#   by path.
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
#   repository on the page, and that the clone chosen again by path shows as "Local clone
#   of", connected as a local folder with GitHub not connected for publishing.
@pytest.mark.parametrize("size", list(SIZES))
def test_disconnecting_updates_the_page_at_once_and_keeps_the_local_clone_apart(ui, tmp_path, size):
    from tests.support.browser import Page

    post(ui, "/api/github/connect", {"token": TOKEN})
    _, chose = post(ui, "/api/github/select", {"full_name": FULL})
    assert chose["ok"], chose
    clone = chose["clone"]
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

        # The clone is still on disk; chosen again as a local checkout it
        # reads as a local repository, never as GitHub connected.
        _, chosen = post(ui, "/api/target", {"path": clone})
        assert chosen.get("ok"), chosen
        page.js("await loadMeta(); await loadGithub(); render(); return 1")
        page.js("await until(() => document.getElementById('target-name').textContent.startsWith('Local clone of')); return 1")
        _show_sidebar(page, size)
        local = page.js(SIDEBAR)
        _shot(page, f"{size}-4-local-clone-available.png")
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
    # The local clone, chosen by path: available, and said to be local.
    assert local["name"] == f"Local clone of {FULL} · main", local
    # It is the folder chosen to work in, and the label says GitHub is not connected for publishing.
    assert local["who"] == "Connected to " + FULL.split("/")[-1], local
    assert "GitHub is not connected for publishing" in local["label"] and "@octo" not in local["side"] + local["label"]
    assert get(ui, "/api/github")["connected"] is False
