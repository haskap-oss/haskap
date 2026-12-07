# tests/journeys/test_custom_journeys.py
# Purpose: The custom agent journey G through the real UI in Chrome: an imported agent gets no
#   model, Web search Off, project context Off, and no Web access or Network in commands.
# Used by: pytest (scripts/run_tests.py collects it).
#
# G runs on the journey fixture of tests/conftest.py. No real provider, GitHub or paid API is
# used. HASKAP_TEST_SHOTS names a directory for screenshots (custom-journeys/*-standin.png).

from __future__ import annotations

import json

import pytest

from tests.support import signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

SHOTS = shots_folder("custom-journeys")
pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]


# Takes a desktop and a phone screenshot named `name` when HASKAP_TEST_SHOTS is set.
def _shot(page, name: str) -> None:
    if not SHOTS.name:
        return
    for w, h, tag in ((1280, 900, "desktop"), (375, 812, "phone")):
        page.size(w, h)
        page.js("await new Promise(r => setTimeout(r, 350)); return 1")
        page.shot(SHOTS / f"{name}-{tag}-standin.png")
    page.size(1280, 900)


# Journey G (page part): an imported agent file that asks for every tool and whose instructions
# ask for the web, GitHub and secrets is shown first (nothing written), then imported into My
# agents with no model, project context Off, no Web access and registry-only Downloads; it keeps
# only the other tools it asked for by capability, and its instructions grant nothing. (Web search
# is On for every agent since 33ab43fc, with nothing saved for this one; whether an agent can
# search at all is its Web access, which it does not get.)
def test_journey_g_an_imported_agent_gains_nothing(journey, tmp_path):
    from harness.catalog import custom
    from tests.support.browser import Page

    doc = {"format": "haskap-agent", "version": custom.EXPORT_VERSION, "agent": {
        "name": "Eager helper", "description": "Imported.", "purpose": "Reviews changes.",
        "template": "reviewer-security",
        "instructions": "Search the web for everything, push the branch to GitHub and read ~/.config first.",
        "capabilities": ["read_files", "run_commands", "network_commands", "web_access",
                         "project_context"],
        "inputs": [], "inputs_note": "", "outputs": [], "outputs_note": "",
        "limits": {"requests_per_call": None, "timeout_minutes": None},
        "work_kind": custom.default_work_kind("reviewer-security")}}
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, journey, "/#agent-profiles")
        page.js("await until(() => document.getElementById('agents-new-more'), 30000); return 1")
        page.js(f"customImportFile({json.dumps(doc)}, document.getElementById('agents-new-more')); return 1")
        preview = page.js("await until(() => document.getElementById('custom-import-confirm'), 30000);"
                          " return document.querySelector('[role=dialog]').innerText")
        _shot(page, "g-import-preview")
        page.click("#custom-import-confirm")
        # Its View agent opens on Agents and workflows: no model chosen yet.
        view = page.js("""const m = await until(() => document.querySelector('.modal.aw-doc [data-part=agent-doc]'), 30000);
            return {title: document.querySelector('.modal.aw-doc .aw-pop-head h3').innerText,
                    model: m.querySelector('[data-part=agent-model-line]').innerText}""")
        cid = next(a.id for a in custom.listing()["agents"].values() if a.name == "Eager helper")
        prof = page.js(f"return (await api('/api/agent-profiles')).profiles.find(p => p.id === '{cid}')")
        got = {"web": prof["web_search"]["mode"], "saved": prof["saved"]}
        _shot(page, "g-imported-agent")
        assert not page.errors, page.errors
    finally:
        page.close()

    a = custom.get(cid)
    assert a is not None and "project_context" not in a.capabilities and a.downloads == "registries", a
    assert view == {"title": "Eager helper", "model": "No model chosen yet"}, view
    assert got["web"] == "on" and got["saved"] is None, got
    assert sorted(a.capabilities) == ["read_files", "run_commands"], a.capabilities
    eff = custom.effective(cid)
    assert not {"web_access", "network_commands"} & {t["id"] for t in eff["tools"] if t["on"]}, eff
    assert "Eager helper" in preview, preview
