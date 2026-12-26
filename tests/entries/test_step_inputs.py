# tests/entries/test_step_inputs.py
# Purpose: Checks how a workflow step passes an earlier step's files to a catalog entry:
#   run_in gives an entry point named input folders (``inputs``, with ``documents`` kept as
#   the same as inputs["documents"]) and refuses a name the entry point does not declare or
#   a folder that is missing before anything is admitted or started; its record names its
#   outputs folder.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing is started: run_entry is replaced by a stand-in that records what it
# was given.

from __future__ import annotations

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
        out.write_text("{}", encoding="utf-8")
        return Outcome(status="completed")

    monkeypatch.setattr(entry_run, "run_entry", run_entry)
    monkeypatch.setattr(entry_step, "_risk_checker", lambda run_dir, *_: object())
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


# The command that tests an attempt is an input a step can be given; its task and its target are not.
def test_a_test_command_is_an_input_a_step_can_be_given(tmp_path):
    from harness.entries import step

    command = tmp_path / "tests"
    command.write_text("pytest -q\n", encoding="utf-8")
    for entry, point in (("bernstein", "compete"), ("gascity", "collaborate")):
        assert step._inputs_problem(entry, point, {"tests": command}) == ""
        assert "takes no input 'task'" in step._inputs_problem(entry, point, {"task": command})
