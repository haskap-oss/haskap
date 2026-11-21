# tests/voice/test_voice_denoise_ui.py
# Purpose: Checks "Clean up background noise first" in Settings, Voice and look in headless Chrome: the switch is off by default, turning it on downloads its model (with its percent) and saves it on, Try it records 5 seconds in the browser and shows what Haskap heard without and with the filter side by side, and turning it off saves it off; at a desk's and a phone's width, light and dark.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real server with the owner signed in. Chrome's fake microphone plays a stand-in recording
# made here (a tone under loud noise); the filter's download and the transcription are stand-ins
# (tests/voice/settings_world.py: "hello fan whirr bear" without the filter, "hello from a quiet
# room" with it), so nothing is downloaded and no model loads. HASKAP_TEST_SHOTS=<folder> keeps
# screenshots in voice-settings/.

from __future__ import annotations

import math
import random

import pytest

from harness.voice import choices, denoise
from tests.support import browser, owner_auth_world
from tests.voice import clips
from tests.voice.settings_world import open_voice, shots, voice_world  # noqa: F401

auth = owner_auth_world.auth
pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(browser.CHROME is None, reason="no Chrome or Chromium here")]


def test_the_switch_and_try_it(auth, voice_world, tmp_path):  # noqa: F811
    r = random.Random(5)
    noisy = [int(5000 * math.sin(2 * math.pi * 220 * i / 16000)) + r.randint(-5000, 5000)
             for i in range(16000 * 8)]
    rec = tmp_path / "noisy.wav"
    rec.write_bytes(clips.wav(noisy))
    auth.enroll()
    session = auth.sign_in()
    page = browser.Page(tmp_path / "profile", width=1440, height=1100, extra_args=(
        "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
        f"--use-file-for-fake-audio-capture={rec}", "--autoplay-policy=no-user-gesture-required"))
    try:
        open_voice(page, auth, session)
        state = page.js("""const s = document.getElementById('voice-denoise');
          return {checked: s.getAttribute('aria-checked'), role: s.getAttribute('role'),
                  model: document.getElementById('voice-denoise-model').textContent,
                  tryDisabled: document.getElementById('voice-try').disabled}""")
        assert state["checked"] == "false" and state["role"] == "switch", state
        assert "Not downloaded" in state["model"] and state["tryDisabled"], state
        # On: its model downloads (percent shown), then it is on and downloaded.
        page.click("#voice-denoise")
        page.js("await until(() => /Downloading · \\d+%|✓ Downloaded/.test(document.getElementById('voice-denoise-model').textContent), 10000); return 1")
        page.js("await until(() => /✓ Downloaded/.test(document.getElementById('voice-denoise-model').textContent)"
                " && document.getElementById('voice-denoise').getAttribute('aria-checked') === 'true', 15000); return 1")
        assert denoise.enabled() and denoise.installed() and choices.saved()["denoise"] is True
        # Try it: 5 seconds from the fake microphone, heard twice, side by side.
        page.js("await until(() => !document.getElementById('voice-try').disabled, 10000); return 1")
        page.click("#voice-try")
        page.js("await until(() => /Recording…/.test(document.getElementById('voice-settings-said').textContent), 5000); return 1")
        page.js("await until(() => document.getElementById('voice-try-cleaned'), 30000); return 1", timeout=60)
        got = page.js("""return {raw: document.querySelector('#voice-try-raw p').textContent,
          cleaned: document.querySelector('#voice-try-cleaned p').textContent,
          rawTitle: document.querySelector('#voice-try-raw h4').textContent,
          cleanedTitle: document.querySelector('#voice-try-cleaned h4').textContent}""")
        assert got == {"raw": "hello fan whirr bear", "cleaned": "hello from a quiet room",
                       "rawTitle": "Without the filter", "cleanedTitle": "With the filter"}, got
        heard = voice_world["heard"]
        assert [h["cleaned"] for h in heard] == [False, True]
        # About 5 seconds of 16 kHz 16-bit mono each time (the same recording both times).
        assert heard[0]["bytes"] == heard[1]["bytes"] and 4.5 * 32000 < heard[0]["bytes"] < 6 * 32000
        shots(page, "noise-filter-tried")
        # Off: saved off.
        page.click("#voice-denoise")
        page.js("await until(() => document.getElementById('voice-denoise').getAttribute('aria-checked') === 'false'"
                " && /filter is off/.test(document.getElementById('voice-settings-said').textContent), 10000); return 1")
        assert not denoise.enabled()
        assert not page.errors, page.errors
    finally:
        page.close()
