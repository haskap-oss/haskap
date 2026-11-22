# tests/voice/test_voice_denoise_ui.py
# Purpose: Checks "Clean up background noise first" and the two voice filters in Settings, Voice and look in headless Chrome: the switches say their state in words (Off, On); the noise filter is off by default and turning it on downloads the model picked (GTCRN when none was); the list of noise-removal models shows each one's state (✓ Downloaded, Downloading · 30% with Cancel, Not downloaded with Download), one download at a time, a model picked only once downloaded, Delete for one not picked; Test your setup, the last row, records until Stop (or Discard) with the time so far and a live waveform, shows Haskap's working arcs while converting, then what gets typed with every setting above and what the model wrote when a filter changed it; the filters' rows keep their examples folded under Examples (closed until opened) and save their switches; at a desk's and a phone's width, light and dark.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real server with the owner signed in. Chrome's fake microphone plays a stand-in recording
# made here (a tone under loud noise); the models' downloads and the transcription are stand-ins
# (tests/voice/settings_world.py: "hello fan whirr bear" without the filter, "hello from a quiet
# room" with it), so nothing is downloaded and no model loads. HASKAP_TEST_SHOTS=<folder> keeps
# screenshots in voice-settings/.

from __future__ import annotations

import math
import random
import threading

import pytest

from harness.voice import choices, denoise, speech_filter, transcribe
from tests.support import browser, owner_auth_world
from tests.voice import clips
from tests.voice.settings_world import open_voice, shots, voice_world  # noqa: F401

auth = owner_auth_world.auth
pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(browser.CHROME is None, reason="no Chrome or Chromium here")]

# Returns: {id: {state, inUse, radioDisabled, checked, tag, name, meta, buttons, links}} of the
#   drawn noise-removal models.
DRAWN = """const out = {};
  for (const li of document.querySelectorAll('#voice-denoise-models > li')) {
    const r = li.querySelector('input[type=radio]');
    out[li.dataset.model] = {state: li.dataset.state, inUse: li.dataset.inUse === 'true',
      radioDisabled: r.disabled, checked: r.checked,
      tag: (li.querySelector('.set-tag') || {}).textContent || '',
      name: li.querySelector('.vs-name').textContent, meta: li.querySelector('.vs-meta').textContent,
      buttons: [...li.querySelectorAll('.vs-act button:not(.set-link)')].map(b => b.textContent + (b.disabled ? ' (off)' : '')),
      links: [...li.querySelectorAll('.vs-act .set-link')].map(b => b.textContent)};
  }
  return out;"""

# Returns: the word a switch shows beside it (its ::after content, without the quotes).
WORD = "return getComputedStyle(document.getElementById(%r), '::after').content.replace(/\"/g, '')"


def _until_said(page, pattern: str) -> None:
    page.js(f"await until(() => new RegExp({pattern!r}).test(document.getElementById("
            "'voice-settings-said').textContent), 10000); return 1")


def test_the_noise_filter_its_models_and_try_it(auth, voice_world, monkeypatch, tmp_path):  # noqa: F811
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
    downloads = voice_world["downloads"]
    # Holds a transcription while the test looks at the converting step.
    hold = threading.Event()
    hold.set()
    standin = transcribe.transcribe

    def held(*args, **kw):
        hold.wait(20)
        return standin(*args, **kw)

    monkeypatch.setattr(transcribe, "transcribe", held)
    try:
        open_voice(page, auth, session)
        state = page.js("""const s = document.getElementById('voice-denoise');
          return {checked: s.getAttribute('aria-checked'), role: s.getAttribute('role'),
                  head: document.getElementById('voice-denoise-models-h').textContent,
                  tryText: document.getElementById('voice-try').textContent,
                  tryTitle: document.querySelector('#voice-try-row .set-t').textContent,
                  setup: document.getElementById('voice-test-setup').textContent,
                  last: [...document.querySelectorAll('#voice-settings > .set-row[id]')].pop().id}""")
        assert {k: state[k] for k in ("checked", "role", "head", "tryText", "tryTitle", "last")} == {
            "checked": "false", "role": "switch", "head": "Noise-removal model", "tryText": "Record",
            "tryTitle": "Test your setup", "last": "voice-try-row"}, state
        assert "Noise cleaning: Off" in state["setup"] and "Leave out sounds: On" in state["setup"]
        assert page.js(WORD % "voice-denoise") == "Off"
        got = page.js(DRAWN)
        assert list(got) == ["gtcrn", "dpdfnet", "dpdfnet2", "dpdfnet4", "dpdfnet8"], got
        assert [g["name"] for g in got.values()] == ["GTCRN", "DPDFNet", "DPDFNet 2", "DPDFNet 4",
                                                     "DPDFNet 8"]
        for fid, g in got.items():
            assert g["tag"] == "Not downloaded" and g["radioDisabled"] and g["buttons"] == ["Download"], fid
        # GTCRN is the one picked (a setup that never picked one keeps it).
        assert got["gtcrn"]["checked"] and got["gtcrn"]["inUse"] and "picked" in got["gtcrn"]["meta"]
        assert "KB" in got["gtcrn"]["meta"] and "MB" in got["dpdfnet8"]["meta"]
        # On: GTCRN downloads (percent shown), then it is on, downloaded and in use.
        page.click("#voice-denoise")
        page.js("await until(() => document.querySelector('[data-model=gtcrn][data-part=voice-denoise-model]').dataset.state === 'downloaded'"
                " && document.getElementById('voice-denoise').getAttribute('aria-checked') === 'true', 15000); return 1")
        assert denoise.enabled() and denoise.installed("gtcrn") and choices.saved()["denoise"] is True
        assert page.js(WORD % "voice-denoise") == "On"
        got = page.js(DRAWN)
        assert got["gtcrn"]["tag"] == "✓ Downloaded" and got["gtcrn"]["meta"].startswith(" · in use · ")
        assert got["gtcrn"]["links"] == [], "the one picked is not deleted"
        # DPDFNet 2 downloading at 30%: Cancel; every other Download waits (one at a time).
        downloads.percent["denoise:dpdfnet2"] = 30
        page.click("#vd-download-dpdfnet2")
        page.js("await until(() => /Downloading · 30%/.test(document.querySelector('[data-model=dpdfnet2][data-part=voice-denoise-model]').textContent), 10000); return 1")
        got = page.js(DRAWN)
        assert got["dpdfnet2"]["buttons"] == ["Cancel"] and got["dpdfnet2"]["radioDisabled"]
        assert got["dpdfnet"]["buttons"] == ["Download (off)"] and got["dpdfnet8"]["buttons"] == ["Download (off)"]
        shots(page, "noise-models-downloading", anchor="voice-denoise-row")
        page.click("#vd-cancel-dpdfnet2")
        page.js("await until(() => document.querySelector('[data-model=dpdfnet2][data-part=voice-denoise-model]').dataset.state === 'not_downloaded', 10000); return 1")
        assert not denoise.installed("dpdfnet2")
        # DPDFNet downloads; it is not used until picked; picked, it is in use and GTCRN can go.
        page.click("#vd-download-dpdfnet")
        page.js("await until(() => document.querySelector('[data-model=dpdfnet][data-part=voice-denoise-model]').dataset.state === 'downloaded', 15000); return 1")
        _until_said(page, "DPDFNet is downloaded. Pick it to clean with it.")
        assert denoise.chosen().id == "gtcrn"
        assert page.js(DRAWN)["dpdfnet"]["links"] == ["Delete"]
        page.click("#vd-pick-dpdfnet")
        _until_said(page, "The noise filter now uses DPDFNet.")
        assert choices.saved()["denoise_model"] == "dpdfnet" and denoise.in_use().kind == "dpdfnet"
        got = page.js(DRAWN)
        assert got["dpdfnet"]["inUse"] and got["dpdfnet"]["links"] == [] and got["gtcrn"]["links"] == ["Delete"]
        # Test your setup: Discard throws a recording away without hearing it.
        page.js("await until(() => !document.getElementById('voice-try').disabled, 10000); return 1")
        page.click("#voice-try")
        page.js("await until(() => document.getElementById('voice-try-discard'), 5000); return 1")
        page.click("#voice-try-discard")
        page.js("await until(() => document.getElementById('voice-try-status').textContent === 'Recording discarded.'"
                " && document.getElementById('voice-try-stage').dataset.step === 'idle', 5000); return 1")
        assert voice_world["heard"] == []
        # Record until Stop: the time so far (no limit shown) and a live waveform of the level.
        page.click("#voice-try")
        page.js("await until(() => document.getElementById('voice-try').textContent === 'Stop', 5000); return 1")
        assert page.js("return document.getElementById('voice-try-stage').dataset.step") == "recording"
        page.js("await new Promise(r => setTimeout(r, 2500)); return 1", timeout=10)
        assert page.js("return /^0:0[1-9]$/.test(document.getElementById('voice-try-time').textContent)")
        assert page.js("return [...document.querySelectorAll('#voice-try-wave i')].some(b => parseFloat(b.style.height) > 12)")
        # Stop: Haskap's working arcs and "Converting to text" while it is turned into text.
        hold.clear()
        page.click("#voice-try")
        page.js("await until(() => document.getElementById('voice-try-working'), 5000); return 1")
        got = page.js("""const w = document.getElementById('voice-try-working');
          return {arcs: !!w.querySelector('[data-part=working-arcs] .ui-arc-a'), label: w.getAttribute('aria-label'),
                  step: document.getElementById('voice-try-stage').dataset.step}""")
        assert got == {"arcs": True, "label": "Converting to text…", "step": "working"}, got
        hold.set()
        # What gets typed, once, with every setting above (the noise filter is on: DPDFNet),
        # and what the model wrote, since a filter changed it.
        page.js("await until(() => document.getElementById('voice-try-result'), 30000); return 1", timeout=60)
        got = page.js("""return {text: document.getElementById('voice-try-text').textContent,
          head: document.querySelector('#voice-try-result .vs-result-head').textContent,
          wrote: [...document.querySelectorAll('[data-part=voice-try-wrote]')].map(p => p.textContent),
          step: document.getElementById('voice-try-stage').dataset.step,
          again: document.getElementById('voice-try').textContent,
          cards: document.querySelectorAll('#voice-try-row .vs-result').length}""")
        assert got == {"text": "hello from a quiet room", "head": "What gets typed 5 s · heard in 0.1 s",
                       "wrote": [("The model wrote “[Music] hello from a quiet room”. Changed by: "
                                  "Leave out sounds that aren’t words.")],
                       "step": "done", "again": "Record again", "cards": 1}, got
        heard = voice_world["heard"]
        assert [h["cleaned"] for h in heard] == [True]
        # The length the person recorded (about 2.5 s of 16 kHz 16-bit mono).
        assert 1.5 * 32000 < heard[0]["bytes"] < 6 * 32000
        shots(page, "noise-filter-tried", anchor="voice-try-row")
        # Delete GTCRN (not picked).
        page.click("#vd-delete-gtcrn")
        page.js("await until(() => document.querySelector('[data-model=gtcrn][data-part=voice-denoise-model]').dataset.state === 'not_downloaded', 10000); return 1")
        assert not denoise.installed("gtcrn") and denoise.installed("dpdfnet")
        # Off: saved off, and the switch says so.
        page.click("#voice-denoise")
        page.js("await until(() => document.getElementById('voice-denoise').getAttribute('aria-checked') === 'false'"
                " && /filter is off/.test(document.getElementById('voice-settings-said').textContent), 10000); return 1")
        assert not denoise.enabled() and page.js(WORD % "voice-denoise") == "Off"
        assert "picked" in page.js(DRAWN)["dpdfnet"]["meta"]
        assert not page.errors, page.errors
    finally:
        page.close()


def test_the_voice_filters(auth, voice_world, tmp_path):  # noqa: F811
    auth.enroll()
    session = auth.sign_in()
    page = browser.Page(tmp_path / "profile", width=1440, height=1100)
    try:
        open_voice(page, auth, session)
        got = page.js("""const row = id => { const r = document.getElementById(id + '-row');
            return {title: r.querySelector('.set-t').textContent, line: r.querySelector('.set-d').textContent,
              on: document.getElementById(id).getAttribute('aria-checked'),
              fold: (r.querySelector('details > summary') || {}).textContent || '',
              closed: !r.querySelector('details').open,
              heads: [...r.querySelectorAll('th')].map(t => t.textContent),
              rows: [...r.querySelectorAll('tbody tr')].map(t => [...t.children].map(c => c.textContent))}; };
          return {sounds: row('voice-filter-sounds'), made_up: row('voice-filter-made_up')}""")
        s, m = got["sounds"], got["made_up"]
        assert (s["fold"], s["closed"], m["fold"], m["closed"]) == ("Examples", True, "Examples", True)
        # Opened, the tables show (the screenshot below has them open).
        page.js("document.querySelectorAll('[data-part=voice-filter-examples]').forEach(d => d.open = true); return 1")
        assert s["title"] == "Leave out sounds that aren’t words" and s["on"] == "true"
        assert "Turn it off to see exactly what the model wrote." in s["line"]
        assert s["heads"] == ["What the model writes", "What gets typed"]
        assert s["rows"][0] == ["[BLANK_AUDIO]", "nothing"]
        assert ["(keyboard clicking) Fix the build.", "Fix the build."] in s["rows"]
        assert ["*sighs* Okay, run it again.", "Okay, run it again."] in s["rows"]
        assert [">> Can you check the logs?", "Can you check the logs?"] in s["rows"]
        assert len(s["rows"]) == 8
        assert m["title"] == "Leave out lines the model makes up in silence" and m["on"] == "true"
        assert "if you really say “Thank you” it’s still typed" in m["line"]
        assert m["heads"] == ["What the model writes on a quiet clip", "What gets typed"]
        assert m["rows"] == [["Thank you for watching!", "nothing"],
                             ["Subtitles by the Amara.org community", "nothing"],
                             ["ご視聴ありがとうございました", "nothing"], ["you", "nothing"],
                             ["so so so so so so so so", "so"]]
        assert page.js(WORD % "voice-filter-sounds") == "On"
        assert page.js(WORD % "voice-filter-made_up") == "On"
        shots(page, "voice-filters", anchor="voice-filter-sounds-row")
        # Off: saved, and the switch says Off.
        page.click("#voice-filter-sounds")
        _until_said(page, "typed exactly as it wrote it")
        assert speech_filter.settings() == {"sounds": False, "made_up": True}
        assert page.js(WORD % "voice-filter-sounds") == "Off"
        page.click("#voice-filter-made_up")
        _until_said(page, "makes up in silence are typed too")
        assert speech_filter.settings() == {"sounds": False, "made_up": False}
        page.click("#voice-filter-sounds")
        _until_said(page, "are left out of what you say")
        assert speech_filter.settings()["sounds"] is True
        assert not page.errors, page.errors
    finally:
        page.close()
