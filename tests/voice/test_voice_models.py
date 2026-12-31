# tests/voice/test_voice_models.py
# Purpose: Checks Settings' speech models: every Whisper size Haskap pins is listed in size order with its state (downloaded, downloading with a percent, failed, not downloaded) and its size read from its pinned files; Download runs in the background and Cancel stops it leaving nothing; a model not downloaded cannot be picked; and the microphone's "Getting voice ready…" state until the chosen model is downloaded and its files checked.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Downloads come from file:// URLs in the test's folder, or a stand-in installer, and the engine
# is a stand-in, so nothing is fetched or loaded. The default model's files are small files made
# here, pinned by their own sha256, so the check before use runs for real.

from __future__ import annotations

import hashlib
import re
import threading
import time
from pathlib import Path

import pytest

from harness.runtime import toolchains
from harness.voice import choices, route, runtime, transcribe


# Returns: {part: pin} for small files written under folder (name prefix), and writes them.
def _files(folder: Path, prefix: str, parts=("encoder", "decoder", "tokens")) -> dict:
    out = {}
    folder.mkdir(parents=True, exist_ok=True)
    for part in parts:
        body = f"{prefix} {part} ".encode() * 3000
        (folder / f"{prefix}-{part}.bin").write_bytes(body)
        out[part] = {"path": f"{prefix}-{part}.bin", "size": len(body),
                     "sha256": hashlib.sha256(body).hexdigest()}
    return out


@pytest.fixture
def world(tmp_path, monkeypatch):
    decl = runtime.section()
    home = tmp_path / "voice-engine"
    base = _files(home / runtime.MODEL, "base")
    decl["model"] = {**decl["model"], "files": base}
    hub = tmp_path / "hub" / "resolve" / "r1"
    decl["choices"] = {
        "whisper-small": {"name": "Whisper small", "kind": "whisper", "licence": "MIT",
                          "source": (tmp_path / "hub").as_uri(), "revision": "r1",
                          "files": _files(hub, "small"), "summary": "Better.", "good_at": "x",
                          "languages": "y"},
        "whisper-tiny": {"name": "Whisper tiny", "kind": "whisper", "licence": "MIT",
                         "source": (tmp_path / "hub").as_uri(), "revision": "r1",
                         "files": _files(hub, "tiny"), "summary": "Fast.", "good_at": "x",
                         "languages": "y"},
    }
    m = runtime.Model(name="Whisper base", id=choices.DEFAULT_ID,
                      **{p: home / runtime.MODEL / f["path"] for p, f in base.items()})
    rt = runtime.Runtime(home=home, engine=home / "engine", model=m, check=home / "c.wav")
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "toolchains"))
    monkeypatch.setattr(runtime, "declared", lambda: decl)
    monkeypatch.setattr(runtime, "find", lambda: rt)
    monkeypatch.setattr(choices, "self_check", lambda c, rt, home: "heard the words")
    choices._INSTALLS.clear()
    choices._CANCELS.clear()
    choices._CHECKS.clear()
    return {"decl": decl, "rt": rt, "tmp": tmp_path}


# Waits until cond() is true (10 s at most).
def _until(cond):
    end = time.monotonic() + 10
    while not cond():
        assert time.monotonic() < end, "it did not happen"
        time.sleep(0.02)


def _rows() -> dict:
    return {r["id"]: r for r in choices.overview()["choices"]}


# The real pins: Settings lists Whisper tiny, base, small, medium, large and turbo, in that
# order, each pinned by revision, size and sha256 (its size the sum of its pinned files), with
# Parakeet after them; nothing but the default is downloaded at setup.
def test_every_whisper_size_is_pinned_and_listed_in_order():
    rows = route.status()[1]["choices"]
    whisper = [r["id"] for r in rows if r["kind"] == "whisper"]
    assert whisper == [f"whisper-{s}" for s in choices.SIZES]
    assert rows[-1]["id"] == "parakeet-ultra"
    for r in rows:
        c = choices.find(r["id"])
        assert r["size"] == sum(int(f["size"]) for f in c.files.values()) > 0
        assert re.fullmatch(r"[0-9a-f]{40}", c.revision)
        assert all(re.fullmatch(r"[0-9a-f]{64}", f["sha256"]) for f in c.files.values())
        assert r["state"] in ("downloaded", "not_downloaded")
    assert route.status()[1]["privacy"].startswith("Everything runs on this computer.")


# Each model's state: the default downloaded and in use; one downloading with its percent; one
# whose download failed with why; the others not downloaded. Downloading never switches; picking
# a downloaded one does, and only one is in use.
def test_the_states_and_switching(world, monkeypatch):
    rows = _rows()
    assert [r for r in rows] == ["whisper-tiny", choices.DEFAULT_ID, "whisper-small"]
    assert rows[choices.DEFAULT_ID]["state"] == "downloaded" and rows[choices.DEFAULT_ID]["in_use"]
    assert rows["whisper-small"]["state"] == "not_downloaded" and rows["whisper-small"]["percent"] == 0
    go = threading.Event()
    real = choices.install_choice

    def slow(cid, progress=None):
        c = choices.find(cid)
        progress(c.size * 45 // 100)
        go.wait(10)
        return real(cid, progress=progress)

    monkeypatch.setattr(choices, "install_choice", slow)
    choices.start_download("whisper-small")
    _until(lambda: _rows()["whisper-small"]["percent"] == 45)
    row = _rows()["whisper-small"]
    assert row["state"] == "downloading" and not row["in_use"] and not row["installed"]
    # One download at a time.
    with pytest.raises(choices.ChoiceError, match="being downloaded"):
        choices.start_download("whisper-tiny")
    go.set()
    _until(lambda: _rows()["whisper-small"]["state"] == "downloaded")
    rows = _rows()
    assert rows[choices.DEFAULT_ID]["in_use"] and not rows["whisper-small"]["in_use"]
    assert choices.choose("whisper-small") == {"state": "chosen"}
    rows = _rows()
    assert rows["whisper-small"]["in_use"] and not rows[choices.DEFAULT_ID]["in_use"]
    assert sum(r["in_use"] for r in rows.values()) == 1
    assert choices.overview()["in_use"] == "whisper-small"
    # A failed download says why and can be tried again.
    src = Path(world["tmp"]) / "hub" / "resolve" / "r1" / "tiny-decoder.bin"
    src.write_bytes(b"x" * src.stat().st_size)
    monkeypatch.setattr(choices, "install_choice", real)
    choices.start_download("whisper-tiny")
    _until(lambda: _rows()["whisper-tiny"]["state"] == "failed")
    assert "not the pinned file" in _rows()["whisper-tiny"]["error"]


# A model that is not downloaded (or still downloading) cannot be picked: refused in words, by
# the route too, and the model in use stays.
def test_an_undownloaded_model_cannot_be_picked(world, monkeypatch):
    with pytest.raises(choices.ChoiceError, match="not downloaded. Download it first"):
        choices.choose("whisper-small")
    assert choices.in_use()[0].id == choices.DEFAULT_ID and "model" not in choices.saved()
    go = threading.Event()
    monkeypatch.setattr(choices, "install_choice", lambda cid, progress=None: go.wait(10))
    choices.start_download("whisper-small")
    with pytest.raises(choices.ChoiceError, match="still downloading"):
        choices.choose("whisper-small")
    go.set()
    code, body = route._model_op("choose", {"model": "whisper-tiny"})
    assert code == 409 and "Download it first" in body["error"]
    assert choices.in_use()[0].id == choices.DEFAULT_ID


# Cancel stops a download at its next block: nothing of it is kept, its state is back to not
# downloaded, and it can be downloaded again. Cancelling when nothing downloads is refused.
def test_cancel_stops_a_download_and_keeps_nothing(world, monkeypatch):
    real = choices.install_choice
    blocks = []

    def slow(cid, progress=None):
        for i in range(400):
            progress(i)
            blocks.append(i)
            time.sleep(0.01)
        return "done"

    monkeypatch.setattr(choices, "install_choice", slow)
    choices.start_download("whisper-small")
    _until(lambda: len(blocks) > 3)
    st = choices.cancel("whisper-small")
    row = _rows()["whisper-small"]
    assert st["cancelling"] and (row["cancelling"] or row["state"] == "not_downloaded")
    _until(lambda: _rows()["whisper-small"]["state"] == "not_downloaded")
    assert len(blocks) < 400
    with pytest.raises(choices.ChoiceError, match="not being downloaded"):
        choices.cancel("whisper-small")
    # The real installer, cancelled at its first block, leaves no folder and no partial file.
    with pytest.raises(choices.Cancelled):
        real("whisper-small", progress=lambda n: (_ for _ in ()).throw(choices.Cancelled()))
    root = toolchains.install_root()
    assert not list(root.glob("voice-model-whisper-small-*")) and not list(root.glob(".voice-model-*"))
    monkeypatch.setattr(choices, "install_choice", real)
    choices.start_download("whisper-small")
    _until(lambda: _rows()["whisper-small"]["state"] == "downloaded")


# The microphone says "Getting voice ready…" until the chosen model's files are checked against
# their pins; then it is ready. A chosen model whose file changed is not used: the default is.
def test_getting_voice_ready_until_the_model_is_checked(world, monkeypatch):
    gate = threading.Event()
    real = choices.check_files

    def held(c, model):
        gate.wait(10)
        return real(c, model)

    monkeypatch.setattr(choices, "check_files", held)
    first = choices.readiness()
    assert first["state"] == "preparing" and first["detail"].startswith("Getting voice ready…")
    assert choices.readiness()["state"] == "preparing", "checked once, in the background"
    gate.set()
    _until(lambda: choices.readiness()["state"] == "ready")
    assert choices.readiness()["model"] == "Whisper base"
    assert route.status()[1]["ready"]["state"] == "ready"
    # (A page that asks only whether it can listen is told the same, without the filters that Settings shows.)
    whole, brief = route.status()[1], route.status(brief=True)[1]
    assert whole.pop("filters")["examples"] and brief == whole
    # A chosen model is checked before it is used too; a changed file falls back to the default.
    monkeypatch.setattr(choices, "check_files", real)
    choices.start_download("whisper-small")
    _until(lambda: choices.installed(choices.find("whisper-small")))
    choices.choose("whisper-small")
    assert choices.readiness()["state"] == "preparing"
    _until(lambda: choices.readiness()["state"] == "ready")
    assert choices.readiness()["model"] == "Whisper small"
    f = choices.home_dir(choices.find("whisper-small")) / runtime.MODEL / "small-decoder.bin"
    f.write_bytes(b"y" * f.stat().st_size)
    _until(lambda: {k: choices.readiness()[k] for k in ("state", "model")}
           == {"state": "ready", "model": "Whisper base"})
    cur, notice = choices.in_use()
    assert cur.id == choices.DEFAULT_ID and "could not be loaded" in notice
    # transcribe checks it before use too.
    choices.choose("whisper-small")
    assert transcribe.choose_model(world["rt"]) == world["rt"].model
    assert choices.in_use()[0].id == choices.DEFAULT_ID


# With nothing downloaded the microphone points to Settings; while the first model downloads it
# is getting ready, with how far it got.
def test_no_model_points_to_settings(world, monkeypatch):
    monkeypatch.setattr(runtime, "find", lambda: None)
    got = choices.readiness()
    assert got["state"] == "none" and got["settings"] == "#settings/look/voice"
    assert "Download one in Settings" in got["detail"]
    assert _rows()[choices.DEFAULT_ID]["state"] == "not_downloaded"
    go = threading.Event()

    def engine(progress=None):
        progress(choices.engine_size() // 2)
        go.wait(10)
        return "installed"

    monkeypatch.setattr(choices, "install_engine", engine)
    choices.start_download(choices.DEFAULT_ID)
    _until(lambda: choices.readiness()["state"] == "preparing")
    got = choices.readiness()
    assert "Whisper base is downloading, 50%" in got["detail"], got
    assert _rows()[choices.DEFAULT_ID]["state"] == "downloading"
    go.set()
