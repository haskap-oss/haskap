# tests/voice/test_voice_first_call.py
# Purpose: Checks what the first voice call downloads (harness.voice.speech start_install,
#   harness.voice.call_route.ready): nothing until the person says yes, with the size said; then
#   voice input's engine when it is missing, the voices and the stage's tools, in that order, with
#   one progress over all of them; a download that failed is said and tried again on a yes; the
#   stage's tools failing stops no call; a computer the engine cannot run on is refused with
#   nothing downloaded; and Listen asks the same way.
# Used by: pytest (scripts/run_tests.py collects it). Stand-ins only: nothing is downloaded.

from __future__ import annotations

import io
import json
import threading
import time

import pytest

from harness.voice import call_route, choices, runtime, speech, stage

ENGINE, VOICES, TOOLS = 100_000_000, 200_000_000, 38_000_000


# The three downloads as stand-ins: which are here, the order they came in, the progress seen, and
#   what fails ("engine", "voices" or "stage").
@pytest.fixture
def here(monkeypatch):
    got = {"engine": False, "voices": False, "stage": False, "order": [], "fails": set()}

    def put(name, size):
        def install(progress=None):
            got["order"].append(name)
            if progress:
                progress(size // 2)
            got.setdefault("seen", []).append(speech.state()["done"])
            if name in got["fails"]:
                raise OSError(f"the {name} did not come")
            got[name] = True
            if progress:
                progress(size)
            return name
        return install

    monkeypatch.setattr(runtime, "find", lambda *a: object() if got["engine"] else None)
    monkeypatch.setattr(runtime, "cannot_run", lambda: "")
    monkeypatch.setattr(choices, "engine_size", lambda: ENGINE)
    monkeypatch.setattr(choices, "install_engine", put("engine", ENGINE))
    monkeypatch.setattr(speech, "find", lambda: object() if got["voices"] else None)
    monkeypatch.setattr(speech, "wanted", lambda decl=None, where=None: [("m", "a", "u", VOICES, "s")])
    monkeypatch.setattr(speech, "install", put("voices", VOICES))
    monkeypatch.setattr(stage, "find", lambda: object() if got["stage"] else None)
    monkeypatch.setattr(stage, "size", lambda: TOOLS)
    monkeypatch.setattr(stage, "install", put("stage", TOOLS))
    speech._INSTALL.clear()
    yield got
    _settled()
    # (The voices can be ready while the stage's tools still come: the thread that brings them
    #   clears the state at its end, which must not be the next test's.)
    for t in threading.enumerate():
        if t.name == "voice-speech-install":
            t.join(10)
    speech._INSTALL.clear()
    choices._INSTALLS.clear()


# Waits until no install runs. Returns: the speech's state.
def _settled() -> dict:
    for _ in range(500):
        st = speech.state()
        if st["state"] != "installing":
            return st
        time.sleep(0.02)
    raise AssertionError(st)


def test_the_first_call_asks_then_downloads_everything_it_needs(here):
    status, out = call_route.ready()
    assert status == 409 and out["kind"] == "voices_needed"
    assert out["speech"]["state"] == "not_installed"
    assert out["speech"]["total"] == ENGINE + VOICES + TOOLS
    assert here["order"] == [], "nothing is downloaded before the person says yes"
    status, out = call_route.ready(download=True)
    assert status == 202 and out["speech"]["state"] == "installing"
    assert out["speech"]["total"] == ENGINE + VOICES + TOOLS
    assert _settled()["state"] == "ready" and call_route.ready() is None
    # (The stage's tools come after the voices: the call can start while they do.)
    for _ in range(200):
        if here["stage"]:
            break
        time.sleep(0.02)
    assert here["order"] == ["engine", "voices", "stage"]


def test_only_what_is_missing_is_counted_and_downloaded(here):
    here["engine"] = here["stage"] = True
    assert call_route.ready()[1]["speech"]["total"] == VOICES
    call_route.ready(download=True)
    assert _settled()["state"] == "ready" and here["order"][:1] == ["voices"]
    assert "engine" not in here["order"]


def test_a_failed_download_is_said_and_tried_again_on_a_yes(here):
    here["fails"] = {"voices"}
    call_route.ready(download=True)
    assert _settled()["state"] == "failed"
    status, out = call_route.ready()
    assert status == 409 and out["kind"] == "voices_needed" and "did not come" in out["error"]
    assert here["order"] == ["engine", "voices"], "not tried again by itself"
    here["fails"] = set()
    # (None when the stand-in download is over before it is looked at again.)
    again = call_route.ready(download=True)
    assert again is None or again[0] == 202
    assert _settled()["state"] == "ready"
    assert here["order"][:3] == ["engine", "voices", "voices"], "the engine is kept"


def test_an_engine_that_does_not_come_fails_the_download_plainly(here):
    here["fails"] = {"engine"}
    call_route.ready(download=True)
    st = _settled()
    assert st["state"] == "failed" and "did not come" in st["detail"]
    assert here["order"] == ["engine"]


def test_the_stages_tools_failing_stops_no_call(here):
    here["fails"] = {"stage"}
    call_route.ready(download=True)
    assert _settled()["state"] == "ready" and call_route.ready() is None


def test_a_computer_the_engine_cannot_run_on_downloads_nothing(here, monkeypatch):
    monkeypatch.setattr(runtime, "cannot_run", lambda: "the speech engine has no build for it")
    for yes in (False, True):
        status, out = call_route.ready(download=yes)
        assert status == 409 and "kind" not in out and "no build" in out["error"]
    assert here["order"] == []


# Listen (Settings, Haskap's voice) without the voices: asked for the same way.
def test_listen_asks_before_it_downloads(here):
    def listen(**more):
        raw = json.dumps({"op": "listen", "voice": speech.voices()[0].id, **more}).encode()
        return call_route.post("/api/voice/voices", len(raw), io.BytesIO(raw))

    status, out = listen()
    assert status == 409 and out["kind"] == "voices_needed" and here["order"] == []
    assert listen(download="yes")[0] == 409 and here["order"] == []
    assert listen(download=True)[0] == 202
