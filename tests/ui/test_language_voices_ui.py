# tests/ui/test_language_voices_ui.py
# Purpose: Checks in a real Chrome that choosing a language whose voice calls need voices of
#   their own (German, Korean, Arabic, Indonesian, Hebrew: page/language.js languageVoices) asks
#   about those voices only of someone who uses voice calls: with the Experiments off, or before
#   their first call, the language is saved and the page restarts in it with no voice dialog;
#   afterwards the voices' dialog comes first. And that the Experiments card is dashed and greyed while they are off.
# Used by: pytest (scripts/run_tests.py collects it). A browser test: run this file alone.

from __future__ import annotations

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_entry_run_ui import _page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

# Records each dialog the Language card opens (its heading), answers the voices' dialog, and
# chooses ``code``; returns the headings once the restart dialog opens.
CHOOSE = """
  location.hash = '#settings/system';
  await until(() => document.getElementById('language-choice'), 20000);
  window.__seen = [];
  const real = languageDialog;
  languageDialog = (h, parts, buttons) => {
    window.__seen.push(h);
    const d = real(h, parts, buttons);
    if (h === T('Voices for calls')) setTimeout(() => d.close(), 50);
    return d;
  };
  // (Its voices not here yet, whatever this computer has, and the calls' own voices as said.)
  const api0 = api;
  api = (url, ...a) => url === '/api/voice/voices'
    ? Promise.resolve({speech: {state: '%s'}, supertonic: {state: 'not_installed'}, hebrew: {state: 'not_installed'}})
    : api0(url, ...a);
  const sel = document.getElementById('language-choice');
  sel.value = '%s'; sel.dispatchEvent(new Event('change'));
  await until(() => window.__seen.some(h => h.startsWith(T('Restarting Haskap in {language}…', {language: ''}).slice(0, 10))), 20000);
  return window.__seen;
"""


# Experiments off: German is saved and the page restarts in it; no voices are asked about.
# The Experiments card is dashed, its features greyed.
@pytest.mark.experiments_off
def test_without_voice_calls_no_voices_are_asked_about(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        seen = page.js(CHOOSE % ("ready", "de"))
        assert seen and not any("Voices for calls" in h for h in seen), seen
        page.js("location.reload(); return 1")
        look = page.js("""location.hash = '#settings/system';
            await until(() => document.querySelector('#settings-experiments.exp-off'), 20000);
            const c = document.getElementById('settings-experiments'), s = getComputedStyle(c);
            const f = c.querySelector('[data-part=experiment-crews]');
            const b = c.querySelector('[data-part=experiments-on]');
            return {border: s.borderTopStyle, feature: getComputedStyle(f).opacity,
                    button: b ? getComputedStyle(b).opacity : null}""")
        assert look["border"] == "dashed" and float(look["feature"]) < 1, look
        assert look["button"] == "1", look
    finally:
        page.close()


# Experiments on, but no call started yet: no voices are asked about.
def test_before_the_first_call_no_voices_are_asked_about(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        seen = page.js(CHOOSE % ("not_installed", "ko"))
        assert seen and not any("Voices for calls" in h for h in seen), seen
    finally:
        page.close()


# Once they have made a call: choosing Korean asks about its call voices first, then restarts.
def test_with_voice_calls_the_languages_voices_are_offered(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        seen = page.js(CHOOSE % ("ready", "ko"))
        assert seen[0] == "Voices for calls" and len(seen) == 2, seen
    finally:
        page.close()
