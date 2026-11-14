# tests/entries/test_workflow_entry_steps.py
# Purpose: Checks catalog entries in a person's workflow: a step names an entry and entry
#   point; its mode follows what the entry point makes (a code change: a writing step, the
#   entry making the builder's turn; anything else: an adapter state in a folder of its
#   own); an unknown entry, a missing entry point and an entry asked to review are refused.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.entries import registry
from harness.workflow import composed
from harness.workflow import custom_workflows as cw


def _point(pid, kinds):
    return SimpleNamespace(id=pid, outputs=[SimpleNamespace(kind=k) for k in kinds])


@pytest.fixture
def catalog(monkeypatch):
    entry = SimpleNamespace(manifest=SimpleNamespace(
        name="Mini agent", entry_points=[_point("solve", ["files", "data"]),
                                         _point("explain", ["report"])]))
    monkeypatch.setattr(registry, "get", lambda i, base=None: entry if i == "mini" else None)


def _step(**kw):
    return cw.AgentStepIn(type="agent", id=kw.pop("id", "s1"), agent="builder", **kw)


def test_entry_mode_follows_what_the_entry_point_makes(catalog):
    assert cw._entry_mode(_step(entry="mini", entry_point="solve")) == "write"
    assert cw._entry_mode(_step(entry="mini", entry_point="explain")) == "read"
    assert cw._entry_mode(_step()) is None


def test_entry_problems(catalog):
    assert cw._entry_problems(0, _step(entry="mini", entry_point="solve"), "stages[0]") == []
    assert "no catalog entry" in str(cw._entry_problems(
        0, _step(entry="nope", entry_point="x"), "stages[0]")[0])
    assert "no entry point" in str(cw._entry_problems(
        0, _step(entry="mini", entry_point="x"), "stages[0]")[0])
    assert "review" in str(cw._entry_problems(
        0, _step(entry="mini", entry_point="solve", do="review"), "stages[0]")[0])


def test_the_compiler_makes_a_writing_entry_build_and_a_reading_entry_an_adapter():
    write = composed._state({"id": "s1", "mode": "write", "entry": "mini",
                             "entry_point": "solve"})
    assert write["action"] == "build" and write["entry"] == "mini"
    assert write["entry_point"] == "solve"
    read = composed._state({"id": "s2", "mode": "read", "entry": "mini",
                            "entry_point": "explain"})
    assert read["action"] == "adapter" and read["entry_point"] == "explain"
    plain = composed._state({"id": "s3", "mode": "write"})
    assert "entry" not in plain


def test_a_machine_with_entry_steps_validates():
    from harness.loop import spec as loopspec

    m = composed.machine([
        {"id": "s1", "mode": "write", "entry": "mini", "entry_point": "solve",
         "outputs": [{"kind": "files"}]},
        {"id": "s2", "mode": "read", "entry": "mini", "entry_point": "explain",
         "outputs": [{"kind": "report"}]}])
    loopspec.LoopSpec.model_validate(m)
