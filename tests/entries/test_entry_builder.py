# tests/entries/test_entry_builder.py
# Purpose: Checks a catalog entry as a run's builder: a build that names an entry has
#   SdkAgents set ENTRY_BUILD around the build stage (and only around it); build_turn runs
#   the entry in the builder's worktree with the builder's brief and model, turns how it
#   ended into the builder's answer, refuses when the entry could not start, and on a
#   cancelled build stops the entry before the cancellation goes on.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from harness.entries import builder as entry_builder
from harness.entries import step as entry_step


def _ticket():
    return SimpleNamespace(id="T-1", problem="Fix the bug.")


def _audit(tmp_path):
    return SimpleNamespace(dir=tmp_path, record=lambda e: None)


def test_a_completed_entry_is_an_implemented_build(tmp_path, monkeypatch):
    seen = {}

    def run_in(**kw):
        seen.update(kw)
        return {"status": "completed", "detail": "", "outputs": [], "problems": []}

    monkeypatch.setattr(entry_step, "run_in", run_in)
    out = asyncio.run(entry_builder.build_turn(
        entry_builder.EntryBuild("mini-swe-agent", "solve"), ticket=_ticket(),
        message="Fix it.", workspace=tmp_path / "wt", model="openai/gpt-x", round_no=2,
        builder_id="builder-a", run_dir=tmp_path, audit=_audit(tmp_path), config=None))
    assert out.implemented is True
    assert seen["workspace"] == tmp_path / "wt" and seen["task_text"] == "Fix it."
    assert seen["route"] == "openai" and seen["model"] == "openai/gpt-x"
    assert seen["state"] == "build:builder-a:r2"
    assert seen["folder"] == tmp_path / "loop" / "entries" / "builder-a-r2"


def test_a_failed_entry_is_a_build_not_implemented(tmp_path, monkeypatch):
    monkeypatch.setattr(entry_step, "run_in", lambda **kw: {
        "status": "failed", "detail": "exit 1", "outputs": [], "problems": []})
    out = asyncio.run(entry_builder.build_turn(
        entry_builder.EntryBuild("e", "p"), ticket=_ticket(), message="m",
        workspace=tmp_path, model="openai/gpt-x", round_no=1, builder_id="b",
        run_dir=tmp_path, audit=_audit(tmp_path), config=None))
    assert out.implemented is False and "exit 1" in out.what_changed


def test_an_entry_that_could_not_start_fails_the_build(tmp_path, monkeypatch):
    monkeypatch.setattr(entry_step, "run_in", lambda **kw: {
        "status": "failed", "detail": "the entry broker is not running for this run",
        "outputs": [], "problems": [], "blocker": "tool_defect"})
    with pytest.raises(entry_builder.EntryBuildFailed, match="broker"):
        asyncio.run(entry_builder.build_turn(
            entry_builder.EntryBuild("e", "p"), ticket=_ticket(), message="m",
            workspace=tmp_path, model="openai/gpt-x", round_no=1, builder_id="b",
            run_dir=tmp_path, audit=_audit(tmp_path), config=None))


def test_a_cancelled_build_stops_the_entry_first(tmp_path, monkeypatch):
    stopped = threading.Event()

    def run_in(**kw):
        controls = kw["controls"]
        while not controls.stop.is_set():
            time.sleep(0.02)
        stopped.set()
        return {"status": "stopped", "detail": "", "outputs": [], "problems": []}

    monkeypatch.setattr(entry_step, "run_in", run_in)

    async def main():
        task = asyncio.ensure_future(entry_builder.build_turn(
            entry_builder.EntryBuild("e", "p"), ticket=_ticket(), message="m",
            workspace=tmp_path, model="openai/gpt-x", round_no=1, builder_id="b",
            run_dir=tmp_path, audit=_audit(tmp_path), config=None))
        await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert stopped.is_set()


def test_sdk_agents_set_the_entry_only_around_the_build(monkeypatch):
    from harness.loop import calls

    seen = []

    class Stages:
        async def build(self, *a, **k):
            seen.append(entry_builder.ENTRY_BUILD.get())
            raise RuntimeError("stop here")

    agents = calls.SdkAgents.__new__(calls.SdkAgents)
    agents.config = SimpleNamespace(builders=[object()])
    agents.stages = Stages()
    agents.ticket = SimpleNamespace(id="T-1")
    req = calls.BuildRequest(agent="builder-a", builder_index=0, base_ref="", findings="",
                             brief="b", state="s", iteration=1, entry="mini-swe-agent",
                             entry_point="solve")
    out = asyncio.run(calls.SdkAgents.build(agents, req))
    assert seen == [entry_builder.EntryBuild("mini-swe-agent", "solve")]
    assert entry_builder.ENTRY_BUILD.get() is None
    assert "stop here" in out.error

