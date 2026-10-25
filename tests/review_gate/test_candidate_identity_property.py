# tests/review_gate/test_candidate_identity_property.py
# Purpose: Checks that candidate identity is read one way and fails closed: a commit's
#   tree comes only from tree_binding.tree_of, an unreadable tree is unknown ("") and
#   never the same as anything, a check result belongs to the judged candidate only on
#   its round, ids and revision, a validation binds only the current identity (commit
#   and tree), and a change is diffed and hashed one way.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The commit shapes covered: present, a ref, missing, only in another repository
# (unfetched), none, a commit whose tree object is gone, a corrupt commit object, and
# an option-shaped name. Every identity consumer must agree on each.

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.github import publish as pub
from harness.loop import detectors
from harness.loop.calls import BuildOutcome
from harness.loop.engine import Engine
from harness.record import taken_up_candidate as tuc
from harness.record.taken_up import Origin
from harness.review import tree_binding
from harness.runtime import newer_base

KNOWN = ("present", "ref")
CASES = (*KNOWN, "missing", "unfetched", "none", "tree_missing", "corrupt", "option")


# Runs git in `repo` with a fixed author. Returns: stripped stdout.
# Errors: CalledProcessError when git fails.
def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                           *args], check=True, capture_output=True, text=True).stdout.strip()


# Creates a repository at `path` with one commit of f.txt holding `text`.
# Returns: (path, commit sha, tree sha).
def _repo(path: Path, text: str) -> tuple[Path, str, str]:
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    (path / "f.txt").write_text(text)
    _git(path, "add", "-A")
    _git(path, "commit", "-qm", "c")
    return path, _git(path, "rev-parse", "HEAD"), _git(path, "rev-parse", "HEAD^{tree}")


# Returns the loose object file path of `oid` in `repo`.
def _loose(repo: Path, oid: str) -> Path:
    return repo / ".git" / "objects" / oid[:2] / oid[2:]


# Provides one commit shape from CASES, parametrized: a namespace with repo, commit,
# the tree the record holds for it, whether it is known, the case name and tmp dir.
# Side effects: deletes or corrupts git objects for the tree_missing and corrupt cases.
@pytest.fixture(params=CASES)
def shape(request, tmp_path):
    repo, commit, tree = _repo(tmp_path / "repo", "one\n")
    case = request.param
    if case == "ref":
        commit = "refs/heads/main"
    elif case == "missing":
        commit = "e" * 40
    elif case == "unfetched":
        _other, commit, tree = _repo(tmp_path / "other", "only there\n")
    elif case == "none":
        commit = ""
    elif case == "tree_missing":
        _loose(repo, tree).unlink()
    elif case == "corrupt":
        p = _loose(repo, commit)
        p.chmod(0o644)
        p.write_bytes(b"not an object")
    elif case == "option":
        commit = f"--output={tmp_path / 'written'}"
    return SimpleNamespace(repo=repo, commit=commit, tree=tree, known=case in KNOWN,
                           case=case, tmp=tmp_path)


# Checks, per shape, that tree_of, commit_of and same, the loop's no-change rule and
# repeat fingerprints, resume tree checks, review reuse and publish's not_verified all
# treat the tree as known only when it is, and an option-shaped name is never run.
def test_every_identity_consumer_takes_an_unknown_tree_for_no_tree(shape):
    s = shape
    got = tree_binding.tree_of(s.repo, s.commit)
    assert (got == s.tree) is s.known and (got == "") is (not s.known), (s.case, got)
    assert (tree_binding.commit_of(s.repo, s.commit) != "") is (s.known or s.case == "tree_missing")
    assert tree_binding.same(got, got) is s.known
    assert not (s.tmp / "written").exists()           # never read as an option

    # The loop: a build whose commit is its parent's is "no change" only on a
    # tree it read (an unreadable one is not the same as itself).
    ns = SimpleNamespace(repo=s.repo, phase=SimpleNamespace(produces_candidate=True))
    ns._tree_sha = lambda c: Engine._tree_sha(ns, c)
    assert Engine._tree_sha(ns, s.commit) == got
    out = BuildOutcome(candidate_id="c-b1", commit=s.commit)
    out.__dict__["_parent"] = s.commit
    Engine._no_change(ns, out)
    assert (out.commit == "" and bool(out.abstain_reason)) is s.known, s.case

    # Repeats: an attempt on an unreadable base or outcome tree repeats nothing.
    fp = detectors.inputs_fingerprint(assignment="a", base_tree=got, base_commit=s.commit,
                                      focus=["AC1"], strategy="repair", agent="b#0", model="")
    out_fp = detectors.outcome_fingerprint(got, ["AC1"])
    assert bool(fp) is (s.known or s.case == "none") and bool(out_fp) is s.known
    failed = [{"id": "A1", "outcome": "failed", "inputs_fingerprint": fp,
               "outcome_fingerprint": out_fp}]
    assert (detectors.repeat_no_change(failed, outcome=out_fp) is not None) is s.known

    # Resume: an earlier run's results and reviews are kept only for its tree.
    origin = SimpleNamespace(trees={(1, "c"): s.tree})
    assert Origin.same_tree(origin, 1, "c", got) is s.known
    assert newer_base.review_reuse_allowed({(1, "c"): ("base", s.tree)}, 1, "c", "base",
                                           got) is s.known

    # Approval: the branch's commit must hold the tree its reviews examined.
    c = pub.Candidate(run_id="r", status="awaiting_approval", branch="b", base_sha="base",
                      copy_path=s.repo, origin_path=s.repo, diff_sha256="d", commit=s.commit,
                      tree=s.tree)
    assert (pub.not_verified(c, s.commit, got) == "") is s.known, s.case


# ------------------------------------------------------------------ the records

C, T, BR = "a" * 40, "b" * 40, "harness/run-1-r2/abc1234567"


# Returns records of a candidate built in round `rnd` whose reviews examined the
# (commit, tree) pairs in `scrubs`, ending with its gate.
def _built(scrubs=((C, T),), rnd: int = 2) -> list[dict]:
    return [{"event": "working_copy", "base_sha": "0" * 40},
            {"event": "build", "round": rnd, "branch": BR, "candidate_id": "candidate-a",
             "diff_sha256": "f" * 64},
            *({"event": "scrub_verified", "round": rnd, "candidate_id": tuc.loop_id("candidate-a", rnd),
               "role": f"r{i}", "commit": c, "tree": t} for i, (c, t) in enumerate(scrubs)),
            {"event": "gate", "round": rnd, "branch": BR}]


# Returns records of a candidate taken up from run-0 at `commit` and `tree`, reviewed
# there, ending with its gate.
def _taken(commit: str = C, tree: str = T) -> list[dict]:
    return [{"event": "working_copy", "base_sha": "0" * 40},
            {"event": tuc.EVENT, "round": 2, "branch": BR, "candidate_id": "candidate-a-b2",
             "build_candidate_id": "candidate-a", "commit": commit, "tree": tree,
             "diff_sha256": "f" * 64, "base_sha": "0" * 40, "built_in": "run-0"},
            {"event": "scrub_verified", "round": 2, "candidate_id": "candidate-a-b2",
             "commit": commit, "tree": tree},
            {"event": "gate", "round": 2, "branch": BR}]


RECORDS = {"built": _built(), "taken_up": _taken(),
           "built_unreviewed": _built(scrubs=()),
           "built_two_commits": _built(scrubs=((C, T), ("c" * 40, T))),
           "loop_id_only": [{"event": "scrub_verified", "round": 2, "candidate_id": "candidate-a-b2",
                             "commit": C}, {"event": "gate", "round": 2, "branch": "candidate-a-b2"}]}


# Checks, per record kind, the judged candidate's round, how it was made and its
# commit, that a result belongs only on its round, candidate and revision (any revision
# only when no review named a commit), and that the last result decides.
@pytest.mark.parametrize("kind", list(RECORDS))
def test_a_result_belongs_only_to_its_round_candidate_and_revision(kind):
    j = tuc.judged(RECORDS[kind])
    assert j["round"] == 2 and j["how"] == {"built": "built", "taken_up": "taken_up",
                                            "built_unreviewed": "built",
                                            "built_two_commits": "built"}.get(kind, "")
    commit_known = kind in ("built", "taken_up", "loop_id_only")
    assert (j["commit"] == C) is commit_known and bool(j["commit"]) is commit_known
    for cid in ("candidate-a", "candidate-a-b2"):
        for rev in (C, "", "c" * 40):
            rec = {"round": 2, "candidate_id": cid, "revision": rev}
            why = tuc.belongs(rec, j)
            # Its own commit, or (no review named one) any: never "" or another
            # when a commit was reviewed, never anything when several were.
            ok = (rev == C) if commit_known else kind == "built_unreviewed"
            assert (why == "") is ok, (kind, cid, rev, why)
            assert tuc.belongs({**rec, "round": 1}, j) == "round"
            assert tuc.belongs({**rec, "candidate_id": "candidate-b"}, j) == "candidate"
    # The one rule both publish and reassess read: the last result decides.
    rows = [*RECORDS[kind][:-1],
            {"event": "specialist_checked", "role": "browser_acceptance", "round": 2,
             "candidate_id": "candidate-a", "revision": C, "outcome": "passed"},
            {"event": "specialist_checked", "role": "browser_acceptance", "round": 2,
             "candidate_id": "candidate-a", "revision": "", "outcome": "passed"}]
    _i, rec, why = tuc.result_of(rows, j, "browser_acceptance")
    assert rec["revision"] == "" and (why == "") is (kind == "built_unreviewed"), (kind, why)


# Checks that a validation bound with the current identity matches, and that an older
# record, no record, another identity version or a changed or unknown bound field does
# not; a candidate with any unknown identity field never binds, not even to a record
# that says the same nothing.
@pytest.mark.parametrize("kind", ["built", "taken_up"])
def test_a_validation_binds_only_the_current_identity_of_the_judged_candidate(kind):
    raw = RECORDS[kind]
    j = tuc.judged(raw)
    bound = tuc.bound(j)
    assert bound["identity"] == tuc.IDENTITY and (bound["commit"], bound["tree"]) == (C, T)
    assert tuc.not_bound(bound, j) == ""
    old = {k: bound[k] for k in ("branch", "diff_sha256", "base_sha")}
    shapes = {"older_record": old, "none": {}, "other_version": {**bound, "identity": "1"},
              **{f"{k}_changed": {**bound, k: "9" * 40} for k in tuc.BOUND},
              **{f"{k}_unknown": {**bound, k: ""} for k in tuc.BOUND}}
    for name, recorded in shapes.items():
        assert tuc.not_bound(recorded, j), name
    # Unknown on both sides: "" never equals "", commit and tree included.
    for k in tuc.BOUND:
        blank = {**j, k: ""}
        why = tuc.not_bound(tuc.bound(blank), blank)
        assert why == f"the candidate's {tuc._WORD[k]} cannot be told from the record", (k, why)
    # No gate: nothing to bind, nothing claimed.
    assert tuc.judged([]) == {} and tuc.not_bound({}, {}) == ""


# Checks that loop_id and loop_parts round-trip and that other names have no loop
# parts.
@pytest.mark.parametrize("n", [0, 1, 7, 12])
def test_one_loop_id_names_a_build_and_its_round(n):
    cid = tuc.loop_id("candidate-a", n)
    assert tuc.loop_parts(cid) == ("candidate-a", n)
    assert tuc.loop_parts("candidate-a") is None and tuc.loop_parts("harness/x-b") is None


# ------------------------------------------------------------------ the change

CHANGES = {
    "edit": lambda wt: (wt / "f.txt").write_text("two\n"),
    "binary": lambda wt: (wt / "b.bin").write_bytes(bytes(range(256))),
    "rename": lambda wt: (wt / "f.txt").rename(wt / "g.txt"),
    "nothing": lambda wt: None,
}


# Checks, per change kind (edit, binary, rename, none), that the staged diff, the
# loop's diff_between and a clean-room diff_between with its own git runner give one
# hash, file list and line count, and that an unknown commit raises GitError.
@pytest.mark.parametrize("change", list(CHANGES))
def test_a_committed_change_is_read_and_hashed_one_way(tmp_path, change):
    from harness.runtime import git_ops, host_git
    from tests.support import probes

    repo, base, _tree = _repo(tmp_path / "repo", "one\n")
    wt = git_ops.create_worktree(repo=repo, root=tmp_path / "wts", branch="cand", base_ref=base)
    for k, v in (("user.name", "t"), ("user.email", "t@t")):
        _git(wt.path, "config", k, v)
    CHANGES[change](wt.path)
    staged = probes.capture_diff(worktree=wt)
    _git(wt.path, "commit", "-qm", "c", "--allow-empty")
    sha = _git(wt.path, "rev-parse", "HEAD")
    room = tmp_path / "room.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(repo), str(room)], check=True)
    loop = git_ops.diff_between(repo, base, sha)
    ran: list = []
    clean = git_ops.diff_between(tmp_path / "unused", base, sha,
                                 git=lambda *a: ran.append(a) or host_git.run(room, *a))
    assert len(ran) == 3                                    # its runner, never another git
    for d in (loop, clean):
        assert (d.sha256, d.files, d.lines_changed) == (
            staged.sha256, staged.files, staged.lines_changed), change
    assert bool(loop.patch) is (change != "nothing") and loop.sha256
    with pytest.raises(git_ops.GitError):
        git_ops.diff_between(repo, base, "e" * 40)
