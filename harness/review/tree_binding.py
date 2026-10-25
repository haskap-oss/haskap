# harness/review/tree_binding.py
# Purpose: Binds every review and check of a final verdict to exactly the candidate's commit.
# Used by: harness.agents.sdk_stages, harness.loop.engine, harness.ui.reader, harness.loop.calls,
#   harness.github.publish and 7 other modules.
#
# A resumed loop can reach its final verdict on a candidate the run being
# resumed built: the resumed run takes it up from its saved row and never
# builds it. A snapshot that fell back to the working copy's HEAD (which a run
# keeps at its base) would have the reviewers examine the base and file their
# blocks against a revision they never saw. The rule here:
#   * the commit examined is the reviewed build's own (BuildResult.commit_sha,
#     the loop's recorded commit for the candidate); a candidate with none
#     recorded is not reviewed (never HEAD);
#   * the tree given is compared, file by file, with that commit's tree before
#     anything examines it (verify()): a mismatch raises TreeMismatch, recorded
#     as a Haskap defect and never as the work's failure;
#   * wrong_tree() finds, from the records, reviews that examined another tree
#     (another commit than the loop recorded, or, for a record without a
#     commit, the working copy's checked-out tree), so they are set aside as
#     invalid (WRONG_TREE) and never taken up.

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping, Sequence
from pathlib import Path

WRONG_TREE = "examined the wrong tree: a Haskap defect"
_SAMPLES = 5


# The tree given to a review or check is not the candidate's recorded commit.
# A Haskap defect: no review or check runs on it.
class TreeMismatch(RuntimeError):
    # Stores what was being examined, the candidate, the commit, the detail and the
    # trees, and builds the message.
    def __init__(self, what: str, candidate_id: str, commit: str, detail: str, *,
                 tree: str = "", given: str = ""):
        self.what, self.candidate_id, self.commit = what, candidate_id, commit
        self.detail, self.tree, self.given = detail, tree, given
        super().__init__(
            f"Haskap defect: the tree given to {what} is not {candidate_id or 'the candidate'}'s "
            f"commit{(' ' + commit[:12]) if commit else ''}: {detail}. Nothing was examined on it")


# Returns: host_git.run()'s CompletedProcess for git in repo.
def _git(repo: Path | str, *args: str, binary: bool = False):
    from harness.runtime import host_git

    return host_git.run(repo, *args, binary=binary)


# Returns: ref peeled to an object id of kind ("commit", "tree"), or "" when it
#   names none or git cannot run.
def _peeled(repo: Path | str, ref: str, kind: str) -> str:
    if not ref or repo is None:
        return ""
    try:
        proc = _git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{{kind}}}")
    except Exception:  # noqa: BLE001 - git could not be run: nothing is known
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


# Returns: ref as a full commit id in repo; "" when it holds none.
def commit_of(repo: Path | str, ref: str) -> str:
    return _peeled(repo, ref, "commit")


# The one way Haskap reads a candidate's tree.
# Returns: The tree id commit (or a ref) holds in repo; "" when it cannot be
#   read, which same() never takes for any tree.
def tree_of(repo: Path | str, commit: str) -> str:
    return _peeled(repo, commit, "tree")


# Returns: True when two recorded ids are equal and both known (an unknown ""
#   is never the same as anything, itself included).
def same(a: str, b: str) -> bool:
    return bool(a) and bool(b) and a == b


# Returns: The first of repos that holds commit, or None.
def holder(commit: str, *repos: Path | str | None) -> Path | None:
    for r in repos:
        if r is not None and commit and commit_of(r, commit) == commit:
            return Path(r)
    return None


# Returns: path -> (mode, object id) of every entry in the commit's tree.
# Errors: Raises RuntimeError when git ls-tree fails.
def _entries(repo: Path | str, commit: str) -> dict[str, tuple[str, str]]:
    proc = _git(repo, "ls-tree", "-r", "-z", "--full-tree", commit, binary=True)
    if proc.returncode != 0:
        raise RuntimeError(f"git ls-tree {commit[:12]} failed")
    out: dict[str, tuple[str, str]] = {}
    for rec in proc.stdout.split(b"\0"):
        if not rec:
            continue
        head, _, path = rec.partition(b"\t")
        mode, _kind, oid = head.decode().split(" ")
        out[path.decode("utf-8", "surrogateescape")] = (mode, oid)
    return out


# Returns: The git blob id of data (SHA-256 for 64-character ids, else SHA-1).
def _blob_id(data: bytes, width: int) -> str:
    h = hashlib.sha256() if width == 64 else hashlib.sha1()
    h.update(b"blob %d\0" % len(data))
    h.update(data)
    return h.hexdigest()


# Compares a directory with a commit's tree by blob id (symlinks by target;
# submodules skipped).
# Inputs: strict also lists files present but not in the commit (a checkout's
#   own .git excluded); a check's tree (not strict) may hold what its own runs
#   wrote beside the commit's files.
# Returns: {"missing": [...], "different": [...], "extra": [...]}.
# Errors: RuntimeError through _entries().
def differences(repo: Path | str, commit: str, tree_dir: Path | str, *,
                strict: bool = True) -> dict[str, list[str]]:
    root = Path(tree_dir)
    want = _entries(repo, commit)
    width = len(commit)
    missing, different, extra = [], [], []
    for rel, (mode, oid) in sorted(want.items()):
        if mode == "160000":
            continue                       # a submodule's commit: not a file here
        p = root / rel
        if mode == "120000":
            if not p.is_symlink() or _blob_id(os.readlink(p).encode(), width) != oid:
                (different if p.exists() or p.is_symlink() else missing).append(rel)
            continue
        if not p.is_file() or p.is_symlink():
            missing.append(rel)
            continue
        if _blob_id(p.read_bytes(), width) != oid:
            different.append(rel)
    tracked = set(want)
    for dirpath, dirnames, filenames in os.walk(root) if strict else ():
        rel_dir = os.path.relpath(dirpath, root)
        rel_dir = "" if rel_dir == "." else rel_dir.replace(os.sep, "/") + "/"
        # A checkout's own .git is not part of its tree.
        dirnames[:] = [d for d in dirnames if rel_dir or d != ".git"]
        links = [d for d in dirnames if (Path(dirpath) / d).is_symlink()]
        for name in [*filenames, *links]:
            rel = rel_dir + name
            if rel not in tracked and (rel_dir or name != ".git"):
                extra.append(rel)
    return {"missing": missing, "different": different, "extra": sorted(extra)}


# Returns: differences() in a sentence, with a few sample paths per kind.
def _said(diff: Mapping[str, Sequence[str]]) -> str:
    parts = []
    for k, word in (("different", "differ"), ("missing", "are missing"), ("extra", "are not in it")):
        xs = list(diff.get(k) or ())
        if xs:
            parts.append(f"{len(xs)} file(s) {word} ({', '.join(xs[:_SAMPLES])}"
                         + (", ..." if len(xs) > _SAMPLES else "") + ")")
    return "; ".join(parts)


# Checks that tree_dir holds exactly commit's tree before anything examines it.
# Inputs: ignore names top-level entries the caller adds itself (a reviewer's
#   scratch directory); strict as in differences().
# Returns: The commit's tree id.
# Errors: Raises TreeMismatch when no commit is given, the repository lacks it,
#   an abbreviated id resolves to another commit, or any file is missing,
#   different or (strict) extra; RuntimeError through differences().
def verify(repo: Path | str, commit: str, tree_dir: Path | str, *, what: str,
           candidate_id: str = "", strict: bool = True, ignore: Sequence[str] = ()) -> str:
    full = commit_of(repo, commit)
    if not commit or not full:
        raise TreeMismatch(what, candidate_id, commit,
                           "no commit is recorded for it" if not commit else
                           f"the repository holds no commit {commit[:12]}")
    if len(commit) >= 7 and not full.startswith(commit):
        raise TreeMismatch(what, candidate_id, commit, f"{commit[:12]} names {full[:12]}")
    diff = differences(repo, full, tree_dir, strict=strict)
    diff["extra"] = [x for x in diff["extra"] if x.split("/", 1)[0] not in set(ignore)]
    tree = tree_of(repo, full)
    if any(diff.values()):
        raise TreeMismatch(what, candidate_id, full, _said(diff), tree=tree)
    return tree


# Returns: The commit a review of candidate_id examines: the reviewed build's
#   own (given), else the one this run recorded building, else ""; never HEAD.
def bound_commit(candidate_id: str, given: str, known: Mapping[str, str]) -> str:
    return str(given or known.get(candidate_id) or "")


# ------------------------------------------------- reviews with no commit on their record


# Returns: The run's audit records, or [] when they cannot be read.
def _audit(run_dir: Path) -> list[dict]:
    from harness.record.jsonl import read_jsonl

    try:
        return list(read_jsonl(Path(run_dir) / "audit.jsonl"))
    except Exception:  # noqa: BLE001 - unreadable: nothing to say
        return []


# Finds the reviews a run recorded on a tree that is not their candidate's
# commit (its scrub_verified records). A record naming a commit is invalid
# when that is not the commit the loop's saved state recorded for the
# candidate. A record naming none examined the working copy's checked-out tree:
# it is invalid when no candidate of that round and id was committed in the run
# (its working-state index) and the loop's recorded commit is not the run's
# base.
# Returns: One {round, candidate_id, role, commit, examined, reason} per
#   invalid review (and base for one without a commit).
def wrong_tree(run_dir: Path, audit: Sequence[Mapping] | None = None) -> list[dict]:
    audit = list(audit) if audit is not None else _audit(Path(run_dir))
    from harness.runtime import workcopy_state

    try:
        built = {(int(c.get("round") or 0), str(c.get("candidate_id") or ""))
                 for c in workcopy_state._read(Path(run_dir), workcopy_state.INDEX)
                 if c.get("kind") == "candidate"}
    except Exception:  # noqa: BLE001 - none recorded
        built = set()
    base = next((str(e.get("base_sha") or "") for e in audit if e.get("event") == "working_copy"),
                "")
    # The commit each loop candidate is (its row in the loop's saved state).
    judged: dict[str, str] = {}
    try:
        from harness.loop import state as loop_state

        doc = loop_state.latest(Path(run_dir)) or {}
        judged = {str(c.get("candidate_id")): str(c.get("commit") or "")
                  for c in doc.get("candidates") or () if c.get("candidate_id")}
    except Exception:  # noqa: BLE001 - not a loop run, or unreadable: none known
        judged = {}
    out: list[dict] = []
    for e in audit:
        if e.get("event") != "scrub_verified":
            continue
        key = (int(e.get("round") or 0), str(e.get("candidate_id") or ""))
        role = str(e.get("role") or "")
        commit = judged.get(key[1], "")
        if e.get("commit"):
            # Exported from a commit and compared with its tree: invalid only
            # when that is not the commit the loop recorded for the candidate.
            if commit and e["commit"] != commit:
                out.append({"round": key[0], "candidate_id": key[1], "role": role,
                            "commit": commit, "examined": str(e["commit"]),
                            "reason": WRONG_TREE})
            continue
        if key in built or not commit or (base and commit == base):
            continue
        out.append({"round": key[0], "candidate_id": key[1], "role": role, "commit": commit,
                    "examined": base or "the working copy's checked-out tree",
                    "base": bool(base), "reason": WRONG_TREE})
    return out


# Returns: {(round, candidate_id, role)} of the verdicts wrong_tree() sets
#   aside.
def invalid_verdicts(run_dir: Path, audit: Sequence[Mapping] | None = None) -> set[tuple]:
    return {(w["round"], w["candidate_id"], w["role"]) for w in wrong_tree(run_dir, audit)}
