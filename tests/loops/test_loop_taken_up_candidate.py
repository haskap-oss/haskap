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


# An unreviewed gate (a candidate with no code independent review, so no scrub_verified) names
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
