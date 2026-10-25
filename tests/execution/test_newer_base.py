# tests/execution/test_newer_base.py
# Purpose: Checks harness.runtime.newer_base: a paused run keeps its base when the origin moves
#   on, a candidate's change is carried onto the newer commit with conflicts named, reviews are
#   reused only for the same base and tree, and the notice that names both commits.
# Used by: pytest (scripts/run_tests.py collects it).
# Runs on real repositories through the git paths a run takes, using the paused fixture of
# tests/storage/test_workcopy_state.py (a candidate with an edit, a new file, a deletion and a
# backup set aside). The whole journey through the page is in
# tests/storage/test_origin_moved_during_pause.py.

from __future__ import annotations

from pathlib import Path

import pytest

from harness.runtime import git_ops, newer_base, repo_copy, workcopy_state
from tests.storage.test_workcopy_state import _git, paused  # noqa: F401 - fixture


# Writes files into origin and commits them with message.
# Returns: the new HEAD sha.
def _advance(origin: Path, files: dict[str, str], message: str = "upstream") -> str:
    for name, text in files.items():
        (origin / name).write_text(text)
    _git(origin, "add", "-A")
    _git(origin, "commit", "-qm", message)
    return _git(origin, "rev-parse", "HEAD")


# A resumed copy is prepared at the recorded base, not the origin's newer HEAD, with the
#   candidate at its recorded commit; a copy with no recorded base starts at the origin's HEAD.
def test_a_resume_keeps_its_base_when_the_origin_moved(paused):  # noqa: F811
    a = workcopy_state.recorded(paused["run_dir"])["copy"]["base"]
    b = _advance(paused["origin"], {"NEWS.md": "moved on\n"})
    kept = newer_base.base_to_keep(paused["run_dir"])
    assert kept == {"base": a, "empty_base": False}
    copy = repo_copy.prepare(origin=paused["origin"], copy_root=paused["tmp"] / "copies",
                             run_id="run-r", path=paused["copy"], **kept)
    try:
        assert (copy.base_sha, copy.origin_head) == (a, b)
        assert _git(copy.path, "rev-parse", "HEAD") == a
        # The candidate is still there, at its recorded commit.
        assert _git(copy.path, "rev-parse", paused["branch"]) == paused["sha"]
        assert workcopy_state.verify(copy.path, workcopy_state.recorded(paused["run_dir"])) == ""
    finally:
        repo_copy.release(copy.path)
    # Without a recorded base, a new copy starts at the origin's HEAD.
    fresh = repo_copy.prepare(origin=paused["origin"], copy_root=paused["tmp"] / "copies2",
                              run_id="run-f")
    try:
        assert fresh.base_sha == fresh.origin_head == b
    finally:
        repo_copy.release(fresh.path)


# A recorded base that the origin's rewritten history no longer contains raises CopyError and
#   leaves no copy behind.
def test_a_base_the_origin_rewrote_away_is_refused_not_replaced(paused, tmp_path):  # noqa: F811
    a = workcopy_state.recorded(paused["run_dir"])["copy"]["base"]
    # A new copy (none to reuse) of an origin whose history no longer has A.
    origin = paused["origin"]
    _git(origin, "checkout", "-q", "--orphan", "rewritten")
    _git(origin, "commit", "-qm", "history rewritten")
    _git(origin, "branch", "-D", "main")
    _git(origin, "branch", "-m", "main")
    _git(origin, "reflog", "expire", "--expire=now", "--all")
    _git(origin, "gc", "-q", "--prune=now")
    with pytest.raises(repo_copy.CopyError, match="no longer in"):
        repo_copy.prepare(origin=origin, copy_root=tmp_path / "elsewhere", run_id="run-x",
                          base=a)
    assert not any((tmp_path / "elsewhere").iterdir()), "a copy that is of no use was left"


# carry applies the files that do not conflict, names the conflicting one and shows the earlier
#   change in the brief; a tampered patch and a commit other than the origin's HEAD are refused.
def test_the_earlier_change_is_carried_where_clean_and_conflicts_are_named(paused, tmp_path):  # noqa: F811
    origin = paused["origin"]
    b = _advance(origin, {"pages.py": "def pages(n, per):\n    return max(1, n // per)\n",
                          "NEWS.md": "moved on\n"})
    rows = newer_base.carry(paused["run_dir"], origin, b, copy_path=paused["copy"],
                            out_dir=tmp_path / "carried")
    [row] = rows
    assert row["conflicts"] == ["pages.py"] and not row["clean"]
    assert sorted(row["applied"]) == ["NOTES.md", "legacy.py"] and not row["error"]
    # Applied by the builder's confined git onto a worktree at B: the new file
    # and the deletion carried, the conflicting file as on B.
    copy = repo_copy.prepare(origin=origin, copy_root=tmp_path / "c", run_id="run-n")
    try:
        wt = git_ops.create_worktree(repo=copy.path, root=copy.worktree_root,
                                     branch="harness/run-n-r1/0000000000")
        newer_base.apply_carried(wt, {**row, "dir": str(tmp_path / "carried")})
        assert (wt.path / "NOTES.md").read_text() == "Pages round up.\n"
        assert not (wt.path / "legacy.py").exists()
        assert (wt.path / "pages.py").read_text().endswith("max(1, n // per)\n")
        assert (wt.path / "NEWS.md").exists()
        brief = newer_base.brief({**row, "dir": str(tmp_path / "carried"), "from_base_sha": "a" * 40,
                                  "base_sha": b})
        assert "pages.py" in brief and "-(-n // per)" in brief      # the earlier change shown
    finally:
        repo_copy.release(copy.path)
    # A patch whose digest does not match is not applied.
    (tmp_path / "carried" / row["patch"]).write_bytes(b"tampered")
    with pytest.raises(newer_base.NewerBaseError, match="digest"):
        newer_base.apply_carried(wt, {**row, "dir": str(tmp_path / "carried")})
    # A commit other than the origin's HEAD is refused.
    with pytest.raises(newer_base.NewerBaseError, match="moved again"):
        newer_base.carry(paused["run_dir"], origin, "f" * 40)


# With no conflicting upstream change, every changed file is applied and the carry is clean.
def test_a_clean_carry_applies_the_whole_change(paused, tmp_path):  # noqa: F811
    b = _advance(paused["origin"], {"NEWS.md": "unrelated\n"})
    [row] = newer_base.carry(paused["run_dir"], paused["origin"], b, out_dir=tmp_path / "c")
    assert row["clean"] and sorted(row["applied"]) == ["NOTES.md", "legacy.py", "pages.py"]


# A review is reusable only for the recorded base and tree of that round's candidate; a
#   round with nothing recorded is allowed.
def test_a_review_is_reused_only_of_the_same_candidate(paused):  # noqa: F811
    scopes = newer_base.candidate_scopes(paused["run_dir"])
    rec = paused["rec"]
    assert scopes == {(1, "cand-a"): (rec["base"], rec["tree"])}
    ok = newer_base.review_reuse_allowed
    assert ok(scopes, 1, "cand-a", rec["base"], rec["tree"])
    assert not ok(scopes, 1, "cand-a", "b" * 40, rec["tree"])          # another base
    assert not ok(scopes, 1, "cand-a", rec["base"], "c" * 40)          # another tree
    assert ok(scopes, 2, "cand-a", "b" * 40, "c" * 40)                 # nothing recorded


# An interrupted run whose origin moved on gets a notice naming its base, the origin's HEAD,
#   the commits ahead and the subject, without a start-again offer when no definition is saved;
#   a running or decided run, or an origin that has not moved, gets none.
def test_the_notice_names_both_commits_for_a_paused_run(paused):  # noqa: F811
    run_dir = paused["run_dir"]
    (run_dir / "audit.jsonl").write_text(
        '{"event": "run_start", "ticket_path": "", "objective": "fix pages", "resumed_from": ""}\n'
        '{"event": "ticket_outcome", "status": "interrupted"}\n')
    assert newer_base.notice(run_dir, {"outcome": {"status": "interrupted"}}) is None
    a = workcopy_state.recorded(run_dir)["copy"]["base"]
    newer_base._HEAD_CACHE.clear()
    b = _advance(paused["origin"], {"NEWS.md": "moved on\n"}, "a newer commit")
    n = newer_base.notice(run_dir, {"outcome": {"status": "interrupted"}})
    assert (n["base"], n["origin_head"], n["ahead"], n["subject"]) == (a, b, 1, "a newer commit")
    assert n["paused"] and not n["continued"]
    # No saved definition: starting again is not offered, and says why.
    assert not n["start_again"]["enabled"] and "definition" in n["start_again"]["reason"]
    assert newer_base.notice(run_dir, {"running": True}) is None
    # A run that ended with a decision is not paused: no notice.
    assert newer_base.notice(run_dir, {"outcome": {"status": "awaiting_approval"}}) is None

