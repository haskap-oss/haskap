# tests/voice/test_voice_settings_ui.py
# Purpose: Checks Settings, Models & usage, Voice input in headless Chrome: it lists exactly the pinned speech models with their words, size and state; choosing one not installed shows its progress and then uses it; Remove takes it away; at a desk's and a phone's width, light and dark.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real server with the owner signed in; the toolchains folder is the test's own and the
# install is a stand-in that writes the pinned files' folder slowly (nothing is downloaded and
# no model loads). HASKAP_VOICE_SHOTS=<folder> keeps a screenshot of each size and theme there.

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from harness.runtime import toolchains
from harness.voice import choices, runtime
from tests.support import browser, owner_auth_world, signin

auth = owner_auth_world.auth
SHOTS = Path(os.environ.get("HASKAP_VOICE_SHOTS") or "")
pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(browser.CHROME is None, reason="no Chrome or Chromium here")]


@pytest.fixture
def standin(tmp_path, monkeypatch):
    home = tmp_path / "voice-engine"
    m = runtime.Model(name="Whisper base", encoder=home / "e",
                      decoder=home / "d", tokens=home / "t", id=choices.DEFAULT_ID)
    rt = runtime.Runtime(home=home, engine=home / "engine", model=m, check=home / "c.wav")
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "toolchains"))
    monkeypatch.setattr(runtime, "find", lambda: rt)
    monkeypatch.setattr(runtime, "preflight", lambda: {
        "state": "ready", "detail": "Voice input: ready.", "fix": "", "home": str(home),
        "model": m.name, "engine": "sherpa-onnx"})

    # The install: its progress in four steps, then the folder with its marker.
    def install(cid, progress=None):
        c = choices.find(cid)
        for i in range(1, 5):
            time.sleep(0.4)
            progress(c.size * i // 5)
        dest = choices.home_dir(c)
        (dest / runtime.MODEL).mkdir(parents=True)
        (dest / toolchains.MARKER).write_text(choices.digest(c) + "\n")
        return "installed"

    monkeypatch.setattr(choices, "install_choice", install)
    choices._INSTALLS.clear()


# Returns: The options drawn: [id, name, state, checked, has Remove] each.
def _options(page) -> list:
    return page.js("""return [...document.querySelectorAll('#voice-models .vs-opt')].map(o => [
      o.dataset.model, o.querySelector('.vs-name').textContent,
      o.querySelector('[data-part=voice-model-state]').textContent,
      o.querySelector('input').checked, !!o.querySelector('button')])""")


# Keeps a screenshot of the Voice input card at each size and theme, when asked to.
def _shots(page, tag: str) -> None:
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    for width, height in ((1440, 1000), (390, 1400)):
        for scheme in ("light", "dark"):
            page.size(width, height)
            page.call("Emulation.setEmulatedMedia",
                      features=[{"name": "prefers-color-scheme", "value": scheme}])
            page.js("document.getElementById('settings-group-voice').scrollIntoView({block: 'start'});"
                    " await document.fonts.ready; await new Promise(r => setTimeout(r, 300)); return 1")
            page.shot(SHOTS / f"voice-{tag}-{width}-{scheme}.png")
    page.size(1440, 1000)
    page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": "light"}])


def test_choose_install_and_remove_a_speech_model(auth, standin, tmp_path):
    auth.enroll()
    session = auth.sign_in()
    page = browser.Page(tmp_path / "profile", width=1440, height=1000)
    try:
        signin.open_signed_in(page, auth.base, session=session)
        page.js("location.hash = '#settings/models/voice';"
                " await until(() => document.querySelector('#voice-models .vs-opt'), 30000); return 1",
                timeout=60)
        cat = choices.catalogue()
        drawn = _options(page)
        # Exactly the pinned models, the default first and in use, the others not installed.
        assert [o[0] for o in drawn] == [c.id for c in cat]
        assert [o[1] for o in drawn] == [c.name for c in cat]
        assert drawn[0][2:] == ["In use", True, False]
        assert all(o[2:] == ["Not installed", False, False] for o in drawn[1:])
        text = page.js("return document.getElementById('voice-settings').innerText")
        for c in cat:
            assert c.summary in text and c.languages in text
        _shots(page, "default")
        # Choosing one not installed: its progress, then in use.
        pick = cat[1]
        page.click(f"#voice-model-{pick.id} input")
        page.js("await until(() => document.querySelector('#voice-models progress'), 10000); return 1")
        _shots(page, "installing")
        page.js(f"await until(() => document.querySelector('#voice-model-{pick.id}"
                " [data-part=voice-model-state]').textContent === 'In use', 20000); return 1", timeout=30)
        drawn = {o[0]: o for o in _options(page)}
        assert drawn[pick.id][2:] == ["In use", True, True]
        assert drawn[choices.DEFAULT_ID][2:] == ["Installed", False, False]
        assert choices.saved()["model"] == pick.id
        assert "is installed and in use" in page.js(
            "return document.getElementById('voice-settings-said').textContent")
        _shots(page, "chosen")
        # Remove: its files go and the default is in use again.
        page.click(f"#voice-remove-{pick.id}")
        page.js(f"await until(() => document.querySelector('#voice-model-{pick.id}"
                " [data-part=voice-model-state]').textContent === 'Not installed', 10000); return 1")
        drawn = {o[0]: o for o in _options(page)}
        assert drawn[choices.DEFAULT_ID][2:4] == ["In use", True]
        assert not choices.installed(pick)
        # No horizontal scroll at a phone's width.
        page.size(390, 1400)
        wide = page.js("await new Promise(r => setTimeout(r, 200));"
                       " return document.documentElement.scrollWidth")
        assert wide <= 390, wide
        assert not page.errors, page.errors
    finally:
        page.close()
