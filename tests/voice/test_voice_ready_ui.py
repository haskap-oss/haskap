# tests/voice/test_voice_ready_ui.py
# Purpose: Checks the microphone's ready state in headless Chrome: while the chosen speech model is being checked, the mic button, the call button and a Talk control say "Getting voice ready…" (the call button disabled) and recording starts by itself once it is ready; with no model downloaded they point to Settings, Voice & look.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A composer made with the page's own HaskapComposer.create (its round mic button and voice mode's
# call button) and a Talk control (HaskapVoice.attach) on the real page, the owner signed in.
# Voice input and the check before use are stand-ins (tests/voice/settings_world.py) the test
# holds and lets go; Chrome's fake microphone plays a stand-in tone. Nothing is downloaded.

from __future__ import annotations

import pytest

from tests.support import browser, owner_auth_world, signin
from tests.voice import clips
from tests.voice.settings_world import voice_world  # noqa: F401

auth = owner_auth_world.auth
pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(browser.CHROME is None, reason="no Chrome or Chromium here")]

# A composer of its own (the mic button, voice mode, the call button) and a Talk control, above
# whatever the page shows.
_SETUP = """
await until(() => window.HaskapComposer && window.HaskapVoice, 20000);
const wrap = document.createElement('div'); wrap.id = 'vrw';
wrap.style.cssText = 'position:fixed;left:10px;top:10px;width:560px;z-index:2147483647;background:var(--raised);padding:8px';
document.body.append(wrap);
window.__called = 0;
const c = HaskapComposer.create({call: {available: () => true, start: () => { window.__called++; }}});
c.el.id = 'vr-composer'; wrap.append(c.el);
const box = document.createElement('textarea'); box.id = 'vr-box'; wrap.append(box);
const t = HaskapVoice.attach(box); t.el.id = 'vr-talk'; wrap.append(t.el);
return 1;
"""

_STATE = """const send = document.querySelector('#vr-composer .send');
  const ring = document.querySelector('#vr-composer [data-voice-btn=call]');
  const talk = document.querySelector('#vr-talk .vc-btn');
  return {ready: send.dataset.voiceReady, mode: send.dataset.mode, title: send.title,
          label: send.getAttribute('aria-label'),
          ring: ring ? {disabled: ring.disabled, label: ring.getAttribute('aria-label')} : null,
          talkTitle: talk.title, talkWord: talk.textContent,
          said: (document.querySelector('#vr-composer .cmp-wave-said') || {}).textContent || '',
          go: !!document.querySelector('#vr-composer .cmp-voice-go')}"""


def test_getting_ready_then_ready_then_none(auth, voice_world, tmp_path):  # noqa: F811
    tone = tmp_path / "tone.wav"
    tone.write_bytes(clips.wav(clips.tone(6.0)))
    gate = voice_world["state"]["gate"]
    gate.clear()
    auth.enroll()
    session = auth.sign_in()
    page = browser.Page(tmp_path / "profile", width=1280, height=900, extra_args=(
        "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
        f"--use-file-for-fake-audio-capture={tone}", "--autoplay-policy=no-user-gesture-required"))
    try:
        signin.open_signed_in(page, auth.base, session=session)
        page.js(_SETUP, timeout=60)
        page.js("await until(() => document.querySelector('#vr-composer .send').dataset.voiceReady === 'preparing', 15000); return 1")
        got = page.js(_STATE)
        assert got["mode"] == "voice" and got["label"] == "Voice"
        assert got["title"].startswith("Voice: Getting voice ready…"), got
        assert got["talkTitle"].startswith("Getting voice ready…"), got
        # Voice mode while getting ready: it says so, and the call button waits.
        page.click("#vr-composer .send")
        page.js("await until(() => document.querySelector('#vr-composer [data-voice-btn=call]'), 5000); return 1")
        page.js("await until(() => /Getting voice ready(…|\\.\\.\\.)/.test((document.querySelector('#vr-composer .cmp-wave-said') || {}).textContent || ''), 10000); return 1")
        got = page.js(_STATE)
        assert got["ring"]["disabled"] and got["ring"]["label"].startswith("Getting voice ready…"), got
        # Talk on its own control waits too, saying so on its button.
        page.click("#vr-talk .vc-btn")
        page.js("await until(() => document.querySelector('#vr-talk .vc-btn .ui-in')?.textContent === 'Getting voice ready...', 5000); return 1")
        # Ready: the call button can be pressed, and both recordings start by themselves.
        gate.set()
        page.js("await until(() => document.querySelector('#vr-composer .send').dataset.voiceReady === 'ready', 15000); return 1")
        page.js("await until(() => document.querySelector('#vr-talk .vc-btn').getAttribute('aria-pressed') === 'true', 15000); return 1")
        page.js("await until(() => document.querySelector('#vr-composer [data-part=composer-voice] .vc-btn').getAttribute('aria-pressed') === 'true', 15000); return 1")
        got = page.js(_STATE)
        assert not got["ring"]["disabled"] and got["ring"]["label"] == "Start a voice call", got
        assert not got["title"].startswith("Voice: Getting"), got
        page.js("document.querySelector('#vr-talk .vc-btn').click(); return 1")
        page.click("#vr-composer [data-voice-btn=end]")
        # No model downloaded: they point to Settings.
        voice_world["state"]["installed"] = False
        page.js("await HaskapVoice.status(true); await until(() => document.querySelector('#vr-composer .send').dataset.voiceReady === 'none' && document.querySelector('#vr-composer .send').title.includes('Settings'), 10000); return 1")
        got = page.js(_STATE)
        assert "Download one in Settings" in got["title"] and "Download one in Settings" in got["talkTitle"], got
        page.click("#vr-composer .send")
        page.js("await until(() => document.querySelector('#vr-composer .cmp-voice-go'), 10000); return 1")
        got = page.js(_STATE)
        assert got["ring"]["label"] == "Download a speech model in Settings first" and not got["ring"]["disabled"]
        assert page.js("return document.querySelector('#vr-composer .cmp-voice-go').getAttribute('href')") == "#settings/look/voice"
        page.click("#vr-talk .vc-btn")
        page.js("await until(() => !document.querySelector('#vr-talk .vc-go').hidden, 10000); return 1")
        assert "Download one in Settings" in page.js("return document.querySelector('#vr-talk .vc-said').textContent")
        # The call button takes the person to Settings instead of starting a call.
        page.click("#vr-composer [data-voice-btn=call]")
        page.js("await until(() => location.hash === '#settings/look/voice' || location.hash.startsWith('#settings/look'), 10000); return 1")
        assert page.js("return window.__called") == 0
        assert not page.errors, page.errors
    finally:
        gate.set()
        page.close()
