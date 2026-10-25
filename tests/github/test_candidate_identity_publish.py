# tests/github/test_candidate_identity_publish.py
# Purpose: Checks that approval and publishing act on exactly the candidate the run's checks
#   examined, for a candidate built in the run, against real git: a bare repository standing
#   in for GitHub and the REST stand-in answering from its refs
#   (tests/support/github_world.py).
# Used by: pytest (scripts/run_tests.py collects it).
# The candidate is bound to the commit its reviews examined (their scrub_verified records).
#   The approval record names that commit, its tree and its evidence, and the final commit
#   GitHub receives holds exactly the reviewed tree. A repository with no GitHub origin has no
#   publishing destination and nothing is pushed. Every way the binding can break, for this
#   candidate and a taken-up one, is in tests/github/test_approval_matrix.py.

from __future__ import annotations

import pytest

from harness.github import publish as pub
from harness.github.record import read_publication
from harness.github.remote import repo_of
from harness.record import events, truthful
from tests.support import audit_fixture as af
from tests.support.github_world import FULL, _publish, git

CID = "candidate-a"


# Returns: a verified ScrubVerified record for role on candidate CID, naming commit (the
#   world's tip and its tree by default; another commit gets a dummy tree) in round rnd.
def _scrub(w, role: str, *, commit: str | None = None, rnd: int = 1) -> events.ScrubVerified:
    c = commit or w["tip"]
    tree = git(w["copy"], "rev-parse", f"{c}^{{tree}}") if commit is None else "d" * 40
    return events.ScrubVerified(ticket_id="T-1", round=rnd, candidate_id=CID, role=role,
                                files_scrubbed=0, tokens_checked=4, verified=True, paths_in_scope=1,
                                paths_out_of_scope=0, commit=c, tree=tree)


# Returns: a blocking browser_acceptance SpecialistChecked record for round rnd with
#   outcome, on revision (the world's tip by default).
def _check(w, rnd: int, outcome: str = "passed", revision: str | None = None):
    return events.SpecialistChecked(
        ticket_id="T-1", round=rnd, stage="acceptance", role="browser_acceptance",
        profile="browser-acceptance@1", revision=revision or w["tip"], outcome=outcome,
        authority="blocking", blocking=outcome == "failed", summary=outcome, candidate_id=CID)


# Writes and validates a run that built the world's candidate itself, with its reviews
#   (scrubs), extra checks, a gate that waits for human approval, and an awaiting_approval
#   outcome. With required, its workflow requires the blocking browser acceptance check.
# Returns: the run directory.
def _run(w, name: str, *, scrubs=None, checks=(), gate_round: int = 1, origin=None,
         required: bool = False) -> object:
    from harness.record.jsonl import read_jsonl
    from harness.workflow import definition as wf

    run_dir = w["tmp"] / "runs" / name
    run_dir.mkdir(parents=True)
    start = {}
    if required:
        start["workflow_sha256"] = wf.save(run_dir, {"version": wf.CURRENT, "parameters": {
            "stack": ["implement", "browser-validation"], "agents": {}},
            "slots": [{"id": "browser-acceptance", "role": "browser_acceptance",
                       "authority": "blocking", "profile": "browser-acceptance@1"}]})
    built = next(e for e in read_jsonl(w["run_dir"] / "audit.jsonl") if e.get("event") == "build")
    b = af.build(branch=w["wt"].branch, round=gate_round, candidate_id=CID).model_copy(
        update={"diff_sha256": built["diff_sha256"], "files": built["files"]})
    scrubs = [_scrub(w, r, rnd=gate_round) for r in ("security_reviewer", "architecture_reviewer")] \
        if scrubs is None else scrubs
    af.write(run_dir, af.run_start(objective="fix total", **start),
             events.WorkingCopy(path=str(w["copy"]), origin=str(origin or w["clone"]),
                                base_sha=w["base_sha"], reused=False),
             events.Plan(tickets=[{"id": "T-1", "problem": "total() adds one",
                                   "definition_of_done": "total([1,2]) == 3"}], ticket_path=""),
             b, *scrubs, *checks,
             *[af.verdict(branch=w["wt"].branch, round=gate_round, role=r, candidate_id=CID,
                          diff_sha256=built["diff_sha256"], reasoning="Correct.\nMore.")
               for r in ("security_reviewer", "architecture_reviewer")],
             events.Gate(ticket_id="T-1", round=gate_round, branch=w["wt"].branch, passed=False,
                         failures=["human_approval"],
                         findings=[{"check": "tests", "passed": True, "detail": "suite passed"},
                                   {"check": "human_approval", "passed": False,
                                    "detail": "human approval required and not recorded"}]),
             af.outcome("awaiting_approval"), af.run_end())
    af.validated(run_dir)
    return run_dir


# Returns: _publish's result for the world with run_dir as its run.
def _pub(w, run_dir, **kw):
    return _publish({**w, "run_dir": run_dir}, **kw)


# Asserts that the stand-in has no haskap/ branch and no pull request, and that the run's
#   publication records are at most one failed attempt that pushed nothing.
def _nothing_pushed(w, run_id: str) -> None:
    assert git(w["bare"], "branch", "--list", "haskap/*") == ""
    assert w["fake"].pulls == []
    recs = read_publication(run_id)
    assert [r["event"] for r in recs] in ([], ["failed"])
    assert all(r.get("pushed_nothing") for r in recs)


# Checks that the approval record names the candidate's commit, tree and id with its gate,
#   reviews and required check as evidence, that GitHub's branch is a final commit of that tree
#   with the reviewed file contents, and that the run's pages claim nothing the records do not
#   back.
def test_approval_names_the_exact_commit_tree_and_evidence_and_pushes_those_files(world):
    w = world
    run_dir = _run(w, "run-a", checks=[_check(w, 1)], required=True)
    c = pub.candidate_of(run_dir, w["where"])
    tree = git(w["copy"], "rev-parse", f"{w['tip']}^{{tree}}")
    assert (c.commit, c.tree, c.candidate_id) == (w["tip"], tree, CID)
    assert _pub(w, run_dir)["state"] == "published"
    [approved] = [r for r in read_publication("run-a") if r["event"] == "approved"]
    assert (approved["candidate_commit"], approved["tree"], approved["candidate_id"]) == (
        w["tip"], tree, CID)
    ev = approved["evidence"]
    assert ev["gate_round"] == 1 and ev["gate_branch"] == w["wt"].branch
    assert sorted((r["role"], r["verdict"], r["commit"], r["tree"]) for r in ev["reviews"]) == [
        ("architecture_reviewer", "pass", w["tip"], tree),
        ("security_reviewer", "pass", w["tip"], tree)]
    assert ev["checks"] == [{"role": "browser_acceptance", "outcome": "passed",
                             "revision": w["tip"]}]
    # What GitHub received is the reviewed tree, file for file, in the approved final commit.
    assert git(w["bare"], "rev-parse", "refs/heads/haskap/run-a") == approved["final_commit"]
    assert git(w["bare"], "rev-parse", "refs/heads/haskap/run-a^{tree}") == tree
    assert git(w["bare"], "show", "haskap/run-a:src/app.py") == \
        git(w["copy"], "show", f"{w['tip']}:src/app.py") == "def total(xs):\n    return sum(xs)"
    # And the run's pages say published only now, backed by the record.
    assert truthful.unbacked(run_dir, destination=FULL) == []


# Checks that a practice repository without a GitHub origin is still approved: the run page and
#   graph say there is no publishing destination and offer the approval (nothing is published),
#   publishing is refused as no_remote and pushes nothing, and Approve (stages.approve_local)
#   records the approval of exactly the checked candidate, pushes nothing, creates no remote and
#   leaves the run finished as "Approved. Nothing published."; a repeated press records nothing
#   new, and a run whose repository has a GitHub origin is refused it.
def test_a_repository_with_no_github_origin_is_approved_and_nothing_is_pushed(world):
    import subprocess

    from harness.github import stages
    from harness.ui import reader, run_graph

    w = world
    practice = w["tmp"] / "practice"
    subprocess.run(["git", "clone", "-q", str(w["clone"]), str(practice)], check=True,
                   capture_output=True)
    git(practice, "remote", "remove", "origin")
    remotes = {p: git(p, "remote", "-v") for p in (practice, w["copy"])}
    assert remotes[practice] == ""
    run_dir = _run(w, "run-f", origin=practice)
    dest = repo_of(practice, base=w["git_base"])
    assert dest is None
    lv = reader.live_view(run_dir, destination=dest)
    assert lv["eligibility"]["state"] == "no_destination"
    assert lv["eligibility"]["label"] == "Change ready. No publishing destination configured."
    assert "no GitHub origin, so nothing is published" in lv["eligibility"]["next"]
    assert (lv["phase"]["phase"], lv["phase"]["action"]) == ("awaiting", "approve")
    ms = {m["id"]: m["state"] for m in lv["milestones"]}
    assert ms["approval"] != "passed" and ms["publish"] != "passed"
    graph = run_graph.build(run_dir, destination=dest)
    [approve] = [n for n in graph["nodes"] if n["id"] == "step:approve"]
    assert approve["state"] == "waiting" and approve.get("result") not in ("Approved", "Published")
    assert truthful.unbacked(run_dir, view=lv, graph=graph) == []
    with pytest.raises(pub.PublishRefused) as exc:
        _pub(w, run_dir)
    assert exc.value.kind == "no_remote"
    _nothing_pushed(w, "run-f")

    c = pub.candidate_of(run_dir, w["where"])
    req = {"candidate_id": c.candidate_id, "candidate_commit": c.commit,
           "candidate_tree": c.tree, "request_id": "al-1"}
    out = stages.approve_local(run_dir, req, where=w["where"], git_base=w["git_base"])
    assert out["ok"] and not out["repeated"]
    rec = out["record"]
    assert (rec["event"], rec["candidate_commit"], rec["candidate_tree"]) == (
        "approved_locally", w["tip"], c.tree)
    assert out["approval"]["state"] == "approved_locally"
    assert out["approval"]["can"]["request_changes"] and not out["approval"]["can"]["approve"]
    assert stages.approve_local(run_dir, req, where=w["where"],
                                git_base=w["git_base"])["repeated"] is True
    assert [r["event"] for r in read_publication("run-f")] == ["approved_locally"]
    with pytest.raises(pub.PublishRefused) as exc:
        stages.approve_local(run_dir, {**req, "request_id": "al-2"}, where=w["where"],
                             git_base=w["git_base"])
    assert exc.value.kind == "already_approved"
    assert git(w["bare"], "branch", "--list", "haskap/*") == "" and w["fake"].pulls == []
    assert {p: git(p, "remote", "-v") for p in (practice, w["copy"])} == remotes
    lv = reader.live_view(run_dir, destination=dest)
    assert (lv["phase"]["phase"], lv["phase"]["action"]) == ("finished", "")
    assert "Nothing is published" in lv["phase"]["next"]
    graph = run_graph.build(run_dir, destination=dest)
    [approve] = [n for n in graph["nodes"] if n["id"] == "step:approve"]
    assert approve["state"] == "completed"
    assert truthful.unbacked(run_dir, view=lv, graph=graph) == []

    # A repository with a GitHub origin publishes: approving without publishing is refused.
    other = _run(w, "run-g")
    c2 = pub.candidate_of(other, w["where"])
    with pytest.raises(pub.PublishRefused) as exc:
        stages.approve_local(other, {"candidate_id": c2.candidate_id,
                                     "candidate_commit": c2.commit, "candidate_tree": c2.tree,
                                     "request_id": "al-3"}, where=w["where"],
                             git_base=w["git_base"])
    assert exc.value.kind == "has_destination"
    assert read_publication("run-g") == []
