# tests/voice/test_voice_denoise.py
# Purpose: Checks "Clean up background noise first": its pins (GTCRN and the DPDFNet family: sha256, a licence the policy allows, in THIRD_PARTY_NOTICES, not part of the engine's folder, GTCRN's folder unchanged), the switch (off by default), each model's download through the installer, one at a time, and Cancel, picking only a downloaded one, Delete for one not picked, a setup that never picked one keeping GTCRN, that with the switch on the cleaned clip goes to the speech model (with the kind and memory of the one picked) while with it off the raw clip does; and Test your setup's transcripts (one before a model is downloaded, two after).
# Used by: pytest (scripts/run_tests.py collects it).
#
# The model files are stand-ins served from a file:// folder, and the engine is a stand-in (a fake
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
from harness.runtime import licences, private_json
from harness.voice import choices, denoise, driver, route, runtime, transcribe
from tests.voice import clips


@pytest.fixture
def world(tmp_path, monkeypatch):
    decl = runtime.declared()
    hub = tmp_path / "hub" / "resolve" / "r1"
    (hub / "onnx").mkdir(parents=True)
    body = b"gtcrn weights " * 4000
    (hub / "gtcrn_simple.onnx").write_bytes(body)
    other = b"dpdfnet2 weights " * 6000
    (hub / "onnx" / "dpdfnet2.onnx").write_bytes(other)
    hub_uri = (tmp_path / "hub").as_uri()
    real = decl["denoise"]
    decl["denoise"] = {**real, "source": hub_uri, "revision": "r1",
                       "files": {"model": {"path": "gtcrn_simple.onnx", "size": len(body),
                                           "sha256": hashlib.sha256(body).hexdigest()}},
                       "choices": {"dpdfnet2": {
                           **real["choices"]["dpdfnet2"], "source": hub_uri, "revision": "r1",
                           "files": {"model": {"path": "onnx/dpdfnet2.onnx", "size": len(other),
                                               "sha256": hashlib.sha256(other).hexdigest()}}}}}
    home = tmp_path / "voice-engine"
    m = runtime.Model(name="Whisper base", encoder=home / "e", decoder=home / "d",
                      tokens=home / "t", id=choices.DEFAULT_ID)
    rt = runtime.Runtime(home=home, engine=home / "engine", model=m, check=home / "c.wav")
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "toolchains"))
    monkeypatch.setattr(runtime, "declared", lambda: decl)
    monkeypatch.setattr(runtime, "find", lambda: rt)
    checked = []
    monkeypatch.setattr(denoise, "self_check", lambda rt, clean: checked.append(clean) or "heard it")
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


# The real pins: GTCRN (MIT) and DPDFNet, 2, 4 and 8 (Apache-2.0, Ceva's own repository), each by
# its Hugging Face revision, size and sha256 and a kind the driver runs; each licence one the
# policy allows freely; named in THIRD_PARTY_NOTICES; not part of the engine's folder; and
# GTCRN's folder the one it always had, so a setup that has it keeps it.
def test_the_pins_are_checked_and_their_licences_allowed():
    decl = runtime.declared()
    d = denoise.declared()
    assert d["licence"] == "MIT" and denoise.licence_problem(d) == ""
    assert {"MIT", "Apache-2.0"} <= set(licences.policy()["permissive"])
    cat = denoise.catalogue()
    assert [f.id for f in cat] == ["gtcrn", "dpdfnet", "dpdfnet2", "dpdfnet4", "dpdfnet8"]
    assert [f.name for f in cat] == ["GTCRN", "DPDFNet", "DPDFNet 2", "DPDFNet 4", "DPDFNet 8"]
    assert cat[0].default and not any(f.default for f in cat[1:])
    for f in cat:
        pin = f.files["model"]
        assert len(pin["sha256"]) == 64 and pin["size"] == f.size > 0, f.id
        assert len(f.revision) == 40 and f.source.startswith("https://huggingface.co/"), f.id
        assert denoise.licence_problem(f) == "" and f.kind in denoise.KINDS, f.id
        assert f.summary and f.memory_mb == 512, f.id
    for f in cat[1:]:
        assert f.kind == "dpdfnet" and f.licence == "Apache-2.0"
        assert f.source == "https://huggingface.co/Ceva-IP/DPDFNet"
    # Smallest first, as Settings lists them.
    assert [f.size for f in cat] == sorted(f.size for f in cat)
    notices = (harness_root() / "THIRD_PARTY_NOTICES.md").read_text()
    assert "GTCRN" in notices and "csukuangfj/speech-enhancement-models" in notices
    assert "DPDFNet" in notices and "Ceva-IP/DPDFNet" in notices
    assert "denoise" not in runtime.pinned(decl)
    assert denoise.licence_problem({**d, "licence": "CC-BY-NC-4.0"}).startswith("its licence")
    # GTCRN's folder digest did not change when the others were added (its pins alone count).
    assert denoise.digest(d)[:12] == denoise.digest(cat[0])[:12] == "657b9b18c896"


# Off by default; turning it on saves it and downloads the model picked (GTCRN when none was:
# each byte checked, then the self-check with it on the check clip) into its own folder; off
# saves it off.
def test_the_switch_downloads_and_turns_it_on(world):
    assert not denoise.enabled() and denoise.overview()["on"] is False
    assert denoise.overview()["state"] == "not_downloaded"
    assert denoise.chosen().id == "gtcrn" and denoise.overview()["chosen"] == "gtcrn"
    got = denoise.set_enabled(True)
    assert got["state"] == "installing" and got["id"] == "gtcrn"
    _until(denoise.installed)
    assert denoise.enabled() and choices.saved()["denoise"] is True
    f = denoise.model_file()
    assert f.parent.parent.name.startswith("voice-denoise-") and denoise.check_file(f) == ""
    assert world["checked"] and world["checked"][0].model.name == "gtcrn_simple.onnx"
    assert world["checked"][0].kind == "gtcrn"
    assert denoise.in_use().model == f and denoise.in_use().kind == "gtcrn"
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


# The list: another model downloads only when asked (one at a time), is picked only once
# downloaded, then is the one the switch uses (its kind and memory go to the driver); the one
# picked cannot be deleted, another can.
def test_picking_another_model(world, monkeypatch):
    from harness.runtime import confined_driver as confined
    from harness.voice import install as voice_install

    with pytest.raises(ValueError, match="not downloaded"):
        denoise.choose("dpdfnet2")
    with pytest.raises(ValueError, match="not one of"):
        denoise.choose("nope")
    # One download at a time: DPDFNet 2 waits while GTCRN downloads.
    hold = threading.Event()
    real_fetch = voice_install.fetch

    def held(url, dest, size, sha, progress=None):
        if "gtcrn" in url:
            while not hold.is_set():
                progress(1)
                time.sleep(0.01)
        return real_fetch(url, dest, size, sha, progress=progress)

    monkeypatch.setattr(voice_install, "fetch", held)
    denoise.start_download("gtcrn")
    with pytest.raises(ValueError, match="GTCRN is being downloaded"):
        denoise.start_download("dpdfnet2")
    row = {r["id"]: r for r in denoise.overview()["choices"]}
    assert row["gtcrn"]["state"] == "downloading" and row["dpdfnet2"]["state"] == "not_downloaded"
    assert denoise.overview()["downloading"] == "gtcrn"
    hold.set()
    _until(lambda: denoise.installed("gtcrn"))
    denoise.start_download("dpdfnet2")
    _until(lambda: denoise.installed("dpdfnet2"))
    assert world["checked"][-1].kind == "dpdfnet"
    with pytest.raises(ValueError, match="downloaded already"):
        denoise.start_download("dpdfnet2")
    # Downloaded, not yet picked: GTCRN is still the one used.
    denoise.set_enabled(True)
    assert denoise.in_use().kind == "gtcrn"
    assert denoise.choose("dpdfnet2") == {"state": "chosen"}
    assert choices.saved()["denoise_model"] == "dpdfnet2"
    clean = denoise.in_use()
    assert clean.kind == "dpdfnet" and clean.model.name == "dpdfnet2.onnx" and clean.memory_mb == 512
    rows = {r["id"]: r for r in denoise.overview()["choices"]}
    assert rows["dpdfnet2"]["in_use"] and rows["dpdfnet2"]["picked"]
    assert not rows["gtcrn"]["in_use"] and rows["gtcrn"]["state"] == "downloaded"
    # The request names its kind; its memory is added to the transcription's limit.
    asked = []
    monkeypatch.setattr(confined, "request", lambda req, **kw: asked.append((req, kw)) or {
        "ok": True, "text": "words", "language": "en"})
    got = transcribe.transcribe(clips.wav(_noisy()), rt=world["rt"])
    req, kw = asked[-1]
    assert req["denoise"] == {"kind": "dpdfnet", "model": str(clean.model)}
    assert kw["limits"].memory_mb == runtime.MEMORY_MB + 512
    assert got["cleaned"] and got["cleaned_by"] == "DPDFNet 2"
    transcribe.transcribe(clips.wav(_noisy()), rt=world["rt"], denoise=False)
    assert asked[-1][1]["limits"].memory_mb == runtime.MEMORY_MB
    # The one picked is not deleted; GTCRN (not picked) is, and only its folder goes.
    with pytest.raises(ValueError, match="the one picked"):
        denoise.remove("dpdfnet2")
    denoise.remove("gtcrn")
    assert not denoise.installed("gtcrn") and denoise.installed("dpdfnet2")


# A setup from before the list (the switch on, no model named) keeps GTCRN; a model that is no
# longer pinned falls back to GTCRN too.
def test_an_earlier_setup_keeps_gtcrn(world):
    private_json.write_json(choices.settings_file(), {"version": 1, "denoise": True})
    assert denoise.enabled() and denoise.chosen().id == "gtcrn"
    denoise.install("gtcrn")
    assert denoise.in_use().kind == "gtcrn"
    private_json.write_json(choices.settings_file(), {"version": 1, "denoise": True,
                                                      "denoise_model": "gone"})
    assert denoise.chosen().id == "gtcrn" and denoise.in_use().kind == "gtcrn"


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
    loaded: typing.ClassVar[list] = []

    class OfflineSpeechDenoiserGtcrnModelConfig:
        def __init__(self, model=""):
            self.model = model

    class OfflineSpeechDenoiserDpdfNetModelConfig:
        def __init__(self, model="", attenuation_limit_db=0.0):
            self.model = model

    class OfflineSpeechDenoiserModelConfig:
        def __init__(self, gtcrn=None, dpdfnet=None, num_threads=1):
            self.gtcrn, self.dpdfnet = gtcrn, dpdfnet

    class OfflineSpeechDenoiserConfig:
        def __init__(self, model=None):
            self.model = model

    class OfflineSpeechDenoiser:
        def __init__(self, config):
            m = config.model
            _Engine.loaded.append(("gtcrn", m.gtcrn.model) if m.gtcrn else
                                  ("dpdfnet", m.dpdfnet.model))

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


# In the driver: with the filter, the cleaned clip is what the speech model reads (GTCRN and
# DPDFNet each loaded through its own part of the engine's config); without it, the raw noisy
# clip is.
def test_the_cleaned_clip_goes_to_whisper_and_the_raw_one_without(monkeypatch):
    import sys

    noisy = _noisy()
    clean = [int(6000 * math.sin(2 * math.pi * 300 * i / 16000)) for i in range(16000)]
    _Engine.clean = [x / 32768.0 for x in clean]
    _Engine.heard, _Engine.loaded = [], []
    monkeypatch.setitem(sys.modules, "sherpa_onnx", _Engine)
    pcm = array.array("h", noisy).tobytes()
    req = {"engine": "/engine", "rate": 16000, "chunks": [[0, 16000]],
           "pcm": base64.b64encode(pcm).decode(), "language": "en",
           "model": {"kind": "whisper", "encoder": "e", "decoder": "d", "tokens": "t"}}
    got = driver.transcribe({**req, "denoise": {"kind": "gtcrn",
                                                "model": "/models/gtcrn_simple.onnx"}})
    assert got["ok"] and got["text"] == "hello"
    assert _Engine.heard[-1] == _Engine.clean
    assert _Engine.loaded[-1] == ("gtcrn", "/models/gtcrn_simple.onnx")
    got = driver.transcribe({**req, "denoise": {"kind": "dpdfnet", "model": "/models/d2.onnx"}})
    assert got["ok"] and _Engine.heard[-1] == _Engine.clean
    assert _Engine.loaded[-1] == ("dpdfnet", "/models/d2.onnx")
    got = driver.transcribe(req)
    assert got["ok"] and _Engine.heard[-1] == [x / 32768.0 for x in noisy]
    assert _Engine.heard[-1] != _Engine.clean
    # A filter that does not run is the answer, in words.
    bad = {**req, "denoise": {"kind": "other", "model": "x"}}
    got = driver.transcribe(bad)
    assert not got["ok"] and "noise filter" in got["error"]


def _call(body):
    raw = json.dumps(body).encode()
    return route.answer(len(raw), io.BytesIO(raw))


# Test your setup: before a noise-removal model is downloaded, the recording is heard once (no
# cleaned side); once one is, without and with it, side by side, with its name and whether the
# switch is on (which of the two gets typed).
def test_try_it_gives_both_transcripts(world, monkeypatch):
    audio = base64.b64encode(clips.wav(_noisy(5.0))).decode()
    seen = []

    def fake(data, *, language="", denoise=None, **kw):
        seen.append(denoise)
        return {"text": "hello there" if denoise else "hello bear fan", "cleaned": bool(denoise)}

    monkeypatch.setattr(transcribe, "transcribe", fake)
    code, body = _call({"op": "try_denoise", "audio": audio})
    assert code == 200 and seen == [False] and body["cleaned"] is None
    assert body["raw"]["text"] == "hello bear fan" and body["name"] == "" and not body["denoise_on"]
    seen.clear()
    denoise.start_download()
    _until(denoise.installed)
    code, body = _call({"op": "try_denoise", "audio": audio})
    assert code == 200 and seen == [False, True] and body["name"] == "GTCRN"
    assert body["raw"]["text"] == "hello bear fan" and body["cleaned"]["text"] == "hello there"
    assert body["denoise_on"] is False
    # The route's switch and its download.
    code, body = _call({"op": "denoise", "on": True})
    assert code == 200 and body["denoise"]["on"] is True
    code, body = _call({"op": "denoise", "on": False})
    assert code == 200 and body["denoise"]["on"] is False
    assert _call({"op": "denoise_cancel"})[0] == 409


# The route's list ops: download one by name, pick it once downloaded, delete one not picked;
# a pick or delete without a model is refused.
def test_the_routes_list_ops(world):
    assert _call({"op": "denoise_choose"})[0] == 400
    assert _call({"op": "denoise_remove"})[0] == 400
    code, body = _call({"op": "denoise_choose", "model": "dpdfnet2"})
    assert code == 409 and "Download it first" in body["error"]
    code, body = _call({"op": "denoise_download", "model": "dpdfnet2"})
    assert code == 200 and body["result"]["id"] == "dpdfnet2"
    _until(lambda: denoise.installed("dpdfnet2"))
    code, body = _call({"op": "denoise_choose", "model": "dpdfnet2"})
    assert code == 200 and body["denoise"]["chosen"] == "dpdfnet2"
    assert [r["id"] for r in body["denoise"]["choices"]] == ["gtcrn", "dpdfnet2"]
    code, body = _call({"op": "denoise_remove", "model": "dpdfnet2"})
    assert code == 409 and "the one picked" in body["error"]
    assert _call({"op": "denoise_choose", "model": "gtcrn"})[0] == 409
