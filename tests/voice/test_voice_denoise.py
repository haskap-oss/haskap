# tests/voice/test_voice_denoise.py
# Purpose: Checks "Clean up background noise first": its pin (sha256, a licence the policy allows, in THIRD_PARTY_NOTICES, not part of the engine's folder), the switch (off by default), its download through the installer and Cancel, and that with the switch on the cleaned clip goes to the speech model while with it off the raw clip does; and Try it's two transcripts.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The model file is a stand-in served from a file:// folder, and the engine is a stand-in (a fake
# sherpa_onnx for the driver, a recorded request for the confined run), so nothing is downloaded
# or loaded.

from __future__ import annotations

import array
import base64
import hashlib
import io
import json
import math
import random
import threading
import time
import typing

import pytest

from harness.paths import harness_root
from harness.runtime import licences
from harness.voice import choices, denoise, driver, route, runtime, transcribe
from tests.voice import clips


@pytest.fixture
def world(tmp_path, monkeypatch):
    decl = runtime.declared()
    hub = tmp_path / "hub" / "resolve" / "r1"
    hub.mkdir(parents=True)
    body = b"gtcrn weights " * 4000
    (hub / "gtcrn_simple.onnx").write_bytes(body)
    decl["denoise"] = {**decl["denoise"], "source": (tmp_path / "hub").as_uri(), "revision": "r1",
                       "files": {"model": {"path": "gtcrn_simple.onnx", "size": len(body),
                                           "sha256": hashlib.sha256(body).hexdigest()}}}
    home = tmp_path / "voice-engine"
    m = runtime.Model(name="Whisper base", encoder=home / "e", decoder=home / "d",
                      tokens=home / "t", id=choices.DEFAULT_ID)
    rt = runtime.Runtime(home=home, engine=home / "engine", model=m, check=home / "c.wav")
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "toolchains"))
    monkeypatch.setattr(runtime, "declared", lambda: decl)
    monkeypatch.setattr(runtime, "find", lambda: rt)
    checked = []
    monkeypatch.setattr(denoise, "self_check", lambda rt, path: checked.append(path) or "heard it")
    denoise._STATE.clear()
    return {"decl": decl, "rt": rt, "tmp": tmp_path, "checked": checked}


def _until(cond):
    end = time.monotonic() + 10
    while not cond():
        assert time.monotonic() < end, "it did not happen"
        time.sleep(0.02)


# Returns: a stand-in noisy clip: a tone (the "speech") with loud random noise over it.
def _noisy(seconds: float = 1.0) -> list[int]:
    r = random.Random(3)
    return [int(6000 * math.sin(2 * math.pi * 300 * i / 16000)) + r.randint(-4000, 4000)
            for i in range(int(seconds * 16000))]


# The real pin: GTCRN by its Hugging Face revision, size and sha256; MIT, which the licence
# policy allows freely; named in THIRD_PARTY_NOTICES; and not part of the engine's folder, so
# adding it installs nothing again.
def test_the_pin_is_checked_and_its_licence_allowed():
    decl = runtime.declared()
    d = denoise.declared()
    assert d["licence"] == "MIT" and denoise.licence_problem(d) == ""
    assert "MIT" in licences.policy()["permissive"]
    f = d["files"]["model"]
    assert len(f["sha256"]) == 64 and f["size"] == denoise.size() > 0
    assert len(d["revision"]) == 40 and d["source"].startswith("https://huggingface.co/")
    notices = (harness_root() / "THIRD_PARTY_NOTICES.md").read_text()
    assert "GTCRN" in notices and "csukuangfj/speech-enhancement-models" in notices
    assert "denoise" not in runtime.pinned(decl)
    assert denoise.licence_problem({**d, "licence": "CC-BY-NC-4.0"}).startswith("its licence")


# Off by default; turning it on saves it and downloads the model (each byte checked, then the
# self-check with the filter on the check clip) into its own folder; off saves it off.
def test_the_switch_downloads_and_turns_it_on(world):
    assert not denoise.enabled() and denoise.overview()["on"] is False
    assert denoise.overview()["state"] == "not_downloaded"
    got = denoise.set_enabled(True)
    assert got["state"] == "installing"
    _until(denoise.installed)
    assert denoise.enabled() and choices.saved()["denoise"] is True
    f = denoise.model_file()
    assert f.parent.parent.name.startswith("voice-denoise-") and denoise.check_file(f) == ""
    assert world["checked"] and world["checked"][0].name == "gtcrn_simple.onnx"
    assert denoise.in_use() == f
    assert denoise.overview()["state"] == "downloaded"
    denoise.set_enabled(False)
    assert not denoise.enabled() and denoise.in_use() is None
    # A file that changed is not used.
    denoise.set_enabled(True)
    f.write_bytes(b"z" * f.stat().st_size)
    assert denoise.check_file(f) == "its file is not the pinned one" and denoise.in_use() is None


# A licence the policy does not allow is refused before anything is downloaded; Cancel stops a
# download and keeps nothing.
def test_licence_refusal_and_cancel(world, monkeypatch):
    world["decl"]["denoise"]["licence"] = "CC-BY-NC-4.0"
    denoise.start_download()
    _until(lambda: denoise.download_state().get("state") == "failed")
    assert "licence" in denoise.overview()["error"] and not denoise.installed()
    world["decl"]["denoise"]["licence"] = "MIT"
    go = threading.Event()
    from harness.voice import install as voice_install

    def slow(url, dest, size, sha, progress=None):
        for i in range(500):
            progress(i)
            time.sleep(0.01)
        go.set()

    monkeypatch.setattr(voice_install, "fetch", slow)
    denoise.start_download()
    _until(lambda: denoise.download_state().get("done", 0) > 2)
    assert denoise.cancel()["cancelling"]
    _until(lambda: denoise.overview()["state"] == "not_downloaded")
    assert not go.is_set()
    assert not list((world["tmp"] / "toolchains").glob("*denoise*"))
    with pytest.raises(ValueError):
        denoise.cancel()


# With the switch on, the confined run is asked to clean the clip with the installed model before
# the speech model reads it; with it off, it is not. An install's own check never uses it.
def test_the_request_carries_the_filter_only_when_on(world, monkeypatch):
    from harness.runtime import confined_driver as confined

    asked = []
    monkeypatch.setattr(confined, "request", lambda req, **kw: asked.append((req, kw)) or {
        "ok": True, "text": "words", "language": "en"})
    noisy = clips.wav(_noisy())
    got = transcribe.transcribe(noisy, rt=world["rt"])
    assert "denoise" not in asked[-1][0] and got["cleaned"] is False
    denoise.set_enabled(True)
    _until(denoise.installed)
    got = transcribe.transcribe(noisy, rt=world["rt"])
    req, kw = asked[-1]
    assert req["denoise"] == {"kind": "gtcrn", "model": str(denoise.model_file())}
    assert denoise.model_file() in kw["readable"] and got["cleaned"] is True
    transcribe.transcribe(noisy, rt=world["rt"], use_owner=False)
    assert "denoise" not in asked[-1][0]
    transcribe.transcribe(noisy, rt=world["rt"], denoise=False)
    assert "denoise" not in asked[-1][0]
    denoise.set_enabled(False)
    transcribe.transcribe(noisy, rt=world["rt"], denoise=True)
    assert asked[-1][0]["denoise"]["model"] == str(denoise.model_file())


# A stand-in engine for the driver: the denoiser removes the noise (it gives the clean tone), and
# the recognizer keeps what it was given.
class _Engine:
    clean: typing.ClassVar[list] = []
    heard: typing.ClassVar[list] = []

    class OfflineSpeechDenoiserGtcrnModelConfig:
        def __init__(self, model=""):
            self.model = model

    class OfflineSpeechDenoiserModelConfig:
        def __init__(self, gtcrn=None, num_threads=1):
            self.gtcrn = gtcrn

    class OfflineSpeechDenoiserConfig:
        def __init__(self, model=None):
            self.model = model

    class OfflineSpeechDenoiser:
        def __init__(self, config):
            assert config.model.gtcrn.model == "/models/gtcrn_simple.onnx"

        def __call__(self, samples, rate):
            return type("D", (), {"samples": list(_Engine.clean), "sample_rate": rate})()

    class OfflineRecognizer:
        @staticmethod
        def from_whisper(**kw):
            class Stream:
                def accept_waveform(self, rate, samples):
                    _Engine.heard.append(list(samples))

                result = type("R", (), {"text": "hello", "lang": "<|en|>"})()

            return type("Rec", (), {"create_stream": lambda self: Stream(),
                                    "decode_stream": lambda self, s: None})()


# In the driver: with the filter, the cleaned clip is what the speech model reads; without it,
# the raw noisy clip is.
def test_the_cleaned_clip_goes_to_whisper_and_the_raw_one_without(monkeypatch):
    import sys

    noisy = _noisy()
    clean = [int(6000 * math.sin(2 * math.pi * 300 * i / 16000)) for i in range(16000)]
    _Engine.clean = [x / 32768.0 for x in clean]
    _Engine.heard = []
    monkeypatch.setitem(sys.modules, "sherpa_onnx", _Engine)
    pcm = array.array("h", noisy).tobytes()
    req = {"engine": "/engine", "rate": 16000, "chunks": [[0, 16000]],
           "pcm": base64.b64encode(pcm).decode(), "language": "en",
           "model": {"kind": "whisper", "encoder": "e", "decoder": "d", "tokens": "t"}}
    got = driver.transcribe({**req, "denoise": {"kind": "gtcrn",
                                                "model": "/models/gtcrn_simple.onnx"}})
    assert got["ok"] and got["text"] == "hello"
    assert _Engine.heard[-1] == _Engine.clean
    got = driver.transcribe(req)
    assert got["ok"] and _Engine.heard[-1] == [x / 32768.0 for x in noisy]
    assert _Engine.heard[-1] != _Engine.clean
    # A filter that does not run is the answer, in words.
    bad = {**req, "denoise": {"kind": "other", "model": "x"}}
    got = driver.transcribe(bad)
    assert not got["ok"] and "noise filter" in got["error"]


# Try it: the same recording turned into text without and with the filter, side by side;
# refused in words before the filter is downloaded.
def test_try_it_gives_both_transcripts(world, monkeypatch):
    def call(body):
        raw = json.dumps(body).encode()
        return route.answer(len(raw), io.BytesIO(raw))

    audio = base64.b64encode(clips.wav(_noisy(5.0))).decode()
    code, body = call({"op": "try_denoise", "audio": audio})
    assert code == 409 and "Download the noise filter first" in body["error"]
    denoise.start_download()
    _until(denoise.installed)
    seen = []

    def fake(data, *, language="", denoise=None, **kw):
        seen.append(denoise)
        return {"text": "hello there" if denoise else "hello bear fan", "cleaned": bool(denoise)}

    monkeypatch.setattr(transcribe, "transcribe", fake)
    code, body = call({"op": "try_denoise", "audio": audio})
    assert code == 200 and seen == [False, True]
    assert body["raw"]["text"] == "hello bear fan" and body["cleaned"]["text"] == "hello there"
    # The route's switch and its download.
    code, body = call({"op": "denoise", "on": True})
    assert code == 200 and body["denoise"]["on"] is True
    code, body = call({"op": "denoise", "on": False})
    assert code == 200 and body["denoise"]["on"] is False
    assert call({"op": "denoise_cancel"})[0] == 409
