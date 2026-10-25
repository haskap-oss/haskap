# tests/loops/test_loop_wrong_tree_resume.py
# Purpose: Checks how a loop treats a final verdict made on a tree other than the
#   candidate's commit.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/loops/test_loop_taken_up_candidate.py and tests/ui/test_wrong_tree_ui.py
#   import its helpers.
#
# A check given a tree without the candidate's commit runs nothing and is recorded
# as a Haskap defect. A run whose final reviews were made on the wrong tree (their
# scrub_verified names no commit, as an older build recorded them) shows each of
# those reviews as invalid on the Review tab. Uses stand-in agents.

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from harness.decide import ticket_doc
from harness.loop import engine as le
from harness.loop import state
from harness.loop.judge import Verdict
from harness.record import events
from tests.loops import test_loop_final_checks as fc
from tests.support import loop_world as lw

BLOCK = ("the security_reviewer review blocked: The working copy does not contain the reported "
         "tags implementation: the README has no Tags section.")
ROLES = ("security_reviewer", "architecture_reviewer")


# Returns the final-checks test ticket parsed from test_loop_final_checks.TICKET.
def _ticket():
    return ticket_doc.parse(fc.TICKET)[0]


# Runs a loop on stand-ins whose every final verdict records commitless
# scrub_verified rows and blocking reviews from both reviewers, as an older build
# did when reviewers saw the checked-out tree.
# Returns: (repo, loop outcome, audit log, list of judged (candidate id, commit)).
def _old_build(tmp_path):
    repo = lw.make_repo(tmp_path, {"README.md": "A tool.\n", "rubric/rubric.yaml": fc.RUBRIC})
    judged: list = []
    revisions = [lw.write({"README.md": f"# greet\nRun it ({n}).\n"}) for n in range(1, 6)]
    agents = lw.Standin(repo, builds={"produce": [lw.write({"README.md": "# greet\nRun it.\n"})],
                                      "revise": revisions},
                        calls={"score": [fc._evaluation(9)], "confirm": [fc._evaluation(9)]})
    runs = tmp_path / "runs"
    log = lw.audit_for(runs, "run-w1")
    agents.run_dir = runs / "run-w1"

    # Stand-in final judge: records commitless scrub_verified rows, a blocking verdict
    # per reviewer and a failed gate, and returns a blocked Verdict.
    async def judge_fn(**kw):
        out, rnd = kw["outcome"], kw["round_no"]
        judged.append((out.candidate_id, out.commit))
        for role in ROLES:
            # As the old snapshot recorded it: no commit (it was HEAD's tree).
            log.record(events.ScrubVerified(ticket_id="T-1", round=rnd, candidate_id=out.candidate_id,
                                            role=role, files_scrubbed=0, tokens_checked=0,
                                            verified=True, paths_in_scope=0, paths_out_of_scope=0))
            log.record(events.Verdict(ticket_id="T-1", round=rnd, branch=out.candidate_id,
                                      candidate_id=out.candidate_id, role=role, verdict="block",
                                      model="openai/gpt-6.1-sol", family="openai",
                                      reasoning=BLOCK, checked=[], evidence=None, span_id="",
                                      diff_sha256="0" * 64, presented_sha256="0" * 64,
                                      injection_attempt_detected=False,
                                      partial_set=False, exposure=None, test_changes=[],
                                      test_changes_missing=[], test_changes_unexplained=[],
                                      test_changes_lost=[]))
        log.record(events.Gate(ticket_id="T-1", round=rnd, branch=out.candidate_id, passed=False,
                               failures=["reviewer_consensus", "human_approval"], findings=[]))
        return Verdict(completeness=fc._comp(), reviewed=True, gate_passed=False,
                       gate_failures=["reviewer_consensus", "human_approval"], blocking=[BLOCK])

    out = asyncio.run(le.run(
        ticket=_ticket(), config=lw.Config(repo), config_path=tmp_path / "c.yaml",
        stages=SimpleNamespace(specialists=None), audit=log, run_id="run-w1",
        agents=agents, phases=[fc._phase()], judge_fn=judge_fn))
    (log.dir / "conversations").mkdir(exist_ok=True)
    return repo, out, log, judged


# Records a Build row for the last judged candidate, as the Review tab lists it.
# Returns: the candidate key "r<round>:<candidate id>".
def built(log, judged) -> str:
    cid, _commit = judged[-1]
    rnd = next(r["round"] for r in lw.lines(log, "verdict") if r["candidate_id"] == cid)
    log.record(events.Build(
        ticket_id="T-1", round=rnd, branch=cid, candidate_id=cid, builder_id="producer",
        model="standin-model", family="standin", approach="A1", files=["README.md"],
        lines_changed=2, diff_sha256="0" * 64, tests_passed=True, failing_tests=[],
        flaky_suspected=False, base_ref="HEAD", base_is_root=False, secret_findings=[],
        dependency_changes=[], efficacy_outcome="verified", efficacy_detail="",
        efficacy_already_failing=[], unrelated_observations=[], injection_attempt_reported=False,
        changed_tests=[], helpers=[]))
    return f"r{rnd}:{cid}"


# Checks the tree guard: when the candidate tree is the base's files, no check
# runs, a tree_mismatch and a tool_defect blocker say "Haskap defect", the run ends
# blocked_external and nothing is sent to a builder for repair.
def test_a_check_given_another_tree_than_the_candidate_s_commit_is_refused(tmp_path, monkeypatch):
    from harness.runtime import git_ops

    repo = lw.make_repo(tmp_path, {"README.md": "A tool.\n", "rubric/rubric.yaml": fc.RUBRIC})
    wrong = tmp_path / "base-tree"
    git_ops.export_tree(repo / ".git", lw.git(repo, "rev-parse", "HEAD"), wrong)
    monkeypatch.setattr(git_ops, "candidate_tree", lambda _w: wrong)
    judged: list = []

    # Stand-in judge that records each candidate it is given and passes it.
    async def judge_fn(**kw):
        judged.append(kw["outcome"].candidate_id)
        return Verdict(completeness=fc._comp(), reviewed=True, gate_passed=True, gate_failures=[])

    agents = lw.Standin(repo, builds={"produce": [lw.write({"README.md": "# greet\nRun it.\n"})]},
                        calls={"score": [fc._evaluation(9)], "confirm": [fc._evaluation(9)]})
    log = lw.audit_for(tmp_path / "runs", "run-g1")
    agents.run_dir = tmp_path / "runs" / "run-g1"
    out = asyncio.run(le.run(
        ticket=_ticket(), config=lw.Config(repo), config_path=tmp_path / "c.yaml", stages=None,
        audit=log, run_id="run-g1", agents=agents, phases=[fc._phase()], judge_fn=judge_fn))
    assert judged == []                                   # nothing examined the wrong tree
    [tm] = lw.lines(log, "tree_mismatch")[:1]
    assert tm["examined_by"] == "check" and "README.md" in tm["detail"]
    assert tm["detail"].startswith("Haskap defect: the tree given to the checks of its ")
    doc = state.latest(log.dir)
    assert any(b["cause"] == "tool_defect" and b["detail"].startswith("Haskap defect")
               for b in doc["blockers"])
    assert out.status == "blocked_external"
    assert not lw.lines(log, "repair_requested")          # never sent to a builder


# Checks that the live view marks both wrong-tree blocking reviews of the candidate
# "examined the wrong tree: a Haskap defect".
def test_the_review_tab_marks_each_wrong_tree_review_invalid(tmp_path):
    from harness.ui import reader

    _repo, _out, log, judged = _old_build(tmp_path)
    key = built(log, judged)
    lv = reader.live_view(log.dir)
    [cand] = [c for c in lv["candidates"] if c["key"] == key]
    assert {(r["role"], r["verdict"], r.get("invalid")) for r in cand["reviews"]} == {
        (role, "block", "examined the wrong tree: a Haskap defect") for role in ROLES}
