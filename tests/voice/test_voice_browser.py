# tests/voice/test_voice_browser.py
# Purpose: Checks voice.js in the real page in headless Chrome: Talk records the microphone, shows its level, and puts the words in at the cursor beside typed text without sending.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Chrome's fake microphone plays the pinned check clip (LibriSpeech speech, from the installed
# voice folder) once; the real server with the owner signed in turns it into text with the real
# engine. Skipped without Chrome or where voice input is not installed.

from __future__ import annotations

import time

import pytest

from harness.voice import runtime
from tests.support import browser, owner_auth_world, signin

auth = owner_auth_world.auth
RT = runtime.find()
pytestmark = [
    pytest.mark.skipif(browser.CHROME is None, reason="no Chrome or Chromium here"),
    pytest.mark.skipif(RT is None, reason="voice input is not installed here"),
]

# A box with typed text and the Talk control beside it, above whatever the page shows. Its
# controls are found inside it (#vtw): the page has a Talk control of its own in the
# conversation box (page/composer_voice.js).
_SETUP = """
await until(() => window.HaskapVoice, 20000);
const wrap = document.createElement('div'); wrap.id = 'vtw';
wrap.style.cssText = 'position:fixed;left:10px;top:10px;z-index:2147483647;background:#fff;padding:8px';
const box = document.createElement('textarea'); box.id = 'vt'; box.value = 'Hello and then';
wrap.append(box); document.body.append(wrap);
box.focus(); box.setSelectionRange(5, 5);
window.__inputs = 0; box.addEventListener('input', () => { window.__inputs++; });
const v = window.HaskapVoice.attach(box); wrap.append(v.el);
return 1;
"""


# Click Talk, the clip plays into the fake microphone with the meter moving, click Stop: the
# words go in at the cursor (between the typed words), the box hears one input event, nothing
# else changes, and the control is ready again.
def test_talk_puts_the_words_at_the_cursor(auth, tmp_path):
    auth.enroll()
    session = auth.sign_in()
    page = browser.Page(tmp_path / "profile", extra_args=(
        "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
        f"--use-file-for-fake-audio-capture={RT.check}%noloop",
        "--autoplay-policy=no-user-gesture-required"))
    try:
        signin.open_signed_in(page, auth.base, session=session)
        page.js(_SETUP, timeout=60)
        page.click("#vtw .vc-btn")
        page.js("await until(() => document.querySelector('#vtw .vc-btn').getAttribute('aria-pressed')"
                " === 'true', 20000); return 1", timeout=60)
        peak = 0.0
        end = time.monotonic() + 8.5
        while time.monotonic() < end:
            peak = max(peak, float(page.js(
                "return parseFloat(document.querySelector('#vtw .vc-level').style.width) || 0")))
            time.sleep(0.2)
        assert peak > 5, "the level meter never moved"
        page.click("#vtw .vc-btn")
        value = page.js("await until(() => /nightfall/i.test(document.getElementById('vt').value),"
                        " 90000); return document.getElementById('vt').value", timeout=120)
        assert value.startswith("Hello After early nightfall"), value
        assert value.endswith(" and then"), value
        state = page.js("const b = document.querySelector('#vtw .vc-btn'); return [b.getAttribute("
                        "'aria-pressed'), b.disabled, window.__inputs, document.querySelector("
                        "'#vtw .vc-said').textContent]")
        assert state == ["false", False, 1, ""], state
        assert not page.errors, page.errors
    finally:
        page.close()


# Holding Talk down records while it is held (press-to-talk): letting go stops it and the words
# go in; Escape during a recording discards it and leaves the box as it was.
def test_hold_to_talk_and_escape(auth, tmp_path):
    auth.enroll()
    session = auth.sign_in()
    page = browser.Page(tmp_path / "profile", extra_args=(
        "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
        f"--use-file-for-fake-audio-capture={RT.check}",
        "--autoplay-policy=no-user-gesture-required"))
    try:
        signin.open_signed_in(page, auth.base, session=session)
        page.js(_SETUP, timeout=60)
        x, y = page.js("const r = document.querySelector('#vtw .vc-btn').getBoundingClientRect();"
                       " return [r.x + r.width / 2, r.y + r.height / 2]")
        for kind in ("mouseMoved", "mousePressed"):
            page.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left",
                      clickCount=0 if kind == "mouseMoved" else 1)
        time.sleep(7.5)
        assert page.js("return document.querySelector('#vtw .vc-btn').getAttribute('aria-pressed')") \
            == "true"
        page.call("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y, button="left",
                  clickCount=1)
        value = page.js("await until(() => /nightfall/i.test(document.getElementById('vt').value),"
                        " 90000); return document.getElementById('vt').value", timeout=120)
        assert value.startswith("Hello After early nightfall"), value
        page.js("const b = document.getElementById('vt'); b.value = 'kept'; return 1")
        page.click("#vtw .vc-btn")
        page.js("await until(() => document.querySelector('#vtw .vc-btn').getAttribute('aria-pressed')"
                " === 'true', 20000); return 1", timeout=60)
        page.call("Input.dispatchKeyEvent", type="keyDown", key="Escape", code="Escape",
                  windowsVirtualKeyCode=27)
        said = page.js("await until(() => document.querySelector('#vtw .vc-btn').getAttribute("
                       "'aria-pressed') === 'false', 10000); return document.querySelector("
                       "'#vtw .vc-said').textContent")
        assert said == "Recording discarded."
        time.sleep(1)
        assert page.js("return document.getElementById('vt').value") == "kept"
        assert not page.errors, page.errors
    finally:
        page.close()
