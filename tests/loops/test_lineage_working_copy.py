# tests/loops/test_lineage_working_copy.py
# Purpose: Checks the working copy status of a resume whose candidates were built
#   by an earlier run of its lineage.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The resume's own record names no candidate, yet the copy holds the candidate an
# earlier run built and the resume launches it. The copy must be checked (not
# reported as "not needed") and must be restorable from that run's snapshot.

from __future__ import annotations

from harness.record import events
from tests.support import loop_world as lw


# Checks that a resume with no candidate of its own reports its copy "present"
# while the lineage's candidate branch exists, "missing" once it is deleted, and
# that restore() brings back the earlier run's frozen commit. A run in another copy
# does not count.
def test_a_resume_s_working_copy_is_the_one_holding_its_lineage_s_candidates(tmp_path):
    from harness.runtime import git_ops, workcopy_state

    repo = lw.make_repo(tmp_path / "copy", {"README.md": "base\n"})
    base = lw.git(repo, "rev-parse", "HEAD")
    lw.git(repo, "checkout", "-q", "-b", "harness/run-o1-r1/x")
    (repo / "README.md").write_text("built\n")
    lw.git(repo, "commit", "-qam", "c1")
    sha = lw.git(repo, "rev-parse", "HEAD")
    lw.git(repo, "checkout", "-q", "--detach", base)
    runs = tmp_path / "runs"
    o0 = lw.audit_for(runs, "run-o0")
    o1 = lw.audit_for(runs, "run-o1", resumed_from="run-o0")
    o2 = lw.audit_for(runs, "run-o2", resumed_from="run-o1")
    o3 = lw.audit_for(runs, "run-o3", resumed_from="run-o2")
    for d in (o1.dir, o2.dir, o3.dir):
        workcopy_state.record_copy(d, path=repo, origin=repo, base_sha=base, empty_base=False)
    # An older run of the lineage that worked in another copy: its work is not this copy's.
    other = lw.make_repo(tmp_path / "other", {"README.md": "x\n"})
    workcopy_state.record_copy(o0.dir, path=other, origin=other, base_sha=base, empty_base=False)
    o0.record(events.Build(
        ticket_id="T-1", round=1, branch="harness/run-o0-r1/elsewhere", candidate_id="c",
        builder_id="b", model="m", family="f", approach="A1", files=[], lines_changed=0,
        diff_sha256="0" * 64, tests_passed=True, failing_tests=[], flaky_suspected=False,
        base_ref="HEAD", base_is_root=False, secret_findings=[], dependency_changes=[],
        efficacy_outcome="verified", efficacy_detail="", efficacy_already_failing=[],
        unrelated_observations=[], injection_attempt_reported=False, changed_tests=[], helpers=[]))
    frozen = git_ops.freeze(repo=repo, branch="harness/run-o1-r1/x", expect=sha,
                            dest=tmp_path / "frozen")
    workcopy_state.save_candidate(o1.dir, frozen=frozen, sha=sha, run_base=base,
                                  branch="harness/run-o1-r1/x", copy_path=repo,
                                  candidate_id="candidate-a", builder_id="b", round_no=1,
                                  snapshot="", aside_dir=None)
    # The latest run of the lineage committed nothing: its own record has no candidate.
    assert workcopy_state.recorded(o3.dir)["candidates"] == []
    st = workcopy_state.status(o3.dir)
    assert st["state"] == "present" and st["path"] == str(repo), st
    assert workcopy_state.restorable(o3.dir) == ""
    # A copy that lost the lineage's work is missing, not "not needed".
    lw.git(repo, "branch", "-D", "harness/run-o1-r1/x")
    st = workcopy_state.status(o3.dir)
    assert st["state"] == "missing" and "harness/run-o1-r1/x" in st["reason"], st
    got = workcopy_state.restore(o3.dir, copy_root=tmp_path / "restored")
    assert got["restored"][0]["commit"] == sha
