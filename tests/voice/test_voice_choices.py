# tests/voice/test_voice_choices.py
# Purpose: Checks the speech model choice of voice input: only pinned models are offered, downloading one installs it (checked by sha256) without switching, picking a downloaded one saves and applies, a model that fails to load falls back to the default, and deleting one.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Downloads come from file:// URLs in the test's folder and the engine is a stand-in, so nothing
# is fetched or loaded; the real pins of config/toolchains.yaml are checked as written. Each test
# has its own settings folder and its own toolchains folder.

from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from pathlib import Path

import pytest

from harness.runtime import toolchains
from harness.voice import choices, route, runtime, transcribe
from tests.voice import clips


# Returns: A stand-in installation of the engine and the default model (nothing runs).
def _rt(tmp_path: Path) -> runtime.Runtime:
    home = tmp_path / "voice-engine"
    m = runtime.Model(name="Whisper base", encoder=home / "e",
                      decoder=home / "d", tokens=home / "t", id=choices.DEFAULT_ID)
    return runtime.Runtime(home=home, engine=home / "engine", model=m, check=home / "c.wav")


# Returns: A voice section whose default is the real one and whose one choice, "big", is served
#   from files in tmp_path (its source a file:// folder at revision "r1").
def _decl(tmp_path: Path) -> dict:
    decl = runtime.section()
    src = tmp_path / "hub"
    files = {}
    for part in ("encoder", "decoder", "joiner", "tokens"):
        body = f"{part} weights ".encode() * 5000
        f = src / "resolve" / "r1" / f"{part}.bin"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(body)
        files[part] = {"path": f"{part}.bin", "size": len(body),
                       "sha256": hashlib.sha256(body).hexdigest()}
    decl["choices"] = {"big": {"name": "Big model", "kind": "nemo_transducer", "licence": "CC-BY-4.0",
                               "source": src.as_uri(), "revision": "r1", "files": files,
                               "summary": "Most accurate.", "memory_mb": 6144}}
    return decl


@pytest.fixture
def world(tmp_path, monkeypatch):
    decl = _decl(tmp_path)
    rt = _rt(tmp_path)
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "toolchains"))
    monkeypatch.setattr(runtime, "declared", lambda: decl)
    monkeypatch.setattr(runtime, "find", lambda: rt)
    monkeypatch.setattr(choices, "self_check", lambda c, rt, home: "heard the words")
    choices._INSTALLS.clear()
    return {"decl": decl, "rt": rt, "tmp": tmp_path}


# Waits for a background install of cid to finish.
def _wait(cid: str) -> None:
    end = time.monotonic() + 30
    while (choices.installs().get(cid) or {}).get("state") == "installing":
        assert time.monotonic() < end, "the install did not finish"
        time.sleep(0.05)


# The real pins: the default is first (on a fresh computer the lightest one); every model is
# pinned by its revision, each file's size and sha256, a licence that allows it, and words for the
# person; none but the default is installed at setup.
def test_the_offered_models_are_the_pinned_ones(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "toolchains"))
    cat = choices.catalogue()
    assert cat[0].default and [c.default for c in cat].count(True) == 1
    assert cat[0].size == min(c.size for c in cat) and cat[0].id == runtime.lightest(
        runtime.section())
    assert len(cat) >= 3 and len({c.id for c in cat}) == len(cat)
    assert {c.id for c in cat} == {choices.DEFAULT_ID, *runtime.section()["choices"]}
    decl = runtime.declared()
    assert [c.id for c in cat[1:]] == list(decl["choices"])
    for c in cat:
        assert c.licence in ("MIT", "Apache-2.0", "CC-BY-4.0"), c.id
        assert re.fullmatch(r"[0-9a-f]{40}", c.revision) and c.source.startswith(
            "https://huggingface.co/csukuangfj/sherpa-onnx-")
        assert set(c.files) == set(runtime.KIND_PARTS[c.kind])
        for f in c.files.values():
            assert int(f["size"]) > 0 and re.fullmatch(r"[0-9a-f]{64}", f["sha256"])
        assert c.summary and c.good_at and c.languages
    # The default's words and the choices do not change the engine's folder (no reinstall).
    assert runtime.digest(decl) == runtime.digest(runtime.pinned(decl))
    assert "choices" not in runtime.pinned(decl)


# A choice with a file missing its sha256 is not offered, and the status lists only the
# pinned, complete ones.
def test_an_incomplete_pin_is_not_offered(world):
    world["decl"]["choices"]["half"] = json.loads(json.dumps(world["decl"]["choices"]["big"]))
    world["decl"]["choices"]["half"]["files"]["joiner"].pop("sha256")
    ids = [c.id for c in choices.catalogue()]
    assert ids == [choices.DEFAULT_ID, "big"]
    assert [c["id"] for c in route.status()[1]["choices"]] == ids


# Downloads cid in the background and waits for it.
def _download(cid: str) -> dict:
    got = choices.start_download(cid)
    _wait(cid)
    return got


# Downloading a model not installed fetches it (each file checked), shows its progress and
# installs it in its own folder, without changing the model in use; picking it then uses it.
# It is not installed before it is downloaded.
def test_downloading_then_picking_uses_it(world):
    big = choices.find("big")
    assert not choices.installed(big)
    assert choices.in_use()[0].id == choices.DEFAULT_ID
    got = _download("big")
    assert got["state"] == "installing" and got["total"] == big.size
    assert choices.installed(big) and "model" not in choices.saved()
    assert choices.in_use()[0].id == choices.DEFAULT_ID, "a download never switches"
    home = choices.home_dir(big)
    assert home.parent == toolchains.install_root() and home.name.startswith("voice-model-big-")
    for f in big.files.values():
        assert runtime.sha256_file(home / runtime.MODEL / f["path"]) == f["sha256"]
    assert choices.choose("big") == {"state": "chosen"}
    cur, notice = choices.in_use()
    assert cur.id == "big" and notice == ""
    model = transcribe.choose_model(world["rt"])
    assert model.kind == "nemo_transducer" and model.joiner == home / runtime.MODEL / "joiner.bin"
    assert transcribe.limits(model).memory_mb == 6144
    rows = {r["id"]: r for r in route.status()[1]["choices"]}
    assert rows["big"]["installed"] and rows["big"]["in_use"]
    assert rows[choices.DEFAULT_ID]["installed"] and not rows[choices.DEFAULT_ID]["in_use"]
    # Choosing the default again saves it and applies at once.
    assert choices.choose(choices.DEFAULT_ID) == {"state": "chosen"}
    assert choices.in_use()[0].id == choices.DEFAULT_ID
    assert transcribe.choose_model(world["rt"]) == world["rt"].model


# A download that is not the pinned bytes installs nothing; the install says so in words and
# the default stays in use.
@pytest.mark.skipif(sys.platform == "win32", reason="no voice build is pinned for Windows (its speech engine, eSpeak NG and Japanese reader are per platform)")
def test_a_wrong_download_installs_nothing(world):
    big = choices.find("big")
    src = Path(big.source.removeprefix("file://")) / "resolve" / "r1" / "decoder.bin"
    src.write_bytes(b"x" * int(big.files["decoder"]["size"]))
    _download("big")
    st = choices.installs()["big"]
    assert st["state"] == "failed" and "not the pinned file" in st["error"]
    assert not choices.installed(big) and choices.in_use()[0].id == choices.DEFAULT_ID
    assert not list(toolchains.install_root().glob("voice-model-big-*"))
    row = {r["id"]: r for r in route.status()[1]["choices"]}["big"]
    assert row["state"] == "failed" and "not the pinned file" in row["error"]


# A chosen model that fails to load: the clip is turned into text with the default, the answer
# says so plainly, and the default stays in use until the model is chosen again.
def test_a_model_that_fails_to_load_falls_back(world, monkeypatch):
    _download("big")
    choices.choose("big")
    tried = []

    def run(clip, model, rt, language, cancel, clean=None):
        tried.append(model.id)
        if model.id == "big":
            return {"ok": False, "stage": "load", "error": "RuntimeError: bad model file"}
        return {"ok": True, "text": "hello there", "language": "en"}

    monkeypatch.setattr(transcribe, "_run", run)
    got = transcribe.transcribe(clips.wav(clips.tone(1.0)), rt=world["rt"])
    assert tried == ["big", choices.DEFAULT_ID] and got["text"] == "hello there"
    assert got["model"] == world["rt"].model.name
    assert got["notice"].startswith("Big model could not be used, so Haskap used Whisper base")
    cur, notice = choices.in_use()
    assert cur.id == choices.DEFAULT_ID and "could not be loaded" in notice
    tried.clear()
    assert "notice" not in transcribe.transcribe(clips.wav(clips.tone(1.0)), rt=world["rt"])
    assert tried == [choices.DEFAULT_ID]
    # Choosing it again tries it once more.
    assert choices.choose("big") == {"state": "chosen"}
    assert choices.in_use() == (choices.find("big"), "")


# The default failing is an error as before: there is nothing to fall back to.
def test_the_default_failing_is_not_retried(world, monkeypatch):
    monkeypatch.setattr(transcribe, "_run", lambda *a: {"ok": False, "error": "no answer"})
    with pytest.raises(transcribe.VoiceError, match="gave no text"):
        transcribe.transcribe(clips.wav(clips.tone(1.0)), rt=world["rt"])


# Deleting a model removes its folder. The one in use is not deleted (pick another first), and
# the default cannot be deleted.
def test_removing_a_model(world):
    _download("big")
    choices.choose("big")
    with pytest.raises(choices.ChoiceError, match="in use"):
        choices.remove("big")
    assert choices.installed(choices.find("big"))
    choices.choose(choices.DEFAULT_ID)
    choices.remove("big")
    assert not choices.installed(choices.find("big"))
    assert not list(toolchains.install_root().glob("voice-model-big-*"))
    assert choices.saved()["model"] == choices.DEFAULT_ID
    assert choices.in_use() == (choices.find(choices.DEFAULT_ID), "")
    with pytest.raises(choices.ChoiceError, match="default"):
        choices.remove(choices.DEFAULT_ID)


# The route: download, choose and remove answer with the new status; an unknown model, and one
# not downloaded, are refused in words.
@pytest.mark.skipif(sys.platform == "win32", reason="no voice build is pinned for Windows (its speech engine, eSpeak NG and Japanese reader are per platform)")
def test_the_route_downloads_chooses_and_removes(world):
    import io

    def call(body):
        raw = json.dumps(body).encode()
        return route.answer(len(raw), io.BytesIO(raw))

    code, body = call({"op": "choose", "model": "nope"})
    assert code == 409 and "not one of the speech models" in body["error"]
    code, body = call({"op": "choose", "model": "big"})
    assert code == 409 and "not downloaded" in body["error"]
    code, body = call({"op": "download", "model": "big"})
    assert code == 200 and body["result"]["state"] == "installing"
    _wait("big")
    code, body = call({"op": "choose", "model": "big"})
    assert code == 200 and body["in_use"] == "big"
    code, body = call({"op": "remove", "model": "big"})
    assert code == 409 and "in use" in body["error"]
    call({"op": "choose", "model": choices.DEFAULT_ID})
    code, body = call({"op": "remove", "model": "big"})
    assert code == 200 and body["result"] == {"state": "removed"} and body["in_use"] == choices.DEFAULT_ID
    assert call({"op": "remove"})[0] == 400


# The driver loads each kind by its own loader and says when a model does not load.
def test_the_driver_loads_by_kind(monkeypatch):
    from harness.voice import driver

    calls = []

    class Rec:
        @staticmethod
        def from_whisper(**kw):
            calls.append(("whisper", kw))
            return "w"

        @staticmethod
        def from_transducer(**kw):
            calls.append(("transducer", kw))
            raise RuntimeError("cannot open joiner")

    sherpa = type("S", (), {"OfflineRecognizer": Rec})
    req = {"model": {"kind": "whisper", "encoder": "e", "decoder": "d", "tokens": "t"}}
    assert driver._recognizer(sherpa, req) == "w"
    req = {"model": {"kind": "nemo_transducer", "encoder": "e", "decoder": "d", "joiner": "j",
                     "tokens": "t"}}
    with pytest.raises(RuntimeError):
        driver._recognizer(sherpa, req)
    assert calls[1][1]["model_type"] == "nemo_transducer" and calls[1][1]["joiner"] == "j"
    with pytest.raises(ValueError):
        driver._recognizer(sherpa, {"model": {"kind": "other"}})
