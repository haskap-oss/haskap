# tests/entries/test_own_points.py
# Purpose: A skill pack's own entry points (EntryPoint.controls): its project's own page or terminal,
#   started with no host agent and no model. The manifest's rules for them, that neither a host nor a
#   connection is asked for, that a start waits for no model, the broker's exec check by the entry
#   point's own controls; and what each project's page opens, from the task's lines and the working
#   copy's files, with the options Haskap sets refused.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import importlib
import types

import pytest
import yaml

from harness.entries import injection, manifest, registry, support
from harness.host import estimate

# Each skill pack's own entry point.
OWN = {"marp": "server", "slidev": "live", "strudel": "play", "motion-canvas": "editor",
       "hyperframes": "studio", "vhs": "record", "pm-claude-skills": "library",
       "playwright-test": "ui"}


# Returns: The manifest of entry ``entry_id`` as its file has it, to be changed and read again.
def _data(entry_id: str) -> dict:
    folder = registry.get(entry_id).adapter_dir
    return yaml.safe_load((folder / "manifest.yaml").read_text(encoding="utf-8"))


# Returns: The own entry point in ``data``.
def _own(data: dict) -> dict:
    return next(p for p in data["entry_points"] if p["id"] == OWN[data["id"]])


# Each says its own controls, calls no model and asks for no connection of its hosts.
@pytest.mark.parametrize("entry_id", sorted(OWN))
def test_a_packs_own_point_needs_no_host_and_no_model(entry_id):
    m = registry.get(entry_id).manifest
    point = next(p for p in m.entry_points if p.id == OWN[entry_id])
    assert manifest.own_point(m, point) and manifest.own_point(m, point.id)
    assert not manifest.calls_model(m, point.id) and not manifest.on_host(m, point)
    assert manifest.controls_of(m, point) == point.controls
    assert manifest.controls_of(m, m.entry_points[0]) == m.controls
    # Its other entry points still run on a host and call the run's model.
    other = next(p for p in m.entry_points if p.uses)
    assert not manifest.own_point(m, other) and manifest.calls_model(m, other.id)
    assert not support.refusal(m, "api_key", "local", point.id)
    # It can be held, but takes no note: there is no model request to put one in.
    how = {i: next(p["how"] for p in injection.points(m, i) if p["id"] == "running")
           for i in (point.id, other.id)}
    assert "takes no note" in how[point.id] and "takes no note" not in how[other.id]
    assert estimate.step(entry_id, point.id, "", [])["calls_model"] is False


# A pack's own entry point that says no controls, or may call a model, is refused; so is a pack with
# no entry point on a host, and controls on an entry point that uses a host's.
def test_the_manifests_rules_for_them():
    read = manifest.EntryManifest.model_validate
    read(_data("marp"))
    for change, words in (
            (lambda d: _own(d).pop("controls"), "says its controls"),
            (lambda d: _own(d).pop("model"), "calls no model"),
            (lambda d: d["entry_points"][0].update(controls=_own(d)["controls"]), "calls no model"),
            (lambda d: _own(d)["controls"].pop("risky_commands"), "control")):
        data = _data("marp")
        change(data)
        with pytest.raises(ValueError, match=words):
            read(data)


# The broker checks what the own entry point starts as its own controls say, for that one alone.
def test_the_broker_checks_execs_as_the_point_says():
    from harness.entries.broker import Broker

    way = {"risky_commands": "execve-audit"}
    m = types.SimpleNamespace(controls={"risky_commands": "hooks"}, entry_points=[
        types.SimpleNamespace(id="own", controls=way), types.SimpleNamespace(id="a", controls={})])
    got = types.SimpleNamespace(entry=types.SimpleNamespace(manifest=m), risk="there")
    it = types.SimpleNamespace(base=None)
    for asked, want in ({"own_point": "own"}, True), ({"own_point": "a"}, False), ({}, False):
        assert Broker._guard_wanted(it, got, asked)[0] is want


# Returns: The runner module of entry ``entry_id``.
def _runner(entry_id: str):
    return importlib.import_module(f"adapters.{entry_id.replace('-', '_')}_adapter.runner")


# What each opens: what the task names, else the only one there; several are asked about, and
# nothing outside the working copy is opened.
def test_what_each_page_opens(tmp_path):
    deck, pattern = _runner("slidev").deck, _runner("strudel").pattern
    motion, video = _runner("motion-canvas").project, _runner("hyperframes").project
    watched, tape = _runner("d2").watched, _runner("vhs").tape
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "out.md").write_text("x", encoding="utf-8")
    assert deck(ws, "") == "slides.md" and motion(ws, "") == ("motion", ["./src/project.ts"])
    assert video(ws, "") == "" and pattern(ws, "") == "pattern.js" and watched(ws, "") == "diagram.d2"
    assert tape(ws, "") == ws / "recording.tape"
    (ws / "recording.tape").write_text("x", encoding="utf-8")
    assert tape(ws, "") == ws / "recording-2.tape"
    for name in ("a.md", "b.md", "README.md", "b.d2"):
        (ws / name).write_text("x", encoding="utf-8")
    for d in ("one", "two"):
        (ws / d / "src").mkdir(parents=True)
        (ws / d / "src" / "project.ts").write_text("x", encoding="utf-8")
        (ws / d / "index.html").write_text('<div data-composition-id="x">', encoding="utf-8")
    assert deck(ws, "Rehearse.\ndeck: b.md") == "b.md"
    assert watched(ws, "file: b.d2") == "b.d2"
    assert motion(ws, "project: two/src/project.ts") == ("two", ["./src/project.ts"])
    assert video(ws, "project: one") == "one"
    for ask in (lambda: deck(ws, ""), lambda: watched(ws, ""), lambda: motion(ws, ""),
                lambda: video(ws, "")):
        with pytest.raises(ValueError, match="name"):
            ask()
    for ask in (lambda: deck(ws, "deck: ../out.md"), lambda: watched(ws, "file: ../x.d2"),
                lambda: pattern(ws, "pattern: ../out.md"), lambda: motion(ws, "project: ../*"),
                lambda: video(ws, "project: .."), lambda: tape(ws, "../x.tape"),
                lambda: tape(ws, "recording.tape")):
        with pytest.raises(ValueError, match="there is no|there is a tape|not "):
            ask()


# What would put the page elsewhere, or on the internet, is refused with the reason.
@pytest.mark.parametrize("entry_id, line", [
    ("slidev", "slidev: --tunnel"), ("slidev", "slidev: --bind 0.0.0.0"), ("slidev", "slidev: -p 80"),
    ("marp", "marp: --server"), ("hyperframes", "hyperframes: --port 80"), ("d2", "d2: --host x")])
def test_what_haskap_sets_is_refused(tmp_path, entry_id, line):
    from adapters._shared import scanner

    task = tmp_path / "task.md"
    task.write_text(line, encoding="utf-8")
    ctx = types.SimpleNamespace(inputs={"task": task})
    with pytest.raises(ValueError, match="Haskap sets"):
        scanner.task_options(ctx, entry_id, _runner(entry_id).REFUSED)
