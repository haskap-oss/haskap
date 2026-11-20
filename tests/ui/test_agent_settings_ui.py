# tests/ui/test_agent_settings_ui.py
# Purpose: Checks the agent-setting labels and their tooltips, Settings > Web search's parts, and
#   that a built-in agent's saved settings apply (no page edits them now).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from harness.catalog import agent_settings
from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_workflow_pages import _page

ROOT = Path(__file__).resolve().parents[2]
NODE = next((str(p) for p in ROOT.glob("haskap-data/toolchains/node-*/bin/node")), "node")


@pytest.mark.parametrize("part", ["agent_settings.js", "websearch.js", "myagents.js", "graph.js"])
def test_agent_setting_page_parts_are_valid_javascript(part):
    got = subprocess.run([NODE, "--check", str(ROOT / "harness" / "ui" / "page" / part)],
                         capture_output=True, text=True, check=False, timeout=60)
    assert got.returncode == 0, got.stderr


@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
@pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")
def test_shared_agent_settings_work_by_keyboard_and_stay_in_the_viewport(journey, tmp_path):
    registry = agent_settings.declarations()
    page = _page(journey, tmp_path)
    try:
        page.size(390, 844)
        page.js("location.hash = '#agent-profiles'; await until(() => document.getElementById('profiles-page'), 30000); return 1")
        got = page.js("""
          const host = el('div'); host.id = 'agent-setting-test';
          host.style.cssText = 'position:fixed;right:8px;bottom:8px;width:300px;overflow:hidden;background:var(--raised)';
          document.body.append(host);
          const profile = {id: 'example', name: 'Example', setting_choices: __SETTING_CHOICES__,
            setting_defaults: {web_search: {value: 'on'}, downloads: {value: 'open'},
              communication: {value: 'handoffs'}, interrupts: {value: 'silent'}},
            web_search: {mode: 'auto'}, downloads: 'open',
            communication: {value: 'blind', source: 'agent'}, interrupts: 'silent'};
          const member = {profile: 'example', review: true, parameters: {
            communication: {value: 'board', reason: 'Share the recorded findings.'}}};
          host.append(workflowAgentSettings(member, profile, {}));
          const chips = [...host.querySelectorAll('[data-part=agent-setting]')];
          const communication = chips.find(x => x.dataset.setting === 'communication');
          communication.focus(); communication.dispatchEvent(new FocusEvent('focus'));
          const tip = document.getElementById(communication.getAttribute('aria-describedby'));
          const r = tip.getBoundingClientRect();
          return {
            chips: chips.map(x => [x.dataset.setting, x.dataset.value, x.dataset.source]),
            tooltip: {role: tip.getAttribute('role'), parent: tip.parentElement.tagName,
              text: tip.innerText, current: [...tip.querySelectorAll('[aria-current=true]')].map(x => x.innerText),
              left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: innerWidth, height: innerHeight},
            warning: (host.querySelector('[data-part=non-blind-warning]') || {}).innerText || '',
            links: tip.querySelectorAll('a').length,
            describedBy: communication.getAttribute('aria-describedby') === tip.id,
            focusable: communication.tabIndex === 0,
          };""".replace("__SETTING_CHOICES__", json.dumps(registry)))
        page.js("""document.querySelector('#agent-setting-test [data-setting=communication]')
          .dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true})); return 1""")
        dismissed = page.js("""const old = document.getElementById('agent-setting-test');
          const chip = old.querySelector('[data-setting=communication]');
          const tip = document.getElementById(chip.getAttribute('aria-describedby'));
          return {focus: document.activeElement === chip, hidden: !tip || tip.hidden};""")
        page.js("document.getElementById('agent-setting-test').remove(); return 1")
        settings = page.js("""const realFetch = window.fetch;
          window.fetch = async () => new Response(JSON.stringify({
            fallbacks: [{id: '', label: 'Automatic', line: 'Choose automatically.', selectable: true}],
            fallback: '', limits: {min: 1, max: 100}, limit_per_run: 7, strict: true,
            strict_line: 'Strict limits.', paid_enabled: false, paid_line: 'Paid search is off.'}),
            {status: 200, headers: {'Content-Type': 'application/json'}});
          const panel = el('div'); document.body.append(panel);
          try { await drawWebSearchSettings(panel); } finally { window.fetch = realFetch; }
          const out = {globalSwitch: !!document.getElementById('ws-enabled'),
            explanation: (document.getElementById('ws-profile-policy') || {}).innerText || '',
            kept: ['ws-fallback', 'ws-limit', 'ws-strict', 'ws-paid', 'run-ws-mode']
              .filter(id => document.getElementById(id)).map(id => id)};
          panel.remove(); return out;""")
        assert not page.errors, page.errors
    finally:
        page.close()
    values = {"web_search": "auto", "downloads": "open", "communication": "board", "interrupts": "silent"}
    sources = {"web_search": "profile", "downloads": "profile",
               "communication": "workflow", "interrupts": "profile"}
    assert got["chips"] == [[key, values[key], sources[key]] for key in registry], got
    assert got["describedBy"] is True and got["focusable"] is True
    assert got["tooltip"]["role"] == "tooltip" and got["tooltip"]["parent"] == "BODY"
    assert "Shared board" in got["tooltip"]["text"] and "Set by this workflow" in got["tooltip"]["text"]
    assert "Workflow reason: Share the recorded findings." in got["tooltip"]["text"]
    assert got["tooltip"]["current"] == ["Shared board"]
    assert 0 <= got["tooltip"]["left"] <= got["tooltip"]["right"] <= got["tooltip"]["width"]
    assert 0 <= got["tooltip"]["top"] <= got["tooltip"]["bottom"] <= got["tooltip"]["height"]
    assert "no longer independent" in got["warning"]
    # No link to an agent's editor (gone): the tooltip only explains.
    assert got["links"] == 0
    assert dismissed == {"focus": True, "hidden": True}
    assert settings["globalSwitch"] is False
    assert "Each agent searches as its own settings say" in settings["explanation"]
    assert settings["kept"] == ["ws-fallback", "ws-limit", "ws-strict", "ws-paid"]


# A built-in agent's saved Downloads, Communication and Interrupts (saved through the store: no
# page edits them now) are what the server reports as its effective settings, after a fresh read
# too; clearing them (the store's empty values) brings back the declared defaults, and Web search
# is untouched.
def test_built_in_shared_traits_saved_apply_and_survive_a_reread(journey):
    from harness.runtime import search_settings
    from tests.planning.test_agent_profiles_ui import view_of

    assert search_settings.save_profile_settings("builder", {
        "downloads": "", "communication": "", "interrupts": ""})["ok"]
    before = view_of(journey, "builder")
    assert search_settings.save_profile_settings("builder", {
        "downloads": "registries", "communication": "board", "interrupts": "asks"})["ok"]
    for _ in range(2):
        v = view_of(journey, "builder")
        assert v["profile_settings"] == {"downloads": "registries", "communication": "board",
                                         "interrupts": "asks"}
        assert {k: v["agent_settings"][k]["value"] for k in ("downloads", "communication", "interrupts")} \
            == {"downloads": "registries", "communication": "board", "interrupts": "asks"}
    assert search_settings.save_profile_settings("builder", {
        "downloads": "", "communication": "", "interrupts": ""})["ok"]
    after = view_of(journey, "builder")
    assert after["profile_settings"] == before["profile_settings"]
    assert after["web_search"]["mode"] == before["web_search"]["mode"]
    assert {k: after["agent_settings"][k]["value"] for k in ("downloads", "communication", "interrupts")} \
        == {k: before["agent_settings"][k]["value"] for k in ("downloads", "communication", "interrupts")}
