# tests/loops/test_loop_evidence_resume.py
# Purpose: Checks that record evidence (records:protected, records:scope,
#   records:dependencies) reads the same after a pause and a resume.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A resumed long-horizon loop can judge a candidate from an exported tree
# (loop/trees/<commit>, no repository). The records are read through the run's
# lineage: its working copy (where the candidates' commits are), the task base, the
# loop's frozen manifest, the candidate's committed tree and the change from the
# task base. On stand-in agents, with every check run by Haskap:
# * with a working copy recorded, as the CLI records one in every run and every
#   resume, the three record checks give the same answers before and after;
# * with none (a candidate seen only as its exported tree), records:protected is
#   still shown, from the frozen manifest and the tree itself;
# * a dependency criterion is never passed on a change that could not be read.

from __future__ import annotations

import asyncio
import json
import re

from harness.loop import engine as le
from harness.models import CriterionCheck
from harness.record import events
from tests.loops.test_loop_workflows_run import FIX, _apply, _phase, _repo, _ticket
from tests.support import loop_world as lw

EXTRA = ("tests/test_acceptance.py remains unchanged throughout the project.",
         "Only notes/ and tests/ change.",
         "The implementation introduces no third-party dependencies.")
CHECKS = (CriterionCheck(id="AC4", verify_by="records:protected", paths=("tests/test_acceptance.py",)),
          CriterionCheck(id="AC5", verify_by="records:scope", paths=("notes", "tests")),
          CriterionCheck(id="AC6", verify_by="records:dependencies", scope="none"))


# Opens a run's audit log, records run_resumed when it resumes `resumed_from`, and
# records the working copy unless `copy` is False.
# Returns: the audit log.
def _start(runs, run_id, repo, *, resumed_from="", copy=True):
    log = lw.audit_for(runs, run_id, resumed_from=resumed_from)
    if resumed_from:
        log.record(events.RunResumed(resumed_from=resumed_from, conversations="", detail=""))
    if copy:
        # What the CLI records in every run, a resume included.
        log.record(events.WorkingCopy(path=str(repo), origin=str(repo),
                                      base_sha=lw.git(repo, "rev-parse", "HEAD"),
                                      reused=bool(resumed_from)))
    return log


# Runs the notes-cli long-horizon loop as "run-a", paused during milestone 2, then
# resumed as "run-b", with extra record criteria and checks added to the ticket.
# Inputs: copy is True (both runs record the working copy), False (neither) or
# "origin" (only run-a).
# Returns: ([outcome a, outcome b], [log a, log b]).
def _go(tmp_path, *, copy, checks=CHECKS, extra=EXTRA):
    f = FIX / "notes-cli"
    repo = _repo(tmp_path, f / "repo")
    inc = f / "increments"
    plan = json.loads((f / "milestones.json").read_text())
    plan["milestones"][0]["requirement_ids"] += [f"AC{4 + i}" for i in range(len(extra))]
    runs = tmp_path / "runs"

    # Stand-in build: applies the milestone's recorded diff, and requests a pause on
    # run-a while building milestone 2.
    def by_milestone(wt, req):
        m = re.search(r"Milestone: M(\d)", req.brief)
        n = int(m.group(1)) if m else 1
        if n == 2:
            le.request_pause(runs / "run-a")       # the owner presses Pause during milestone 2
        _apply(inc / {1: "m1-add.diff", 2: "m2-list.diff", 3: "m3-search.diff"}[n])(wt, req)

    agents = lw.Standin(repo, calls={"plan": [plan]},
                        builds={"increment": [by_milestone], "repair": [by_milestone]})
    t = _ticket(f / "ticket.md")
    ticket = t.model_copy(update={"acceptance_criteria": (*t.acceptance_criteria, *extra),
                                  "criteria_checks": checks})
    outs, logs = [], []
    for run_id, origin in (("run-a", ""), ("run-b", "run-a")):
        log = _start(runs, run_id, repo, resumed_from=origin,
                     copy=copy is True or (copy == "origin" and not origin))
        agents.run_dir = runs / run_id
        outs.append(asyncio.run(le.run(ticket=ticket, config=lw.Config(repo),
                                       config_path=tmp_path / "c.yaml", stages=None, audit=log,
                                       run_id=run_id, resumed_from=origin, agents=agents,
                                       phases=[_phase("long-horizon")])))
        logs.append(log)
    return outs, logs


# Returns the entries for criterion `cid` from every completeness row of the log.
def _criteria(log, cid):
    return [next(c for c in d["criteria"] if c["id"] == cid) for d in lw.lines(log, "completeness")]


# Checks that with a working copy recorded, AC4 to AC6 are covered by
# haskap:records before and after the resume, the protected file reads as
# unchanged, and the resumed run judged an exported tree without a stall.
def test_record_evidence_reads_the_same_after_a_pause_and_a_resume(tmp_path):
    (first, _second), (a, b) = _go(tmp_path, copy=True)
    assert first.status == "paused_by_owner", first
    assert lw.lines(b, "loop_outcome")[-1]["kind"] == "completed", lw.lines(b, "loop_outcome")
    for cid in ("AC4", "AC5", "AC6"):
        before, after = _criteria(a, cid), _criteria(b, cid)
        assert before and after, cid
        assert {c["status"] for c in before} == {c["status"] for c in after} == {"covered"}, (
            cid, [c["notes"] for c in after])
        assert {c["verified_by"] for c in after} == {"haskap:records"}
    prot = next(e for e in _criteria(b, "AC4")[0]["evidence"] if e["kind"] == "execution")
    assert prot["facts"][0].startswith("tests/test_acceptance.py: unchanged (sha256 ")
    assert "could not be read" not in json.dumps(_criteria(b, "AC4"))
    # The resumed run judged a candidate built before the pause, from its exported tree.
    assert any(p.name for p in (tmp_path / "runs" / "run-b" / "loop" / "trees").iterdir())
    assert not lw.lines(b, "stall_diagnosed")


# Checks that with no working copy recorded, the protected-input criterion is
# still covered from the candidate's committed tree after the resume.
def test_without_a_working_copy_the_protected_input_is_still_shown_after_the_resume(tmp_path):
    (_first, _second), (_a, b) = _go(tmp_path, copy=False, checks=CHECKS[:1], extra=EXTRA[:1])
    after = _criteria(b, "AC4")
    assert after and {c["status"] for c in after} == {"covered"}, [c["notes"] for c in after]
    # Read from the candidate's own committed tree, not only from the measurements.
    prot = next(e for e in after[0]["evidence"] if e["kind"] == "execution")
    assert prot["facts"][0].startswith("tests/test_acceptance.py: unchanged (sha256 "), prot
    assert lw.lines(b, "loop_outcome")[-1]["kind"] == "completed"


# Checks that a resumed run whose own records name no working copy finds its
# origin's through run_resumed, and all three record criteria are covered.
def test_a_resumed_run_reads_the_working_copy_its_origin_recorded(tmp_path):
    (_first, _second), (_a, b) = _go(tmp_path, copy="origin")
    assert not lw.lines(b, "working_copy")
    for cid in ("AC4", "AC5", "AC6"):
        after = _criteria(b, cid)
        assert after and {c["status"] for c in after} == {"covered"}, (
            cid, [c["notes"] for c in after])


# Checks that dependency_row gives passed None, "could not be read", for a build
# whose files are known but whose patch is empty.
def test_a_dependency_criterion_is_never_passed_on_a_change_it_could_not_read():
    from types import SimpleNamespace

    from harness.decide import execution_evidence as ee
    from harness.models import Diff

    # Files known, the patch not (a candidate rebuilt from its recorded row).
    build = SimpleNamespace(gate_diff=Diff(patch="", files=("requirements.txt",), lines_changed=1),
                            worktree_path="", commit_sha="c" * 40)
    row = ee.dependency_row([], ticket_id="T-1", build=build, scope="none")
    assert row["passed"] is None and row["detail"] == "the candidate's change could not be read"
