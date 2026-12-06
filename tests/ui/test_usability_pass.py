# tests/ui/test_usability_pass.py
# Purpose: Checks everyday UI surfaces in Chrome on the stand-ins, with real clicks and
#   keys.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Help sits beside Settings; the home screen shows no clone path and no draft-PR
# promise; billing is said directly (and simulated in the demo).
# Pages are at the default 1280x900, or the desktop size (SIZES) where a test is
# parametrized. Needs a sandbox and Landlock ABI 6.

from __future__ import annotations

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support import signin

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SIZES = {"desktop": (1280, 900)}


# Opens a Chrome page signed in with GitHub connected and the repository chosen
# (everything before the first message).
# Returns: the Page; the caller closes it.
def _page(journey, tmp_path, name="chrome"):
    from tests.support.browser import Page
    from tests.ui.test_ui_conversation import _signed_in

    page = Page(tmp_path / name)
    _signed_in(page, journey)
    return page


# Help is a visible button of at least 36x36 px just left of Settings, outside the page
# list, and Enter on it opens Help as the current page without sideways scroll.
@pytest.mark.parametrize("size", ["desktop"])
def test_help_sits_beside_settings_and_opens_by_keyboard(journey, tmp_path, size):
    page = _page(journey, tmp_path)
    try:
        page.size(*SIZES[size])
        if not page.js("return !!document.getElementById('nav-help').offsetParent"):
            page.click("#menu")
            page.js("await until(() => document.querySelector('#menu[aria-expanded=true]')); return 1")
        foot = page.js("""const h = document.getElementById('nav-help'), s = document.getElementById('nav-settings');
            const a = h.getBoundingClientRect(), b = s.getBoundingClientRect();
            return {name: h.textContent.trim(), title: h.title, visible: !!h.offsetParent,
                    beside: Math.abs(a.top - b.top) < 2 && a.right <= b.left + 1 && b.left - a.right < 12,
                    size: [Math.round(a.width), Math.round(a.height)],
                    inPages: !!document.querySelector('[data-part=main-nav] #nav-help')}""")
        page.js("document.getElementById('nav-help').focus(); return 1")
        page.press("Enter")
        opened = page.js("await until(() => location.hash === '#help' && document.getElementById('help-heading'));"
                         " return {current: document.getElementById('nav-help').getAttribute('aria-current'),"
                         " wide: document.documentElement.scrollWidth}")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert foot["name"] == "Help" and foot["title"] == "Help" and foot["visible"], foot
    assert foot["beside"] and not foot["inPages"], foot
    assert foot["size"][0] >= 36 and foot["size"][1] >= 36, "a usable click target"
    assert opened["current"] == "page" and opened["wide"] <= SIZES[size][0], opened


# The home screen's steps are centred under the heading, name the repository and the
# account but not the project folder or a draft pull request, and mark describing the
# task as the current step.
def test_the_home_screen_shows_the_project_not_its_folder_and_promises_no_draft_pr(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        folder = page.js("return meta.repo_path")
        home = page.js("""const S = k => document.querySelector('[data-part=first-run-step][data-key="' + k + '"]');
            await until(() => S(2) && S(2).dataset.state === 'done');
            const e = document.querySelector('[data-part=welcome]');
            return {text: e.innerText, details: e.querySelectorAll('details').length,
                    project: S(2).innerText, account: S(1).innerText, now: S(3).dataset.state,
                    // Centre of the steps against the heading's: the column is centred.
                    off: (r => r.left + r.width / 2)(e.querySelector('[data-part=first-run-steps]').getBoundingClientRect())
                       - (r => r.left + r.width / 2)(e.querySelector('h2').getBoundingClientRect())}""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert abs(home["off"]) < 2, f"the steps are {home['off']}px off centre"
    assert len(folder) > 3 and folder not in home["text"], folder
    assert "local path" not in home["text"].lower() and home["details"] == 0
    assert "draft pull request" not in home["text"] and "draft PR" not in home["text"]
    assert "acme/widgets · main" in home["project"] and "@octo" in home["account"]
    assert home["now"] == "current", "the next step, describing the task, is the one marked"


# The planner line says the route billed and the conversation's API spending limit
# directly; in the demo it says it is simulated and nothing is billed.
def test_billing_is_said_directly_and_the_demo_says_it_is_simulated(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        real = page.js("return (await until(() => document.getElementById('planner-line').textContent)).trim()")
        page.close()
        journey["state"].demo = "SIMULATED DEMO for this test"
        from tests.support.browser import Page

        page = Page(tmp_path / "demo")
        signin.open_signed_in(page, journey)
        demo = page.js("return (await until(() => document.getElementById('planner-line').textContent)).trim()")
        assert not page.errors, page.errors
    finally:
        page.close()
        journey["state"].demo = ""
    # The model is named only in the composer's picker: the line starts with what it is billed to.
    assert real.startswith("Billed through ") and " API. " in real, real
    assert "API spending limit for this conversation: $" in real and "may spend" not in real, real
    # The billing sentence says it is simulated; Haskap's line may follow it.
    assert "Simulated: nothing is billed." in demo and "Billed through" not in demo, demo


