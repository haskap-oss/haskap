# tests/ui/test_loop_handoff_ui.py
# Purpose: Checks a composed run's stages, hand-offs, iterations and outcomes as Graph,
#   Activity, Review, Context and Troubleshooting show them, and the loop previews'
#   hand-offs and conditional dependency check.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/review_gate/test_approval_adversarial.py (composed_run),
#   tests/ui/test_final_verdict_header.py (composed_run),
#   tests/ui/test_historical_approval.py (composed_run), tests/ui/test_phone_layout.py
#   (composed_run), tests/ui/test_process_graph.py (C2, T, _definition, composed_run),
#   tests/ui/test_request_counts_read_now.py (composed_run).
#
# Engine-backed: [long-horizon, quality-refinement, independent-review] executed by the
# real loop engine on stand-in agents (the loop engine tests' world,
# tests/support/handoff_world.py), so every record the pages read is one the engine
# wrote: completed and handed on, a chain the earlier loop's outcome stopped, a run
# killed at the hand-off and resumed, a pause at the hand-off. The composed definition
# is saved beside each run, as Start does.
# Synthetic (simulated, written by the harness's own writers; no agent ran): a composed
# run with the builds, reviews, browser check and gate the Review tab reads; a hand-off
# Haskap could not carry; a plan of two loops with no hand-offs (unsupported).
# Previews: the composed stack's plan graph and the verdict row of several stacks, from
# the plan builder with the fixed planning team (no provider request).
# HASKAP_TEST_SHOTS names a directory for the browser screenshots (labelled -standin).

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from harness.loop import handoff
from harness.loop import state as loop_state
from harness.record import events
from harness.ui import composition, context_view, execution, reader, troubleshooting
from harness.workflow import blueprints
from harness.workflow import definition as wf
from tests.planning.test_blueprints import CONFIG, world  # noqa: F401 - the fixed team
from tests.support import audit_fixture as af
from tests.support import graph_world as gw
from tests.support.shots import shots_folder

SHOTS = shots_folder("loop-handoff-ui")
IDS = ["long-horizon", "quality-refinement", "independent-review"]
SLOTS = [{"id": "builder-a", "profile": "builder"}, {"id": "evaluator", "profile": "evaluator"}]


# Returns a saved definition whose plan is the composed plan Start compiles for `ids`.
# Inputs: older=True drops the hand-off keys (final, handoff, ticket_inputs, hands) from
# each phase, as a plan compiled before hand-offs records it.
def _definition(ids=IDS, *, older: bool = False) -> dict:
    d = gw.team(helpers={})
    phases = blueprints.phases(ids, {}, SLOTS)
    if older:
        phases = [{k: v for k, v in p.items() if k not in ("final", "handoff", "ticket_inputs",
                                                           "hands")} for p in phases]
    d["stack"] = {"components": list(ids), "plan_sha256": "", "plan": {"phases": phases}}
    return d


# ---------------------------------------------------------------- engine-backed

# Runs the loop engine on stand-in agents to record four composed runs under `root`:
# done, stopped by an upstream abstention, killed at the hand-off and resumed, and
# paused at the hand-off and resumed.
# Returns: run directories keyed done, stopped, killed-origin, killed, paused and
# paused-later; each has the composed definition saved beside it.
def _engine_runs(root: Path) -> dict[str, Path]:
    from harness.loop import engine as le
    from tests.loops import test_loop_handoff as t
    from tests.support import loop_world as lw

    out: dict[str, Path] = {}
    mp = pytest.MonkeyPatch()
    try:
        for name in ("done", "stopped", "killed", "paused"):
            base = root / name
            repo = lw.make_repo(base, t.hw.repo_files())
            agents = t._agents(repo)
            if name == "done":
                _out, log = t._run(base, repo, agents)
                out["done"] = log.dir
            elif name == "stopped":
                agents.builds["increment"] = [lambda wt, req: {"abstain": "read-only working copy"}]
                _out, log = t._run(base, repo, agents)
                out["stopped"] = log.dir
            elif name == "killed":
                real = le._handoff_for

                # Stand-in for the engine's hand-off step that kills the run at the
                # hand-off.
                def dying(*a, **kw):
                    raise t._Killed()
                mp.setattr(le, "_handoff_for", dying)
                with pytest.raises(t._Killed):
                    t._run(base, repo, agents, run_id="run-k1")
                mp.setattr(le, "_handoff_for", real)
                _out, log = t._run(base, repo, agents, run_id="run-k2", resumed_from="run-k1")
                out["killed-origin"], out["killed"] = log.dir.parent / "run-k1", log.dir
            else:
                real = le._handoff_for

                # Requests a pause on the run, then performs the real hand-off step.
                def pausing(*a, real=real, **kw):
                    le.request_pause(kw["run_dir"])
                    return real(*a, **kw)
                mp.setattr(le, "_handoff_for", pausing)
                _out, log = t._run(base, repo, agents, run_id="run-p1")
                mp.setattr(le, "_handoff_for", real)
                out["paused"] = log.dir
                _out, log = t._run(base, repo, agents, run_id="run-p2", resumed_from="run-p1")
                out["paused-later"] = log.dir
    finally:
        mp.undo()
    d = _definition()
    for p in out.values():
        wf.save(p, d)
    return out


# Module-scoped: the engine-recorded composed runs from _engine_runs, in a scratch
# folder.
@pytest.fixture(scope="module")
def ran(tmp_path_factory) -> dict[str, Path]:
    return _engine_runs(tmp_path_factory.mktemp("composed"))


# Returns the run's raw audit records whose event is `name`.
def _events(run_dir: Path, name: str) -> list[dict]:
    return [r for r in reader._raw_audit(run_dir) if r.get("event") == name]


# The loop strip shows each loop's own state visits from its decisions, the earlier loop
# handed on and the later one ending the run, and the handed candidate and commit as
# recorded.
def test_the_strip_shows_each_loop_that_ran_and_what_was_handed_between_them(ran):
    strip = context_view.loop_strip(ran["done"])
    [h] = _events(ran["done"], "loop_handoff")
    lh, qr = strip["phases"]
    assert [p["blueprint"] for p in (lh, qr)] == ["long-horizon", "quality-refinement"]
    # Each loop with its own states and entries, from its own decisions.
    for p in (lh, qr):
        want: dict[str, int] = {}
        ds = [e for e in _events(ran["done"], "loop_decision") if e["blueprint"] == p["blueprint"]]
        want[ds[0]["from_state"]] = 1
        for e in ds:
            want[e["to_state"]] = want.get(e["to_state"], 0) + 1
        assert {s["id"]: s["visits"] for s in p["states"] if s["visits"]} == want, p["blueprint"]
    # The earlier loop handed on; the later one is the run's ending.
    assert (lh["state"], lh["outcome"]["status"]) == ("handed_on", "handed_on")
    assert (qr["state"], qr["outcome"]["status"]) == ("ended", "awaiting_approval")
    # What was handed, as recorded: that candidate and commit.
    [edge] = strip["handoffs"]
    assert edge["label"] == f"Candidate {h['candidate_id']} ({h['commit'][:12]})"
    assert qr["handed_in"] == lh["handed_out"] == edge["label"]
    # The final verdict is the later loop's only.
    assert (lh["final"], qr["final"]) == (False, True)
    # The strip's own line (and the run header) is the loop now: the later one.
    assert strip["blueprint"] == "quality-refinement"
    assert context_view.loop_of(ran["done"])["chain"] == ["Build in milestones", "Refine against a rubric"]


# A chain stopped by the earlier loop says, in the strip, Activity and Troubleshooting,
# which loop stopped it, with which outcome, and that the later loop did not start.
def test_a_stopped_chain_says_which_loop_stopped_it_and_what_did_not_start(ran):
    run = ran["stopped"]
    [h] = _events(run, "loop_handoff")
    strip = context_view.loop_strip(run)
    lh, qr = strip["phases"]
    assert lh["state"] == "ended" and lh["outcome"]["kind"] == h["upstream_outcome"] != "completed"
    assert (qr["state"], qr["reason"]) == ("not_started", h["reason"]) and h["reason"]
    assert not qr.get("states") and not strip["handoffs"][0]["label"]
    # Activity: the stop, as a warning, in the record's words.
    tl = [x for x in reader.live_view(run)["timeline"] if x.get("loop_event") == "loop_handoff"]
    assert [(x["words"], x["state"]) for x in tl] == [(h["reason"], "warning")]
    # Troubleshooting: which loop stopped it, with which outcome, what did not start.
    s = troubleshooting.build_run(run)["summary"]
    [p] = [p for p in s["what_failed"] if p["kind"] == "workflow_chain"]
    assert p["title"] == "The chain stopped at Build in milestones"
    assert context_view.outcome_words(h["upstream_outcome"], "long-horizon") in p["plain"]
    w = s["workflows"]
    assert (w["stopped_by"], w["not_started"]) == ("Build in milestones", ["Refine against a rubric"])
    assert [x["state"] for x in w["workflows"]] == ["ended", "not_started"]


# Activity shows the hand-off between the two loops in the record's words, and the
# earlier loop's outcome says it was handed on, not that the run awaits approval.
def test_activity_says_each_handoff_and_a_handed_on_loop_is_not_the_runs_end(ran):
    run = ran["done"]
    [h] = _events(run, "loop_handoff")
    tl = [x for x in reader.live_view(run)["timeline"] if x.get("event") == "loop"]
    kinds = [x["loop_event"] for x in tl if x["loop_event"] in ("loop_started", "loop_outcome",
                                                                 "loop_handoff")]
    assert kinds == ["loop_started", "loop_outcome", "loop_handoff", "loop_started", "loop_outcome"]
    first_end = next(x for x in tl if x["loop_event"] == "loop_outcome")
    said = next(x for x in tl if x["loop_event"] == "loop_handoff")
    assert said["words"] == h["words"] + "." and said["state"] == "done"
    assert first_end["words"].startswith("Build in milestones completed")
    assert first_end["words"].endswith("handed on to Refine against a rubric.")
    assert "approval" not in first_end["words"].lower()


# A run resumed after a kill at the hand-off records the hand-off afresh (not as taken
# up) and counts the earlier loop's entries from the origin run, without repeating that
# loop.
def test_a_resumed_run_records_the_handoff_afresh_not_taken_up_and_the_earlier_loop_not_repeated(ran):
    later, origin = ran["killed"], ran["killed-origin"]
    [h] = _events(later, "loop_handoff")
    tl = [x for x in reader.live_view(later)["timeline"] if x.get("loop_event") == "loop_handoff"]
    # run-k1 never recorded the hand-off (killed before it): made here, so
    # never said as taken up.
    assert tl[0]["words"] == h["words"] + "." and "taken up" not in tl[0]["words"]
    strip = context_view.loop_strip(later)
    lh, qr = strip["phases"]
    # The earlier loop ran in the origin only: its entries are counted there.
    assert all(s["visits"] == s["earlier"] for s in lh["states"])
    assert sum(s["visits"] for s in lh["states"]) == 1 + len(
        [e for e in _events(origin, "loop_decision") if e["blueprint"] == "long-horizon"])
    assert not [e for e in _events(later, "loop_decision") if e["blueprint"] == "long-horizon"]
    assert lh["outcome"]["status"] == "handed_on" and qr["state"] == "ended"
    assert strip["handoffs"][0]["taken_up_from"] == ""


# A run paused at the hand-off has the later loop as its current workflow, with what it
# was handed, the run-wide bounds and the earlier loop's use, and its own loop bounds.
def test_the_context_says_what_the_later_loop_was_handed_and_both_bounds(ran):
    from tests.support import handoff_world as hw

    run = ran["paused"]          # paused at the hand-off, the later loop current
    [h] = _events(run, "loop_handoff")
    v = context_view.view(run)["run"]
    # The run's loop now is the later one; the earlier loop's ending is not its.
    assert v["workflow_name"] == "Refine against a rubric" and v["outcome"] is None
    assert context_view.loop_of(run)["outcome"] is None
    w = v["workflow"]
    assert (w["name"], w["position"], w["of"], w["final"]) == ("Refine against a rubric", 2, 2, True)
    assert w["handed"]["label"] == f"Candidate {h['candidate_id']} ({h['commit'][:12]})"
    assert w["handed"]["candidate"]["candidate_id"] == h["candidate_id"]
    assert [(r["id"], r["status"], r["verified_on"]) for r in w["handed"]["requirements"]] == [
        (r["id"], r["status"], r["verified_on"]) for r in h["carried"]["requirements"]]
    assert [c["id"] for c in w["handed"]["constraints"]] == h["carried"]["constraints"]
    up = next(loop_state.read(run, x["version"]) for x in reversed(loop_state.versions(run))
              if loop_state.read(run, x["version"])["workflow"]["blueprint"] == "long-horizon")
    assert w["run_bounds"]["limits"] == hw.run_bounds(IDS)
    assert w["run_bounds"]["used_before"]["requests"] == up["bounds"]["used"]["requests"]
    assert w["bounds"]["limits"]["iterations"] == blueprints.blueprint(
        "quality-refinement").loop.bounds.iterations


# ---------------------------------------------------------------- synthetic

T = "T-1"
C1, C2, C3 = "1" * 40, "2" * 40, "3" * 40


# Returns an initial loop state document for ticket T-1 with the phase `blueprint` at
# `index`; `kw` passes further fields (bounds defaults to 8 iterations).
def _doc(run_id: str, blueprint: str, index: int, **kw) -> dict:
    return loop_state.initial(
        run_id=run_id, root_run_id=run_id,
        goal={"ticket_id": T, "title": "Fix the counter and its README (simulated)",
              "ticket_sha256": "b" * 64, "summary": "Add one adds one; README says how."},
        scope={"accepted_sha256": "a" * 64, "requirements": ["AC1"], "approved_plan_sha256": "c" * 64},
        constraints=[{"id": "C1", "text": "No new dependencies."}],
        protected={"manifest_sha256": "d" * 64, "paths": []},
        permissions={"network": "none", "spending": {"api_limit_usd": None}, "delegation": False},
        workflow={"phases": IDS[:2], "phase": blueprint, "blueprint": blueprint, "phase_index": index,
                  "state": "done", "iteration": 2, "milestone": ""},
        ledger={"items": [], "findings": []}, bounds=kw.pop("bounds", {"limits": {"iterations": 8}}),
        **kw)


# Writes a simulated composed run: Build in milestones builds candidate A twice (rounds
# 1, 2) and hands round 2's build on; Refine against a rubric adopts it and builds round 3
# from it; the final verdict (browser check, two reviews, no dependency changed, the
# final checks) runs on round 3 only.
# Inputs: how="defect" ends the run blocked where the hand-off could not be carried.
# Returns: the run directory.
def composed_run(root: Path, run_id: str = "run-compose-ui", *, how: str = "done") -> Path:
    c = gw.Clock(datetime(2026, 10, 14, 9, 0, 0, tzinfo=UTC))
    log, run_dir = gw._start(root, run_id, _definition(), c)

    # Records event `e` at simulated time offset `t`.
    def at(t, e):
        log.record(e.model_copy(update={"ts": c(t)}))
    at(1, events.TicketValidated(ticket_id=T))
    at(2, events.LoopStarted(ticket_id=T, blueprint="long-horizon", phase_index=0, spec_sha256="e" * 64,
                             bounds={"iterations": 8, "requests": 800}, success=["all_required_verified"],
                             scope_sha256="a" * 64, state_version=1))
    steps = [("plan", "check_plan"), ("check_plan", "increment"), ("increment", "verify"),
             ("verify", "checkpoint"), ("checkpoint", "increment"), ("increment", "verify"),
             ("verify", "checkpoint"), ("checkpoint", "final"), ("final", "done")]
    for k, (a, b) in enumerate(steps):
        if (a, b) == ("increment", "verify"):
            n = 1 if k < 4 else 2
            at(10 + k, af.role_started(builder_id="builder-a", candidate_id="candidate-a", round=n, ticket_id=T))
            at(10.5 + k, af.build(round=n, builder_id="builder-a", candidate_id="candidate-a", branch=f"b{n}",
                                  ticket_id=T, parent_ref=C1 if n == 2 else "base"))
            at(10.6 + k, af.role_ended(builder_id="builder-a", candidate_id="candidate-a", round=n, ticket_id=T))
        at(11 + k, events.LoopDecision(ticket_id=T, blueprint="long-horizon", iteration=1 + k // 5,
                                       from_state=a, to_state=b,
                                       guard="verified" if a in ("verify", "final") else "else",
                                       reason=f"{a} -> {b}: verified" if a in ("verify", "final")
                                       else f"{a} -> {b}: no earlier condition held", state_version=2 + k))
    doc = _doc(run_id, "long-horizon", 0, artifacts={
        "best": {"candidate_id": "candidate-a-b2", "commit": C2, "verified_by": "haskap:tests"},
        "current": {}, "environment": {}})
    loop_state.write(run_dir, doc, "start")
    doc = loop_state.advance(loop_state.latest(run_dir), candidates=[
        {"candidate_id": "candidate-a-b1", "commit": C1, "outcome": "verified", "round": 1, "agent": "builder"},
        {"candidate_id": "candidate-a-b2", "commit": C2, "outcome": "verified", "round": 2, "agent": "builder"}])
    loop_state.write(run_dir, doc, "outcome:completed")
    at(30, events.LoopOutcome(ticket_id=T, blueprint="long-horizon", kind="completed", status="handed_on",
                              detail="Completed: Every required item is verified (4 verified).", iterations=2,
                              best={"candidate_id": "candidate-a-b2", "commit": C2}, state_version=2))
    if how == "defect":
        # As the engine records it (harness.loop.engine._handoff_defect).
        at(31, events.LoopHandoff(
            ticket_id=T, outcome="stopped", defect=True, from_blueprint="long-horizon", from_phase=0,
            to_blueprint="quality-refinement", to_phase=1, upstream_outcome="completed",
            not_started=["quality-refinement"],
            reason="Haskap defect: Refine against a rubric is handed candidate by Build in milestones, "
                   "which did not record one; it does not start from the run's base instead."))
        at(32, af.outcome("blocked_external", ticket_id=T, rounds_used=0))
        at(33, af.run_end())
        return run_dir
    arts = [{"artifact": "candidate", "type": "candidate", "from": "long-horizon", "into": "produce",
             "how": handoff.CONTRACTS[("quality-refinement", "candidate")]["how"]}]
    lineage = [{"phase": 0, "blueprint": "long-horizon", "candidate_id": "candidate-a-b2", "commit": C2}]
    at(31, events.LoopHandoff(
        ticket_id=T, outcome="handed", from_blueprint="long-horizon", from_phase=0,
        to_blueprint="quality-refinement", to_phase=1, upstream_outcome="completed", artifacts=arts,
        candidate_id="candidate-a-b2", commit=C2, lineage=lineage,
        carried={"requirements": [{"id": "AC1", "status": "verified", "verified_on": C2}],
                 "constraints": ["C1"], "evidence": ["milestone:M1"]},
        words=f"Handed candidate candidate-a-b2 ({C2[:12]}) from Build in milestones to Refine against a rubric",
        sha256="f" * 64))
    at(32, events.LoopStarted(ticket_id=T, blueprint="quality-refinement", phase_index=1, spec_sha256="e" * 64,
                              bounds={"iterations": 6, "requests": 500}, success=["verified"],
                              scope_sha256="a" * 64, state_version=3))
    doc = loop_state.latest(run_dir)
    qr = loop_state.advance(doc, workflow={**doc["workflow"], "phase": "quality-refinement",
                                           "blueprint": "quality-refinement", "phase_index": 1},
                            handoff={"from": {"index": 0, "blueprint": "long-horizon",
                                              "name": "Build in milestones"},
                                     "artifacts": arts, "candidate": {"candidate_id": "candidate-a-b2",
                                                                      "commit": C2, "lineage": lineage},
                                     "requirements": [{"id": "AC1", "status": "verified", "verified_on": C2,
                                                       "by": "haskap:tests"}],
                                     "constraints": [{"id": "C1", "text": "No new dependencies."}]},
                            bounds={"limits": {"iterations": 6, "requests": 500},
                                    "used": {"iterations": 1, "requests": 3},
                                    "run": {"limits": {"iterations": 14, "requests": 1300},
                                            "used_before": {"iterations": 2, "requests": 5}}},
                            candidates=[
                                {"candidate_id": "candidate-a-b2", "commit": C2, "outcome": "pending", "round": 2,
                                 "adopted_from": lineage[0], "lineage": lineage, "strategy": "adopted"},
                                {"candidate_id": "candidate-a-b3", "commit": C3, "outcome": "verified", "round": 3,
                                 "parent": C2, "lineage": lineage}])
    loop_state.write(run_dir, qr, "outcome:completed")
    at(40, af.role_started(builder_id="builder-a", candidate_id="candidate-a", round=3, ticket_id=T))
    at(41, af.build(round=3, builder_id="builder-a", candidate_id="candidate-a", branch="b3", ticket_id=T,
                    parent_ref=C2))
    at(42, af.role_ended(builder_id="builder-a", candidate_id="candidate-a", round=3, ticket_id=T))
    for k, (a, b) in enumerate((("produce", "mechanical"), ("mechanical", "score"), ("score", "decide"),
                                ("decide", "revise"), ("revise", "mechanical"), ("mechanical", "score"),
                                ("score", "decide"), ("decide", "confirm"), ("confirm", "final"))):
        at(43 + k, events.LoopDecision(ticket_id=T, blueprint="quality-refinement", iteration=1 + k // 4,
                                       from_state=a, to_state=b, guard="else",
                                       reason=f"{a} -> {b}: no earlier condition held", state_version=4 + k))
    at(60, events.SpecialistChecked(ticket_id=T, round=3, stage="acceptance", role="browser_acceptance",
                                    profile="browser-acceptance@1", revision=C3, outcome="passed",
                                    authority="blocking", blocking=False, summary="2 assertions held",
                                    candidate_id="candidate-a"))
    for role in ("security_reviewer", "architecture_reviewer"):
        at(61, af.verdict(round=3, branch="b3", candidate_id="candidate-a", role=role, ticket_id=T))
    at(62, events.StageSkipped(ticket_id=T, round=3, stage="dependency_check", role="dependency_check",
                               condition="no dependency manifest changed in the candidate"))
    at(63, events.Gate(ticket_id=T, round=3, branch="b3", passed=False, failures=["human_approval"],
                       findings=[]))
    at(64, events.LoopDecision(ticket_id=T, blueprint="quality-refinement", iteration=3, from_state="final",
                               to_state="done", guard="verified", reason="final -> done: verified",
                               state_version=14))
    at(65, events.LoopOutcome(ticket_id=T, blueprint="quality-refinement", kind="completed",
                              status="awaiting_approval", detail="Completed: Every required item is verified.",
                              iterations=3, best={"candidate_id": "candidate-a-b3", "commit": C3},
                              state_version=4))
    at(66, af.outcome("awaiting_approval", ticket_id=T, rounds_used=3))
    at(67, af.run_end())
    return run_dir


# Writes a simulated run of a plan of two loops with no hand-offs (no `final` key in its
# phases, a shape this build never compiles): Research from sources completed, then
# Computational research ran from the run's base. Returns the run directory.
def older_run(root: Path, run_id: str = "run-older-two") -> Path:
    ids = ["evidence-research", "computational-research"]
    c = gw.Clock(datetime(2026, 10, 14, 8, 0, 0, tzinfo=UTC))
    log, run_dir = gw._start(root, run_id, _definition(ids, older=True), c)
    for k, bid in enumerate(ids):
        log.record(events.LoopStarted(ts=c(1 + 10 * k), ticket_id=T, blueprint=bid, phase_index=k,
                                      spec_sha256="e" * 64, bounds={"iterations": 3}, success=["verified"],
                                      scope_sha256="a" * 64, state_version=1 + k))
        log.record(events.LoopOutcome(ts=c(5 + 10 * k), ticket_id=T, blueprint=bid, kind="completed",
                                      status="report_ready", detail="Completed: verified.", iterations=1,
                                      state_version=2 + k))
    log.record(af.outcome("report_ready", ticket_id=T, ts=c(30)))
    log.record(af.run_end().model_copy(update={"ts": c(31)}))
    return run_dir


# Review lists the handed candidate once, with the loop that built it and the one it was
# handed to, the later candidate's lineage, and reviews and the gate only on the final
# candidate.
def test_review_shows_the_handed_candidate_once_with_its_loop_and_the_later_ones_lineage(tmp_path):
    run = composed_run(tmp_path / "runs")
    lv = reader.live_view(run)
    cands = {c["key"]: c for c in lv["candidates"]}
    assert sorted(cands) == ["r1:candidate-a", "r2:candidate-a", "r3:candidate-a"]   # adopted: not again
    handed, final = cands["r2:candidate-a"], cands["r3:candidate-a"]
    assert handed["state"] == "loop_verified", handed["state"]
    assert handed["workflow"] == {"built_by": "Build in milestones", "handed_to": "Refine against a rubric",
                                  "descends_from": ""}
    assert "handed on to Refine against a rubric" in handed["loop_verdict"]
    assert final["workflow"]["built_by"] == "Refine against a rubric"
    assert final["workflow"]["descends_from"] == "descends from candidate-a-b2 (Build in milestones)"
    assert cands["r1:candidate-a"]["workflow"] == {"built_by": "Build in milestones", "handed_to": "",
                                                   "descends_from": ""}
    # The reviews and the final checks are on the candidate they examined only.
    assert [r["role"] for r in final["reviews"]] == ["security_reviewer", "architecture_reviewer"]
    assert final["gate"] is not None
    assert all(not cands[k]["reviews"] and cands[k]["gate"] is None
               for k in ("r1:candidate-a", "r2:candidate-a"))
    # Not "reviews missing": where they run is said instead.
    assert handed["reviews_at"] == ("Reviewed only at the run's final verdict, on its final candidate; "
                                    "this build was handed on to Refine against a rubric")
    assert final["reviews_at"] == ""
    ex = {c["key"]: c for c in lv["execution"]["candidates"]}
    assert ex["r2:candidate-a"]["state"] == "loop_verified" and not ex["r2:candidate-a"]["stopped_before_review"]


# The final verdict (reviews, browser acceptance, the skipped dependency check, final
# checks) is shown on the final loop only.
def test_the_final_verdict_is_on_the_final_loop_only(tmp_path):
    run = composed_run(tmp_path / "runs")
    lh, qr = context_view.loop_strip(run)["phases"]
    assert lh["verdict"] == []
    assert qr["verdict"] == ["2 reviews passed", "Browser acceptance: passed",
                             "dependency check not needed (no dependency manifest changed)",
                             "final checks passed"]


# A hand-off Haskap could not carry is explained from the record, the later loop is not
# started for that reason, and Troubleshooting reports it as a hand-off failure.
def test_a_handoff_haskap_could_not_carry_is_explained(tmp_path):
    run = composed_run(tmp_path / "runs", how="defect")
    info = composition.read(run)
    assert info["defect"].startswith("Haskap could not hand Build in milestones's work to "
                                     "Refine against a rubric")
    # What it could not carry, from the record (never inferred).
    assert info["defect"].endswith("is handed candidate by Build in milestones, which did not "
                                   "record one; it does not start from the run's base instead.")
    assert info["stopped"] is None          # not a stop by the upstream's outcome
    qr = info["phases"][1]
    assert (qr["state"], qr["reason"]) == ("not_started", info["defect"])
    s = troubleshooting.build_run(run)["summary"]
    assert [p["kind"] for p in s["what_failed"] if p["kind"].startswith("workflow")] == ["workflow_handoff"]
    assert s["workflows"]["defect"] == info["defect"]


# A plan of two loops with no hand-offs (an unsupported development version's) is not shown:
# the run page and Troubleshooting refuse it, and a composed plan is shown as usual.
def test_a_two_loop_plan_without_hand_offs_is_unsupported(tmp_path):
    from harness.record import run_build

    run = older_run(tmp_path / "runs")
    assert "several loops without hand-offs" in run_build.unsupported_because(run)
    with pytest.raises(reader.UnreadableRun, match="unsupported development version"):
        reader.live_view(run)
    assert reader.record_restriction(run)["kind"] == "unsupported"
    assert run_build.unsupported_because(composed_run(tmp_path / "runs2")) == ""


# A single-loop run's loop rows keep their outcomes and best candidate and name no
# workflow.
def test_loop_rows_of_a_single_loop_run_are_unchanged(tmp_path):
    from tests.support import due_world as dw

    run = dw.parallel_run(tmp_path / "runs", "run-par")
    rows = execution.loop_rows(run)
    assert {k: (v["outcome"], v["best"]) for k, v in rows.items()} == {
        "candidate-a-b1": ("not better", False), "candidate-b-b2": ("verified", True)}
    assert all(execution.workflow_of(v) is None for v in rows.values())


# ---------------------------------------------------------------- previews

COMPOSED = ["prepare", "long-horizon", "quality-refinement", "browser-validation", "independent-review"]


# Returns the plan preview graph for `stack` from harness.ui.plan_preview.
# Errors: AssertionError when the preview does not answer 200.
def _plan(world, stack):  # noqa: F811
    from harness.ui import plan_preview

    code, g = plan_preview.plan_graph({"stack": stack}, world["cfg"], CONFIG)
    assert code == 200, g
    return g


# The composed preview draws each hand-off (the plan into Build in milestones, its
# candidate into Refine against a rubric's Uses card), the verdict services only after the
# final loop, and the hand-off only from the earlier loop's completed ending.
def test_the_composed_preview_hands_each_artifact_on_and_reviews_only_the_final_loop(world):  # noqa: F811
    g = _plan(world, COMPOSED)
    edges = {e["id"]: e for e in g["edges"]}
    plan_in = edges["handoff:agent:research->state:long-horizon:plan"]
    # A later loop's input: a card in its "Uses" column (as its workflow draws
    # it), the hand-off into it and on from it to the state that adopts it.
    cand_in = edges["handoff:state:long-horizon:checkpoint->io:quality-refinement:in:candidate"]
    cand_on = edges["handoff:io:quality-refinement:in:candidate->state:quality-refinement:produce"]
    card = next(n for n in g["nodes"] if n["id"] == "io:quality-refinement:in:candidate")
    assert (card["label"], card["sub"], card["row"]) == ("Candidate", "From Build in milestones",
                                                       "row:quality-refinement:uses")
    assert plan_in["label"] == "Plan" and "milestone plan" in plan_in["title"]
    assert "adopted as the first version" in cand_in["title"] and cand_on["state"] == "planned"
    services = {n["id"] for n in g["nodes"] if n.get("row") == "row:services"}
    assert {"agent:browser-acceptance", "agent:security-reviewer", "agent:design-reviewer"} <= services
    into = {e["from"] for e in g["edges"] if e["to"] in services and e["kind"] != "delegation"}
    assert into and all(f.startswith("state:quality-refinement:") for f in into), into
    # Handed on only from the earlier loop's completed ending (its other endings are not
    # cards: they end the run there).
    assert "Handed on when it ends completed" in cand_in["title"], cand_in["title"]
    assert not [n for n in g["nodes"] if n["id"].startswith("state:long-horizon:") and n["kind"] == "outcome"]


# Where a candidate is offered, the verdict row has one conditional dependency check fed
# by solid "If deps changed" moves from the reviewers' sources; a report-only stack has
# none.
@pytest.mark.parametrize("stack, drawn", [
    (COMPOSED, True), (["long-horizon", "independent-review"], True),
    (["quality-refinement", "independent-review"], True),
    (["evidence-research"], False)], ids=lambda x: "+".join(x) if isinstance(x, list) else str(x))
def test_the_verdict_row_has_the_conditional_dependency_check_where_a_candidate_is_offered(
        world, stack, drawn):  # noqa: F811
    g = _plan(world, stack)
    dep = [n for n in g["nodes"] if n.get("role") == "dependency_check"]
    if not drawn:
        assert not dep
        return
    [n] = dep
    assert n["row"] == "row:services" and n["conditional"] is True
    assert "dependency manifest" in n["detail"]
    # The step is conditional (its card is dashed, its rule on it); it is one of the reviews, under
    # Haskap's review card with the reviewers, never a conditional line.
    into = [e for e in g["edges"] if e["to"] == n["id"]]
    assert into and not any(e["conditional"] for e in into)
    assert n["parent"] == "verdict:reviews", n
    rev = {e["from"] for e in g["edges"] if e["to"] == "agent:security-reviewer"}
    assert {e["from"] for e in into} == rev == {"verdict:reviews"}


# ---------------------------------------------------------------- the page

# The graph is the whole process (harness/ui/process_graph.py); above
# it one line per workflow and the final verdict; what was handed is on the
# later loop's input card (where its workflow draws what it uses).
STRIP = """
  const box = document.querySelector('#panel-graph [data-part=graph-process-lines]');
  if (!box) return null;
  const fin = box.querySelector('[data-part=graph-loop-final]');
  return {bars: [...box.querySelectorAll('[data-part=graph-process-line]')].map(b => ({bp: b.dataset.blueprint,
            state: b.dataset.state, text: b.innerText,
            final: fin && fin.dataset.blueprint === b.dataset.blueprint ? fin.innerText : ''})),
          hands: [...document.querySelectorAll('#panel-graph svg .g-node[data-kind=io]')]
            .map(t => ({text: t.querySelector('.g-model').textContent, tip: (t.querySelector(':scope > title') || {}).textContent || ''}))};
"""
# Every line fits its column: nothing scrolls sideways, nothing sits past the
# lines' or the graph's edge (the graph is wider than the tab's column on a
# desktop, by design).
FITS = """
  const box = document.querySelector('#panel-graph [data-part=graph-process-lines]');
  const R = e => e.getBoundingClientRect(), b = R(box), pane = R(box.closest('.g-host'));
  const bad = [];
  if (b.left < pane.left - 1 || b.right > pane.right + 1) bad.push(['lines past the graph', b.left, b.right, pane.left, pane.right]);
  for (const e of [box, ...box.querySelectorAll('*')]) {
    const r = R(e);
    if (e.clientWidth && e.scrollWidth > e.clientWidth + 1) bad.push(['wider than shown', e.className, e.scrollWidth, e.clientWidth]);
    if (r.width && (r.left < b.left - 1 || r.right > b.right + 1)) bad.push(['past the edge', e.className, (e.textContent || '').slice(0, 40), r.left, r.right]);
  }
  return {bad, page: document.documentElement.scrollWidth - innerWidth};
"""


# In Chrome at desktop size, the Graph shows one line per loop with the final verdict,
# every line within its column, and the handed candidate on the later loop's input
# card; Activity says the hand-off, Review explains the handed build, and a defect run
# says the later loop did not start.
@pytest.mark.browser
@pytest.mark.parametrize("size", ["desktop"])
def test_the_page_shows_the_chain_the_handoff_and_the_candidates_loop(tmp_path, size):
    from harness.config import load_config
    from harness.ui import server
    from tests.support import signin
    from tests.support.browser import CHROME, Page

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    root = tmp_path / "pr" / "runs"
    run = composed_run(root)
    stopped = composed_run(root, "run-compose-defect", how="defect")
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "pr" / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    w, h = {"desktop": (1440, 960), "phone": (390, 844)}[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)

    # Saves a screenshot labelled with `name` and the size when HASKAP_TEST_SHOTS is
    # set.
    def shot(name):
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            time.sleep(0.4)
            page.shot(SHOTS / f"{name}-{size}-standin.png")
    try:
        signin.open_signed_in(page, base, "/", session=signin.owner_session(base))
        page.js(f"location.hash = '#run/{run.name}/graph';"
                " await until(() => document.querySelector('#panel-graph [data-part=graph-process-lines]'), 20000);"
                " await new Promise(r => setTimeout(r, 500)); return 1")
        got = page.js(STRIP)
        fits = page.js(FITS)
        page.js("document.querySelector('#panel-graph [data-part=graph-process-lines]').scrollIntoView({block: 'start'});"
                " return 1")
        shot("compose-graph")
        page.js(f"location.hash = '#run/{run.name}/activity';"
                " await until(() => [...document.querySelectorAll('#panel-activity *')]"
                ".some(x => /Handed candidate candidate-a-b2/.test(x.textContent)), 20000); return 1")
        act = page.js("const x = [...document.querySelectorAll('#panel-activity li, #panel-activity .tl-row, #panel-activity div')]"
                      ".filter(e => /Handed candidate candidate-a-b2/.test(e.textContent)).pop();"
                      " x.scrollIntoView({block: 'center'}); return x.textContent")
        shot("compose-activity")
        # Review: the handed-on build is an earlier round's candidate, opened in place.
        page.js(f"location.hash = '#run/{run.name}/review';"
                " await until(() => document.getElementById('cand-r2-candidate-a'), 20000);"
                " document.querySelector('[data-part=earlier-rounds]').open = true;"
                " document.getElementById('cand-r2-candidate-a').open = true;"
                " await until(() => document.querySelector('#cand-r2-candidate-a [data-part=cand-workflow]'), 20000);"
                " await new Promise(r => setTimeout(r, 300)); return 1")
        r2 = page.js("return document.querySelector('#cand-r2-candidate-a [data-part=cand-workflow]').innerText")
        assert page.js("return document.querySelector('#cand-r2-candidate-a [data-part=reviews-at] .ck-line').innerText").startswith(
            "Reviewed only at the run's final verdict")
        assert not page.js("return /\\d+ of \\d+ missing/.test(document.getElementById('panel-review').innerText)")
        shot("compose-review-handed")
        page.js(f"location.hash = '#run/{stopped.name}/graph';"
                " await until(() => document.querySelector('#panel-graph [data-part=graph-loop-defect]'), 20000);"
                " await new Promise(r => setTimeout(r, 400)); return 1")
        defect = page.js("return document.querySelector('#panel-graph [data-part=graph-loop-defect]').innerText")
        not_handed = page.js("return [...document.querySelectorAll('#panel-graph [data-part=graph-process-line]')]"
                             ".map(l => [l.dataset.blueprint, l.dataset.state, l.innerText])")
        assert ["quality-refinement", "not_reached"] == not_handed[1][:2], not_handed
        assert "Did not start" in not_handed[1][2], not_handed
        shot("compose-graph-defect")
        assert not page.errors, page.errors
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    assert got is not None
    assert fits["bad"] == [] and fits["page"] <= 0, fits
    lh, qr = got["bars"]
    assert (lh["bp"], lh["state"], qr["bp"], qr["state"]) == ("long-horizon", "completed",
                                                              "quality-refinement", "completed")
    assert "Completed, handed on" in lh["text"] and not lh["final"]
    assert qr["final"].startswith("Final verdict: 2 reviews passed")
    assert [h["text"] for h in got["hands"]] == [f"candidate-a-b2 ({C2[:7]})"], got["hands"]
    assert got["hands"][0]["tip"].startswith("Handed candidate candidate-a-b2"), got["hands"]
    assert "Handed candidate candidate-a-b2" in act
    assert r2.startswith("Built by Build in milestones; handed on to Refine against a rubric"), r2
    assert defect.startswith("Haskap could not hand"), defect
