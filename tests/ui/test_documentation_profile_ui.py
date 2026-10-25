# tests/ui/test_documentation_profile_ui.py
# Purpose: Checks the Documentation agent profile through the real page in headless
#   Chrome at 1440x900.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The profile is listed with the builders; its editor takes a primary model and
# connection and ordered backups; Save stores exactly that and Clear profile removes it,
# touching no other agent.
# The server runs in this process on the stand-ins; the connections are local records.
# HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import time

import pytest

from harness.runtime import agent_profiles as ap
from tests.planning.test_agent_profiles_ui import (  # noqa: F401 - fixture used by name
    OPUS,
    SOL,
    SONNET,
    TERRA,
    back_to_overview,
    chain_of,
    journey,
    open_editor,
    open_page,
    rows,
    shown_chain,
    stored,
)
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("documentation-profile-ui")


# Scrolls `selector` into view when given, then saves a screenshot under SHOTS when
# HASKAP_TEST_SHOTS is set.
def _shot(page, name, selector=""):
    if selector:
        page.js(f"document.querySelector('{selector}').scrollIntoView({{block: 'center'}}); return 1")
    if SHOTS.name:
        SHOTS.mkdir(parents=True, exist_ok=True)
        time.sleep(0.4)
        page.shot(SHOTS / name)


# Picks the model `sel` (its route and model) for the Documentation profile's position
# `slot` and waits for the list to close.
def _choose(page, slot, sel):
    page.click(f"#pick-documentation-{slot}")
    page.click(f'#pick-documentation-{slot}-list [role=option][data-key="{sel["route"]}::{sel["model"]}"]')
    page.js(f"await until(() => !document.querySelector('#pick-documentation-{slot}-list')); return 1")


# The Documentation profile, listed under Building after the lead builder, saves a
# primary and three backups in the order set by hand, reads back the same after a
# reload, and clears; no other profile changes.
@pytest.mark.parametrize("size", ["desktop"])
def test_the_documentation_profile_saves_a_primary_with_three_ordered_backups_and_clears(
        journey, tmp_path, size):  # noqa: F811
    others = stored()
    page = open_page(journey, tmp_path, size=size)
    try:
        listed = page.js("""const a = document.getElementById('aprow-documentation');
            const g = a && a.closest('[data-part=profile-group]');
            return a && {group: g.querySelector('h3').textContent, state: a.dataset.state,
                         purpose: a.querySelector('[data-part=profile-purpose]').innerText,
                         after: a.closest('li').previousElementSibling
                                ? a.closest('li').previousElementSibling.querySelector('a').id : ''}""")
        _shot(page, f"profiles-overview-documentation-{size}-standin.png", "#aprow-documentation")
        open_editor(page, "documentation")
        _choose(page, 0, SONNET)
        for i, sel in enumerate((SOL, TERRA, OPUS), 1):
            page.click("#pick-documentation-add")
            page.click(f'#pick-documentation-{i}-list [role=option][data-key="{sel["route"]}::{sel["model"]}"]')
            page.js(f"await until(() => !document.querySelector('#pick-documentation-{i}-list')); return 1")
        full = page.js("return document.getElementById('pick-documentation-add').disabled")
        # Order by hand: Backup 3 (Opus) up to Backup 2.
        page.click("#pick-documentation-3-up")
        drafted = [s["name"] for s in shown_chain(page, "documentation")]
        not_yet = stored() == others
        _shot(page, f"profiles-documentation-editor-{size}-standin.png")
        page.click("#aprof-save-documentation")
        page.js("await until(() => document.getElementById('agent-profile-documentation')"
                ".dataset.state === 'saved'); return 1")
        saved_chain = chain_of("documentation")
        back_to_overview(page)
        row = rows(page)["documentation"]
        # Read again from the server: what the page shows is what was stored.
        page.js("location.reload(); return 1")
        page.js("await until(() => document.getElementById('aprow-documentation')); return 1")
        reread = rows(page)["documentation"]
        _shot(page, f"profiles-overview-documentation-saved-{size}-standin.png", "#aprow-documentation")
        open_editor(page, "documentation")
        page.click("#aprof-clear-documentation")
        page.click("#aprof-save-documentation")
        page.js("await until(() => document.getElementById('agent-profile-documentation')"
                ".dataset.state === 'empty'); return 1")
        status = page.js("return document.getElementById('aprof-status-documentation').innerText")
        back_to_overview(page)
        cleared = rows(page)["documentation"]
        assert not page.errors, page.errors
    finally:
        page.close()
    assert listed["group"] == "Building" and listed["state"] == "empty", listed
    # Documentation follows the Builder group (builder, lead-builder, builder-helper) in the
    # profiles list (harness.runtime.agent_profiles.ORDER), so its predecessor is builder-helper.
    assert "Markdown documentation" in listed["purpose"] and listed["after"] == "aprow-builder-helper"
    # Three backups fill the list only when three is the most (ap.MAX_BACKUPS).
    assert full is (3 >= ap.MAX_BACKUPS) and not_yet
    assert drafted == ["Claude Sonnet 5", "GPT-5.6 Sol", "Claude Opus 5", "GPT-5.6 Terra"], drafted
    assert saved_chain == [SONNET, SOL, OPUS, TERRA]
    assert row["state"] == "saved" and row["primary"] == "Claude Sonnet 5 · Anthropic"
    assert row["backups"] == "then GPT-5.6 Sol · OpenAI, Claude Opus 5 · Anthropic, GPT-5.6 Terra · OpenAI"
    assert reread == row
    assert status.startswith("Cleared") and cleared["state"] == "empty"
    assert chain_of("documentation") == [] and stored() == others, "only this agent changed"
