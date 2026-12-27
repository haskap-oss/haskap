# tests/entries/test_auto_editor_adapter.py
# Purpose: Checks the auto-editor entry ("Cut the silence out of a video"): its manifest and
#   pinned source (unchanged, Unlicense, calls no model, reaches no network, runs no command
#   of its own); its release builds pinned by the digest GitHub records; the settings a task
#   may give, each a value and never an option; the one video it edits; and, where it is
#   installed, the real broker and jail: its own example clip (from the pinned source) edited
#   into a shorter MP4.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import importlib.util
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from adapters._shared import said
from harness.entries import broker, install, registry, support
from tests.support.sources import assert_source


def _entry() -> registry.Entry:
    e = registry.get("auto-editor")
    assert e is not None, "auto-editor is not listed in adapters/index.yaml"
    return e


def _runner():
    path = _entry().adapter_dir / "runner.py"
    spec = importlib.util.spec_from_file_location("haskap_test_auto_editor", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_auto_editor_is_a_tool_that_calls_no_model():
    e = _entry()
    m = e.manifest
    assert m.outcome == "Cut the silence out of a video" and m.kind == "own-client"
    assert m.upstream.commit == "1fb5d4939ee2632674d2de117a434622443a0acb"
    assert m.upstream.tag == "31.9.0" and m.upstream.licence == "Unlicense"
    assert "public domain" in (e.source_dir / "LICENSE").read_text(encoding="utf-8")
    assert_source(e)
    assert m.models.protocol == "none" and m.network.hosts == () and m.network.fetch == "none"
    assert m.controls["risky_commands"] == "no-commands" and m.sandbox.workspace == "ro"
    assert m.risk.tier == "R1"    # (its agent mode's; its own runs run no command)
    assert {o.name: (o.kind, o.glob) for o in m.entry_points[0].outputs} == {
        "video": ("video", "edited.mp4"), "edit": ("data", "edited*")}
    b = m.install.release["linux-x64"]
    assert b.url.endswith("/31.9.0/auto-editor-linux-x86_64") and b.unpack == "file"
    assert b.sha256 == "5a921b1396ebf72e27d4bec106894782b739b30a908bd195d63a42e80524548e"
    assert support.refusal(m, "api_key") == ""


def test_the_settings_are_values_never_options():
    r = _runner()
    assert r.settings("margin: 0.3sec\nedit: audio:-19dB\nsilent-speed: 4\n") == [
        ("--margin", "0.3sec"), ("--edit", "audio:-19dB"), ("--when-inactive", "speed:4")]
    assert r.settings("# a note\n\n") == []
    for bad in ("margin: --output /etc/x", "edit: -o x", "speed: 2", "margin 0.2s",
                "silent-speed: 4; rm -rf /", "edit: audio\n--debug: x"):
        with pytest.raises(ValueError):
            r.settings(bad)


# A step's sentence, or what an earlier step noted, sits beside the settings and is no error.
def test_words_beside_the_settings_are_passed_over():
    r = _runner()
    assert r.settings("Cut the silence from the talk.\nmargin: 0.3sec\n\n## What step draft "
                      "handed on\n\nIts note: the talk is 4 minutes long\n\nSummary: cut it "
                      "tight\n- video (video), kept by Haskap\n") == [("--margin", "0.3sec")]


def test_it_edits_exactly_one_video(tmp_path):
    r = _runner()
    ws = tmp_path / "ws"
    ws.mkdir()
    ctx = SimpleNamespace(inputs={}, workspace=ws)
    with pytest.raises(ValueError, match="none was given"):
        r.video(ctx)
    (ws / "a.mp4").write_bytes(b"x")
    assert r.video(ctx) == ws / "a.mp4"
    (ws / "b.mov").write_bytes(b"x")
    with pytest.raises(ValueError, match="2 were given"):
        r.video(ctx)
    one = tmp_path / "given.webm"
    one.write_bytes(b"x")
    assert r.video(SimpleNamespace(inputs={"media": one}, workspace=ws)) == one


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return install.installed(_entry()) is not None and _bwrap_works()


class _Checker:
    async def check(self, action, **kw):
        raise AssertionError("auto-editor runs no command to check")


# The real broker and jail: its own example clip, given as the media input, edited with a
# setting from the task; the edited video is an MP4, shorter than the clip.
@pytest.mark.skipif(not _ready(), reason="auto-editor or bubblewrap is missing")
def test_the_jail_cuts_the_silence_out_of_its_example_clip(tmp_path):
    from harness.entries import kinds as artifacts
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    clip = tmp_path / "talk.mp4"
    shutil.copyfile(_entry().source_dir / "example.mp4", clip)
    task = tmp_path / "task.md"
    task.write_text("margin: 0.1sec\n", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    ptmp = Path(tempfile.mkdtemp(prefix="hxa-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "auto-editor", "cut-silence", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=0, provider="", workspace=ws, outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs={"task": task, "media": clip},
            connection="api_key", model="", checker=_Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    edited = tmp_path / "out" / "edited.mp4"
    assert artifacts.check_file("video", edited) == ""
    assert 0 < edited.stat().st_size < clip.stat().st_size
    assert_source(_entry())



# Its timeline export for an editor, from an export: line, with an option of its own.
@pytest.mark.skipif(not _ready(), reason="auto-editor or bubblewrap is missing")
def test_the_jail_exports_a_premiere_timeline_of_its_example_clip(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    clip = tmp_path / "talk.mp4"
    shutil.copyfile(_entry().source_dir / "example.mp4", clip)
    task = tmp_path / "task.md"
    task.write_text("export: premiere\nauto-editor: --margin 0.2sec\n", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    ptmp = Path(tempfile.mkdtemp(prefix="hxa-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "auto-editor", "cut-silence", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=0, provider="", workspace=ws, outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs={"task": task, "media": clip},
            connection="api_key", model="", checker=_Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    xml = (tmp_path / "out" / "edited.xml").read_text(encoding="utf-8")
    assert "<xmeml" in xml
    # An export it does not have is refused.
    with pytest.raises(ValueError, match="exports"):
        _runner_prepare_export(tmp_path)


def _runner_prepare_export(tmp_path):
    from harness.entries.contract import RunContext

    e = _entry()
    clip = tmp_path / "x.mp4"
    clip.write_bytes(b"")
    task = tmp_path / "t2.md"
    task.write_text("export: avid\n", encoding="utf-8")
    ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[0], install_dir=tmp_path,
                     workspace=tmp_path, outputs_dir=tmp_path / "o", scratch=tmp_path / "s",
                     inputs={"task": task, "media": clip}, connection="api_key", model="",
                     proxy_port=0, proxy_token="")
    from unittest import mock

    from adapters._shared import scanner

    with mock.patch.object(scanner, "program", lambda c: "/x/auto-editor"):
        _runner().RUNNER.prepare(ctx)


def _prepare(r, tmp_path, task_text, media_name="in.mp4"):
    from unittest import mock

    from adapters._shared import scanner
    from harness.entries.contract import RunContext

    e = _entry()
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / media_name).write_bytes(b"x")
    task = tmp_path / "t.md"
    task.write_text(task_text)
    ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[0], install_dir=tmp_path,
                     workspace=ws, outputs_dir=tmp_path / "o", scratch=tmp_path / "s",
                     inputs={"task": task}, connection="api_key", model="", proxy_port=0,
                     proxy_token="")
    with mock.patch.object(scanner, "program", lambda c: "/x/auto-editor"):
        return r.RUNNER.prepare(ctx)


# The output container and type are the task's to choose (output:), written as edited.<ext>; a
# container it does not write is refused.
def test_the_output_container_comes_from_the_task(tmp_path):
    r = _runner()
    for ext in ("mkv", "mov", "webm", "gif", "mp3", "wav"):
        plan = _prepare(r, tmp_path / ext, f"output: {ext}\n")
        argv = list(said.command(plan.argv))
        assert Path(argv[argv.index("-o") + 1]).name == f"edited.{ext}", (ext, argv)
    # A bare video input with no output: line still writes edited.mp4, as before.
    plan = _prepare(r, tmp_path / "default", "margin: 0.1s\n")
    argv = list(said.command(plan.argv))
    assert Path(argv[argv.index("-o") + 1]).name == "edited.mp4"
    with pytest.raises(ValueError, match="names a container"):
        _prepare(r, tmp_path / "bad", "output: xyz\n")


# An exported timeline is taken as the input (auto-editor re-renders it): found in the working
# copy by its own extension, or named outright (then any, including the generic .json).
def test_a_timeline_can_be_the_input(tmp_path):
    r = _runner()
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "edit.v3").write_text("{}")
    assert r.media(SimpleNamespace(inputs={}, workspace=ws)) == [ws / "edit.v3"]
    assert r.video(SimpleNamespace(inputs={}, workspace=ws)) == ws / "edit.v3"
    # A real video beside a timeline is preferred (the timeline is only a fallback).
    (ws / "clip.mp4").write_bytes(b"x")
    assert r.media(SimpleNamespace(inputs={}, workspace=ws)) == [ws / "clip.mp4"]
    # Named outright, a generic .json timeline is accepted (not found by scanning a folder).
    j = tmp_path / "edit.json"
    j.write_text("{}")
    assert r.media(SimpleNamespace(inputs={"media": j}, workspace=ws)) == [j]
    only_json = tmp_path / "jsons"
    only_json.mkdir()
    (only_json / "notes.json").write_text("{}")
    with pytest.raises(ValueError, match="none was given"):
        r.media(SimpleNamespace(inputs={"media": only_json}, workspace=ws))


# Several media given: joined into one edit, as its own command line joins the files it is
# given.
def test_several_media_are_joined_into_one_edit(tmp_path):
    r = _runner()
    ws = tmp_path / "ws"
    ws.mkdir()
    for n in ("a.mp4", "b.mov"):
        (ws / n).write_bytes(b"x")
    assert r.media(SimpleNamespace(inputs={}, workspace=ws)) == [ws / "a.mp4", ws / "b.mov"]


# Its own commands (inspect: info, levels...) on its example clip, in its jail.
@pytest.mark.skipif(not _ready(), reason="auto-editor or bubblewrap is missing")
def test_the_jail_runs_its_info_and_levels_commands(tmp_path):
    import json

    from harness.entries import run as entry_run
    from harness.runtime import proxy, risk_checker

    class Allow:
        async def check(self, action, **kw):
            return risk_checker.Decision(True, "fine")

    clip = tmp_path / "talk.mp4"
    shutil.copyfile(_entry().source_dir / "example.mp4", clip)
    ws = tmp_path / "ws"
    ws.mkdir()
    for command, name in (("info", "info.json"), ("levels", "levels.txt")):
        task = tmp_path / f"{command}.md"
        task.write_text(f"command: {command}\n", encoding="utf-8")
        out = tmp_path / f"out-{command}"
        ptmp = Path(tempfile.mkdtemp(prefix="hxa-", dir="/tmp"))
        b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                          writable=[tmp_path]).start()
        try:
            outcome = entry_run.run_entry(
                "auto-editor", "inspect", proxy_state=proxy.ProxyState({}, generations={}),
                proxy_port=0, provider="", workspace=ws, outputs_dir=out,
                scratch=tmp_path / f"scratch-{command}", inputs={"task": task, "media": clip},
                connection="api_key", model="", checker=Allow(),
                broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
        finally:
            b.stop()
            shutil.rmtree(ptmp, ignore_errors=True)
        assert outcome.status == "completed", outcome
        text = (out / name).read_text(encoding="utf-8")
        if command == "info":
            (about,) = json.loads(text).values()
            assert about["video"][0]["codec"] == "h264"
        else:
            assert "@start" in text


# Its whisper on a model fetched once into Haskap's data store (optional data), each file it is
# given transcribed in turn into transcript-<n>.<format>.
def test_its_transcribe_runs_its_whisper_on_the_fetched_model(tmp_path, monkeypatch):
    from harness.entries import install as entry_install
    from harness.entries.contract import RunContext

    e = _entry()
    models = tmp_path / "models"
    models.mkdir()
    (models / "ggml-small.bin").write_bytes(b"x")
    monkeypatch.setattr(entry_install, "optional_ready",
                        lambda entry, name: models if name == "whisper-small" else None)
    from adapters._shared import scanner

    monkeypatch.setattr(scanner, "program", lambda ctx: tmp_path / "inst" / "auto-editor")
    ws = tmp_path / "ws"
    ws.mkdir()
    for n in ("a.mp4", "b.mp4"):
        (ws / n).write_bytes(b"x")
    task = tmp_path / "task.md"
    task.write_text("model: small\nformat: json\nwhisper: --prompt 'Haskap, Lonicera'\n", encoding="utf-8")
    point = next(p for p in e.manifest.entry_points if p.id == "transcribe")
    plan = _runner().RUNNER.prepare(RunContext(
        entry=e, entry_point=point, install_dir=tmp_path / "inst", workspace=ws,
        outputs_dir=tmp_path / "out", scratch=tmp_path / "s", inputs={"task": task},
        connection="api_key", model="", proxy_port=0, proxy_token=""))
    script = said.command(plan.argv)[2]
    assert script.count(" whisper ") == 2 and str(models / "ggml-small.bin") in script
    assert "transcript-1.json" in script and "transcript-2.json" in script
    assert "'Haskap, Lonicera'" in script and models in plan.ro
    task.write_text("model: huge\n", encoding="utf-8")
    with pytest.raises(ValueError, match="model:"):
        _runner().RUNNER.prepare(RunContext(
            entry=e, entry_point=point, install_dir=tmp_path / "inst", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "s", inputs={"task": task},
            connection="api_key", model="", proxy_port=0, proxy_token=""))
