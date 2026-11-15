# tests/entries/test_step_inputs.py
# Purpose: Checks how a workflow step passes an earlier step's files to a catalog entry:
#   run_in gives an entry point named input folders (``inputs``, with ``documents`` kept as
#   the same as inputs["documents"]) and refuses a name the entry point does not declare or
#   a folder that is missing before anything is admitted or started; its record names its
#   outputs folder; run_state gives each input its step declares from an earlier entry step
#   that step's outputs folder, under the entry point's input that takes it (input_name).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing is started: run_entry (or run_in) is replaced by a stand-in that records what it
# was given.

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import broker, registry
from harness.entries import run as entry_run
from harness.entries import step as entry_step
from harness.entries.contract import Outcome
from harness.runtime import proxy as proxy_mod


def _point(entry: str, point: str):
    m = registry.get(entry).manifest
    return next(p for p in m.entry_points if p.id == point)


# Runs run_in for ``entry``'s ``point`` with ``kw`` against a stand-in run_entry.
# Returns: (its record, what run_entry was given, or {} when it was not called).
def _run_in(tmp_path, monkeypatch, entry="docling", point="convert", **kw):
    seen: dict = {}

    def run_entry(*a, **given):
        seen.update(given)
        out = given["outputs_dir"] / "conversion.json"
        out.write_text("{}")
        return Outcome(status="completed")

    monkeypatch.setattr(entry_run, "run_entry", run_entry)
    monkeypatch.setattr(entry_step, "_risk_checker", lambda run_dir, config: object())
    monkeypatch.setenv(broker.SOCKET_ENV, "/tmp/x.sock")
    fake = SimpleNamespace(state=SimpleNamespace(ledger=None), base_url="http://127.0.0.1:4321")
    token = proxy_mod._PROXY.set(fake)
    try:
        rec = entry_step.run_in(
            run_dir=tmp_path, folder=tmp_path / "loop" / "entries" / "abc", entry=entry,
            entry_point=point, workspace=tmp_path, task_text="t", route="", model="",
            config=None, ticket_id="T", state="s", record=lambda e: None, **kw)
    finally:
        proxy_mod._PROXY.reset(token)
    return rec, seen


def test_named_input_folders_reach_the_entry_point(tmp_path, monkeypatch):
    docs = tmp_path / "docs"
    docs.mkdir()
    rec, seen = _run_in(tmp_path, monkeypatch, inputs={"documents": docs})
    assert rec["status"] == "completed"
    assert seen["inputs"]["documents"] == docs
    assert seen["inputs"]["task"].name == "task.md"
    # Its record names its outputs folder, relative to the run directory.
    assert rec["outputs_dir"] == "loop/entries/abc/outputs"


def test_the_documents_parameter_still_works(tmp_path, monkeypatch):
    docs = tmp_path / "docs"
    docs.mkdir()
    rec, seen = _run_in(tmp_path, monkeypatch, documents=docs)
    assert rec["status"] == "completed" and seen["inputs"]["documents"] == docs


@pytest.mark.parametrize("inputs,why", [
    ({"sources": "docs"}, "takes no input 'sources'"),
    ({"task": "docs"}, "takes no input 'task'"),
    ({"documents": "missing"}, "does not exist"),
], ids=["undeclared", "task", "missing"])
def test_an_input_it_does_not_take_is_refused_before_it_starts(tmp_path, monkeypatch,
                                                               inputs, why):
    (tmp_path / "docs").mkdir()
    rec, seen = _run_in(tmp_path, monkeypatch,
                        inputs={k: tmp_path / v for k, v in inputs.items()})
    assert rec["status"] == "failed" and rec["blocker"] == "missing_context"
    assert why in rec["detail"] and seen == {}


# ------------------------------------------------------------------ which input takes it

def test_the_input_that_takes_an_earlier_steps_folder():
    # D2 takes D2 sources as files; Docling and PDFMathTranslate take documents.
    assert entry_step.input_name(_point("d2", "render"), "diagram-source") == "sources"
    assert entry_step.input_name(_point("d2", "render"), "files") == "sources"
    assert entry_step.input_name(_point("docling", "convert"), "pdf") == "documents"
    assert entry_step.input_name(_point("pdf-math-translate", "translate"),
                                 "document", "documents") == "documents"
    with pytest.raises(ValueError, match="no input 'sources'"):
        entry_step.input_name(_point("docling", "convert"), "files", "sources")


def test_an_entry_point_with_two_folder_inputs_must_be_told_which():
    from harness.entries.manifest import EntryPoint

    point = EntryPoint.model_validate({
        "id": "p", "argv": ["x"], "outputs": [{"name": "o", "kind": "data"}],
        "inputs": [{"name": "task", "kind": "task"}, {"name": "a", "kind": "files"},
                   {"name": "b", "kind": "files"}]})
    with pytest.raises(ValueError, match="must name which one"):
        entry_step.input_name(point, "document")
    assert entry_step.input_name(point, "document", "b") == "b"


# ------------------------------------------------------------------ run_state

# A loop engine as run_state reads it: the step table of its phase, the entry runs so far.
def _engine(tmp_path, steps: dict, runs: dict):
    return SimpleNamespace(run_dir=tmp_path, repo=None, task=SimpleNamespace(problem="p"),
                           tid="T", config=None, _record=lambda e: None,
                           phase=SimpleNamespace(steps=steps), facts={"entry_runs": runs})


def _state(step: str, entry: str, point: str):
    return SimpleNamespace(step=step, agent=step, entry=entry, entry_point=point)


def test_a_step_is_given_an_earlier_entry_steps_outputs_folder(tmp_path, monkeypatch):
    from harness.decide import ticket_doc

    earlier = tmp_path / "loop" / "entries" / "first" / "outputs"
    earlier.mkdir(parents=True)
    steps = {"translate": {"inputs": [{"kind": "task", "from": "task"}]},
             "read": {"inputs": [{"kind": "pdf", "from": "translate", "required": True},
                                 {"kind": "files", "from": "write", "required": True}]}}
    runs = {"translate": {"status": "completed", "step": "translate",
                          "outputs_dir": "loop/entries/first/outputs"}}
    seen: dict = {}
    monkeypatch.setattr(ticket_doc, "render", lambda task: "the task")
    monkeypatch.setattr(entry_step, "run_in", lambda **kw: seen.update(kw) or {
        "status": "completed", "detail": "", "outputs": [], "problems": []})
    rec = entry_step.run_state(_engine(tmp_path, steps, runs), "read",
                               _state("read", "docling", "convert"), "0" * 32)
    # The PDFs come from the translation's outputs folder; the files of an agent step
    # ("write") are in the run's working copy, not a folder of their own.
    assert seen["inputs"] == {"documents": earlier.resolve()}
    assert rec["step"] == "read" and rec["status"] == "completed"


def test_a_required_input_whose_step_left_no_folder_is_refused(tmp_path, monkeypatch):
    from harness.decide import ticket_doc

    steps = {"read": {"inputs": [{"kind": "pdf", "from": "translate", "required": True}]}}
    runs = {"translate": {"status": "failed", "step": "translate",
                          "outputs_dir": "loop/entries/gone/outputs"}}
    monkeypatch.setattr(ticket_doc, "render", lambda task: "the task")
    monkeypatch.setattr(entry_step, "run_in", lambda **kw: pytest.fail("started"))
    rec = entry_step.run_state(_engine(tmp_path, steps, runs), "read",
                               _state("read", "docling", "convert"), "0" * 32)
    assert rec["status"] == "failed" and rec["blocker"] == "missing_context"
    assert "left no outputs folder" in rec["detail"]


def test_a_folder_outside_the_run_is_never_given(tmp_path, monkeypatch):
    from harness.decide import ticket_doc

    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    steps = {"read": {"inputs": [{"kind": "pdf", "from": "translate", "required": False}]}}
    runs = {"translate": {"step": "translate", "outputs_dir": f"../{outside.name}"}}
    seen: dict = {}
    monkeypatch.setattr(ticket_doc, "render", lambda task: "the task")
    monkeypatch.setattr(entry_step, "run_in", lambda **kw: seen.update(kw) or {
        "status": "completed", "detail": "", "outputs": [], "problems": []})
    entry_step.run_state(_engine(run_dir, steps, runs), "read",
                         _state("read", "docling", "convert"), "0" * 32)
    assert seen["inputs"] == {}
    assert Path(outside).is_dir()
