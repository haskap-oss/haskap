# tests/custom_entries/test_odd_file_names.py
# Purpose: A step that writes a file whose name is no text (bytes that are not UTF-8, which Linux allows) does its work
#   like any other: a whole run of an entry in its sandbox, whose record gives the name back as it is.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import sys
from types import SimpleNamespace

import pytest

from harness.cli import main
from harness.crews import crew, wire
from harness.entries import step
from harness.host import go_back, refusals
from harness.record.jsonl import read_jsonl
from harness.ui import host_runs
from tests.support import custom_entries_world as world

NAME = b"caf\xe9 \xff.txt"
TOOL = """import os, sys, time
with open(os.fsencode(sys.argv[1]) + b"/" + bytes.fromhex(sys.argv[2]), "w") as f:
    f.write("one\\ntwo\\n")
open(sys.argv[3] + "/out.txt", "w").write("done")
open(os.fsencode(sys.argv[3]) + b"/\\xff.odd", "w").write("done")
"""


@world.needs_sandbox
@pytest.mark.skipif(sys.platform != "linux", reason="other systems have no such names")
def test_a_step_may_write_a_file_whose_name_is_no_text(home, monkeypatch, capfd):
    outputs = [{"name": "said", "kind": "document", "glob": "out.txt"}, {"name": "change", "kind": "files"},
               {"name": "odd", "kind": "document", "glob": "*.odd"}]
    point = {"id": "go", "summary": "Writes.", "argv": ["go"], "outputs": outputs, "timeout_s": 120,
             "inputs": [{"name": "task", "kind": "task", "required": False}]}
    world.write("odd-names", {"entry_points": [point], "sandbox": {"workspace": "rw"}}, files={"tool/go.py": TOOL},
                argv=f"['python', ctx.entry.source_dir / 'go.py', ctx.workspace, '{NAME.hex()}', ctx.outputs_dir]")
    world.usable("odd-names")
    world.installed("custom-odd-names", monkeypatch)
    repo = home / "project"
    repo.mkdir()
    (repo / "a.md").write_text("one\n", encoding="utf-8")
    step = {"type": "entry", "entry": "custom-odd-names", "entry_point": "go", "task": "Go.", "workspace": "shared"}
    wf = {"format": "haskap-host/1", "name": "t", "start": "a", "nodes": [{"id": "a", **step}, {"id": "b", **step}],
          "edges": [{"from": "a", "to": "b"}, {"from": "b", "to": "end"}]}
    code, run = world.host_run(home / "host", wf, repo)
    rows = read_jsonl(run / "audit.jsonl")
    assert code == 0, [r for r in rows if r["event"] in ("adapter_finished", "host_step")]
    written = [r["path"] for r in rows if r["event"] == "adapter_signal" and r["signal"] == "file"]
    assert any(os.fsencode(p).endswith(NAME) for p in written), written
    (done,) = [r["outputs"] for r in rows if r["event"] == "host_step" and r["node"] == "a"]
    assert [os.fsencode(o["path"])[-5:] for o in done if o["path"].endswith(".odd")] == [b"\xff.odd"]
    # The run's page and lists, which go to a browser as JSON text, name it too.
    state = SimpleNamespace(host_runs_root=run.parent, root=home)
    for status, view in (host_runs.view(state, run.name), host_runs.deliverables(state, run.name)):
        assert status == 200 and json.loads(json.dumps(view, default=str).encode())
    assert [r["run_id"] for r in host_runs.listing(state)["runs"]] == [run.name]
    # And it can be gone back in: its records are copied with the name as it is, and a folder of such a name left out.
    put_back = go_back._Copy._workspaces
    monkeypatch.setattr(go_back._Copy, "_workspaces", lambda self: [*put_back(self), os.fsdecode(NAME)])
    assert main(["host", "back", run.name, "--runs-root", str(run.parent), "--step", "b", "--run-id",
                 "host-20260101-000001-abcdef"]) == 0, capfd.readouterr()
    rows = read_jsonl(run.parent / "host-20260101-000001-abcdef" / "audit.jsonl")
    assert [r["left_out"] for r in rows if r["event"] == "host_went_back"] == [[os.fsdecode(NAME)]]
    again = [r["path"] for r in rows if r["event"] == "adapter_signal" and r["signal"] == "file"]
    assert any(os.fsencode(p).endswith(NAME) for p in again), again


# What an agent said of such a file: in the task a step hands on, in a message to a teammate's Haskap, in the refusals
# kept of a run.
def test_what_is_said_of_such_a_file_is_kept(tmp_path):
    said = f"I made {os.fsdecode(NAME)}"
    assert wire.parse(wire.frame({"t": "step.offer", "task": said})[4:])["task"] == said
    assert crew.size_of({"task": said}) > len(said)
    refusals.record(tmp_path, {"step": "a", "reason": said})
    assert refusals.of_run(tmp_path)[0]["reason"] == said
    step.run_in(run_dir=tmp_path, folder=tmp_path / "s", entry="claude-code", entry_point="change",
                workspace=tmp_path, task_text=said, route="", model="", config=None, ticket_id="t", state="s",
                record=lambda *_a, **_kw: None)
    assert (tmp_path / "s" / "inputs" / "task.md").read_text(encoding="utf-8") == "I made caf\\udce9 \\udcff.txt"
