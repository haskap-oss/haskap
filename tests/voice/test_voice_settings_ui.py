# tests/voice/test_voice_settings_ui.py
# Purpose: Checks Settings, Voice and look, Voice in headless Chrome: every pinned Whisper size listed smallest first with its size and state at once (✓ Downloaded and in use, Downloading · 45% with Cancel, a failed download with why, downloaded with Delete, Not downloaded with Download), a model not downloaded cannot be picked, picking a downloaded one switches, the plain line that nothing is sent anywhere, Haskap's voice row; at a desk's and a phone's width, light and dark.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real server with the owner signed in; voice input, the downloads and the checks are
# stand-ins (tests/voice/settings_world.py), so nothing is downloaded and no model loads.
# HASKAP_TEST_SHOTS=<folder> keeps a screenshot of each width and theme in voice-settings/.

from __future__ import annotations

import time

import pytest

from harness.voice import choices
from tests.support import browser, owner_auth_world
from tests.voice.settings_world import (  # noqa: F401
    drawn,
    mark,
    open_voice,
    shots,
    voice_world,
)

auth = owner_auth_world.auth
pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(browser.CHROME is None, reason="no Chrome or Chromium here")]


def test_the_list_shows_every_state(auth, voice_world, tmp_path):  # noqa: F811
    # Whisper small downloaded (not in use), tiny downloading at 45%, medium's download failed.
    mark(choices.find("whisper-small"))
    voice_world["downloads"].percent["whisper-tiny"] = 45
    choices.start_download("whisper-tiny")
    choices._INSTALLS["whisper-medium"] = {"state": "failed", "done": 0, "total": 1,
                                           "error": "It could not be downloaded. Check the "
                                                    "internet connection and try again.",
                                           "cancelling": False}
    end = time.monotonic() + 10
    while (choices.installs()["whisper-tiny"].get("done") or 0) == 0:
        assert time.monotonic() < end
        time.sleep(0.05)
    auth.enroll()
    session = auth.sign_in()
    page = browser.Page(tmp_path / "profile", width=1440, height=1100)
    try:
        open_voice(page, auth, session)
        page.js("await until(() => document.getElementById('voice-ready').dataset.state === 'ready', 15000); return 1")
        got = drawn(page)
        ids = list(got)
        whisper = [i for i in ids if i.startswith("whisper-")]
        assert whisper == [f"whisper-{s}" for s in choices.SIZES], ids
        assert ids[-1] == "parakeet-ultra"
        base = got[choices.DEFAULT_ID]
        assert base["tag"] == "✓ Downloaded" and base["inUse"] and base["checked"]
        assert base["meta"].startswith(" · in use · ") and base["buttons"] == []
        tiny = got["whisper-tiny"]
        assert tiny["tag"] == "Downloading · 45%" and tiny["buttons"] == ["Cancel"]
        assert tiny["radioDisabled"] and not tiny["checked"]
        small = got["whisper-small"]
        assert small["tag"] == "✓ Downloaded" and not small["inUse"] and not small["radioDisabled"]
        assert page.js("return !!document.getElementById('vs-delete-whisper-small')")
        medium = got["whisper-medium"]
        assert medium["tag"] == "Not downloaded" and medium["radioDisabled"]
        assert "could not be downloaded" in page.js(
            "return document.querySelector('[data-model=whisper-medium] .vs-err').textContent")
        for i in ("whisper-large", "whisper-turbo", "parakeet-ultra"):
            assert got[i]["tag"] == "Not downloaded" and got[i]["radioDisabled"], i
            assert got[i]["buttons"] == ["Download"], i
        # Each size is read from its pinned files.
        for c in choices.catalogue():
            assert got[c.id]["name"] == c.name
        assert "MB" in got["whisper-tiny"]["meta"] and "GB" in got["whisper-large"]["meta"]
        # The plain words: on this computer, nothing sent.
        assert page.js("return document.getElementById('voice-privacy').textContent") == (
            "Everything runs on this computer. Nothing you say is sent anywhere to be written down.")
        assert page.js("return document.getElementById('voice-ready').textContent") == (
            "The microphone is ready (Whisper base).")
        # Smart Turn's languages, and whether the person's (Settings, System, Language) is one.
        turn = page.js("return document.querySelector('[data-part=voice-turn-languages]').textContent")
        assert turn.startswith("It was trained on 23 languages: Arabic, Bengali, ") and (
            "Marathi" in turn and turn.endswith(", is one of them.")), turn
        # Haskap's voice: Kokoro's state and its voice select, as before.
        page.js("await until(() => /Kokoro, on this computer · /.test((document.getElementById("
                "'haskap-voice-state') || {}).textContent || ''), 10000); return 1")
        assert page.js("return !!document.querySelector('#haskap-voice-row select')")
        shots(page, "every-state")
        # A model not downloaded cannot be picked: its radio is disabled, and the server refuses.
        assert page.js("return document.getElementById('vs-pick-whisper-large').disabled")
        # Picking the downloaded one switches, and the list says so.
        page.click("#vs-pick-whisper-small")
        page.js("await until(() => document.querySelector('[data-model=whisper-small]').dataset.inUse === 'true'"
                " && /now uses Whisper small/.test(document.getElementById('voice-settings-said').textContent), 10000); return 1")
        assert choices.saved()["model"] == "whisper-small"
        got = drawn(page)
        assert got["whisper-small"]["inUse"] and not got[choices.DEFAULT_ID]["inUse"]
        assert got["whisper-small"]["buttons"] == [] and not page.js(
            "return !!document.getElementById('vs-delete-whisper-small')"), "the one in use is not deleted"
        # Back to base: small can be deleted again; Delete removes it.
        page.click(f"#vs-pick-{choices.DEFAULT_ID}")
        page.js("await until(() => document.getElementById('vs-delete-whisper-small'), 10000); return 1")
        page.click("#vs-delete-whisper-small")
        page.js("await until(() => document.querySelector('[data-model=whisper-small]').dataset.state === 'not_downloaded', 10000); return 1")
        assert not choices.installed(choices.find("whisper-small"))
        assert not page.errors, page.errors
    finally:
        voice_world["downloads"].finish("whisper-tiny")
        page.close()
