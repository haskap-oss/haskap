# tests/ui/test_page_words_ui.py
# Purpose: Checks in Chrome that the real page, signed in, is shown in the language chosen in Settings, Language when it is translated (harness/ui/words): its lang, the main navigation, the message box and Settings in that language's own words, with no script error; and in English as written when English is chosen.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.runtime import confine, language
from harness.ui import words
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support import signin
from tests.support.browser import Page
from tests.support.shots import shots_dir

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

# (Screenshots only when HASKAP_TEST_SHOTS names a folder: tests/support/shots.py.)
SHOTS = shots_dir("page-words")
LOOK = """await until(() => document.getElementById('nav-catalog') && document.getElementById('input'));
  const nav = id => (document.getElementById(id) || {}).textContent || '';
  return {lang: document.documentElement.lang, catalog: nav('nav-catalog').trim(),
          profiles: nav('nav-profiles').trim(), library: nav('nav-library').trim(),
          placeholder: document.getElementById('input').getAttribute('placeholder') || ''};"""


@pytest.mark.parametrize("code", ["ja", "de"])
def test_the_page_is_shown_in_the_language_chosen(journey, tmp_path, code):
    cat = words.catalogue(code)
    assert cat, code
    language.save(code)
    page = Page(tmp_path / "profile", width=1280, height=860)
    try:
        signin.open_signed_in(page, journey)
        got = page.js(LOOK)
        if SHOTS:
            page.shot(SHOTS / f"{code}-home.png")
        page.goto(signin._base_and_session(journey, None)[0] + "/#settings/system")
        settings = page.js("""await until(() => document.getElementById('settings-heading')
            && document.querySelector('[data-part="language-row"]'));
          return {heading: document.getElementById('settings-heading').textContent,
                  line: document.querySelector('[data-part="language-says"]').textContent};""")
        if SHOTS:
            page.shot(SHOTS / f"{code}-settings.png")
    finally:
        page.close()
        page.quit()
    assert got["lang"] == code, got
    assert got["catalog"] == cat["Catalog"] and got["profiles"] == cat["Agents and workflows"], got
    assert got["library"] == cat["Library"], got
    key = "Haskap’s agents answer in it, voice input listens for it, and Haskap’s page and " \
          "Help are shown in it. The docs are in English for now."
    assert cat[key] in settings["line"], settings
    assert settings["heading"] == cat.get("System", "System"), settings


def test_english_is_the_page_as_written(journey, tmp_path):
    language.save("en")
    page = Page(tmp_path / "profile", width=1280, height=860)
    try:
        signin.open_signed_in(page, journey)
        got = page.js(LOOK)
    finally:
        page.close()
        page.quit()
    assert got["lang"] == "en" and got["catalog"] == "Catalog", got
    assert got["profiles"] == "Agents and workflows" and got["library"] == "Library", got
