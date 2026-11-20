# tests/voice/test_voice_settings_ui.py
# Purpose: Checks Settings, Voice and look, Voice in headless Chrome: the speech model is one select of exactly the pinned models with their size; choosing one not installed shows its progress and then uses it; Remove takes it away; at a desk's and a phone's width, light and dark.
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


# Returns: The select's options: [id, name, selected] each, and the line under the select.
def _options(page) -> dict:
    return page.js("""const s = document.getElementById('voice-model');
      return {opts: [...s.options].map(o => [o.value, o.textContent, o.selected]), disabled: s.disabled,
              about: (document.getElementById('voice-model-about') || {}).textContent || ''}""")


# Keeps a screenshot of the Voice card at each size and theme, when asked to.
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
        # The old address of Voice input opens Voice and look, at the Voice card.
        page.js("location.hash = '#settings/models/voice';"
                " await until(() => document.getElementById('voice-model') && location.hash === '#settings/look/voice', 30000); return 1",
                timeout=60)
        cat = choices.catalogue()
        drawn = _options(page)
        # Exactly the pinned models in one select, the default first and in use.
        assert [o[0] for o in drawn["opts"]] == [c.id for c in cat]
        assert all(o[1].startswith(c.name + " · ") for o, c in zip(drawn["opts"], cat, strict=True))
        assert [o[2] for o in drawn["opts"]] == [True] + [False] * (len(cat) - 1)
        assert cat[0].summary in drawn["about"] and cat[0].languages in drawn["about"], drawn["about"]
        _shots(page, "default")
        # Choosing one not installed: it installs, with its progress, then it is in use.
        pick = cat[1]
        page.js(f"const s = document.getElementById('voice-model'); s.value = '{pick.id}';"
                " s.dispatchEvent(new Event('change')); return 1")
        page.js("await until(() => document.querySelector('#voice-settings progress'), 10000); return 1")
        assert page.js("return document.getElementById('voice-model').disabled"), "one install at a time"
        _shots(page, "installing")
        page.js("await until(() => /is installed and in use/.test(document.getElementById('voice-settings-said').textContent)"
                f" && document.getElementById('voice-model').value === '{pick.id}', 20000); return 1", timeout=30)
        drawn = _options(page)
        assert [o[0] for o in drawn["opts"] if o[2]] == [pick.id] and not drawn["disabled"]
        assert choices.saved()["model"] == pick.id
        # Back to the default: the one just installed can be removed.
        page.js(f"const s = document.getElementById('voice-model'); s.value = '{choices.DEFAULT_ID}';"
                f" s.dispatchEvent(new Event('change')); await until(() => document.getElementById('voice-remove-{pick.id}'), 10000); return 1")
        _shots(page, "chosen")
        page.click(f"#voice-remove-{pick.id}")
        page.js(f"await until(() => !document.getElementById('voice-remove-{pick.id}')"
                " && /Removed/.test(document.getElementById('voice-settings-said').textContent), 10000); return 1")
        assert [o[0] for o in _options(page)["opts"] if o[2]] == [choices.DEFAULT_ID]
        assert not choices.installed(pick)
        # No horizontal scroll at a phone's width.
        page.size(390, 1400)
        wide = page.js("await new Promise(r => setTimeout(r, 200));"
                       " return document.documentElement.scrollWidth")
        assert wide <= 390, wide
        assert not page.errors, page.errors
    finally:
        page.close()
