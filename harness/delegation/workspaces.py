# harness/delegation/workspaces.py
# Purpose: Where a delegated helper works, and how a builder takes its work.
# Used by: harness.delegation, harness.delegation.runner.
#
#   * A builder's helper gets its own worktree, cut from the builder's HEAD with
#     the builder's current files on top (tracked and untracked, deletions
#     applied, symbolic links copied as links, never followed). That state is
#     the helper's base commit, so its work is exactly the diff from it.
#   * integrate() applies that diff to the builder's working tree with a
#     three-way apply. Conflicts are left in the files, as git marks them, and
#     listed for the builder to resolve; nothing is merged silently. Files the
#     builder has not committed are merged file by file from the helper's base
#     instead (merge_files()), because git's three-way apply refuses them. The
#     diff is read from the repository's objects, shared by every worktree of
#     the run's copy, or from the helper's saved record when a resumed run
#     takes over a helper its origin finished.
#   * A helper that is stopped commits what it reached on its own branch,
#     marked interrupted: evidence and a starting point for a rerun, never
#     integrated.
#   * A reviewer's helper works on its own copy of the reviewer's snapshot, so
#     nothing it does reaches what is reviewed or published.
# Every git command runs confined (git_ops._agent_git(), host_git.run_confined()),
# as builders' do.

from __future__ import annotations

import os
import re
import shutil
import tempfile
from pathlib import Path

from harness.runtime import git_ops
from harness.runtime.git_ops import Worktree

# "error: <path>: patch does not apply", and "error: patch failed: <path>:<line>"
# (the second ends its line: the path is not "patch failed").
_REFUSED = re.compile(r"^error: (?:patch failed: )?([^:\n]+?)(?::\d+)?(?:: |$)", re.MULTILINE)
# A three-way apply works through the index, and refuses a file whose index
# entry is not what the target holds: one the target edited and has not
# committed ("does not match index"), or one it created and never added
# ("does not exist in index", "already exists in index").
_INDEX_REFUSAL = re.compile(r"(?:does not match|does not exist in|already exists in) index")


# Returns: The paths git ls-files lists in parent for args (confined).
def _files(parent: Path, *args: str, git_dir: Path | None = None) -> list[str]:
    out = git_ops._agent_git(parent, "ls-files", *args, "-z",
                             writable=(parent, git_dir) if git_dir else ())
    return [f for f in out.split("\0") if f]


# Returns: root/rel when it stays inside root (a symlink judged by where its
#   parent directory resolves), else None.
def _inside(root: Path, rel: str) -> Path | None:
    p = (root / rel)
    try:
        p.resolve().relative_to(root.resolve()) if not p.is_symlink() else \
            p.parent.resolve().relative_to(root.resolve())
    except ValueError:
        return None
    return p


# Creates a worktree for a builder's helper on branch from the builder's HEAD,
# copies the builder's modified and untracked files over it (inside-root paths
# only), applies its deletions, and commits that state when it differs.
# Returns: (the worktree, the base commit the helper's work starts from).
# Errors: git_ops.GitError through git.
def builder_child(*, parent: Path, repo: Path, root: Path, branch: str,
                  node_id: str, parent_label: str) -> tuple[Worktree, str]:
    head = git_ops._agent_git(parent, "rev-parse", "HEAD", writable=()).strip()
    wt = git_ops.create_worktree(repo=repo, root=root, branch=branch, base_ref=head)
    for rel in _files(parent, "-co", "--exclude-standard"):
        src, dst = _inside(parent, rel), _inside(wt.path, rel)
        if src is None or dst is None or not (src.exists() or src.is_symlink()):
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists() or dst.is_symlink():
            dst.unlink()
        if src.is_symlink():
            os.symlink(os.readlink(src), dst)
        elif src.is_file():
            shutil.copy2(src, dst, follow_symlinks=False)
    for rel in _files(parent, "-d"):
        dst = _inside(wt.path, rel)
        if dst is not None and (dst.exists() or dst.is_symlink()):
            dst.unlink()
    status = git_ops._agent_git(wt.path, "status", "--porcelain", writable=(wt.path, wt.git_dir))
    if status.strip():
        base = git_ops.commit_all(worktree=wt, message=(
            f"Starting state from {parent_label}\n\nHaskap-Delegation: {node_id} (base)"))
    else:
        base = head
    return wt, base


# Commits what a builder's helper changed, with a Haskap-Delegation trailer
# (marked interrupted when it was stopped).
# Returns: (tip commit, the files changed since base).
def finish_child(wt: Worktree, *, base: str, node_id: str, parent_label: str,
                 interrupted: bool = False) -> tuple[str, list[str]]:
    status = git_ops._agent_git(wt.path, "status", "--porcelain", writable=(wt.path, wt.git_dir))
    if status.strip():
        git_ops.commit_all(worktree=wt, message=(
            (f"Interrupted delegated work for {parent_label}\n\nHaskap-Delegation: {node_id} "
             "(interrupted)") if interrupted else
            f"Delegated work for {parent_label}\n\nHaskap-Delegation: {node_id}"))
    tip = git_ops._agent_git(wt.path, "rev-parse", "HEAD", writable=()).strip()
    return tip, changed_between(wt.path, base, tip, git_dir=wt.git_dir)


# Returns: The paths that differ between two commits, sorted; [] when either is
#   empty or they are equal.
def changed_between(path: Path, base: str, tip: str, *, git_dir: Path | None = None) -> list[str]:
    if not base or not tip or base == tip:
        return []
    out = git_ops._agent_git(path, "diff-tree", "-r", "--name-only", "--no-commit-id", "-z",
                             base, tip, writable=(path, git_dir) if git_dir else ())
    return sorted({f for f in out.split("\0") if f})


# Returns: The diff from base to tip, binary included, read from the objects;
#   "" when either is empty or they are equal.
# Errors: git_ops.GitError through git.
def patch_between(path: Path, base: str, tip: str, *, git_dir: Path | None = None) -> str:
    if not base or not tip or base == tip:
        return ""
    return git_ops._agent_git(path, "diff-tree", "-p", "--binary", "--no-color", base, tip,
                              writable=(path, git_dir) if git_dir else ())


# Puts an interrupted attempt's changes back into a new helper worktree for it
# to continue from (three-way, left uncommitted).
# Returns: (applied, git's output).
def apply_partial(wt: Worktree, patch: str) -> tuple[bool, str]:
    ok, _conflicts, text = _apply(wt.path, wt.git_dir, patch)
    return ok, text


# Applies patch to target with a confined `git apply --3way`.
# Inputs: plain retries a refusal because the index does not match the working
#   tree as a plain apply.
# Returns: (applied, conflicted or refused paths, git's output); applied is
#   False only when git refused the patch whole.
def _apply(target: Path, git_dir: Path | None, patch: str,
           plain: bool = True) -> tuple[bool, list[str], str]:
    with tempfile.NamedTemporaryFile("w", suffix=".patch", delete=False) as fh:
        fh.write(patch)
        path = fh.name
    try:
        from harness.runtime import host_git

        writable = tuple(p for p in (target, git_dir, Path(path).parent) if p)
        proc = host_git.run_confined(target, "apply", "--3way", "--whitespace=nowarn", path,
                                     writable=writable)
        if plain and proc.returncode != 0 and _INDEX_REFUSAL.search(proc.stdout + proc.stderr):
            # The target has edits it has not committed (a lead that worked
            # before it delegated, or between two integrations): a three-way
            # apply needs the index to match the file, so it refuses. The
            # helper's diff was cut from those very files, so it applies to
            # the working tree as it is; whatever does not is a conflict.
            proc = host_git.run_confined(target, "apply", "--whitespace=nowarn", path,
                                         writable=writable)
    finally:
        Path(path).unlink(missing_ok=True)
    text = (proc.stdout + proc.stderr).strip()
    conflicts = sorted({ln.split(" ", 1)[1].strip() for ln in text.splitlines()
                        if ln.startswith("U ")})
    if proc.returncode == 0:
        return True, conflicts, text or "applied"
    if conflicts:
        return True, conflicts, text
    # Refused whole (git apply changes nothing then): the paths it names
    # are the conflicts, e.g. a file both sides created.
    refused = sorted({m.group(1) for m in _REFUSED.finditer(text)})
    return False, refused, text or f"git apply exited {proc.returncode}"


# Applies a helper's diff (base to tip) to the builder's working tree: read
# from the objects, else the saved patch; falls back to merge_files() when the
# three-way apply is refused because the builder has uncommitted files the diff
# touches.
# Returns: (applied, conflicted paths, message).
def integrate(*, parent: Path, parent_git_dir: Path, base: str, tip: str,
              patch: str = "") -> tuple[bool, list[str], str]:
    # Between the two commits' objects only: no worktree, index or temporary
    # file is involved, so nothing the confinement refuses. The saved diff
    # when the objects are not there.
    try:
        diff = patch_between(parent, base, tip, git_dir=parent_git_dir)
    except git_ops.GitError:
        diff = ""
        if patch.strip():
            return _apply(parent, parent_git_dir, patch)
    if not diff.strip():
        return True, [], "the helper changed nothing"
    ok, conflicts, text = _apply(parent, parent_git_dir, diff, plain=False)
    if not ok and _INDEX_REFUSAL.search(text):
        # The builder has files it has not committed that the helper's diff
        # touches: edited since its last commit, or created and never added
        # (a lead that wrote a file, then had its helper extend it). The
        # helper's base holds those files as they were when it delegated, so
        # each file is merged three ways from there, on the working tree.
        return merge_files(parent, parent_git_dir, base, tip)
    return ok, conflicts, text


# Takes each file the helper changed (base to tip) onto target's working tree
# by itself, tracked or not, without touching the index: the helper's version
# where the file is still as it was at base; a three-way text merge where both
# changed it (conflict markers left); otherwise the target's file is kept and
# the path is a conflict (binary, links, absent, or outside the copy).
# Returns: (True, conflicted paths, a line per file); (False, [], reason) when
#   the helper's change cannot be read.
def merge_files(target: Path, git_dir: Path, base: str,
                tip: str) -> tuple[bool, list[str], str]:
    from harness.runtime import host_git

    work = Path(tempfile.mkdtemp(prefix="haskap-merge-"))
    writable = (target, git_dir, work)

    # Runs git confined in target.
    # Returns: The CompletedProcess.
    # Errors: Raises git_ops.GitError for a non-zero exit when check is set.
    def git(*args: str, check: bool = True):
        proc = host_git.run_confined(target, *args, writable=writable)
        if check and proc.returncode != 0:
            raise git_ops.GitError(f"git {args[0]}: {(proc.stdout + proc.stderr).strip()}")
        return proc

    # Returns: One side of a tree entry: None for an absent file, else (kind, blob
    #   sha or link target).
    def side(mode: str, sha: str):
        if set(mode) == {"0"}:
            return None
        if mode == "120000":
            return ("link", git("cat-file", "blob", sha).stdout)
        if mode == "160000":
            return ("gitlink", sha)
        return ("blob", sha)

    try:
        fields = git("diff-tree", "-r", "--no-commit-id", "--no-renames", "-z",
                     base, tip).stdout.split("\0")
        binary = set()
        for rec in git("diff-tree", "-r", "--no-commit-id", "--no-renames", "--numstat",
                       "-z", base, tip).stdout.split("\0"):
            if rec.startswith("-\t-\t"):
                binary.add(rec[4:])
        took, merged, conflicts, why = [], [], [], {}
        i = 0
        while i + 1 < len(fields) and fields[i].startswith(":"):
            omode, nmode, osha, nsha, _status = fields[i][1:].split(" ")[:5]
            rel = fields[i + 1]
            i += 2
            p = _inside(target, rel)
            if p is None:
                conflicts.append(rel)
                why[rel] = "outside your working copy"
                continue
            try:
                was, now = side(omode, osha), side(nmode, nsha)
                if p.is_symlink():
                    cur = ("link", os.readlink(p))
                elif p.is_file():
                    cur = ("blob", git("hash-object", "--", rel).stdout.strip())
                elif p.exists():
                    cur = ("other", "")
                else:
                    cur = None
                if cur == now:
                    continue
                if cur == was:
                    if now is None:
                        p.unlink()
                    else:
                        git("restore", f"--source={tip}", "--worktree", "--",
                            f":(literal){rel}")
                    took.append(rel)
                    continue
                if (cur is None or now is None or rel in binary
                        or {cur[0], now[0], (was or ("blob",))[0]} != {"blob"}):
                    conflicts.append(rel)
                    why[rel] = ("you and the helper both changed it and it cannot be merged "
                                f"as text; yours is kept, the helper's is {tip[:12]}:{rel}")
                    continue
                texts = []
                for name, blob in (("base", was), ("helper", now)):
                    data = b""
                    if blob:
                        proc = host_git.run_confined_bytes(target, "cat-file", "blob", blob[1],
                                                           writable=writable)
                        if proc.returncode != 0:
                            raise git_ops.GitError(proc.stderr.decode(errors="replace"))
                        data = proc.stdout
                    f = work / f"{len(texts)}-{name}"
                    f.write_bytes(data)
                    texts.append(str(f))
                proc = git("merge-file", "-L", "yours", "-L", "when you delegated",
                           "-L", "helper", "--", rel, *texts, check=False)
                if proc.returncode == 0:
                    merged.append(rel)
                elif 0 < proc.returncode < 128:
                    conflicts.append(rel)
                    why[rel] = "both changed the same lines: conflict markers left in the file"
                else:
                    raise git_ops.GitError((proc.stdout + proc.stderr).strip())
            except (git_ops.GitError, OSError) as exc:
                conflicts.append(rel)
                why[rel] = (f"could not be merged ({str(exc)[:200]}); yours is kept, the "
                            f"helper's is {tip[:12]}:{rel}")
    except git_ops.GitError as exc:
        return False, [], f"could not read the helper's change: {exc}"
    finally:
        shutil.rmtree(work, ignore_errors=True)
    lines = ([f"took {r}" for r in took] + [f"merged {r} with your own edits" for r in merged]
             + [f"U {r}: {why[r]}" for r in conflicts])
    return True, sorted(set(conflicts)), "\n".join(lines) or "the helper changed nothing"


# Returns: A private copy of a reviewer's snapshot for its helper (symlinks
#   copied as links), replacing an earlier copy of the same name.
def reviewer_child(snapshot: Path, node_id: str) -> Path:
    dest = snapshot.parent / f"{snapshot.name}-helper-{node_id}"
    if dest.exists():
        from harness.runtime import protected_fs

        protected_fs.release_under(dest)
        shutil.rmtree(dest)
    shutil.copytree(snapshot, dest, symlinks=True)
    return dest
