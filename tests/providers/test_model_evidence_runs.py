# tests/providers/test_model_evidence_runs.py
# Purpose: Checks what the local model evidence (harness.providers.model_evidence) counts of host runs, from records
#   that the host itself wrote (tests.host.host_world: everything but the agents is real).
# Used by: pytest (scripts/run_tests.py collects it).
# What it must hold: only steps whose kind of work is clear and that no other model may have worked on count, each once
# and by how it last ended, also when the run goes on after it ended or was gone back in; a failure is the model's only where Haskap judged it so; a run's folder is read as one its
# agents could have written; the page never waits for the counting.

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from itertools import pairwise
from types import SimpleNamespace

import pytest

from harness.entries import run as entry_run
from harness.host import cli, subcycle
from harness.providers import model_evidence as me
from harness.record import events
from harness.runtime import profile_defaults as pd
from harness.subscription import classify
from tests.host.host_world import CATALOG, MODEL, World, _entry, _point, act
from tests.providers.test_ranking_independence import row
from tests.providers.test_ranking_independence import world as connections

OTHER, GPT = "chatgpt/gpt-6.1-sol", "openai/gpt-6.1-sol"
AUTO = ({"kind": "approval_mode", "scope": "run", "step": "", "settings": {"mode": "full_auto"}, "words": ""},)
CHANGED = {"app.py": "value = 2\n"}


# The world, with entries that are chosen to change code ("coder", "rival"), to review a change ("critic") and for
# something else ("writer"), whose changes to the working copy are recorded as harness.entries.run records them.
@pytest.fixture
def world(tmp_path, monkeypatch):
    for eid, point, needs in (("coder", "solve", "change-code"), ("rival", "change", "change-code"),
                              ("critic", "review", "review-change"), ("writer", "solve", "slides")):
        entry = _entry(eid, "own-client", _point(point, ("change", "files", False, "")))
        entry.manifest.choose = SimpleNamespace(needs=(needs,))
        monkeypatch.setitem(CATALOG, eid, entry)
    monkeypatch.setattr(subcycle.Cycle, "listed", lambda self: [OTHER])
    monkeypatch.setattr(subcycle.Cycle, "_works", lambda self, ref: True)
    w = World(tmp_path, monkeypatch)
    inner = entry_run.run_entry

    def run_entry(entry_id, point, *, on_event, workspace, **kw):
        before = {p.name: p.read_bytes() for p in workspace.iterdir() if p.is_file()}

        def told(e):
            if e["event"] == "adapter_finished":
                for p in workspace.iterdir():
                    if p.is_file() and before.get(p.name) != p.read_bytes():
                        on_event({"event": "adapter_signal", "signal": "file", "path": f"workspace/{p.name}", "change": "changed"})
            on_event(e)
        return inner(entry_id, point, on_event=told, workspace=workspace, **kw)

    monkeypatch.setattr(entry_run, "run_entry", run_entry)
    return w


# Returns: A workflow of ``steps`` ({"id", "entry", "point", more}) one after another.
def plan(*steps) -> dict:
    nodes = [{"type": "entry", "entry_point": "solve", "task": f"Do {s['id']}.", **s} for s in steps]
    names = [s["id"] for s in steps] + ["end"]
    return {"format": "haskap-host/1", "name": "test", "start": names[0], "nodes": nodes,
            "edges": [{"from": a, "to": b} for a, b in pairwise(names)]}


# Returns: What is counted of ``model`` for ``kind``, without what is 0.
def counted(route: str, model: str, kind: str) -> dict:
    return {k: v for k, v in me.stats(route, model, kind, None).items() if k in me.COUNTS and v}


# A step counts for the model that did it: changing code, a review, and nothing of a step that is neither, that changed
# nothing, or that the run took on another day's model for.
def test_steps_count_for_their_models_by_what_they_did(world):
    world.script = {"coder": lambda n: act(workspace=CHANGED) if n == 0 else act(), "critic": lambda _n: act(),
                    "writer": lambda _n: act(workspace={"slides.md": "one"})}
    wf = plan({"id": "fix", "entry": "coder"}, {"id": "look", "entry": "coder"},
              {"id": "read", "entry": "critic", "entry_point": "review"}, {"id": "show", "entry": "writer"})
    assert world.host(wf, modifiers=AUTO).start()["outcome"] == "completed"
    assert me.record_run(world.run_dir) == 2
    assert counted("anthropic", MODEL, "code") == {"completed": 1}
    assert counted("anthropic", MODEL, "deep") == {"completed": 1}
    assert me.record_run(world.run_dir) == 0 == me.scan([world.root])["recorded"]
    # Its class is not known, so it is told and moves nothing.
    assert me.stats("anthropic", MODEL, "code", "routine")["n"] == 0
    assert me.stats("anthropic", MODEL, "code", "routine", unknown=True)["line"] == "Few Haskap runs here."
    text = me._path().read_text()
    assert not any(w in text for w in ("host-test", "fix", "coder", "app.py"))


# A model that did not do the step, as Haskap judged it, has that against it; the one that took over, its success. What
# a model declines for safety is no lack of skill.
@pytest.mark.parametrize("why, against", [("work", {"competence": 1}), ("project", {"competence": 1}), ("safety", {})])
def test_a_step_that_moved_counts_for_both_models(world, why, against):
    world.script = {"coder": lambda n: act(workspace=CHANGED) if n else act(cannot={
        "reason": why, "why": "I cannot do this kind of work." if why != "safety" else "It is against my safety rules."})}
    assert world.host(plan({"id": "fix", "entry": "coder"}), modifiers=AUTO).start()["outcome"] == "completed"
    me.record_run(world.run_dir)
    assert counted("anthropic", MODEL, "code") == against
    assert counted("chatgpt", GPT, "code") == {"completed": 1}


# A failure whose cause Haskap knows is recorded with one fixed word and is never the model's; one it does not know
# counts nothing.
@pytest.mark.parametrize("kind, cause", [(classify.EXHAUSTED, "limit"), (classify.AUTH, "key"), (classify.OUTAGE, "network"),
                                         (classify.UNSUPPORTED, "not_offered"), (None, "")])
def test_a_failure_counts_by_its_known_cause(world, monkeypatch, kind, cause):
    monkeypatch.setattr(subcycle.Cycle, "listed", lambda self: [])
    world.script = {"coder": lambda _n: act(status="failed", note="429 invalid key network error",
                                            failure=SimpleNamespace(kind=kind) if kind else None)}
    world.host(plan({"id": "fix", "entry": "coder"}), modifiers=AUTO).start()
    (finished,) = [e for e in world.events() if isinstance(e, events.AdapterFinished)]
    assert finished.cause == cause
    me.record_run(world.run_dir)
    assert counted("anthropic", MODEL, "code") == ({"infra": 1} if cause else {})


# Of two attempts at one step, the one whose change went on counts.
def test_a_step_two_agents_tried_counts_once(world):
    world.script = {"coder": lambda _n: act(workspace=CHANGED), "rival": lambda _n: act(status="failed", workspace=CHANGED)}
    wf = plan({"id": "fix", "entry": "coder", "race": {"entry": "rival", "entry_point": "change"}})
    assert world.host(wf, modifiers=AUTO).start()["outcome"] == "completed"
    assert me.record_run(world.run_dir) == 1
    assert counted("anthropic", MODEL, "code") == {"completed": 1} and counted("chatgpt", GPT, "code") == {}


# A run that ends with its change not taken says no success; what it does once it goes on counts then, and only that.
def test_a_run_that_goes_on_is_counted_once_more_for_what_is_new(world):
    world.script = {"coder": lambda n: act(workspace={"app.py": f"value = {n + 2}\n"})}
    wf = plan({"id": "fix", "entry": "coder"}, {"id": "more", "entry": "coder"})
    world.host(wf, modifiers=AUTO).start()
    audit = world.run_dir / "audit.jsonl"
    lines = audit.read_text().splitlines(keepends=True)
    whole = "".join(lines)
    at = next(i for i, x in enumerate(lines) if '"host_step"' in x)
    ended = next(x for x in lines if '"host_ended"' in x)

    def ends(text, kind="completed"):
        audit.write_text(text + ended.replace('"kind": "completed"', f'"kind": "{kind}"'))
        return me.record_run(world.run_dir)

    audit.write_text("".join(lines[:at + 1]))
    assert me.record_run(world.run_dir) == 0, "it has not ended"
    first = "".join(lines[:at + 1])
    assert ends(first, "target_unmet") == 0
    assert ends(first) == 1
    assert ends(first + ended + first) == 0, "the step done again"
    audit.write_text(whole)
    assert me.record_run(world.run_dir) == 1, "the second step"
    assert counted("anthropic", MODEL, "code") == {"completed": 2}
    # Gone on with at its end, the second step is not done: what it counted before is taken back.
    again = [x for x in lines if '"more"' in x and '"adapter_' in x]
    moved = {**json.loads(again[-1]), "event": "host_step_moved", "node": "more", "kind": "work", "act": "moved",
             "from_model": json.loads(again[0])["model"]}
    audit.write_text(whole + "".join(again) + json.dumps(moved) + "\n" + ended)
    assert me.record_run(world.run_dir) == 1
    assert counted("anthropic", MODEL, "code") == {"completed": 1, "competence": 1}
    # And then done by the same model after all.
    audit.write_text(audit.read_text() + "".join(again) + ended)
    assert me.record_run(world.run_dir) == 1
    assert counted("anthropic", MODEL, "code") == {"completed": 2}
    audit.write_text(audit.read_text() + ended)
    assert me.scan([world.root]) == {"recorded": 1, "results": 0, "stopped": False}
    assert counted("anthropic", MODEL, "code") == {"completed": 2}
    (one,) = me.load()["rows"].values()
    assert len(one["seconds"]) == 2
    # What a run took over from the one it went back in is that one's.
    back = world.root / "host-back"
    shutil.copytree(world.run_dir, back)
    (back / "host" / "run.json").write_text(json.dumps({"went_back": {"records": {"audit.jsonl": len(first.encode())}}}))
    assert me.record_run(back) == 1


# A step that other models may have worked on says nothing of its own one, whether it did it or not, nor does one
# whose record is from before Haskap noted them.
@pytest.mark.parametrize("others", [["gpt-5.4-mini"], None])
@pytest.mark.parametrize("cannot", [None, {"reason": "work", "why": "I cannot do this kind of work."}])
def test_a_step_with_other_models_counts_nothing(world, others, cannot):
    world.script = {"coder": lambda n: act(workspace=CHANGED) if n or not cannot else act(cannot=cannot)}
    world.host(plan({"id": "fix", "entry": "coder"}), modifiers=AUTO).start()
    audit = world.run_dir / "audit.jsonl"
    told = [json.loads(x) for x in audit.read_text().splitlines()]
    for r in told:
        if r["event"] == "adapter_started":
            assert r.pop("other_models") == []
            if others:
                r["other_models"] = others
    audit.write_text("".join(json.dumps(r) + "\n" for r in told))
    assert me.record_run(world.run_dir) == 0 and me.load()["rows"] == {}


# What the store says of a host run is taken as it is meant to be, or not at all.
def test_a_store_changed_by_hand_is_read_as_far_as_it_is_sound(world):
    world.script = {"coder": lambda _n: act(workspace=CHANGED)}
    world.host(plan({"id": "fix", "entry": "coder"}), modifiers=AUTO).start()
    me.record_run(world.run_dir)
    good = me.load()
    (mark,) = good["host_runs"]
    for bad in (7, [1], [1, 2], ["1", []], [1, [["a", "completed", 1]]], [1, [["a|b|c|d", "other", 1]]]):
        with me._locked():
            me._save({**good, "host_runs": {mark: bad}})
        assert me.load()["host_runs"] == {}
    with me._locked():
        me._save({**good, "host_runs": []})
    assert me.load() == {**good, "host_runs": {}}


# A run's folder is ground its agents could have reached: no link is followed, nothing that waits is opened, and what
# cannot be read says nothing.
def test_a_runs_folder_is_read_with_care(world, tmp_path):
    world.script = {"coder": lambda _n: act(workspace=CHANGED)}
    world.host(plan({"id": "fix", "entry": "coder"}), modifiers=AUTO).start()
    audit = world.run_dir / "audit.jsonl"
    good = audit.read_bytes()
    away = tmp_path / "away.jsonl"
    away.write_bytes(good)
    audit.unlink()
    audit.symlink_to(away)
    assert me.record_run(world.run_dir) == 0
    audit.unlink()
    if hasattr(os, "mkfifo"):
        os.mkfifo(audit)
        assert me.record_run(world.run_dir) == 0
        audit.unlink()
    (world.root / "host-link").symlink_to(world.run_dir)
    audit.write_bytes(b'{"event": "adapter_started", "state": [1], "connections": "x"}\n\xff\xfe\n[' + b"[" * 5000 + b"\n" + good)
    (world.run_dir / "host" / "run.json").write_text('{"went_back": {"records": {"audit.jsonl": "x"}}}')
    assert me.scan([world.root])["results"] == 1


# The page says how much the runs of this kind here are, also of a class that is not known, and never waits for them to
# be read.
def test_the_page_tells_the_runs_and_does_not_wait(world, monkeypatch):
    world.script = {"coder": lambda _n: act(workspace=CHANGED)}
    world.host(plan({"id": "fix", "entry": "coder"}), modifiers=AUTO).start()
    rts = connections(monkeypatch, "all")
    monkeypatch.setattr(me, "WAIT_S", 60.0)
    pd.summary(rts, runs_roots=[world.root])
    with me._locked():
        store = me.load()
    key = f"anthropic|{MODEL}|code|unknown"
    assert store["rows"][key]["completed"] == 1
    first = row(pd.for_profiles(rts, saved={}), "builder")["positions"][0]
    assert first["confidence"]["label"] == "none"
    store["rows"][f"{first['route']}|{first['model']}|code|unknown"] = {**store["rows"][key], "completed": 24}
    me._save(store)
    shown = row(pd.for_profiles(rts, saved={}), "builder")["positions"][0]
    assert shown["model"] == first["model"] and shown["confidence"]["line"] == (
        "Finished 24 steps here and did not do 0; steps that failed for a reason Haskap cannot tell are not counted.")
    go = threading.Event()
    monkeypatch.setattr(me, "WAIT_S", 0.05)
    monkeypatch.setattr(me, "scan", lambda *a, **k: go.wait(30))
    began = time.monotonic()
    me.scan_behind([world.root])
    me.scan_behind([world.root])
    assert time.monotonic() - began < 5
    go.set()


# A run that ended is counted by the process that drove it; one that waits is not yet.
def test_the_host_counts_a_run_as_it_ends(world):
    world.script = {"coder": lambda _n: act(workspace=CHANGED)}
    status = world.host(plan({"id": "fix", "entry": "coder"}), modifiers=AUTO).start()
    cli._count(world.run_dir, {**status, "status": "paused"})
    assert counted("anthropic", MODEL, "code") == {}
    cli._count(world.run_dir, status)
    assert counted("anthropic", MODEL, "code") == {"completed": 1}
