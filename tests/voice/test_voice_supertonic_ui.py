# tests/voice/test_voice_supertonic_ui.py
# Purpose: Checks Settings' German and Korean voices row in headless Chrome: Not downloaded until the licence is read and accepted (Accept is offered only once its text is shown), Accept and download records the yes and downloads, the voices are then in Haskap's voice, and Turn off asks again; at a desk's and a phone's width, light and dark.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real server with the owner signed in; voice input is a stand-in (tests/voice/settings
# _world.py), the licence's fetch and the download are stand-ins, so nothing is downloaded.

from __future__ import annotations

import hashlib
import json

import pytest

from harness.runtime import toolchains
from harness.voice import supertonic
from tests.support import browser, owner_auth_world
from tests.support.shots import shots_folder
from tests.voice.settings_world import open_voice, shots, voice_world  # noqa: F401

auth = owner_auth_world.auth
pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(browser.CHROME is None, reason="no Chrome or Chromium here")]
TERMS = "BigScience Open RAIL-M License\n\nAttachment A\nUse Restrictions\n"


@pytest.fixture
def st_world(voice_world, tmp_path, monkeypatch):  # noqa: F811
    p = json.loads(json.dumps(supertonic.pin()))
    p["terms"].update(size=len(TERMS.encode()), sha256=hashlib.sha256(TERMS.encode()).hexdigest())
    monkeypatch.setattr(supertonic, "pin", lambda decl=None: p)
    monkeypatch.setattr(supertonic, "record_path", lambda: tmp_path / "state" / "supertonic.json")
    monkeypatch.setattr(supertonic, "terms_text", lambda pin=None: TERMS)

    # The download: the folder written with a stand-in for each file, then ready.
    def install(progress=None):
        home = supertonic.home_dir(p)
        home.mkdir(parents=True, exist_ok=True)
        for name in p["files"].values():
            (home / name).write_bytes(b"stand-in")
        (home / toolchains.MARKER).write_text(supertonic.digest(p) + "\n", encoding="utf-8")
        return "installed"

    monkeypatch.setattr(supertonic, "install", install)
    supertonic._INSTALL.clear()
    yield p
    supertonic._INSTALL.clear()


def _row(page) -> dict:
    return page.js("""const r = document.getElementById('voice-supertonic-row'); if (!r) return null;
      const vis = s => { const e = r.querySelector('[data-part=' + s + ']'); return !!e && !e.hidden; };
      return {hidden: r.hidden, state: r.querySelector('[data-part=voice-supertonic-state]').textContent,
        read: vis('voice-supertonic-read'), accept: vis('voice-supertonic-accept'),
        acceptText: r.querySelector('[data-part=voice-supertonic-accept]').textContent,
        off: vis('voice-supertonic-off'), terms: vis('voice-supertonic-terms'),
        text: r.textContent,
        voices: [...document.querySelectorAll('#haskap-voice-row select option')].map(o => o.value)};""")


def test_the_licence_is_read_and_accepted_before_the_download(auth, st_world, tmp_path):
    auth.enroll()
    session = auth.sign_in()
    page = browser.Page(tmp_path / "profile", width=1440, height=1100)
    try:
        open_voice(page, auth, session)
        # (Folded under Voices for more languages, closed: opened to read and accept.)
        page.js("await until(() => document.querySelector('[data-part=voice-more-languages]'), 15000);"
                " document.querySelector('[data-part=voice-more-languages]').open = true; return 1")
        page.js("await until(() => { const r = document.getElementById('voice-supertonic-row');"
                " return r && !r.hidden; }, 15000); return 1")
        got = _row(page)
        assert got["state"] == "Not downloaded"
        assert got["read"] and not got["accept"] and not got["off"] and not got["terms"]
        assert "Its licence forbids some uses" in got["text"] and "medical advice" in got["text"]
        assert "greta" not in got["voices"]
        shots(page, "supertonic-ask", "voice-supertonic-row")
        page.click("[data-part=voice-supertonic-read]")
        page.js("await until(() => !document.querySelector('[data-part=voice-supertonic-accept]')"
                ".hidden, 10000); return 1")
        got = _row(page)
        assert got["terms"] and page.js("return document.querySelector("
                                        "'[data-part=voice-supertonic-terms]').textContent") == TERMS
        assert got["acceptText"] == "Accept and download (123 MB)"
        shots(page, "supertonic-licence", "voice-supertonic-row")
        page.click("[data-part=voice-supertonic-accept]")
        page.js("await until(() => /✓ Downloaded/.test(document.querySelector("
                "'[data-part=voice-supertonic-state]').textContent), 15000); return 1")
        assert supertonic.accepted() and supertonic.record()["sha256"] == st_world["terms"]["sha256"]
        page.js("await until(() => [...document.querySelectorAll('#haskap-voice-row select option')]"
                ".some(o => o.value === 'greta'), 10000); return 1")
        got = _row(page)
        assert "You accepted its licence on" in got["state"] and got["off"] and not got["read"]
        assert {"greta", "jonas", "soyeon", "minjun"} <= set(got["voices"])
        shots(page, "supertonic-ready", "voice-supertonic-row")
        page.click("[data-part=voice-supertonic-off]")
        page.js("await until(() => !document.querySelector('[data-part=voice-supertonic-read]')"
                ".hidden, 10000); return 1")
        assert not supertonic.accepted() and supertonic.find() is None
        page.js("await until(() => ![...document.querySelectorAll('#haskap-voice-row select "
                "option')].some(o => o.value === 'greta'), 10000); return 1")
    finally:
        page.close()


# Choosing German in Settings, System, Language offers its call voices, to someone who has made a
# call before (the calls' own voices are here), in a dialog (in German,
# with the same Read the licence); Continue closes it, then Haskap says it restarts in German and
# the page reloads in it. English offers none.
def test_choosing_german_offers_its_voices_then_restarts_in_it(auth, st_world, tmp_path, monkeypatch):
    from harness.runtime import language
    from harness.ui import words
    from harness.voice import speech
    from tests.support import signin

    monkeypatch.setattr(speech, "state", lambda: {"state": "ready", "detail": "", "done": 1, "total": 1})
    auth.enroll()
    session = auth.sign_in()
    page = browser.Page(tmp_path / "profile", width=1440, height=1100)
    try:
        signin.open_signed_in(page, auth.base, "/#settings/system", session=session)
        page.js("await until(() => document.getElementById('language-choice'), 20000);"
                " const s = document.getElementById('language-choice'); s.value = 'de';"
                " s.dispatchEvent(new Event('change')); return 1", timeout=40)
        got = page.js("""await until(() => { const d = document.querySelector('[data-part=language-dialog] [data-part=voice-supertonic-row]');
              return d && !d.hidden; }, 20000);
            const r = document.querySelector('[data-part=language-dialog] [data-part=voice-supertonic-row]');
            return {head: r.querySelector('.set-t').textContent,
                    read: !r.querySelector('[data-part=voice-supertonic-read]').hidden};""", timeout=40)
        assert got["read"] and got["head"] == "German voices for calls"
        assert language.choice() == "de"
        if shots_folder("voice-settings").name:
            page.shot(shots_folder("voice-settings") / "supertonic-language-de.png")
        page.js("[...document.querySelectorAll('[data-part=language-dialog] button')]"
                ".find(b => b.textContent === 'Continue').click(); return 1")
        restarting = page.js("await until(() => /Restarting Haskap in/.test((document.querySelector("
                             "'[data-part=language-dialog] h2') || {}).textContent || ''), 10000);"
                             " return document.querySelector('[data-part=language-dialog] h2').textContent")
        assert "Deutsch" in restarting
        # The page comes back in German.
        page.js("await until(() => document.documentElement.lang === 'de', 20000); return 1", timeout=40)
        title = page.js("await until(() => document.querySelector('#settings-language'), 20000);"
                        " return document.getElementById('settings-language-h').textContent", timeout=40)
        assert title == words.catalogue("de")["Language"]
    finally:
        page.close()
