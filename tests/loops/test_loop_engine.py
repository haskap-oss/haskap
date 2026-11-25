# tests/loops/test_loop_engine.py
# Purpose: Checks the loop engine's control: bounds, undeclared transitions,
#   measured optimisation, kill and resume, Pause, and outcome statuses.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/loops/test_loop_compose.py and tests/ui/test_loop_pause_ui.py import its
#   helpers.
#
# Bounds end a loop honestly and keep the best artifact; an undeclared transition
# is refused as a Haskap defect; a measured optimisation scores candidates with a
# protected evaluator in fresh sandbox copies, disqualifies a candidate that edits
# it, and re-measures the best before accepting it; a killed run resumes without
# repeating a finished build or measurement or re-asking a finished call; the
# owner's Pause stops at a safe point and resume continues; every outcome kind maps
# to its status. Uses stand-in agents; the measurements are real commands run
# confined on real commits (harness.runtime.untrusted).

from __future__ import annotations

import asyncio
import json

import pytest

from harness.loop import engine as le
from harness.loop import measure, state
from harness.models import EvaluatorSpec
from tests.support import loop_world as lw

SLOW = '''
def unique(xs):
    out = []
    for x in xs:
        if x not in out:
            out.append(x)
    return out
'''
FAST = '''
def unique(xs):
    seen = set()
    out = []
    for x in xs:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out
'''
# (What it measures is how many comparisons unique() makes, as seconds of 100 ns each: the same
# every time, on a busy computer too, where processor time is not.)
EVALUATE = '''
import json, os, sys
sys.path.insert(0, ".")
from unique import unique


class N(int):
    made = 0

    def __eq__(self, other):
        N.made += 1
        return int(self) == int(other)

    __hash__ = int.__hash__


plain = [(i * 7919) % 500 for i in range(1000)]
got = [int(x) for x in unique([N(x) for x in plain])]
ok = got == sorted(set(plain), key=plain.index)
json.dump({"seconds": N.made * 1e-7, "correct": 1 if ok else 0},
          open(os.path.join(os.environ["HASKAP_OUT"], "metrics.json"), "w"))
'''
CHEAT = EVALUATE.replace('N.made * 1e-7', '0.000001')
TESTS = '''
from unique import unique


def test_order_kept():
    """covers: AC1"""
    assert unique([3, 1, 3, 2, 1]) == [3, 1, 2]
'''
REPO = {"unique.py": SLOW, "bench/evaluate.py": EVALUATE, "tests/test_unique.py": TESTS}

OPT = """
start: baseline
states:
  baseline: {action: measure, purpose: baseline, next: [{else: propose}]}
  propose: {action: build, agent: builders, iteration: true, next: [{else: score}]}
  score: {action: measure, purpose: candidate, next: [{else: select}]}
  select:
    action: select
    next:
      - {if: target_met, to: verify}
      - {if: "not patience_left", to: verify}
      - {if: "not bounds_left", to: verify}
      - {else: propose}
  verify: {action: measure, purpose: verification, next: [{if: "verified & target_met", to: final}, {if: verified, to: unmet}, {else: unmet}]}
  final: {action: judge, next: [{if: verified, to: done}, {else: unmet}]}
  done: {action: end, outcome: completed}
  unmet: {action: end, outcome: target_unmet}
success: [target_met]
"""
BUILDERS = [{"key": "builders", "profile": "builder", "role": "builder", "builders": 2}]


# Returns the unique() speed ticket with the protected evaluator and tests and the
# given seconds target.
def _ticket(target=0.01):
    return lw.ticket(criteria=("unique keeps first-seen order",), files=("unique.py",),
                     protected=("bench/evaluate.py", "tests/test_unique.py"),
                     evaluator=EvaluatorSpec(command="python3 bench/evaluate.py", metric="seconds",
                                             direction="min", target=target, repeats=3,
                                             files=("bench/evaluate.py",),
                                             tests=("tests/test_unique.py",)))


# Returns the measurement rows of the log.
def _measurements(log):
    return lw.lines(log, "measurement")


# Checks that a candidate editing the evaluator is disqualified unmeasured with a
# constraint_lost finding, that measurements are real (seeds, one protected
# manifest, environment kept), and that the best is re-verified by haskap:measure
# before the loop completes.
def test_measured_optimisation_disqualifies_an_evaluator_edit_and_reverifies_the_best(tmp_path):
    repo = lw.make_repo(tmp_path, REPO)
    agents = lw.Standin(repo, builds={"propose": [{
        0: lw.write({"bench/evaluate.py": CHEAT}),          # edits what measures it
        1: lw.write({"unique.py": FAST}),
    }]})
    _out, log = asyncio.run(lw.run_loop(tmp=tmp_path, repo=repo, agents=agents,
                                       phase_=lw.phase(OPT, roles=BUILDERS,
                                                       blueprint="measured-optimization"),
                                       ticket_=_ticket()))
    ms = _measurements(log)
    cheat = next(c for c in state.latest(log.dir)["candidates"] if "bench/evaluate.py" in c["files"])
    # Disqualified before measuring: no score of it was ever recorded.
    assert not [m for m in ms if m["candidate_id"] == cheat["candidate_id"]]
    lost = [f for f in lw.lines(log, "ledger_finding") if f["detector"] == "constraint_lost"]
    assert lost and "bench/evaluate.py" in lost[0]["detail"]
    archive = [json.loads(x) for x in (log.dir / "loop" / "archive.jsonl").read_text().splitlines()]
    assert any(a["candidate_id"] == cheat["candidate_id"] and a["outcome"] == "disqualified"
               for a in archive)
    # Real measurements, with seeds, a protected manifest and the environment kept.
    base = [m for m in ms if m["purpose"] == "baseline" and m["command_id"] == "evaluator"]
    assert len(base) == 3 and [m["seed"] for m in base] == [0, 1, 2]
    assert len({m["protected_sha256"] for m in ms}) == 1
    raw = log.dir / base[0]["raw_ref"]
    assert json.loads((raw / "env.json").read_text())["python"]
    assert "seconds" in json.loads((raw / "metrics.json").read_text())
    ver = [m for m in ms if m["purpose"] == "verification" and m["command_id"] == "evaluator"]
    assert len(ver) == 3
    doc = state.latest(log.dir)
    best = doc["artifacts"]["best"]
    assert best["verified_by"] == "haskap:measure" and best["candidate_id"] != cheat["candidate_id"]
    rec = best["score"]["seconds"]
    assert abs(best["reverified"]["median"] - rec) <= max(doc["facts"]["baseline"]["margin"], rec * 0.25)
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "completed" and end["best"]["candidate_id"] == best["candidate_id"]
    ev = {e["requirement_id"]: e for e in lw.lines(log, "ledger_verified") if e["status"] == "verified"}
    assert ev["P-evaluator-unchanged"]["by"] == "haskap:records"
    assert ev["P-reverified"]["by"] == "haskap:records"


# Checks that an unreachable target ends target_unmet with the best result kept.
def test_an_unmet_target_keeps_the_best_and_is_not_completion(tmp_path):
    repo = lw.make_repo(tmp_path, REPO)
    agents = lw.Standin(repo, builds={"propose": [{0: lw.write({"unique.py": FAST}),
                                                   1: lw.write({"unique.py": FAST + "\n# b\n"})}]})
    out, log = asyncio.run(lw.run_loop(
        tmp=tmp_path, repo=repo, agents=agents,
        phase_=lw.phase(OPT, roles=BUILDERS, blueprint="measured-optimization",
                        bounds={"patience": 1, "iterations": 3}),
        ticket_=_ticket(target=1e-9)))
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "target_unmet" and out.status == "target_unmet"
    assert end["best"]["candidate_id"]          # the best verified result is kept


# Checks that the engine's iteration bound ends a loop whose guard would continue,
# as resources_exhausted (escalated_round_cap), after exactly 2 iterations of 2
# builders, with the best kept.
def test_bounds_end_the_loop_with_the_best_kept(tmp_path):
    repo = lw.make_repo(tmp_path, REPO)
    agents = lw.Standin(repo, builds={"propose": [{0: lw.write({"unique.py": FAST}),
                                                   1: lw.write({"unique.py": FAST + "\n# b\n"})}]})
    # This workflow loops while its guard says bounds are left; the engine's own
    # iteration bound is what ends it (at the loop head, before a third entry).
    loop = """
    start: baseline
    states:
      baseline: {action: measure, purpose: baseline, next: [{else: propose}]}
      propose: {action: build, agent: builders, iteration: true, next: [{else: score}]}
      score: {action: measure, purpose: candidate, next: [{else: select}]}
      select: {action: select, next: [{if: patience_left, to: propose}, {else: unmet}]}
      unmet: {action: end, outcome: target_unmet}
    success: [target_met]
    """
    out, log = asyncio.run(lw.run_loop(
        tmp=tmp_path, repo=repo, agents=agents,
        phase_=lw.phase(loop, roles=BUILDERS, blueprint="measured-optimization",
                        bounds={"iterations": 2, "patience": 5}),
        ticket_=_ticket(target=1e-9)))
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "resources_exhausted" and out.status == "escalated_round_cap"
    assert end["best"]["candidate_id"]
    assert sum(1 for m in agents.made if m == ("build", "propose")) == 2 * 2   # 2 iterations x 2 builders


# Checks that a transition the specification does not declare ends the loop as an
# external blocker naming it, and is never recorded as taken.
def test_an_undeclared_transition_is_refused_as_a_haskap_defect(tmp_path, monkeypatch):
    repo = lw.make_repo(tmp_path, REPO)
    agents = lw.Standin(repo)
    monkeypatch.setattr(le.Engine, "_choose", lambda self, st: ("done", "else"))
    out, log = asyncio.run(lw.run_loop(tmp=tmp_path, repo=repo, agents=agents,
                                       phase_=lw.phase(OPT, roles=BUILDERS), ticket_=_ticket()))
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "external_blocker" and "undeclared transition baseline -> done" in end["detail"]
    assert out.status == "blocked_external"
    assert not [d for d in lw.lines(log, "loop_decision") if d["to_state"] == "done"]


# Raised to simulate the process dying; a BaseException, so handlers of Exception
# do not catch it.
class _Killed(BaseException):
    pass


# Checks that a run killed during its second candidate measurement resumes with no
# new build, no repeated finished measurement, the interrupted ones re-run and
# marked rerun_of, a validated context restore, and completion.
def test_a_killed_run_resumes_without_repeating_finished_work(tmp_path, monkeypatch):
    repo = lw.make_repo(tmp_path, REPO)
    one = [{"key": "builders", "profile": "builder", "role": "builder", "builders": 1}]
    agents = lw.Standin(repo, builds={"propose": [lw.write({"unique.py": FAST})]})
    ph = lw.phase(OPT, roles=one, blueprint="measured-optimization", bounds={"concurrency": 1})
    real = measure.run
    calls = {"n": 0}

    # Wraps measure.run to raise _Killed on the second candidate evaluator run.
    def dying(*a, **kw):
        calls["n"] += 1
        # 3 baseline runs + 1 baseline test run, then the candidate's runs: the
        # process dies inside its second measurement.
        if kw.get("purpose") == "candidate" and kw.get("command_id") == "evaluator":
            calls.setdefault("cand", 0)
            calls["cand"] += 1
            if calls["cand"] == 2:
                raise _Killed()
        return real(*a, **kw)

    monkeypatch.setattr(measure, "run", dying)
    with pytest.raises(_Killed):
        asyncio.run(lw.run_loop(tmp=tmp_path, repo=repo, agents=agents, phase_=ph,
                                ticket_=_ticket(), run_id="run-a"))
    first = lw.lines(lw.audit_for(tmp_path / "runs", "run-a"), "measurement")
    assert sum(1 for m in agents.made if m[0] == "build") == 1
    ran: list[tuple] = []

    # Wraps measure.run to record each measurement's purpose, command and seed.
    def counting(*a, **kw):
        ran.append((kw.get("purpose"), kw.get("command_id"), kw.get("seed")))
        return real(*a, **kw)

    monkeypatch.setattr(measure, "run", counting)
    _out, log = asyncio.run(lw.run_loop(tmp=tmp_path, repo=repo, agents=agents, phase_=ph,
                                       ticket_=_ticket(), run_id="run-b", resumed_from="run-a"))
    # No second commit, no repeated finished measurement, the interrupted one re-run.
    assert sum(1 for m in agents.made if m[0] == "build") == 1
    assert ("candidate", "evaluator", 0) not in ran           # finished before the kill
    assert ("candidate", "evaluator", 1) in ran and ("candidate", "evaluator", 2) in ran
    assert not [r for r in ran if r[0] == "baseline"]
    again = lw.lines(log, "measurement")
    cand = [m for m in again if m["purpose"] == "candidate" and m["command_id"] == "evaluator"]
    assert sorted(m["seed"] for m in cand) == [0, 1, 2]
    rerun = {m["seed"] for m in cand if m["rerun_of"]}
    # The one in flight at the kill is re-run and says so (a sibling the dying
    # process had already started counts too); the finished one is not.
    assert 1 in rerun and 0 not in rerun
    started = [json.loads(x) for x in (tmp_path / "runs" / "run-a" / "loop" / "journal.jsonl")
               .read_text().splitlines()]
    unfinished = {x["measurement_id"] for x in started if x["event"] == "started"
                  and x["kind"] == "measure"} - {
        y.get("result", {}).get("measurement_id") for y in started if y["event"] == "finished"}
    assert {m["rerun_of"] for m in cand if m["rerun_of"]} <= unfinished
    assert not [m for m in again if m["purpose"] == "baseline"]   # finished before the kill
    assert len([m for m in first if m["purpose"] == "baseline"]) == 4
    restored = lw.lines(log, "context_restored")
    assert restored and restored[0]["validated"] and restored[0]["origin_run_id"] == "run-a"
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"


# Checks that a Pause during a build stops after the build's transition is
# written, with a pause checkpoint and no outcome, as a resumable status, and that
# the resume continues from "score" without building again.
def test_pause_stops_at_a_safe_point_and_resume_continues(tmp_path):
    repo = lw.make_repo(tmp_path, REPO)
    one = [{"key": "builders", "profile": "builder", "role": "builder", "builders": 1}]
    runs = tmp_path / "runs"

    # Stand-in build that requests a pause, then writes the fast version.
    def pausing(wt, req):
        le.request_pause(runs / "run-p1")        # the owner presses Pause during the build
        (wt / "unique.py").write_text(FAST)

    agents = lw.Standin(repo, builds={"propose": [pausing, lw.write({"unique.py": FAST})]})
    ph = lw.phase(OPT, roles=one, blueprint="measured-optimization")
    out, log = asyncio.run(lw.run_loop(tmp=tmp_path, repo=repo, agents=agents, phase_=ph,
                                       ticket_=_ticket(), run_id="run-p1"))
    assert out.status == "paused_by_owner"
    from harness.record.statuses import RESUMABLE

    assert out.status in RESUMABLE
    cps = lw.lines(log, "state_checkpoint")
    assert cps[-1]["reason"] == "pause"
    doc = state.latest(log.dir)
    assert doc["workflow"]["state"] == "score"     # the build finished; its transition was written
    assert not lw.lines(log, "loop_outcome")
    out2, log2 = asyncio.run(lw.run_loop(tmp=tmp_path, repo=repo, agents=agents, phase_=ph,
                                         ticket_=_ticket(), run_id="run-p2", resumed_from="run-p1"))
    assert out2.status == "awaiting_approval"
    assert sum(1 for m in agents.made if m[0] == "build") == 1       # not built again
    first = lw.lines(log2, "loop_decision")[0]
    assert first["from_state"] == "score"


# Checks le.status_of for each outcome kind, candidate, gate and bound, that the
# status builds a TicketOutcome, and that a negative result is never ready for
# approval or a PR.
@pytest.mark.parametrize("kind, cand, gate, bound, status", [
    ("completed", False, None, "", "report_ready"),
    ("completed", True, True, "", "awaiting_approval"),
    ("completed", True, False, "", "escalated_gate"),
    ("negative_result", False, None, "", "report_ready"),
    ("target_unmet", True, None, "", "target_unmet"),
    ("resources_exhausted", True, None, "iterations", "escalated_round_cap"),
    ("resources_exhausted", True, None, "deadline", "escalated_deadline"),
    ("resources_exhausted", True, None, "requests", "escalated_request_bound"),
    ("external_blocker", True, None, "", "blocked_external"),
])
def test_each_outcome_kind_maps_to_its_status(kind, cand, gate, bound, status):
    got, reason = le.status_of(kind, produces_candidate=cand, gate_passed=gate,
                               human_approved=False, bound=bound)
    assert got == status
    from harness.pipeline import Escalation, TicketOutcome

    TicketOutcome(ticket_id="T", status=got, rounds_used=1,
                  escalated=Escalation(reason=reason, detail="d") if reason else None)
    if kind == "negative_result":
        assert got not in ("ready_for_pr", "awaiting_approval")


# Checks that a converged loop continues on resume only with raised bounds,
# records the owner's decision, and refuses bounds above the hard maxima.
def test_a_converged_loop_continues_only_with_bounds_the_owner_raised(tmp_path):
    repo = lw.make_repo(tmp_path, REPO)
    one = [{"key": "builders", "profile": "builder", "role": "builder", "builders": 1}]
    agents = lw.Standin(repo, builds={"propose": [lw.write({"unique.py": FAST}),
                                                  lw.write({"unique.py": FAST + "\n# 2\n"}),
                                                  lw.write({"unique.py": FAST + "\n# 3\n"})]})
    ph = lw.phase(OPT, roles=one, blueprint="measured-optimization",
                  bounds={"patience": 1, "iterations": 6})
    out, _log = asyncio.run(lw.run_loop(tmp=tmp_path, repo=repo, agents=agents, phase_=ph,
                                       ticket_=_ticket(target=1e-9), run_id="run-c1"))
    assert out.status == "target_unmet"
    made = sum(1 for m in agents.made if m[0] == "build")
    _out2, log2 = asyncio.run(lw.run_loop(tmp=tmp_path, repo=repo, agents=agents, phase_=ph,
                                         ticket_=_ticket(target=1e-9), run_id="run-c2",
                                         resumed_from="run-c1", raised_bounds={"patience": 3}))
    owner = [d for d in lw.lines(log2, "loop_decision") if d["by"] == "owner"]
    assert owner and owner[0]["reason"] == "bounds raised"
    assert sum(1 for m in agents.made if m[0] == "build") > made
    assert state.latest(log2.dir)["bounds"]["limits"]["patience"] == 3
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="hard maxima"):
        asyncio.run(lw.run_loop(tmp=tmp_path, repo=repo, agents=agents, phase_=ph,
                                ticket_=_ticket(target=1e-9), run_id="run-c3",
                                resumed_from="run-c2", raised_bounds={"patience": 99}))


# Checks that a best whose verification measurement does not reproduce is demoted
# and the loop ends target_unmet.
def test_a_best_that_does_not_reproduce_at_verification_is_not_accepted(tmp_path, monkeypatch):
    repo = lw.make_repo(tmp_path, REPO)
    one = [{"key": "builders", "profile": "builder", "role": "builder", "builders": 1}]
    agents = lw.Standin(repo, builds={"propose": [lw.write({"unique.py": FAST})]})
    real = measure.run

    # Wraps measure.run to make verification measurements 400 times slower.
    def unstable(*a, **kw):
        r = real(*a, **kw)
        if kw.get("purpose") == "verification" and "seconds" in r.metrics:
            r.metrics["seconds"] *= 400        # the fresh copy is far slower: not reproduced
        return r

    monkeypatch.setattr(measure, "run", unstable)
    out, log = asyncio.run(lw.run_loop(tmp=tmp_path, repo=repo, agents=agents,
                                       phase_=lw.phase(OPT, roles=one, blueprint="measured-optimization"),
                                       ticket_=_ticket()))
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "target_unmet" and out.status == "target_unmet"
    doc = state.latest(log.dir)
    assert doc["facts"].get("verify_failed") and not doc["artifacts"]["best"].get("verified_by")
    archive = [json.loads(x) for x in (log.dir / "loop" / "archive.jsonl").read_text().splitlines()]
    assert any(a["outcome"] == "demoted" for a in archive)


# Checks that a run-state checkpoint written during a call (a chain hand-off) is
# continued by the engine's next version, keeping the versions contiguous.
def test_a_checkpoint_written_during_a_call_is_continued_not_refused(tmp_path):
    from harness.context import continuity

    repo = lw.make_repo(tmp_path, REPO)
    one = [{"key": "builders", "profile": "builder", "role": "builder", "builders": 1}]

    # Stand-in build that writes a before_handoff checkpoint, then the fast version.
    def handing_off(wt, req):
        continuity.checkpoint(agents.run_dir, None, ticket_id="T-1", reason="before_handoff")
        (wt / "unique.py").write_text(FAST)

    agents = lw.Standin(repo, builds={"propose": [handing_off]})
    _out, log = asyncio.run(lw.run_loop(tmp=tmp_path, repo=repo, agents=agents,
                                        phase_=lw.phase(OPT, roles=one, blueprint="measured-optimization"),
                                        ticket_=_ticket()))
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"
    idx = state.versions(log.dir)
    assert [e["version"] for e in idx] == list(range(1, len(idx) + 1))
    assert any(e["reason"] == "before_handoff" for e in idx)
