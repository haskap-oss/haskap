# tests/ui/test_help_chat_ui.py
# Purpose: Checks the help assistant's pop-up (page/help_chat.js) in a real browser: the "?" button
#   opens it, an empty chat offers example questions, a question with no model connected is
#   answered with the matching help sections as links (harness.haskap_agents.helper's own search),
#   a proposed Open goes to its page and a proposed theme switch happens only on Confirm; Escape
#   closes it and gives focus back to the button.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_settings_ui import _page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


def test_the_help_pop_up_answers_from_the_help_and_acts_only_on_confirm(journey, tmp_path, monkeypatch):
    from harness.haskap_agents import helper
    from harness.ui import help_chat_routes

    monkeypatch.setattr(help_chat_routes, "connection", lambda state: "")
    page = _page(journey, tmp_path)
    try:
        page.js("await until(() => document.getElementById('help-fab'), 20000); return 1")
        first = page.js("""document.getElementById('help-fab').click();
          await until(() => document.querySelector('.help-chat-try'), 10000);
          return {tries: [...document.querySelectorAll('.help-chat-try')].map(b => b.innerText),
                  open: document.getElementById('help-fab').getAttribute('aria-expanded')}""")
        assert len(first["tries"]) == 3 and first["open"] == "true", first
        # The shared composer, as in Describe a theme: voice while empty, the send arrow once typed.
        mode = page.js("return document.getElementById('help-chat-send').dataset.mode")
        assert mode == "voice", mode
        page.click("#help-chat-text")
        page.call("Input.insertText", text="How do I open Haskap away from home?")
        assert page.js("return document.getElementById('help-chat-send').dataset.mode") != "voice"
        page.press("Enter")
        got = page.js("""await until(() => document.querySelectorAll('[data-part=help-chat-msg]').length >= 2, 20000);
          const last = [...document.querySelectorAll('[data-part=help-chat-msg]')].pop();
          return {text: last.innerText, links: [...last.querySelectorAll('.help-chat-sources a')].map(a => a.href)}""")
        assert "No model" in got["text"] or "no model" in got["text"], got
        assert any(h.endswith("docs/install/remote.md#from-anywhere") and h.startswith("https://github.com/haskap-oss/haskap/blob/main/")
                   for h in got["links"]), got
        # An answer that proposes actions: Open goes there; the theme switches only on Confirm.
        def ask(text, connection="", root=None, opener=None):
            return {"id": "help-x", "busy": False, "model": {"ready": True, "name": "Test"}, "messages": [
                {"who": "person", "text": text},
                {"who": "helper", "text": "You can switch to dark.", "actions": [
                    {"action": "theme:dark", "label": "Switch to dark"},
                    {"action": "open:settings/access", "label": "Open Access & devices"},
                    {"action": "delete:everything", "label": "Never drawn"}]}]}
        monkeypatch.setattr(helper, "ask", ask)
        before = page.js("return document.documentElement.getAttribute('data-theme')")
        page.click("#help-chat-text")
        page.call("Input.insertText", text="dark please")
        page.press("Enter")
        acts = page.js("""const before = """ + json.dumps(before) + """;
          await until(() => document.querySelectorAll('.help-chat-action button').length >= 2, 20000);
          const buttons = [...document.querySelectorAll('.help-chat-action button')].map(b => b.innerText);
          const still = document.documentElement.getAttribute('data-theme');
          [...document.querySelectorAll('.help-chat-action button')].find(b => b.innerText === 'Confirm').click();
          await until(() => document.documentElement.getAttribute('data-theme') === 'dark', 5000);
          [...document.querySelectorAll('.help-chat-action button')].find(b => b.innerText.includes('Access')).click();
          await until(() => location.hash === '#settings/access', 5000);
          return {before, still, buttons, after: document.documentElement.getAttribute('data-theme'), hash: location.hash}""")
        assert acts["still"] == acts["before"], "nothing changes before Confirm"
        assert acts["buttons"] == ["Confirm", "Open Access & devices"], acts
        assert acts["after"] == "dark" and acts["hash"] == "#settings/access", acts
        closed = page.js("""document.getElementById('help-chat-text').dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
          await until(() => document.getElementById('help-chat').hidden, 3000);
          return document.activeElement.id""")
        assert closed == "help-fab"
        assert not page.errors, page.errors
    finally:
        page.close()


# Settings, Voice and look, Help button: off hides the button at once and after a reload; on
# shows it again.
def test_the_help_button_can_be_turned_off_in_settings(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#settings/look'; await until(() => document.getElementById('help-button-switch') && document.getElementById('help-fab'), 20000); return 1")
        assert page.js("return document.getElementById('help-button-switch').getAttribute('aria-checked')") == "true"
        page.click("#help-button-switch")
        page.js("await until(() => document.getElementById('help-fab').hidden, 5000); return 1")
        page.js("location.reload(); return 1")
        hidden = page.js("""await until(() => document.getElementById('help-fab'), 20000);
          return getComputedStyle(document.getElementById('help-fab')).display""")
        assert hidden == "none", hidden
        page.js("location.hash = '#settings/look'; await until(() => document.getElementById('help-button-switch'), 20000); return 1")
        assert page.js("return document.getElementById('help-button-switch').getAttribute('aria-checked')") == "false"
        page.click("#help-button-switch")
        shown = page.js("""await until(() => !document.getElementById('help-fab').hidden, 5000);
          return getComputedStyle(document.getElementById('help-fab')).display""")
        assert shown != "none", shown
        assert not page.errors, page.errors
    finally:
        page.close()


def test_the_help_button_sits_across_from_the_sidebar(journey, tmp_path):
    # A sidebar moved to the right (Look's layout, or a right-to-left language) sends Help to
    # the lower left, so it never covers the sidebar's own buttons; moved back, Help returns.
    page = _page(journey, tmp_path)
    try:
        where = """const f = document.getElementById('help-fab').getBoundingClientRect(),
            s = document.querySelector('.app > .side').getBoundingClientRect();
          return [f.left < innerWidth / 2 ? 'left' : 'right', s.left + s.width / 2 < innerWidth / 2 ? 'left' : 'right']"""
        page.js("await until(() => document.getElementById('help-fab'), 20000); return 1")
        assert page.js(where) == ["right", "left"]
        page.js("""const st = document.createElement('style'); st.id = 'zz-side-right';
          st.textContent = '.app{grid-template-columns:minmax(0,1fr) 246px!important}.app>.side{grid-column:2;grid-row:1}.app>.main{grid-column:1;grid-row:1}';
          document.head.append(st); window.dispatchEvent(new Event('resize'));
          await until(() => document.documentElement.dataset.helpSide === 'left', 5000); return 1""")
        assert page.js(where) == ["left", "right"]
        page.js("""document.getElementById('zz-side-right').remove(); window.dispatchEvent(new Event('resize'));
          await until(() => !document.documentElement.dataset.helpSide, 5000); return 1""")
        assert page.js(where) == ["right", "left"]
        assert not page.errors, page.errors
    finally:
        page.close()
