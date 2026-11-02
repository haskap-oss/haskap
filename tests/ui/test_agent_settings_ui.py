# tests/ui/test_agent_settings_ui.py
# Purpose: Checks agent-setting labels, controls, and the built-in save/reload browser journey.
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


@pytest.mark.parametrize("part", ["agent_settings.js", "websearch.js", "myagents.js", "myworkflows.js", "graph.js"])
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
          host.append(workflowAgentSettings(member, profile, {profileLink: true}));
          const chips = [...host.querySelectorAll('[data-part=agent-setting]')];
          const communication = chips.find(x => x.dataset.setting === 'communication');
          communication.focus(); communication.dispatchEvent(new FocusEvent('focus'));
          const tip = document.getElementById(communication.getAttribute('aria-describedby'));
          const r = tip.getBoundingClientRect();
          const record = {web_search: '', downloads: '', communication: '', interrupts: ''};
          const form = agentSettingsForm('agent-setting-test-form', record, profile, null);
          host.append(form);
          const labels = () => [...form.querySelectorAll('[data-part=custom-agent-preview-labels] [data-part=agent-setting]')]
            .map(x => [x.dataset.setting, x.dataset.value]);
          const initialPreview = labels();
          const choice = form.querySelector('input[name="agent-setting-test-form-communication"][value="board"]');
          choice.checked = true; choice.dispatchEvent(new Event('change', {bubbles: true}));
          return {
            chips: chips.map(x => [x.dataset.setting, x.dataset.value, x.dataset.source]),
            tooltip: {role: tip.getAttribute('role'), parent: tip.parentElement.tagName,
              text: tip.innerText, current: [...tip.querySelectorAll('[aria-current=true]')].map(x => x.innerText),
              left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: innerWidth, height: innerHeight},
            warning: (host.querySelector('[data-part=non-blind-warning]') || {}).innerText || '',
            saved: record.communication,
            customRecord: customRecordOf({web_search: 'on', downloads: 'registries',
              communication: 'board', interrupts: 'asks'}),
            initialPreview, preview: labels(),
            describedBy: communication.getAttribute('aria-describedby') === tip.id,
            focusable: communication.tabIndex === 0,
          };""".replace("__SETTING_CHOICES__", json.dumps(registry)))
        linked = page.js("""const chip = document.querySelector('#agent-setting-test [data-setting=interrupts]');
          chip.focus(); chip.dispatchEvent(new FocusEvent('focus'));
          chip.dispatchEvent(new KeyboardEvent('keydown', {key: 'Tab', bubbles: true}));
          const tip = document.getElementById(chip.getAttribute('aria-describedby'));
          const into = tip.contains(document.activeElement) && document.activeElement.tagName === 'A';
          tip.dispatchEvent(new KeyboardEvent('keydown', {key: 'Tab', shiftKey: true, bubbles: true}));
          return {into, back: document.activeElement === chip};""")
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
    assert got["saved"] == "board"
    assert got["customRecord"]["communication"] == "board" and got["customRecord"]["interrupts"] == "asks"
    assert got["customRecord"]["downloads"] == "registries"
    assert "web_search" not in got["customRecord"]
    assert got["initialPreview"] == [["web_search", "on"], ["downloads", "open"],
                                     ["communication", "handoffs"], ["interrupts", "silent"]]
    assert got["preview"] == [["web_search", "on"], ["downloads", "open"],
                              ["communication", "board"], ["interrupts", "silent"]]
    assert linked == {"into": True, "back": True}
    assert dismissed == {"focus": True, "hidden": True}
    assert settings["globalSwitch"] is False
    assert "Each agent searches as its Agent profile says" in settings["explanation"]
    assert settings["kept"] == ["ws-fallback", "ws-limit", "ws-strict", "ws-paid"]


@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
@pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")
def test_built_in_shared_traits_save_and_survive_reload(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#agent-profiles/builder';"
                " await until(() => document.getElementById('aprof-settings-form-builder'), 30000); return 1")
        initial = page.js("""const form = document.getElementById('aprof-settings-form-builder');
          return {fields: [...form.querySelectorAll('.as-field')].map(x => x.dataset.setting),
            selected: [...form.querySelectorAll('input:checked')].map(x => [x.name, x.value]),
            webSearch: !!document.getElementById('aprof-ws-builder'),
            saveDisabled: document.getElementById('aprof-save-builder').disabled};""")
        assert initial["fields"] == ["downloads", "communication", "interrupts"]
        assert initial["selected"] == [["aprof-settings-form-builder-downloads", ""],
                                       ["aprof-settings-form-builder-communication", ""],
                                       ["aprof-settings-form-builder-interrupts", ""]]
        assert initial["webSearch"] and initial["saveDisabled"]

        page.js("document.getElementById('aprof-settings-form-builder-downloads-registries').click();"
                " document.getElementById('aprof-settings-form-builder-communication-board').click();"
                " document.getElementById('aprof-settings-form-builder-interrupts-asks').click(); return 1")
        assert page.js("return document.getElementById('aprof-save-builder').disabled") is False
        page.click("#aprof-cancel-builder")
        cancelled = page.js("""const form = document.getElementById('aprof-settings-form-builder');
          return {values: [...form.querySelectorAll('input:checked')].map(x => x.value),
            disabled: document.getElementById('aprof-save-builder').disabled};""")
        assert cancelled == {"values": ["", "", ""], "disabled": True}

        page.js("document.getElementById('aprof-settings-form-builder-downloads-registries').click();"
                " document.getElementById('aprof-settings-form-builder-communication-board').click();"
                " document.getElementById('aprof-settings-form-builder-interrupts-asks').click(); return 1")
        page.click("#aprof-save-builder")
        saved = page.js("""await until(() => document.getElementById('aprof-save-builder').disabled
            && document.getElementById('aprof-status-builder').textContent === 'Saved.');
          const p = (await api('/api/agent-profiles')).profiles.find(x => x.id === 'builder');
          return {raw: p.profile_settings, effective: p.agent_settings,
            web: p.web_search.mode, preview: [...document.querySelectorAll(
              '#aprof-settings-form-builder [data-part=custom-agent-preview-labels] [data-setting]')]
              .map(x => [x.dataset.setting, x.dataset.value])};""")
        assert saved["raw"] == {"downloads": "registries", "communication": "board", "interrupts": "asks"}
        assert saved["effective"]["downloads"]["value"] == "registries"
        assert saved["effective"]["communication"]["value"] == "board"
        assert saved["effective"]["interrupts"]["value"] == "asks"
        assert saved["preview"] == [["downloads", "registries"],
                                    ["communication", "board"], ["interrupts", "asks"]]

        page.goto(page.js("return location.href"))
        reloaded = page.js("""await until(() => document.getElementById('aprof-settings-form-builder'), 30000);
          const form = document.getElementById('aprof-settings-form-builder');
          return {values: [...form.querySelectorAll('input:checked')].map(x => x.value),
            chips: [...document.querySelectorAll('#agent-profile-builder [data-part=profile-editor-settings] [data-setting]')]
              .map(x => [x.dataset.setting, x.dataset.value])};""")
        assert reloaded["values"] == ["registries", "board", "asks"]
        assert dict(reloaded["chips"])["downloads"] == "registries"
        assert dict(reloaded["chips"])["communication"] == "board"
        assert dict(reloaded["chips"])["interrupts"] == "asks"

        page.js("document.getElementById('aprof-settings-form-builder-downloads-default').click();"
                " document.getElementById('aprof-settings-form-builder-communication-default').click();"
                " document.getElementById('aprof-settings-form-builder-interrupts-default').click(); return 1")
        page.click("#aprof-save-builder")
        reset = page.js("""await until(() => document.getElementById('aprof-save-builder').disabled
            && document.getElementById('aprof-status-builder').textContent === 'Saved.');
          const p = (await api('/api/agent-profiles')).profiles.find(x => x.id === 'builder');
          return {raw: p.profile_settings, web: p.web_search.mode};""")
        assert reset == {"raw": {"downloads": "", "communication": "", "interrupts": ""},
                         "web": saved["web"]}

        kinds = {}
        for profile_id in ("lead-builder", "cad-builder"):
            page.js(f"location.hash = '#agent-profiles/{profile_id}';"
                    f" await until(() => document.getElementById('aprof-settings-form-{profile_id}'), 30000); return 1")
            kinds[profile_id] = page.js(f"""return [...document.querySelectorAll(
              '#aprof-settings-form-{profile_id} .as-field')].map(x => x.dataset.setting)""")
        assert kinds == {pid: ["downloads", "communication", "interrupts"] for pid in kinds}
        assert not page.errors, page.errors
    finally:
        page.close()
