# tests/voice/settings_world.py
# Purpose: The stand-in world the voice settings browser tests share: voice input "installed" with nothing real (a stand-in engine, files checked by a stand-in), downloads that move only when the test says, the noise filter's install a stand-in, and helpers to open Settings at the Voice card, read its model list and keep screenshots at a desk's and a phone's width, light and dark.
# Used by: tests/voice/test_voice_settings_ui.py, tests/voice/test_voice_download_ui.py,
#   tests/voice/test_voice_denoise_ui.py, tests/voice/test_voice_ready_ui.py.
#
# Nothing is downloaded and no model loads: the real server runs in this process (owner signed
# in), its toolchains folder is the test's own, and each install is a function here.

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from harness.runtime import toolchains
from harness.voice import choices, denoise, runtime, transcribe
from tests.support import signin
from tests.support.shots import shots_folder


class Downloads:
    """The stand-in downloads: each goes to `percent` of its size and waits until let go."""

    def __init__(self):
        self.percent: dict[str, int] = {}
        self.go: dict[str, threading.Event] = {}
        self.started: list[str] = []

    # The stand-in for choices.install_choice: reports progress as `percent` says, stops when
    # cancelled (progress raises), and writes the installed folder once let go.
    def install(self, cid: str, progress=None) -> str:
        c = choices.find(cid)
        self.started.append(cid)
        ev = self.go.setdefault(cid, threading.Event())
        while not ev.is_set():
            progress((c.size * self.percent.get(cid, 45) + 99) // 100)
            time.sleep(0.05)
        mark(c)
        return "installed"

    # Lets cid's download finish.
    def finish(self, cid: str) -> None:
        self.go.setdefault(cid, threading.Event()).set()


# Writes choice c's installed folder with its marker and a stand-in for each file (nothing in it
# is a real model; the check before use is a stand-in too).
def mark(c) -> None:
    dest = choices.home_dir(c)
    (dest / runtime.MODEL).mkdir(parents=True, exist_ok=True)
    for f in c.files.values():
        (dest / runtime.MODEL / Path(str(f["path"])).name).write_bytes(b"stand-in")
    (dest / toolchains.MARKER).write_text(choices.digest(c) + "\n")


@pytest.fixture
def voice_world(tmp_path, monkeypatch):
    home = tmp_path / "voice-engine"
    home.mkdir()
    m = runtime.Model(name="Whisper base", encoder=home / "e", decoder=home / "d",
                      tokens=home / "t", id=choices.DEFAULT_ID)
    for f in m.files():
        f.write_bytes(b"stand-in")
    rt = runtime.Runtime(home=home, engine=home / "engine", model=m, check=home / "c.wav")
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "toolchains"))
    state = {"rt": rt, "installed": True}
    monkeypatch.setattr(runtime, "find", lambda: rt if state["installed"] else None)
    monkeypatch.setattr(runtime, "preflight", lambda: {
        "state": "ready" if state["installed"] else "not_installed",
        "detail": "Voice input: ready." if state["installed"] else "Voice input is not installed.",
        "fix": "", "home": str(home), "model": m.name, "engine": "sherpa-onnx"})
    # The check before use: instant unless a test holds it.
    gate = threading.Event()
    gate.set()
    state["gate"] = gate
    monkeypatch.setattr(choices, "check_files", lambda c, model: gate.wait(30) and "")
    downloads = Downloads()
    monkeypatch.setattr(choices, "install_choice", downloads.install)

    # The noise filter's install: its folder written with a file of the pinned size, slowly.
    def filter_install(progress=None):
        d = denoise.declared()
        size = int(d["files"]["model"]["size"])
        for i in range(1, 5):
            if progress:
                progress(size * i // 5)
            time.sleep(0.15)
        dest = denoise.home_dir(d)
        (dest / runtime.MODEL).mkdir(parents=True, exist_ok=True)
        (dest / runtime.MODEL / d["files"]["model"]["path"]).write_bytes(b"\0" * size)
        (dest / toolchains.MARKER).write_text(denoise.digest(d) + "\n")
        return "installed"

    monkeypatch.setattr(denoise, "install", filter_install)
    monkeypatch.setattr(denoise, "check_file", lambda path=None: "" if denoise.model_file()
                        else "it is not downloaded")
    # Transcription is a stand-in: "noise" when the filter is off, the words when it is on.
    heard = []

    def fake_transcribe(data, *, source="local", language="", cancel=None, rt=None,
                        use_owner=True, denoise=None):
        clean = transcribe._cleaner(denoise, use_owner)
        heard.append({"bytes": len(data), "cleaned": clean is not None})
        return {"text": "hello from a quiet room" if clean else "hello fan whirr bear",
                "language": "en", "silent": False, "seconds": 0.1, "audio_seconds": 5.0,
                "model": m.name, "own_model": False, "cleaned": clean is not None}

    monkeypatch.setattr(transcribe, "transcribe", fake_transcribe)
    choices._INSTALLS.clear()
    choices._CANCELS.clear()
    choices._CHECKS.clear()
    denoise._STATE.clear()
    yield {"rt": rt, "state": state, "downloads": downloads, "heard": heard, "tmp": tmp_path}
    for ev in downloads.go.values():
        ev.set()
    gate.set()


# Opens Settings, Voice and look at the Voice card (signed in), and waits for the model list.
def open_voice(page, auth, session) -> None:
    signin.open_signed_in(page, auth.base, session=session)
    page.js("location.hash = '#settings/look/voice';"
            " await until(() => document.getElementById('voice-models'), 30000); return 1", timeout=60)


# Returns: {id: {state, inUse, radioDisabled, checked, tag, buttons}} of the drawn model list.
def drawn(page) -> dict:
    return page.js("""const out = {};
      for (const li of document.querySelectorAll('#voice-models > li')) {
        const r = li.querySelector('input[type=radio]');
        out[li.dataset.model] = {state: li.dataset.state, inUse: li.dataset.inUse === 'true',
          radioDisabled: r.disabled, checked: r.checked,
          tag: (li.querySelector('.set-tag') || {}).textContent || '',
          name: li.querySelector('.vs-name').textContent,
          meta: li.querySelector('.vs-meta').textContent,
          buttons: [...li.querySelectorAll('.vs-act button')].map(b => b.textContent)};
      }
      return out;""")


# Keeps screenshots of the Voice card at a desk's and a phone's width, light and dark, when
# HASKAP_TEST_SHOTS is set; checks there is no horizontal scroll at the phone's width.
def shots(page, tag: str) -> None:
    folder: Path = shots_folder("voice-settings")
    for width, height in ((1440, 1100), (390, 1500)):
        for scheme in ("light", "dark"):
            page.size(width, height)
            page.call("Emulation.setEmulatedMedia",
                      features=[{"name": "prefers-color-scheme", "value": scheme}])
            page.js("document.getElementById('settings-group-voice').scrollIntoView({block: 'start'});"
                    " await document.fonts.ready; await new Promise(r => setTimeout(r, 250)); return 1")
            if width < 500:
                wide = page.js("return document.documentElement.scrollWidth")
                assert wide <= width, (tag, wide)
            if folder.name:
                page.shot(folder / f"{tag}-{width}-{scheme}.png")
    page.size(1440, 1100)
    page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme",
                                                        "value": "light"}])
