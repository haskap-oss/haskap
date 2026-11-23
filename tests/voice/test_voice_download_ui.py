# tests/voice/test_voice_download_ui.py
# Purpose: Checks Download and Cancel in Settings, Voice and look in headless Chrome: Download starts a model's download in the background with its percent read over the page's polling, Cancel stops it and nothing of it is kept (said so even when the cancel ends before its answer is written), and a download that finishes shows ✓ Downloaded and can then be picked (it never switches by itself).
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real server with the owner signed in; voice input and the downloads are stand-ins
# (tests/voice/settings_world.py) whose progress the test moves, so nothing is downloaded.
# HASKAP_TEST_SHOTS=<folder> keeps screenshots in voice-settings/.

from __future__ import annotations

import time

import pytest

from harness.voice import choices
from tests.support import browser, owner_auth_world
from tests.voice.settings_world import (  # noqa: F401
    drawn,
    open_voice,
    shots,
    voice_world,
)

auth = owner_auth_world.auth
pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(browser.CHROME is None, reason="no Chrome or Chromium here")]


def test_download_then_cancel_then_download_and_pick(auth, voice_world, tmp_path):  # noqa: F811
    downloads = voice_world["downloads"]
    auth.enroll()
    session = auth.sign_in()
    page = browser.Page(tmp_path / "profile", width=1440, height=1100)
    try:
        open_voice(page, auth, session)
        assert drawn(page)["whisper-tiny"]["buttons"] == ["Download"]
        # Download: the line says Downloading with its percent and offers Cancel.
        downloads.percent["whisper-tiny"] = 20
        page.click("#vs-download-whisper-tiny")
        page.js("await until(() => document.querySelector('[data-model=whisper-tiny]').dataset.state === 'downloading', 10000); return 1")
        assert downloads.started == ["whisper-tiny"]
        page.js("await until(() => /Downloading · 20%/.test(document.querySelector('[data-model=whisper-tiny] .set-tag').textContent), 10000); return 1")
        # The polling moves the percent on.
        downloads.percent["whisper-tiny"] = 63
        page.js("await until(() => /Downloading · 63%/.test(document.querySelector('[data-model=whisper-tiny] .set-tag').textContent)"
                " && document.querySelector('[data-model=whisper-tiny] progress').value === 63, 10000); return 1")
        got = drawn(page)
        assert got["whisper-tiny"]["buttons"] == ["Cancel"] and got["whisper-tiny"]["radioDisabled"]
        # One at a time: the other Download buttons wait.
        assert page.js("return document.getElementById('vs-download-whisper-small').disabled")
        shots(page, "downloading")
        # Cancel: back to Not downloaded, nothing kept, said plainly.
        page.click("#vs-cancel-whisper-tiny")
        page.js("await until(() => document.querySelector('[data-model=whisper-tiny]').dataset.state === 'not_downloaded'"
                " && /download cancelled/.test(document.getElementById('voice-settings-said').textContent), 10000); return 1")
        assert not choices.installed(choices.find("whisper-tiny")) and not choices.installs()
        assert drawn(page)["whisper-tiny"]["buttons"] == ["Download"]
        # Download small and let it finish: ✓ Downloaded, pickable, and base stays in use.
        downloads.percent["whisper-small"] = 90
        page.click("#vs-download-whisper-small")
        page.js("await until(() => /Downloading · 90%/.test(document.querySelector('[data-model=whisper-small] .set-tag').textContent), 10000); return 1")
        downloads.finish("whisper-small")
        page.js("await until(() => document.querySelector('[data-model=whisper-small]').dataset.state === 'downloaded'"
                " && /Whisper small is downloaded/.test(document.getElementById('voice-settings-said').textContent), 10000); return 1")
        got = drawn(page)
        assert got["whisper-small"]["tag"] == "✓ Downloaded" and not got["whisper-small"]["radioDisabled"]
        assert got[choices.DEFAULT_ID]["inUse"] and not got["whisper-small"]["inUse"]
        page.click("#vs-pick-whisper-small")
        page.js("await until(() => document.querySelector('[data-model=whisper-small]').dataset.inUse === 'true', 10000); return 1")
        assert choices.in_use()[0].id == "whisper-small"
        assert not page.errors, page.errors
    finally:
        for cid in ("whisper-tiny", "whisper-small"):
            downloads.finish(cid)
        page.close()


# A cancel that ends before its answer is written (the download stops at its next block, which
# can come before the server has made the answer, on a loaded machine or a fast connection): the
# answer already says Not downloaded, no poll follows, and the page still says it was cancelled.
def test_a_cancel_that_ends_before_its_answer_is_still_said(auth, voice_world, tmp_path,  # noqa: F811
                                                            monkeypatch):
    downloads = voice_world["downloads"]
    real = choices.cancel

    def cancel_then_stopped(cid):
        got = real(cid)
        deadline = time.monotonic() + 10
        while cid in choices.installs() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert cid not in choices.installs(), "the stand-in download did not stop"
        return got

    monkeypatch.setattr(choices, "cancel", cancel_then_stopped)
    auth.enroll()
    session = auth.sign_in()
    page = browser.Page(tmp_path / "profile", width=1440, height=1100)
    try:
        open_voice(page, auth, session)
        downloads.percent["whisper-tiny"] = 20
        page.click("#vs-download-whisper-tiny")
        page.js("await until(() => /Downloading · 20%/.test(document.querySelector('[data-model=whisper-tiny] .set-tag').textContent), 10000); return 1")
        page.click("#vs-cancel-whisper-tiny")
        page.js("await until(() => document.querySelector('[data-model=whisper-tiny]').dataset.state === 'not_downloaded'"
                " && /download cancelled/.test(document.getElementById('voice-settings-said').textContent), 10000); return 1")
        assert page.js("return document.getElementById('voice-settings-said').textContent") == (
            choices.find("whisper-tiny").name + ": download cancelled. Nothing of it was kept.")
        assert drawn(page)["whisper-tiny"]["buttons"] == ["Download"]
        assert not choices.installed(choices.find("whisper-tiny")) and not choices.installs()
        assert not page.errors, page.errors
    finally:
        downloads.finish("whisper-tiny")
        page.close()
