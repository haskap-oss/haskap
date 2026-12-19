# tests/host/test_host_machines.py
# Purpose: Checks choosing a machine for a host run's entry steps from the CLI and from
#   the host workflow: `harness host run --machine` and a node's own "machine" ("local" for this
#   computer) reach exactly their steps; a machine that is not saved, or cannot take entries
#   now, is refused before anything starts; `harness host resume --machine` moves the steps
#   still to run (kept with when), and `harness host machines` lists what can be chosen. A
#   node's machine left out leaves an existing workflow's hash as it was.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

from harness.cli import main
from harness.entries import run as entry_run
from harness.host import cli, graph
from harness.host import workflow as hw
from tests.host import host_world
from tests.host.host_world import MODEL, World, act
from tests.host.test_host_second_connection import _reviewers_entry

READY = {"state": "ready", "remote": "m-x", "port": 40001,
         "ssh": {"user": "ray", "host": "lab.example.org", "port": 22}}
HOSTS = [{"id": "m1", "label": "Lab box", **READY}, {"id": "m2", "label": "GPU box", **READY},
         {"id": "m3", "label": "Untested", **READY, "state": "unchecked"}]
WORKFLOW = {"format": hw.FORMAT, "name": "Research, decide, review", "start": "research",
            "nodes": [{"id": "research", "type": "entry", "entry": "researcher",
                       "entry_point": "report", "task": "Find out how it greets."},
                      {"id": "ok", "type": "person", "of": ["research"]},
                      {"id": "review", "type": "entry", "entry": "reviewers",
                       "entry_point": "review", "task": "Review it."}],
            "edges": [{"from": "research", "to": "ok"},
                      {"from": "ok", "to": "review", "when": ["accept"]},
                      {"from": "review", "to": "end"}]}


# Returns: (the World with machines HOSTS, the machine each entry step was given, in
#   order: [(entry, machine or "")]). The steps themselves run here (the stand-in entries).
def _world(tmp_path, monkeypatch):
    from harness.machines import incus
    from harness.machines import registry as machines

    w = World(tmp_path, monkeypatch)
    monkeypatch.setitem(host_world.CATALOG, "reviewers", _reviewers_entry())
    w.script = {"researcher": lambda n: act(outputs={"report": ("report", "report.md", "# R\n")}),
                "reviewers": lambda n: act(outputs={"report": ("report", "report.md", "# V\n")})}
    monkeypatch.setattr(machines, "load", lambda: [dict(h) for h in HOSTS])
    monkeypatch.setattr(incus, "local_socket", lambda: None)
    seen: list[tuple[str, str]] = []
    inner = entry_run.run_entry

    def spy(entry_id, entry_point_id, **kw):
        seen.append((entry_id, str(kw.pop("machine", "") or "")))
        return inner(entry_id, entry_point_id, **kw)

    monkeypatch.setattr(entry_run, "run_entry", spy)
    return w, seen


def test_a_machine_is_checked_before_anything_starts(tmp_path, monkeypatch, capsys):
    _w, seen = _world(tmp_path, monkeypatch)
    assert [m["ready"] for m in cli.machines()] == [True, True, False]
    assert cli.machine_refusal("Lab box") == "" and cli.machine_refusal("m2") == ""
    assert "no machine is named" in cli.machine_refusal("nosuch")
    assert "last check" in cli.machine_refusal("m3")
    wf = tmp_path / "wf.json"
    wf.write_text(json.dumps(WORKFLOW), encoding="utf-8")
    root = tmp_path / "host-runs"
    for machine in ("nosuch", "m3"):
        rc = main(["host", "run", str(wf), "--model", MODEL, "--machine", machine,
                   "--runs-root", str(root), "--run-id", "no-" + machine])
        assert rc == 2 and "cannot take it now" in capsys.readouterr().err
        assert not (root / ("no-" + machine)).exists()
    # A node's own machine is checked the same way.
    bad = {**WORKFLOW, "nodes": [{**WORKFLOW["nodes"][0], "machine": "nosuch"},
                                 *WORKFLOW["nodes"][1:]]}
    wf.write_text(json.dumps(bad), encoding="utf-8")
    rc = main(["host", "run", str(wf), "--model", MODEL, "--runs-root", str(root),
               "--run-id", "no-node"])
    assert rc == 2 and "nosuch" in capsys.readouterr().err and seen == []
    assert main(["host", "machines"]) == 0
    listed = json.loads(capsys.readouterr().out)["machines"]
    assert [(m["id"], m["ready"]) for m in listed] == [("m1", True), ("m2", True), ("m3", False)]


def test_the_run_and_its_nodes_choose_and_resume_moves_what_is_left(tmp_path, monkeypatch,
                                                                     capsys):
    _w, seen = _world(tmp_path, monkeypatch)
    wf = tmp_path / "wf.json"
    wf.write_text(json.dumps({**WORKFLOW, "nodes": [
        {**WORKFLOW["nodes"][0], "machine": "local"}, *WORKFLOW["nodes"][1:]]}), encoding="utf-8")
    root = tmp_path / "host-runs"
    rc = main(["host", "run", str(wf), "--model", MODEL, "--machine", "m1",
               "--runs-root", str(root), "--run-id", "moved"])
    capsys.readouterr()
    assert rc == 0 and seen == [("researcher", "")]          # its own: this computer
    settings = json.loads((root / "moved" / "host" / "run.json").read_text(encoding="utf-8"))
    assert settings["machine"] == "m1"
    # Resumed on another machine: the step still to run goes there; the history is kept.
    rc = main(["host", "resume", "moved", "--decision", "approve", "--machine", "m2",
               "--runs-root", str(root)])
    capsys.readouterr()
    assert rc == 0 and seen == [("researcher", ""), ("reviewers", "m2")]
    settings = json.loads((root / "moved" / "host" / "run.json").read_text(encoding="utf-8"))
    assert settings["machine"] == "m2" and [m["machine"] for m in settings["machines"]] == ["m2"]
    # A machine that cannot take entries now is refused, and nothing is changed.
    rc = main(["host", "resume", "moved", "--machine", "m3", "--runs-root", str(root)])
    assert rc == 2 and "last check" in capsys.readouterr().err
    assert json.loads((root / "moved" / "host" / "run.json").read_text(encoding="utf-8"))["machine"] == "m2"


def test_a_nodes_machine_left_out_keeps_the_workflows_hash():
    wf = hw.parse(WORKFLOW)
    assert all(getattr(n, "machine", None) is None for n in wf.nodes)
    assert "machine" not in json.dumps(wf.dump())
    run = graph.HostRun.__new__(graph.HostRun)
    object.__setattr__(run, "machine", "m1")
    on = hw.parse({**WORKFLOW, "nodes": [{**WORKFLOW["nodes"][0], "machine": "m2"},
                                         {**WORKFLOW["nodes"][2], "machine": "local"},
                                         WORKFLOW["nodes"][1]]})
    assert [graph.machine_of(run, n) for n in on.nodes[:2]] == ["m2", ""]
    assert graph.machine_of(run, wf.nodes[0]) == "m1"
