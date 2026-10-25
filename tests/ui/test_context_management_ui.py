# tests/ui/test_context_management_ui.py
# Purpose: Checks each agent profile's Context management choice in Chrome.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The choice (Auto, Favor quality, Conserve usage) sits right after Web search, is saved
# with the card's Save and undone by Cancel; its meaning is shown for each model of the
# profile's chain and worked out again when a model changes; the profiles overview names
# a profile that is not Auto.
# SIMULATED connections (tests/ui/test_web_search_policy_ui.py's world: every agent on
# the Claude subscription). Nothing is sent to any provider. HASKAP_TEST_SHOTS names a
# directory for screenshots (-standin).

from __future__ import annotations

import json
import time

import pytest

from harness.runtime import agent_profiles as ap
from harness.runtime import context_strategy as cs
from tests.support.browser import CHROME
from tests.support.shots import shots_folder
from tests.ui.test_web_search_policy_ui import (
    OPUS,
    PHONE,
    _page,
    world,  # noqa: F401 - fixture used by name
)

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("context-management-ui")
SONNET46 = {"route": "claude-code", "model": "anthropic/claude-sonnet-4-6"}

STATE = """const b = document.getElementById('aprof-cm-builder'); if (!b) return null;
  return {mode: b.dataset.mode, checked: (b.querySelector('input:checked') || {}).value,
    labels: [...b.querySelectorAll('label')].map(l => l.innerText),
    said: document.getElementById('aprof-cm-said-builder').innerText,
    models: [...b.querySelectorAll('[data-part=profile-context-model]')].map(li => li.textContent),
    status: document.getElementById('aprof-status-builder').innerText,
    after_ws: (document.getElementById('aprof-net-builder') || document.getElementById('aprof-ws-builder') || {}).nextElementSibling === b,
    before_save: !!b.nextElementSibling && b.nextElementSibling.classList.contains('aprof-foot'),
    height: b.getBoundingClientRect().height}"""


# Takes desktop and phone screenshots of the builder profile card when HASKAP_TEST_SHOTS
# is set, then restores the desktop size; does nothing otherwise.
def _shot(page, name):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    for size, label in (((1440, 900), "desktop"), (PHONE, "phone")):
        page.size(*size)
        page.js("await new Promise(r => setTimeout(r, 400));"
                " const e = document.getElementById('aprof-ws-builder') || document.getElementById('aprow-builder'),"
                " c = document.getElementById('chat');"
                " if (e && c) c.scrollTop += e.getBoundingClientRect().top - c.getBoundingClientRect().top - 220;"
                " document.querySelectorAll('details.cm-each').forEach(d => { d.open = true; });"
                " await new Promise(r => setTimeout(r, 300)); return 1")
        time.sleep(0.2)
        page.shot(SHOTS / f"{name}-{label}-standin.png")
    page.size(1440, 900)


# Waits in the page up to 20 seconds for the JS condition js_cond to hold.
def _until(page, js_cond):
    page.js(f"await until(() => {js_cond}, 20000); return 1", timeout=40)


# The builder profile's Context management follows Web search (and its Network in commands
# below it), explains each chain
# model, recomputes for a draft change, is undone by Cancel, saved by Save for that
# profile only, and named in the overview.
def test_context_management_beside_web_search_per_model_and_saved_with_the_card(world, tmp_path):  # noqa: F811
    assert ap.save("builder", OPUS, [SONNET46], rts=world["rts"])
    page = _page(world, tmp_path, "/#agent-profiles/builder")
    try:
        _until(page, "document.querySelector('#aprof-cm-builder [data-part=profile-context-model]')")
        got = page.js(STATE)
        assert got["after_ws"] and got["before_save"], got
        assert got["labels"] == ["Auto", "Favor quality", "Conserve usage"]
        assert got["mode"] == got["checked"] == "auto" and got["height"] < 120, got
        assert got["said"] == cs.AUTO_WORDS[cs.BUILD][0].upper() + cs.AUTO_WORDS[cs.BUILD][1:] + "."
        # Each model of the chain, on its own window.
        assert got["models"] == [
            "Primary · Claude Opus 5.5: Whole 1M window; Claude Code compacts near it.",
            "Backup 1 · Claude Sonnet 4.6: Whole 200K window; Claude Code compacts near it."], got
        # Conserve usage, not yet saved: worked out again for each model.
        page.click("label[for=aprof-cm-mode-builder-conserve]")
        _until(page, "/Held to 200K/.test(document.getElementById('aprof-cm-builder').textContent)")
        got = page.js(STATE)
        assert got["status"] == "Unsaved changes." and cs.current().mode_of("builder") == "auto"
        assert got["models"][0].endswith("Held to 200K of its 1M (Claude Code's documented "
                                         "setting); compacts near that.")
        assert "no documented setting compacts earlier" in got["models"][1]
        _shot(page, "profile-context-unsaved")
        # A model changed in the draft: worked out again on the new one.
        page.js(f"document.getElementById('aprof-cm-builder').update([{json.dumps(SONNET46)}, "
                f"{json.dumps(OPUS)}]); return 1")
        _until(page, "/Backup 1 · Claude Opus 5.5: Held to 200K/.test("
                     "document.getElementById('aprof-cm-builder').textContent)")
        # Cancel puts it back; Save keeps it.
        page.click("#aprof-cancel-builder")
        assert page.js(STATE)["checked"] == "auto"
        page.click("label[for=aprof-cm-mode-builder-conserve]")
        page.click("#aprof-save-builder")
        _until(page, "document.getElementById('aprof-status-builder').innerText === 'Saved.'")
        assert cs.current().mode_of("builder") == "conserve"
        assert cs.current().mode_of("research") == "auto", "no other profile changed"
        _shot(page, "profile-context-saved")
        # The overview names it.
        page.js("location.hash = '#agent-profiles'; await until(() => document.getElementById('aprow-builder'), 30000); return 1")
        rows = page.js("return Object.fromEntries([...document.querySelectorAll('[data-part=profile-row]')]"
                       ".map(a => [a.id.slice(6), (a.querySelector('[data-part=profile-context-tag]') || {}).innerText || '']))")
        assert rows["builder"] == "Context: Conserve usage" and rows["research"] == "", rows
        _shot(page, "profiles-overview-context")
        assert world["searches"] == [], "saving started nothing"
        assert page.errors == [], page.errors
    finally:
        page.quit()
