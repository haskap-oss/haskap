# tests/loops/test_loop_taken_up_candidate.py
# Purpose: Checks that a resumed loop judging a candidate an earlier run built
#   records where that candidate is, and that its gate names that branch; a resume that
#   took the build up from the loop journal passes its post-run validation and is approvable.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The first run builds its candidate on a real branch named as the build stage
# names them (harness/<run>-r<n>/<hash>), noted in the loop journal, and is killed
# while the candidate is judged; its resume judges that candidate without building
# it.

from __future__ import annotations

import asyncio
import hashlib
import subprocess
from types import SimpleNamespace

import pytest

from harness.decide import integrity
from harness.loop import engine as le
from harness.loop.judge import Verdict, as_build
from harness.record import events
from harness.runtime.host_git import DIFF_FLAGS
from tests.loops import test_loop_final_checks as fc
from tests.loops import test_loop_wrong_tree_resume as wt
from tests.support import loop_world as lw


# Stand-in agents that build as loop_world.Standin does and put each committed
# build on a branch named as the build stage names them.
class Branching(lw.Standin):
    # Runs the stand-in build and, when it committed, sets out.branch and points that
    # branch at the commit.
    async def build(self, req):
        out = await super().build(req)
        if out.commit:
            run = getattr(self, "run_dir", None)
            rid = run.name if run is not None else "run-x"
            out.branch = f"harness/{rid}-r{self._n}/{hashlib.sha1(out.candidate_id.encode()).hexdigest()[:10]}"
            lw.git(self.repo, "branch", "-f", out.branch, out.commit)
        return out


# Raised by a stand-in judge to simulate the process dying; a BaseException, so
# handlers of Exception do not catch it.
class _Killed(BaseException):
    pass


# Runs "run-w1", which builds one candidate and is killed while it is judged.
# Returns: (repo, audit log, list of judged (candidate id, commit)).
def _killed_at_judging(tmp_path):
    repo = lw.make_repo(tmp_path, {"README.md": "A tool.\n", "rubric/rubric.yaml": fc.RUBRIC})
    agents = Branching(repo, builds={"produce": [lw.write({"README.md": "# greet\nRun it.\n"})]},
                       calls={"score": [fc._evaluation(9)], "confirm": [fc._evaluation(9)]})
    runs = tmp_path / "runs"
    log = lw.audit_for(runs, "run-w1")
    agents.run_dir = runs / "run-w1"
    judged: list = []

    # Stand-in judge that records the candidate and raises _Killed.
    async def judge_fn(**kw):
        judged.append((kw["outcome"].candidate_id, kw["outcome"].commit))
        raise _Killed()

    with pytest.raises(_Killed):
        asyncio.run(le.run(
            ticket=wt._ticket(), config=lw.Config(repo), config_path=tmp_path / "c.yaml",
            stages=SimpleNamespace(specialists=None), audit=log, run_id="run-w1",
            agents=agents, phases=[fc._phase()], judge_fn=judge_fn))
    assert agents.made[0] == ("build", "produce") and len(judged) == 1
    return repo, log, judged


# Checks that the resume builds nothing, judges the earlier candidate on its
# branch and commit, records candidate_taken_up with the git diff hash approval
# uses, its tree and run of origin, and that integrity.candidate_in reads the real
# branch and diff hash.
def test_the_taken_up_candidate_and_its_gate_name_the_branch_its_build_made(tmp_path):
    repo, old, judged = _killed_at_judging(tmp_path)
    cid, commit = judged[-1]
    branch = next(r["result"]["branch"] for r in lw.lines(SimpleNamespace(
        path=old.dir / "loop" / "journal.jsonl")) if r.get("event") == "finished"
        and isinstance(r.get("result"), dict) and r["result"].get("candidate_id") == cid)
    assert branch.startswith("harness/run-w1-r")
    seen: list = []
    runs = tmp_path / "runs"
    log2 = lw.audit_for(runs, "run-w2", resumed_from="run-w1")

    # Stand-in judge that records the build's identity and a gate naming its branch,
    # as the real judge does, and passes it pending human approval.
    async def judge_fn(**kw):
        b = as_build(kw["outcome"])
        seen.append((b.candidate_id, b.branch, b.commit_sha))
        # As the real judge records it: its gate names the build's branch.
        log2.record(events.Gate(ticket_id="T-1", round=kw["round_no"], branch=b.branch,
                                passed=False, failures=["human_approval"], findings=[]))
        return Verdict(completeness=fc._comp(), reviewed=True, gate_passed=True,
                       gate_failures=["human_approval"])

    agents2 = Branching(repo)
    agents2.run_dir = runs / "run-w2"
    out2 = asyncio.run(le.run(
        ticket=wt._ticket(), config=lw.Config(repo), config_path=tmp_path / "c.yaml",
        stages=SimpleNamespace(specialists=None), audit=log2, run_id="run-w2",
        resumed_from="run-w1", agents=agents2, phases=[fc._phase()], judge_fn=judge_fn))
    assert out2.status == "awaiting_approval", out2
    assert agents2.made == []                            # nothing built here
    assert seen == [(cid, branch, commit)]
    [t] = lw.lines(log2, "candidate_taken_up")
    # Hashed as approval hashes it: git's own diff from the run's base.
    patch = subprocess.run(["git", "-C", str(repo), "diff", *DIFF_FLAGS, t["base_sha"], commit, "--"],
                           capture_output=True, text=True, check=True).stdout
    assert "README.md" in patch
    assert t["diff_sha256"] == hashlib.sha256(patch.encode()).hexdigest()
    assert (t["candidate_id"], t["branch"], t["commit"], t["built_in"]) == (cid, branch, commit, "run-w1")
    assert t["tree"] == lw.git(repo, "rev-parse", f"{commit}^{{tree}}")
    # What the post-run record and approval read: the real branch and a non-empty diff.
    raw = lw.lines(log2)
    assert integrity.candidate_in(raw) == {"identity": "2", "branch": branch,
                                           "diff_sha256": t["diff_sha256"], "base_sha": "",
                                           "commit": commit, "tree": t["tree"]}


# Resumes "run-w1" as "run-w2" with a judge that records each candidate's branch.
# Returns: (audit log of run-w2, list of branches judged).
def _resume(tmp_path, repo):
    runs = tmp_path / "runs"
    log2 = lw.audit_for(runs, "run-w2", resumed_from="run-w1")
    seen: list = []

    # Stand-in judge that records the build's branch and passes it pending approval.
    async def judge_fn(**kw):
        seen.append(as_build(kw["outcome"]).branch)
        return Verdict(completeness=fc._comp(), reviewed=True, gate_passed=True,
                       gate_failures=["human_approval"])

    agents2 = Branching(repo)
    agents2.run_dir = runs / "run-w2"
    asyncio.run(le.run(
        ticket=wt._ticket(), config=lw.Config(repo), config_path=tmp_path / "c.yaml",
        stages=SimpleNamespace(specialists=None), audit=log2, run_id="run-w2",
        resumed_from="run-w1", agents=agents2, phases=[fc._phase()], judge_fn=judge_fn))
    return log2, seen


# Checks that when the build's branch was moved off the commit, the resume judges
# the candidate with no branch (the build's branch falls back to the candidate id)
# and records no candidate_taken_up.
def test_a_branch_that_no_longer_holds_the_commit_is_never_named(tmp_path):
    repo, old, judged = _killed_at_judging(tmp_path)
    cid, commit = judged[-1]
    branch = next(r["result"]["branch"] for r in lw.lines(SimpleNamespace(
        path=old.dir / "loop" / "journal.jsonl")) if r.get("event") == "finished"
        and isinstance(r.get("result"), dict) and r["result"].get("candidate_id") == cid)
    lw.git(repo, "branch", "-f", branch, f"{commit}~1")
    log2, seen = _resume(tmp_path, repo)
    assert seen == [cid]
    assert lw.lines(log2, "candidate_taken_up") == []


# Stand-in agents whose builds are on a harness candidate branch, as Branching's, named by
# commit (a step's builds share one round counter).
class StepBranching(lw.Standin):
    # Runs the stand-in build and, when it committed, points its branch at the commit.
    async def build(self, req):
        out = await super().build(req)
        if out.commit:
            out.branch = (f"harness/{self.run_dir.name}-r{self._n}/"
                          f"{hashlib.sha1(out.commit.encode()).hexdigest()[:10]}")
            lw.git(self.repo, "branch", "-f", out.branch, out.commit)
        return out


# Runs the CAD steps (tests/loops/test_composed_steps.py) as run_id with a final judge whose
# first verdict fails on the tests check and which records a gate naming the build's branch, as
# the real judge does; a resumed run records its working copy first, as harness.cli does.
# Returns: the audit log.
def _cad_steps(tmp_path, repo, agents, *, run_id, judge, resumed_from=""):
    from harness.subscription import request_limit
    from tests.loops import test_composed_steps as cs

    runs = tmp_path / "runs"
    log = lw.audit_for(runs, run_id, resumed_from=resumed_from)
    log.record(events.WorkingCopy(path=str(repo), origin=str(repo), reused=True,
                                  base_sha=lw.git(repo, "rev-list", "--max-parents=0", "HEAD")))
    agents.run_dir = runs / run_id
    request_limit.configure(limit=None, run_dir=runs / run_id)

    # The final judge: its verdict, after a gate record naming the judged build's branch.
    async def gating(**kw):
        log.record(events.Gate(ticket_id="T-1", round=kw["round_no"], branch=as_build(kw["outcome"]).branch,
                               passed=False, failures=["human_approval"], findings=[]))
        return await judge(**kw)

    asyncio.run(le.run(ticket=lw.ticket(criteria=(cs.HEIGHT,), new=("cad/model.py",)),
                       config=lw.Config(repo), config_path=tmp_path / "c.yaml", stages=None,
                       audit=log, run_id=run_id, resumed_from=resumed_from, agents=agents,
                       phases=[cs._phase([cs.CAD_BUILDER, cs.CAD_LOOKER])], judge_fn=gating))
    return log


# The shape of a real Design a CAD part resume: the run paused at the builder's answer about its repair
# commit, and the resume took that build up from the loop journal (no build in this run, no
# span of the configured builder). The resume records where that candidate is, so its post-run
# validation, with the builder counted as invoked through the take-up, binds the candidate and
# passes: approval is offered. A configured builder that never built anything still fails it.
def test_a_resume_that_took_its_build_up_from_the_journal_is_approvable(tmp_path, monkeypatch):
    from harness.agents import cad_view_tool
    from harness.cad import check as cad_check
    from harness.decide import postrun
    from harness.github import publish
    from harness.record import taken_up_candidate
    from harness.subscription import request_limit
    from tests.loops import test_composed_steps as cs

    monkeypatch.setattr(cad_check, "for_engine", cs._passed_check)
    monkeypatch.setattr(cad_view_tool, "review_params",
                        lambda run_dir, candidate, artifacts: {"candidate": candidate})
    judge, judged = cs._tests_then_passing()
    paused = request_limit.ScopePaused("limit", "Paused at the request limit: stand-in.",
                                       call={"role": "builder", "send": "new"}, used=78, limit=80)
    repo = lw.make_repo(tmp_path, {"README.md": "base\n"})
    first = StepBranching(repo, builds={"s1": [lw.write({"cad/model.py": "PARTS = [1]\n"}),
                                               lw.write({"cad/model.py": "PARTS = [2]\n",
                                                         "pytest.ini": "[pytest]\n"})]},
                          calls={"s1": [cs._said("model"), paused], "s2": [cs.ACCEPT]},
                          model="anthropic/claude-sonnet-5")
    with pytest.raises(request_limit.ScopePaused):
        _cad_steps(tmp_path, repo, first, run_id="run-c1", judge=judge)
    again = StepBranching(repo, builds={"s1": [lw.abstaining("Already meets the task.")]},
                          calls={"s1": [cs._said("model, repaired")], "s2": [cs.ACCEPT]},
                          model="anthropic/claude-sonnet-5")
    again._n = 10
    log = _cad_steps(tmp_path, repo, again, run_id="run-c2", judge=judge, resumed_from="run-c1")
    assert ("build", "s1") not in again.made and lw.lines(log, "build") == []
    raw = lw.lines(log)
    j = taken_up_candidate.judged(raw)
    assert j["how"] == "taken_up" and j["commit"] == judged[-1] and j["built_in"] == "run-c1"

    # Post-run validation as harness.cli records it, with one configured builder that made no
    # span here (its builds are the origin's).
    builder = SimpleNamespace(id="builder-x", llm=SimpleNamespace(model="m"))
    config = SimpleNamespace(builders=(builder,), roles={}, security_reviewers=(),
                             architecture_reviewers=())
    violations = postrun.check_slot_invocation(config, [], postrun.skipped_stages(raw), {},
                                               postrun.taken_up_slots(config, raw))
    assert violations == []
    log.record(events.TicketOutcome(ticket_id="T-1", status="awaiting_approval", rounds_used=2))
    log.record(events.PostrunResult(**integrity.result_fields(log.dir, [])))
    assert integrity.state(log.dir)["state"] == integrity.PASSED, integrity.state(log.dir)
    assert publish.not_approvable(log.dir) == ""

    # A second configured builder that never built anything is still never invoked.
    two = SimpleNamespace(**{**vars(config), "builders": (builder, SimpleNamespace(
        id="builder-y", llm=SimpleNamespace(model="m")))})
    got = postrun.check_slot_invocation(two, [], postrun.skipped_stages(raw), {},
                                        postrun.taken_up_slots(two, raw))
    assert {v.invariant for v in got} == {"model-slot-never-invoked"}
    assert "builder-y" in " ".join(v.detail for v in got)


# An unreviewed gate (a CAD candidate: no code independent review, so no scrub_verified) names
# the candidate it judged, and that is the candidate the post-run validation binds; a reviewed
# gate's commit still comes from its reviews only.
def test_an_unreviewed_gate_names_the_candidate_it_judged():
    from harness.record import taken_up_candidate

    build = {"event": "build", "branch": "b-r1", "round": 1, "candidate_id": "candidate-a",
             "diff_sha256": "d"}
    gate = {"event": "gate", "round": 1, "branch": "b-r1", "reviewed": False,
            "commit": "c" * 40, "tree": "t" * 40}
    j = taken_up_candidate.judged([build, gate])
    assert (j["how"], j["commit"], j["tree"]) == ("built", "c" * 40, "t" * 40)
    j = taken_up_candidate.judged([build, {**gate, "reviewed": True}])
    assert (j["commit"], j["tree"]) == ("", "")
