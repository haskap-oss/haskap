# tests/host/test_deliverables.py
# Purpose: A run's deliverables (harness.host.deliverables), from its own records: grouped by
#   the entry that made them in the workflow's order; one deliverable per declared output, a
#   set when it is many files of one output (24 sprites, one deliverable of 24 items, with its
#   progress while the step runs); each step's earlier versions kept behind the latest; whether
#   Haskap can show it or only offer it to download; the verdict of Haskap's check of it; a code
#   change as a deliverable of its own; an output still to come listed as pending.
# Used by: pytest (scripts/run_tests.py collects it). Offline: the host's stand-in entries
#   (tests/host/host_world.py), everything else real.

from __future__ import annotations

import json

from harness.host import deliverables as dv
from harness.host import graph
from harness.host import workflow as hw
from tests.host.host_world import CATALOG, REVIEWER, World, _entry, _point, act

SPRITES = {"id": "sprites", "type": "entry", "entry": "artist", "entry_point": "draw",
           "task": "Draw the sprites."}
REPORT = {"id": "research", "type": "entry", "entry": "researcher", "entry_point": "report",
          "task": "Find out."}
CHECK = {"id": "check", "type": "check", "of": ["research"]}


def _sprites(n):
    return act(outputs={f"sprite-{i}": ("image", f"sprite-{i}.png", "png") for i in range(3)})


def test_by_entry_in_workflow_order_with_sets_versions_and_verdicts(tmp_path, monkeypatch):
    monkeypatch.setitem(CATALOG, "artist", _entry(
        "artist", "own-client", _point("draw", ("sprites", "image", True, "*.png"),
                                       ("notes", "document", False, "notes.md"))))
    w = World(tmp_path, monkeypatch)
    w.script = {"researcher": lambda n: act(
        outputs={"report": ("report", "report.md", f"# Round {n + 1}\nIt prints hello.\n")}),
        "artist": _sprites}
    # The stand-in names each output by the file; a set is many files of one output.
    inner = w._run_entry

    def run_entry(entry_id, entry_point_id, **kw):
        if entry_id == "artist":
            told = kw["on_event"]

            def on_event(e):
                if e.get("event") == "adapter_finished":
                    e = {**e, "outputs": [{**o, "name": "sprites"} for o in e["outputs"]]}
                told(e)

            kw["on_event"] = on_event
        out = inner(entry_id, entry_point_id, **kw)
        if entry_id == "artist":
            from dataclasses import replace

            out = replace(out, outputs=tuple(replace(o, name="sprites") for o in out.outputs))
        return out

    from harness.entries import run as entry_run

    monkeypatch.setattr(entry_run, "run_entry", run_entry)
    data = {"format": hw.FORMAT, "name": "t", "start": "research",
            "nodes": [REPORT, CHECK, SPRITES,
                      {"id": "ask", "type": "person", "of": ["research"]}],
            "edges": [{"from": "research", "to": "check"},
                      {"from": "check", "to": "ask"},
                      {"from": "ask", "to": "research", "when": ["revise"], "max": 2},
                      {"from": "ask", "to": "sprites", "when": ["accept"]},
                      {"from": "ask", "to": "end"},
                      {"from": "sprites", "to": "end"}]}
    status = w.host(data, reviewers=(REVIEWER,)).start()
    assert status["status"] == "waiting"
    got = dv.of_run(w.run_dir)
    assert [g["node"] for g in got["groups"]] == ["research", "sprites"]
    research, sprites = got["groups"]
    assert research["deliverables"][0]["check"] == "passed"
    # Not run yet: what it will make is listed, still to come.
    assert sprites["state"] == "waiting"
    assert [d["pending"] for d in sprites["deliverables"]] == [True]
    w.host(data, reviewers=(REVIEWER,)).resume({"decision": "revise", "note": "again"})
    w.host(data, reviewers=(REVIEWER,)).resume({"decision": "approve"})
    got = dv.of_run(w.run_dir)
    research, sprites = got["groups"]
    report = research["deliverables"][0]
    assert (report["name"], report["kind"], report["version"], report["versions"]) == (
        "report", "report", 2, 2)
    assert report["view"] == "document" and report["renderable"]
    assert (report["entry_name"], report["check_words"]) == ("Researcher", "Checks passed")
    assert [e["version"] for e in report["earlier"]] == [1]
    assert (w.run_dir / report["items"][0]["path"]).read_text().startswith("# Round 2")
    set_ = sprites["deliverables"][0]
    assert set_["set"] and set_["progress"] == {"made": 3, "expected": None}
    assert [i["name"] for i in set_["items"]] == ["sprite-0.png", "sprite-1.png", "sprite-2.png"]
    assert set_["view"] == "image" and set_["check"] == "" and set_["check_words"]
    assert got["total"] == 2 and got["ready"] == 2


def test_a_code_change_and_a_step_still_running(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.script = {"coder": lambda n: act(workspace={"app.py": "print('hi')\n"})}
    code = {"id": "code", "type": "entry", "entry": "coder", "entry_point": "solve"}
    w.host({"format": hw.FORMAT, "name": "t", "start": "code", "nodes": [code],
            "edges": [{"from": "code", "to": "end"}]}).start()
    got = dv.of_run(w.run_dir)
    change = got["groups"][0]["deliverables"][0]
    assert change["name"] == "Code change" and change["view"] == "code-diff"
    # A step running now: the files it has written so far of an output (its live signals) are
    # its deliverable in progress, with how many it would make when the run knows.
    run_dir = tmp_path / "live"
    (run_dir / graph.HOST_DIR).mkdir(parents=True)
    monkeypatch.setitem(CATALOG, "artist", _entry(
        "artist", "own-client", _point("draw", ("sprites", "image", True, "*.png"))))
    graph.write_json(run_dir / graph.HOST_DIR / graph.WORKFLOW, {
        "start": "sprites", "nodes": [SPRITES], "edges": []})
    graph.write_json(run_dir / graph.HOST_DIR / "expected.json", {"sprites": {"sprites": 24}})
    rows = [{"ts": "2026-11-18T10:00:00+00:00", "event": "adapter_started", "state": "sprites",
             "entry_id": "artist", "entry_point": "draw"}]
    rows += [{"ts": f"2026-11-18T10:00:0{i + 1}+00:00", "event": "adapter_signal",
              "state": "sprites", "entry_id": "artist", "signal": "file",
              "path": f"outputs/bat-{i}.png", "change": "added", "size": 400} for i in range(8)]
    (run_dir / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    live = dv.of_run(run_dir)["groups"][0]
    d = live["deliverables"][0]
    assert live["state"] == "working" and d["in_progress"] and d["set"]
    assert d["progress"] == {"made": 8, "expected": 24} and d["check"] == "running"
    assert d["check_words"] == "Checked when it is done"
