# tests/execution/test_resume_lineage.py
# Purpose: Checks that each resume decision reads the whole chain of resumed runs: checks, test
#   design, documentation, calls by place and searches are taken from the nearest run that
#   reached that point, and the lineage never crosses into another installation.
# Used by: pytest (scripts/run_tests.py collects it).
# Every reader of "the run being resumed" follows one resolver (harness.record.lineage), whose
# walks are tested in tests/execution/test_lineage_one_resolver.py. Work at a place is never taken
# from a run that a nearer run superseded at that place. Synthetic records only (no provider, no
# model, no runtime).

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.record import lineage


# Autouse: gives each test an empty list of registered lineage places.
@pytest.fixture(autouse=True)
def _own_places(monkeypatch):
    # The places a test registers are this test's alone.
    monkeypatch.setattr(lineage, "_PLACES", [])


# Creates run directory root/name with a conversations folder and an audit.jsonl holding a
#   run_start resumed from origin, then rows.
# Returns: the run directory.
def _run(root: Path, name: str, origin: str = "", rows: list[dict] | None = None) -> Path:
    d = root / name
    (d / "conversations").mkdir(parents=True, exist_ok=True)
    lines = [{"event": "run_start", "resumed_from": origin}, *(rows or [])]
    (d / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in lines))
    return d


# Creates n runs run-a, run-b, ..., each resuming the one before, with rows[name] as each
#   run's extra records.
# Returns: the run directories, oldest first.
def _chain(root: Path, n: int, rows: dict | None = None) -> list[Path]:
    out, prev = [], ""
    for i in range(n):
        name = f"run-{chr(97 + i)}"
        out.append(_run(root, name, prev, (rows or {}).get(name)))
        prev = name
    return out


# ------------------------------------------------- what an interrupted resume never reached

# Returns the records of a first-round build of candidate-a and its finished tests check with
#   outcome (tree is not used).
def _checks(tree: str, outcome: str = "passed") -> list[dict]:
    return [{"event": "build", "round": 1, "candidate_id": "candidate-a", "failing_tests": []},
            {"event": "check_ended", "check": "tests", "round": 1, "candidate_id": "candidate-a",
             "outcome": outcome, "detail": "3 passed"}]


# Writes a working-state index recording candidate-a's first-round tree as tree.
def _index(run: Path, tree: str) -> None:
    (run / "working-state").mkdir(exist_ok=True)
    (run / "working-state" / "index.jsonl").write_text(json.dumps(
        {"kind": "candidate", "round": 1, "candidate_id": "candidate-a", "tree": tree}) + "\n")


# A check run-a finished is taken up by run-c, which resumes run-b that was interrupted before
#   that round, and its artifacts are copied; reading only one run back finds nothing.
def test_a_check_finished_before_an_interrupted_resume_is_taken_up_from_its_run(tmp_path):
    from harness.record import taken_up

    a, b, c = _chain(tmp_path / "runs", 3, {"run-a": _checks("T1")})
    _index(a, "T1")
    (a / "specialists" / "tests" / "candidate-a-r1").mkdir(parents=True)
    # run-b was interrupted before the first round; run-c resumes run-b.
    origin = taken_up.Origin.load(c.parent, b.name)
    got = origin.suite(1, "candidate-a", "T1", "pytest -q")
    assert got is not None and got.passed
    assert origin.run_of(1, "candidate-a") == "run-a"
    origin.copy_artifacts("specialists/tests/candidate-a-r1", c)
    assert (c / "specialists" / "tests" / "candidate-a-r1").is_dir()
    # Read one run back only (an earlier build's reading), nothing is found.
    assert taken_up.Origin(b, lineage=False).suite(1, "candidate-a", "T1", "pytest -q") is None


# When a nearer run rebuilt the round with another tree and finished no check, run-a's check is
#   not taken up for either tree.
def test_a_nearer_run_that_rebuilt_the_place_supersedes_the_older_check(tmp_path):
    from harness.record import taken_up

    a, b, c = _chain(tmp_path / "runs", 3, {
        "run-a": _checks("T1"),
        "run-b": [{"event": "build", "round": 1, "candidate_id": "candidate-a",
                   "failing_tests": []}]})
    _index(a, "T1")
    _index(b, "T2")
    origin = taken_up.Origin.load(c.parent, b.name)
    # run-b rebuilt the first round (another tree) and finished no check there.
    assert origin.suite(1, "candidate-a", "T1", "pytest -q") is None
    assert origin.suite(1, "candidate-a", "T2", "pytest -q") is None


# Test design recorded two runs before the resumed run is taken up, until a nearer run records
#   its own.
def test_test_design_is_taken_from_the_run_that_made_it(tmp_path):
    from harness.specialists.engine import Hooks

    rec = {"event": "acceptance_tests", "ticket_id": "T-1", "commit": "abc", "revised": True,
           "base_results": {"t1": "failed"}}
    _a, b, c, _d = _chain(tmp_path / "runs", 4, {"run-a": [rec]})
    hooks = Hooks.__new__(Hooks)
    hooks.origin_dir = c
    ticket = SimpleNamespace(id="T-1")
    assert hooks._origin_tests(ticket)["revised"] is True
    assert hooks._origin_base_results(ticket) == {"t1": "failed"}
    # A nearer run that recorded its own test design is the one that counts.
    (b / "audit.jsonl").write_text((b / "audit.jsonl").read_text() + json.dumps(
        {"event": "acceptance_tests", "ticket_id": "T-1", "commit": "def", "revised": False})
        + "\n")
    assert hooks._origin_tests(ticket)["revised"] is False


# A documentation update two runs back is taken up for the same inputs digest only.
def test_documentation_finished_two_runs_back_is_taken_up(tmp_path):
    from harness.specialists import documentation as doc

    upd = {"event": "documentation_update", "ticket_id": "T-1", "inputs_sha": "s1",
           "outcome": "updated", "examples": {"version": 2}, "files": ["README.md"]}
    _a, _b, c = _chain(tmp_path / "runs", 3, {"run-a": [upd]})
    assert doc._origin_update(c, "T-1", "s1")["files"] == ["README.md"]
    assert doc._origin_ran_examples(c, "T-1", "s1", 2) is True
    assert doc._origin_update(c, "T-1", "other") is None


# A call finished two runs back is found by its place in that run's store; a nearer run that
#   started the same call without finishing it stops the search.
def test_a_call_by_place_is_taken_from_the_run_that_finished_it(tmp_path):
    from harness.agents import resume_notes
    from harness.models import Role

    done = [{"event": "role_started", "stage": "synthesize", "role": "synthesizer", "round": 1},
            {"event": "role_ended", "stage": "synthesize", "role": "synthesizer", "round": 1,
             "outcome": "ok"},
            {"event": "plan_call", "stage": "synthesize", "role": "synthesizer", "round": 1,
             "outcome": "ok", "conversation_id": "c" * 32, "model": "openai/m"}]
    a, b, c = _chain(tmp_path / "runs", 3, {"run-a": done})
    (a / "conversations" / ("c" * 32)).mkdir()

    # Minimal audit for resume_notes.Watch: run-c's directory, records discarded.
    class Audit:
        dir = c

        # Discards the record.
        def record(self, e):
            pass

    # Builds a resume_notes.Watch of the first round's synthesizer call for run_id, resuming origin.
    # Returns: the Watch.
    def watch(run_id, origin):
        return resume_notes.Watch(audit=Audit(), origin_store=origin / "conversations",
                                  run_id=run_id, stage="synthesize", role=Role.SYNTHESIZER,
                                  ticket_id="T-1", rnd=1, candidate_id=None, builder_id=None,
                                  kwargs={"replay_from": origin / "conversations"})

    w = watch("run-c", b)
    assert w.origin_call is not None and w.place_dir == a
    pos = w.position()
    assert pos["store"] == str(a / "conversations") and "run-a, an earlier run" in pos["why"]
    # An older run between them that started the call and never finished it
    # superseded run-a's: nothing is taken by place past it.
    _a2, b2, _c2, d2 = _chain(tmp_path / "runs2", 4, {"run-a": done, "run-b": done[:1]})
    (tmp_path / "runs2" / "run-a" / "conversations" / ("c" * 32)).mkdir()
    assert watch("run-d", d2.parent / "run-c").origin_call is None
    assert b2.name == "run-b"
    # run-b started that call itself (and stopped): its own place, not run-a's.
    (b / "audit.jsonl").write_text((b / "audit.jsonl").read_text() + json.dumps(done[0]) + "\n")
    resume_notes._STARTED.clear()
    resume_notes._FINISHED.clear()
    assert watch("run-c2", b).origin_call is None


# A search with results two or four runs back settles the evidence, so the take-up does not
#   continue to search; with no search in the lineage it does.
@pytest.mark.parametrize("n", [3, 5])
def test_a_search_several_runs_back_settles_the_evidence(tmp_path, n):
    from harness.research import evidence_gate, routes

    runs = _chain(tmp_path / "runs", n)
    (runs[0] / evidence_gate.FILE).write_text(json.dumps(
        {"agent": "rnd_compare", "kind": "search", "result_count": 2}) + "\n")
    sel = routes.selection({"search_required": True, "search_connection": "chatgpt"})
    roles = {"rnd_compare": ("web_search",)}
    assert not evidence_gate.continues_on_take_up(runs[-1], "rnd_compare", selection=sel,
                                                  roles=roles, role="rnd_compare")
    # A search permission turned on later, with no search anywhere in the
    # lineage: the take-up goes on to search (said in the plan, see
    # test_resume_plan).
    (runs[0] / evidence_gate.FILE).unlink()
    assert evidence_gate.continues_on_take_up(runs[-1], "rnd_compare", selection=sel,
                                              roles=roles, role="rnd_compare")


# roles.origin_key takes, from an older run's store, the conversation resume_notes.Watch found at
#   this place there (although its text now differs), and resume_lineage.located reads it there.
def test_an_older_runs_call_found_by_its_place_is_the_key_taken(tmp_path):
    from harness.agents import resume_lineage, roles
    from harness.agents.schemas import SynthesisOut
    from harness.models import Role

    a, b, _c = _chain(tmp_path / "runs", 3)
    conv = a / "conversations" / ("c" * 32)
    conv.mkdir()
    (conv / "plan.json").write_text(json.dumps({"answer": {"action": "select",
                                                           "rationale": "r"}}))
    pos = {"store": str(a / "conversations"), "hex": "c" * 32, "model": "openai/m",
           "role": "synthesizer", "why": "taken up by its place"}
    tok = resume_lineage.POSITION.set(pos)
    try:
        got = roles.origin_key(b / "conversations", Role.SYNTHESIZER, "openai/m", SynthesisOut,
                               "the text as it reads now", instructions="told")
    finally:
        resume_lineage.POSITION.reset(tok)
    assert got.hex == "c" * 32
    assert resume_lineage.located(b / "conversations", got.hex) == conv


# ------------------------------------------------- never into another installation

# Returns the runs folder of another Haskap installation (a checkout's data folder) under
#   tmp_path/elsewhere.
def _other(tmp_path: Path) -> Path:
    from harness.paths import ROOT_DIR_NAME

    return tmp_path / "elsewhere" / ROOT_DIR_NAME / "runs"


# A run in the chain that is a symlink into another installation ends the older stores and the
#   lineage before it.
def test_older_stores_never_follow_a_record_into_another_installation(tmp_path):
    from harness.agents import resume_lineage

    other = _other(tmp_path)
    _run(other, "run-a")
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / "run-a").symlink_to(other / "run-a")          # resolves into the other one
    b = _run(runs, "run-b", "run-a")
    c = _run(runs, "run-c", "run-b")
    assert [p.parent for p in resume_lineage.older_stores(c / "conversations")] == [b]
    assert lineage.dirs(c) == [c, b]


# A run named by the records that lives only in another installation (even as the archive root)
#   is not followed by sdk_stages.resume_lineage or the older stores; lineage.of places run-a in
#   this runs folder even with that root as an extra root.
def test_the_resume_lineage_never_crosses_into_another_installation(tmp_path):
    from harness.agents import sdk_stages

    other = _other(tmp_path)
    _run(other, "run-a")
    runs = tmp_path / "runs"
    _run(runs, "run-b", "run-a")
    # Its archive root is another installation's runs folder.
    cfg = SimpleNamespace(runs_root=runs, resolved_archive_root=other)
    # The run it names is another installation's: nothing past run-b.
    assert sdk_stages.resume_lineage(cfg, "run-b") == [runs / "run-b"]
    # The stores a resume reads are never the other installation's.
    from harness.agents import resume_lineage

    replay_from = runs / "run-b" / "conversations"
    sdk_stages._lineage_stores(cfg, "run-b", replay_from)
    assert resume_lineage.older_stores(replay_from) == ()
    assert lineage.of(runs, "run-a", extra_roots=[other]) == [runs / "run-a"]
    assert lineage.dirs(runs / "run-b") == [runs / "run-b", runs / "run-a"]
