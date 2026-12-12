# tests/ui/test_run_keys_ui.py
# Purpose: Checks the Keys for runs card in a real Chrome (harness/ui/page/run_keys.js): in
#   Settings, Machines and keys it says no keys yet; Add a key asks for the name, the key value
#   (a password field, emptied once saved), the service's address and what it is for; a bad
#   name is said and nothing saved; a saved key shows its name, address, the AI-provider mark
#   for a model provider's address, a masked tail (never its value) and what it is for; Edit
#   changes what it is for with Key value left empty, keeping the value; Remove takes it away. Nothing scrolls sideways on a phone.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

import pytest

from harness.runtime import confine, run_keys
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_settings_ui import _page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

KEY = "sk-proj-abcdefghijklmnopqrstuvwx"
CARD = """const c = await until(() => document.getElementById('run-keys'), 20000);
  return {text: c.innerText, rows: [...c.querySelectorAll('[data-part=run-key]')].map(r => r.innerText.replace(/\\s+/g, ' ').trim()),
    form: !c.querySelector('.rk-form').hidden, value: (c.querySelector('[data-part=run-key-value]') || {}).value || '',
    type: (c.querySelector('[data-part=run-key-value]') || {}).type, wide: document.documentElement.scrollWidth, win: innerWidth}"""
FILL = """const c = document.getElementById('run-keys');
  c.querySelector('[data-part=run-keys-add]').click();
  const set = (p, v) => { const i = c.querySelector('[data-part=' + p + ']'); i.value = v; i.dispatchEvent(new Event('input')); };
  set('run-key-name', %s); set('run-key-value', %s); set('run-key-hosts', %s); set('run-key-about', %s);
  c.querySelector('[data-part=run-key-save]').click();
  await new Promise(r => setTimeout(r, 600)); return 1"""


def test_a_key_is_added_shown_masked_and_removed(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        page.size(1280, 900)
        page.js("location.hash = '#settings/machines'; await until(() => document.getElementById('run-keys'), 20000); return 1")
        empty = page.js(CARD)
        page.js(FILL % (json.dumps("lower"), json.dumps(KEY), json.dumps("api.openai.com"), json.dumps("")))
        refused = page.js(CARD)
        page.js("const c = document.getElementById('run-keys');"
                " c.querySelector('.rk-form .row button:not(.primary)').click(); return 1")
        page.js(FILL % (json.dumps("OPENAI_API_KEY"), json.dumps(KEY), json.dumps("api.openai.com"),
                        json.dumps("Sorts the scraped reviews")))
        saved = page.js(CARD)
        page.js("""const c = document.getElementById('run-keys');
          c.querySelector('[data-part=run-key-edit]').click();
          const about = c.querySelector('[data-part=run-key-about]');
          if (c.querySelector('[data-part=run-key-name]').value !== 'OPENAI_API_KEY') throw new Error('not filled');
          about.value = 'Sorts reviews, test project only';
          c.querySelector('[data-part=run-key-save]').click();
          await new Promise(r => setTimeout(r, 600)); return 1""")
        edited = page.js(CARD)
        kept = run_keys.values(["OPENAI_API_KEY"])
        page.size(390, 844)
        phone = page.js(CARD)
        page.size(1280, 900)
        page.js("document.querySelector('[data-part=run-key][data-key=OPENAI_API_KEY] .rk-acts button:last-child').click();"
                " await until(() => !document.querySelector('[data-part=run-key]'), 10000); return 1")
        gone = page.js(CARD)
        assert not page.errors, page.errors
    finally:
        page.close()
        run_keys.remove("OPENAI_API_KEY")
    assert "Keys for runs" in empty["text"] and "No keys yet." in empty["text"], empty
    assert refused["form"] and "capital letters" in refused["text"] and not refused["rows"], refused
    assert saved["rows"] == [("OPENAI_API_KEY api.openai.com · AI provider · …uvwx Edit Remove "
                              "Sorts the scraped reviews")], saved
    assert edited["rows"][0].endswith("Sorts reviews, test project only"), edited
    assert kept == {"OPENAI_API_KEY": KEY}
    assert not saved["form"] and saved["value"] == "" and saved["type"] == "password", saved
    assert KEY not in saved["text"]
    assert phone["wide"] <= phone["win"] + 1, phone
    assert gone["rows"] == [] and "No keys yet." in gone["text"], gone


# The Start's keys (runKeysPick): none ticked at first; ticking an AI provider's key says its
# spending is outside Haskap's cap; only the names ticked are sent; a plan that cannot be given
# keys says why, its boxes disabled.
def test_the_start_offers_each_key_unticked_and_warns_for_an_ai_key(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        got = page.js("""
          const keys = [{name: 'STRIPE_SECRET_KEY', hosts: ['api.stripe.com'], ai: false, masked: '…1234'},
                        {name: 'OPENAI_API_KEY', hosts: ['api.openai.com'], ai: true, masked: '…uvwx'}];
          const p = runKeysPick({run_keys: keys, run_keys_why: ''});
          document.body.append(p.node);
          const boxes = [...p.node.querySelectorAll('input[type=checkbox]')];
          const warn = () => !p.node.querySelector('[data-part=plan-run-keys-ai]').hidden;
          const before = {chosen: p.chosen(), warn: warn(), text: p.node.innerText};
          boxes[1].click();
          const after = {chosen: p.chosen(), warn: warn()};
          const no = runKeysPick({run_keys: keys, run_keys_why: 'Keys for runs are not given to runs on macOS yet.'});
          return {before, after, none: runKeysPick({run_keys: []}),
                  why: no.node.innerText, disabled: [...no.node.querySelectorAll('input')].every(b => b.disabled)}""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["before"]["chosen"] == [] and not got["before"]["warn"], got
    assert "STRIPE_SECRET_KEY · api.stripe.com" in got["before"]["text"]
    assert "OPENAI_API_KEY · api.openai.com · AI provider" in got["before"]["text"]
    assert got["after"] == {"chosen": ["OPENAI_API_KEY"], "warn": True}, got
    assert got["none"] is None and got["disabled"] and "macOS" in got["why"], got
