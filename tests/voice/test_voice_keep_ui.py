# tests/voice/test_voice_keep_ui.py
# Purpose: Checks that a line "Leave out lines the model makes up in silence" took out is never lost unseen, in headless Chrome: the Talk control says what was left out and offers Type it anyway, which puts it in at the cursor; a clip with words gives no such offer.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A Talk control (HaskapVoice.attach) on the real page, the owner signed in. Voice input is the
# stand-in of tests/voice/settings_world.py, here answering as transcribe does when the whole
# transcript of a quiet clip was a stock line ("unsure"); Chrome's fake microphone plays a tone.

from __future__ import annotations

import pytest

from harness.voice import transcribe
from tests.support import browser, owner_auth_world, signin
from tests.voice import clips
from tests.voice.settings_world import voice_world  # noqa: F401

auth = owner_auth_world.auth
pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(browser.CHROME is None, reason="no Chrome or Chromium here")]

_SETUP = """
await until(() => window.HaskapVoice, 20000);
const wrap = document.createElement('div'); wrap.id = 'kw';
wrap.style.cssText = 'position:fixed;left:10px;top:10px;width:560px;z-index:2147483647;background:var(--raised);padding:8px';
document.body.append(wrap);
const box = document.createElement('textarea'); box.id = 'kw-box'; wrap.append(box);
const t = HaskapVoice.attach(box); t.el.id = 'kw-talk'; wrap.append(t.el);
return 1;
"""

_STATE = """const k = document.querySelector('#kw-talk [data-part=voice-keep]');
  return {said: document.querySelector('#kw-talk .vc-said').textContent, keep: !k.hidden,
          word: k.textContent, box: document.getElementById('kw-box').value}"""


def _talk(page) -> None:
    page.js("await until(() => document.querySelector('#kw-talk .vc-btn').dataset.ready === 'ready', 15000); return 1")
    page.js("document.querySelector('#kw-talk .vc-btn').click(); return 1")
    page.js("await until(() => document.querySelector('#kw-talk .vc-btn').getAttribute('aria-pressed') === 'true', 10000); return 1")
    page.js("await new Promise(r => setTimeout(r, 1200)); return 1", timeout=10)
    page.js("document.querySelector('#kw-talk .vc-btn').click(); return 1")
    page.js("await until(() => document.querySelector('#kw-talk .vc-btn').getAttribute('aria-pressed') === 'false'"
            " && !/Turning speech/.test(document.querySelector('#kw-talk .vc-said').textContent), 15000); return 1")


def test_a_line_left_out_is_offered_back(auth, voice_world, monkeypatch, tmp_path):  # noqa: F811
    answers = [{"text": "", "wrote": "Thank you.", "left_out": ["made_up"], "unsure": "Thank you."},
               {"text": "Ship it.", "wrote": "Ship it.", "left_out": [], "unsure": ""}]

    def fake(data, **kw):
        return {**answers.pop(0), "language": "en", "silent": False, "seconds": 0.1,
                "audio_seconds": 1.2, "model": "Whisper base", "own_model": False,
                "cleaned": False}

    monkeypatch.setattr(transcribe, "transcribe", fake)
    tone = tmp_path / "tone.wav"
    tone.write_bytes(clips.wav(clips.tone(6.0)))
    auth.enroll()
    session = auth.sign_in()
    page = browser.Page(tmp_path / "profile", width=1280, height=900, extra_args=(
        "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
        f"--use-file-for-fake-audio-capture={tone}", "--autoplay-policy=no-user-gesture-required"))
    try:
        signin.open_signed_in(page, auth.base, session=session)
        page.js(_SETUP, timeout=60)
        _talk(page)
        got = page.js(_STATE)
        assert got == {"said": "Left out “Thank you.”: it sounded like silence.", "keep": True,
                       "word": "Type it anyway", "box": ""}, got
        page.click("#kw-talk [data-part=voice-keep]")
        got = page.js(_STATE)
        assert (got["box"], got["keep"], got["said"]) == ("Thank you.", False, ""), got
        # Words heard: they go in, and nothing is offered.
        _talk(page)
        got = page.js(_STATE)
        assert got["keep"] is False and got["box"].endswith("Ship it."), got
        assert not page.errors, page.errors
    finally:
        page.close()
