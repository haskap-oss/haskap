# harness/runtime/git_ops.py
# Purpose: Git worktrees for builders, candidate commits, frozen candidates, and diffs computed from git, not reported by agents.
# Used by: harness.checks.deps, harness.host.apply, harness.host.checks, harness.host.graph.
# Builders' git worktrees, candidate commits, frozen candidates, exported trees and diffs.
# Worktree isolation is a thin wrapper over git worktree. Diff facts (file list, line
# counts, the patch whose sha256 approvals compare) are computed here from git, never
# reported by an agent, so a builder cannot understate its own change. git in the working
# copy or a worktree, or reading objects from one, runs confined (_agent_git); git in a repository
# only the harness writes (a frozen candidate) runs through host_git.run.

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import stat
import sys
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from harness.models import Diff
from harness.runtime import file_lock, host_git
from harness.runtime.host_git import EMPTY_TREE, GitError

__all__ = ["GitError"]


# Debris a test run leaves behind. `git add -A` honours .gitignore, but a
# repository that does not ignore its own build artifacts would otherwise have
# them staged, counted against the gate's diff-size limits, and shipped into
# the patch a reviewer reads. Excluded explicitly so the harness does not
# depend on every target repo having a well-formed .gitignore.
#
# `glob` magic: without it a pathspec is an fnmatch pattern, and
# `**/node_modules/**` needs a "/" before the name, so a top-level
# `node_modules/`, `<name>.egg-info/`, `.ruff_cache/`, `.pytest_cache/` or
# `x.pyc` would be staged into the candidate (only nested ones excluded). With
# it, `**/` also matches no directory at all.
_ARTIFACT_GLOBS: tuple[str, ...] = (
    "**/__pycache__/**",
    "**/*.py[cod]",
    "**/.pytest_cache/**",
    "**/.ruff_cache/**",
    "**/.mypy_cache/**",
    "**/*.egg-info/**",
    "**/node_modules/**",
    ".coverage",
    "**/.DS_Store",
)
_ARTIFACT_EXCLUDES: tuple[str, ...] = tuple(f":(exclude,glob){g}" for g in _ARTIFACT_GLOBS)


# Whether a relative "/"-separated path is debris a commit leaves out (_ARTIFACT_GLOBS): a
# compiled Python file, .DS_Store, a top-level .coverage, or anything under __pycache__,
# .pytest_cache, .ruff_cache, .mypy_cache, node_modules or a *.egg-info directory.
def is_generated(path: str) -> bool:
    parts = [p for p in str(path).split("/") if p]
    if not parts:
        return False
    name = parts[-1]
    return (name.endswith((".pyc", ".pyo", ".pyd")) or name in (".DS_Store",)
            or path == ".coverage"
            or any(p in ("__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache",
                         "node_modules") or p.endswith(".egg-info") for p in parts[:-1]))


# Runs git confined (host_git.run_confined) in the working copy or a worktree, whose config,
# attributes and .git pointers builders can write.
# Inputs: writable is all that git, or a filter or driver the repository names, may change;
#   () for a read; readable is what else they may read (a worktree's git_dir); extra_env is
#   added to its environment.
# Returns: stdout (not stripped).
# Errors: GitError on a non-zero exit when check; ConfinementRefused, GitUnsafe through
#   host_git.run_confined.
def _agent_git(repo: Path, *args: str, writable: tuple[Path, ...] = (), readable: tuple[Path, ...] = (),
               check: bool = True, extra_env: dict[str, str] | None = None) -> str:
    proc = host_git.run_confined(repo, *args, writable=writable, readable=readable,
                                 **({"extra_env": extra_env} if extra_env else {}))
    return _printed(proc, repo, args) if check else proc.stdout


# Returns: What ``proc``, git with ``args`` in ``repo``, printed. Errors: GitError when it failed.
def _printed(proc, repo: Path, args: Sequence[str]) -> str:
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed in {repo}: {proc.stderr.strip()}")
    return proc.stdout


# Returns the working copy's git directory as <repo resolved>/.git, never by asking git in
# it: a .git file an agent rewrote would otherwise choose what becomes writable.
# Errors: GitError when .git is missing or is not a real directory (a link or a file).
def copy_git_dir(repo: Path) -> Path:
    git_dir = Path(repo).resolve() / ".git"
    info = git_dir.lstat() if os.path.lexists(git_dir) else None
    if info is None or not stat.S_ISDIR(info.st_mode):
        raise GitError(f"{repo} has no .git directory of its own")
    return git_dir


# Returns the branch name harness/<run_id>/<token>, where token is the first 10 hex digits of
# sha256("<run_id>:<builder_id>"). Stable within a run, and the builder id does not appear
# in it. Not secret: anyone who knows the run id and the builder ids can recompute it.
def opaque_branch_name(run_id: str, builder_id: str) -> str:
    token = hashlib.sha256(f"{run_id}:{builder_id}".encode()).hexdigest()[:10]
    return f"harness/{run_id}/{token}"


# A builder's worktree: its directory, its branch, the base commit sha it was cut at
# (base_ref), and the working copy's git directory, which holds the worktree's objects and
# refs. git_dir comes from copy_git_dir, never from git in the worktree. Immutable.
@dataclass(frozen=True)
class Worktree:

    path: Path
    branch: str
    base_ref: str
    # The copy's git directory, which the worktree's objects and refs live in.
    # From the harness's knowledge of the copy (copy_git_dir); what git in the
    # worktree may write besides the worktree itself.
    git_dir: Path | None = None

    # The paths confined git in this worktree may write: the worktree and, when known, git_dir.
    @property
    def writable(self) -> tuple[Path, ...]:
        return (self.path, *((self.git_dir,) if self.git_dir else ()))


# Worktree directory names are `harness_<run_id>-r<N>_<hash>`, from
# `opaque_branch_name` with "/" replaced. The run id is recoverable from the
# name, which is what lets a later process tell one run's leftovers from
# another's without any additional bookkeeping.
# The run id is greedy: ids are not restricted to one hyphen-free token
# (`run-agg-4` and `run-agg-signature-2` are both valid), and a stricter
# pattern would silently miss some directories, the failure mode where a
# sweep looks like it worked.
# Beside each worktree, what Haskap makes from it: the frozen candidate
# (``.frozen``), a check's copy (``.check``), and Documentation's frozen commit
# and export (``.docs-base``, ``.docs``).
_WORKTREE_NAME = re.compile(
    r"^harness_(?P<run>run-.+)-r\d+_[0-9a-f]+(?:\.(?:frozen|check|docs-base|docs))?$")


# Returns lines added plus removed from git diff --numstat output. A binary file reports
# "-" and counts as one line on each side, so it still uses diff budget.
def _lines_changed(numstat: str) -> int:
    lines = 0
    for row in numstat.splitlines():
        parts = row.split("\t")
        if len(parts) >= 3:
            lines += (int(parts[0]) if parts[0].isdigit() else 1)
            lines += (int(parts[1]) if parts[1].isdigit() else 1)
    return lines


# Removes from the index the files new since base_ref (status A) that is_generated matches,
# staged by git add -A or committed by the builder. Index only: the files stay on disk, and
# nothing the base tracks is touched.
# Inputs: git is the caller's confined git callable; listed is what git names as new since then.
# Returns: The paths unstaged.
# Errors: GitError through git from the git rm step.
def _unstage_generated(git, listed: str) -> list[str]:
    new = [p for p in listed.splitlines() if p and is_generated(p)]
    for i in range(0, len(new), 500):
        git("rm", "-q", "-f", "--cached", "--", *(f":(literal){p}" for p in new[i:i + 500]))
    return new


# Stages and commits the worktree's changes, confined (staging runs the copy's clean
# filters, committing its signing program).
# Inputs: exclude are worktree-relative paths kept out of the commit (literal pathspecs);
#   env says who the commit is by (harness.github.identity.commit_env).
# Returns: The sha of the new commit; or HEAD when nothing was staged but HEAD has moved
#   past the base (the builder committed its own work). The sha is a claim until freeze
#   has fetched that object into a repository the harness owns.
# Errors: GitError when nothing is staged and HEAD is still at the base (also when only
#   excluded files, set-aside files or untracked artifacts the add leaves out changed);
#   GitError through _agent_git for a git failure.
# Side effects: Changes the worktree's index and branch.
def commit_all(*, worktree: Worktree, message: str, exclude: tuple[str, ...] = (),
               env: dict[str, str] | None = None) -> str:
    # Confined git in the worktree, writable the worktree and git_dir; returns stdout.
    def git(*args: str) -> str:
        return _agent_git(worktree.path, *args, writable=worktree.writable, extra_env=env)

    git("add", "-A", "--", ".", *_ARTIFACT_EXCLUDES,
        *(f":(exclude,literal){p}" for p in exclude))
    # (These two share a start, as neither runs a program of the repository's. The add and the commit do, a filter or a
    # signing program, which could print an answer there in git's place: so each of them has a start of its own.)
    staged = ("diff", "--cached", "--name-only")
    new, there = host_git.run_confined_each(
        worktree.path, (*staged, "--no-renames", "--diff-filter=A", worktree.base_ref, "--"), staged,
        writable=worktree.writable, extra_env=env)
    # (The base may not be in this repository, when a builder repointed `.git`: then the excludes on the `add` are what
    # applies.)
    changed = new.returncode != 0 or _unstage_generated(git, new.stdout)
    status = git(*staged) if changed else _printed(there, worktree.path, staged)
    if not status.strip() and exclude:
        # Only set-aside files changed: nothing of the change is left.
        head = git("rev-parse", "HEAD").strip()
        if head and head != worktree.base_ref:
            return head
        raise GitError(f"nothing to commit in {worktree.path} but files set aside")
    # Only the index decides: untracked artifacts the add left out (a __pycache__) are
    # listed by git status but cannot be committed.
    if not status.strip():
        # Builders have a shell, and some commit their own work. Raising here
        # would leave a real commit on the branch while the orchestrator
        # records sha="", which sends `snapshot_for` to the main repo's HEAD
        # (the wrong tree) and makes `verify_evidence` refuse for a candidate
        # that was never at fault.
        #
        # Nothing staged *and* HEAD still at base means the builder produced
        # nothing. Nothing staged with HEAD advanced means it already committed.
        head = git("rev-parse", "HEAD").strip()
        if head and head != worktree.base_ref:
            return head
        raise GitError(f"nothing to commit in {worktree.path}")
    git("commit", "-m", message)
    return git("rev-parse", "HEAD").strip()


# Whether commit_all would have something to commit in the worktree: a commit of the builder's
# own past the base, or a change git sees that is not debris (is_generated) left unstaged or
# newly added. Files the repository ignores are not seen. Changes nothing.
# Errors: GitError through _agent_git for a git failure.
def something_to_commit(worktree: Worktree) -> bool:
    if _agent_git(worktree.path, "rev-parse", "HEAD",
                  readable=worktree.writable).strip() != worktree.base_ref:
        return True
    listed = _agent_git(worktree.path, "--no-optional-locks", "status", "--porcelain", "-z",
                        "--no-renames", "--untracked-files=all", readable=worktree.writable)
    return any(line and not (line[0] in " ?A" and is_generated(line[3:]))
               for line in listed.split("\0"))


# New files that look like a builder's own scratch. Only one kind is ever kept
# out of a candidate: a backup of another file in it (`x.py.bak2`, `x.py.orig`,
# `x.py~`, `.x.py.swp`), undeclared by the task. Anything else that merely
# looks like scratch (a file under `workspace/`, `*.tmp`) is kept in the
# candidate and flagged: a name is not evidence enough to drop a deliverable.
# Nothing is deleted; what is kept out is copied aside (regular files only) with
# its reason.
_BACKUP = re.compile(r"^(?:\.(?P<swap>.+)\.sw[op]|\.#(?P<lock>.+)|(?P<stem>.+?)"
                     r"(?:\.bak\d*|\.orig|\.rej|~))$")
SCRATCH_DIRS = ("workspace/", "scratch/", "tmp/")
SCRATCH_NAMES = ("*.tmp",)


# The size of an index from which on it is worth a wait of a part of a second: about 2,000 files.
_MANY = 200_000


# Has git trust the index of the new working copy ``repo``, which no step has run in yet. Its files and its index are
# written in the same second, and git tells times by the second: any of those files could have changed after the index
# was written, so git reads every one of them again at each status, for as long as the index stays as it is (the agents'
# own programs ask for one as they start, and leave the index alone). Once that second is over the index is given the
# time it is now: what changes from here on has a later time than the index holds for it, and is seen.
# Nothing may have changed a file of the copy since it was made. For a copy with many files it waits for that second to
# end; a small one is read again in no time, and is left as it is when the second is not over. On Windows nothing is done:
# there git takes the time a file was made, which no later change moves, for the one that tells of every change.
def settle_index(repo: Path) -> None:
    if sys.platform == "win32":
        return
    index = Path(repo) / ".git" / "index"
    with contextlib.suppress(OSError):
        held = os.lstat(index)
        # (A little more: what the system stamps a file with can lag behind the clock.)
        left = int(held.st_mtime) + 1.05 - time.time()
        if not stat.S_ISREG(held.st_mode) or left > 1.05 or (left > 0 and held.st_size < _MANY):
            return
        time.sleep(max(left, 0))
        os.utime(index)


# Returns HEAD of the working copy or a worktree, read with confined git and nothing
# writable; "" when git fails.
def head(repo: Path) -> str:
    return _agent_git(repo, "rev-parse", "HEAD", check=False).strip()


# --------------------------------------------------------------------------
# Freezing a candidate
# --------------------------------------------------------------------------

# Makes the frozen candidate: a bare repository at dest holding branch from repo, which must
# be at expect. From here on the candidate is this repository.
# Returns: dest.
# Errors: GitError when the fetched tip is not expect (the branch moved), or through
#   host_git.out for a failed init or fetch; OSError from removing or creating dest.
# Side effects: Deletes any existing dest; creates it; fetches into refs/frozen/candidate.
# A builder's processes can outlive its conversation and keep write access to its worktree
# and the copy's git directory, so nothing checked, snapshotted or published later is read
# from there. dest is outside both. The objects arrive by fetch: git-upload-pack serves
# them from repo and index-pack hashes what arrives, so an object altered in the copy's
# store does not arrive under the expected id.
def freeze(*, repo: Path, branch: str, expect: str, dest: Path) -> Path:
    dest = Path(dest)
    if dest.exists():
        file_lock.rmtree(dest)
    dest.mkdir(parents=True)
    host_git.out(dest, "init", "-q", "--bare")
    source = Path(repo).resolve()
    # (--update-shallow: a history cut off, as a shallow clone's is, is taken as it is.)
    fetch = ("-c", "gc.auto=0", "-c", "maintenance.auto=false", "fetch", "--quiet", "--no-tags",
             "--no-write-fetch-head", "--update-shallow", "--end-of-options", str(source),
             f"+refs/heads/{branch}:refs/frozen/candidate")
    if sys.platform == "win32":
        # (Git starts upload-pack by its sh there, which cannot start in Windows' sandbox. It starts nothing
        # the repository it reads names: tests/security/test_git_boundary.py.)
        host_git.out(dest, *fetch)
    else:
        # Where the history was cut off is told dest before, so that the fetch writes only objects and refs,
        # never what decides how the next Git runs there.
        cut = _cut_off(source)
        if cut:
            (dest / "shallow").write_bytes(cut)
        _agent_git(dest, *fetch, writable=(dest / "objects", dest / "refs"), readable=(source,))
    tip = host_git.out(dest, "rev-parse", "--verify", "refs/frozen/candidate^{commit}").strip()
    if tip != expect:
        raise GitError(f"{branch} moved to {tip[:12]} after it was committed at {expect[:12]}; "
                       "something changed it while the candidate was being taken")
    return dest


# Returns: Where the history in working copy ``repo`` was cut off (git's own list of commits, checked to be
#   one); b"" when it is whole. No link is followed.
def _cut_off(repo: Path) -> bytes:
    from harness.runtime import anchored

    try:
        cut = anchored.read_bytes(repo, ".git/shallow", 1_000_000) or b""
    except OSError:
        return b""
    return cut if re.fullmatch(rb"(?:[0-9a-f]{40}(?:[0-9a-f]{24})?\n)+", cut) else b""


# Returns where a builder's committed candidate is exported for its checks: <worktree>.check
# beside the worktree, outside what the builder's confinement may write.
def check_export(worktree: Path | str) -> Path:
    w = Path(worktree)
    return w.parent / f"{w.name}.check"


# Returns the tree a candidate's later checks run on: check_export(worktree) when that
# directory exists, else the worktree itself (a candidate made without a build, in tests).
# The worktree is the builder's: set-aside files, ignored build output and anything a
# process it left running writes are not the revision the check is recorded against.
def candidate_tree(worktree: Path | str) -> Path:
    export = check_export(worktree)
    return export if export.is_dir() else Path(worktree)


# Writes the tree of commit sha into dest byte for byte, with no .git.
# Inputs: git_dir is the repository holding sha (a frozen candidate, or the working copy); readable are
#   the folders it borrows objects from, if any.
# Returns: dest.
# Errors: GitError when sha has no tree, git fails, or the export holds a link that resolves
#   outside dest (the exported files stay in dest in that case).
# Side effects: Replaces dest; writes a temporary bare repository, removed.
# Not git archive, which obeys the tree's own .gitattributes (export-ignore could hide
# tests). read-tree and checkout-index run in a fresh bare repository of the harness's own,
# with git_dir's objects as an alternate, attributes from the empty tree and autocrlf off,
# so no filter, eol conversion or export rule from git_dir applies. All of it runs confined, reading
# git_dir and readable: objects a run wrote cannot bring in those of another project.
def export_tree(git_dir: Path, sha: str, dest: Path, *, readable: Sequence[Path] = ()) -> Path:
    dest = Path(dest)
    if dest.exists():
        file_lock.rmtree(dest)
    dest.mkdir(parents=True)
    git_dir, reads = Path(git_dir), (Path(git_dir).resolve(), *readable)
    # Checked out in a repository of the harness's own, with git_dir's objects as
    # its alternate store: git_dir may be the working copy, whose config,
    # info/attributes and attributesFile an agent can write, and a filter named
    # there is a command checkout-index would run. Only its objects are used.
    host_git.within_reach(git_dir)
    said = host_git.run_confined_each(
        git_dir, ("rev-parse", "--verify", "--end-of-options", f"{sha}^{{tree}}"),
        ("rev-parse", "--path-format=absolute", "--git-common-dir"), readable=readable)
    if any(p.returncode for p in said):
        raise GitError(f"could not export {sha}: {said[0].stderr.strip()[:300]}")
    tree, common = said[0].stdout.strip(), Path(said[1].stdout.strip())
    room = Path(tempfile.mkdtemp(prefix="haskap-export-")).resolve()
    try:
        host_git.out(room, "init", "-q", "--bare")
        # (One LF line: git would take a CR, as Windows' text mode writes it, as part of the path.)
        (room / "objects" / "info" / "alternates").write_bytes(
            f"{common / 'objects'}\n".encode())
        # --work-tree: the repository is bare.
        # (One start for both: this repository names no program, and no more than how each ended is read.)
        # (core.longpaths: Git for Windows refuses paths past 260 characters otherwise.)
        how = (f"--attr-source={EMPTY_TREE}", "-c", "core.autocrlf=false", "-c", "core.longpaths=true",
               "--work-tree", str(dest.resolve()))
        done = host_git.run_confined_each(room, (*how, "read-tree", tree), (*how, "checkout-index", "--all", "--force"),
                                          writable=(room, dest.resolve()), readable=reads, timeout=1200)
        if any(p.returncode for p in done):
            raise GitError(f"could not export {sha}: {done[0].stderr.strip()[:200]}")
    finally:
        file_lock.rmtree(room, ignore_errors=True)
    real = dest.resolve()
    for link in (p for p in dest.rglob("*") if p.is_symlink()):
        if not link.resolve().is_relative_to(real):
            raise GitError(f"{link.relative_to(dest)} links outside the tree")
    return dest


# Returns: The path of every file in commit ``sha``. ``confined``, ``readable`` and errors as diff_between's.
def files_at(git_dir: Path, sha: str, *, confined: bool = False, readable: Sequence[Path] = (), persons: bool = False,
             timeout: int = 600) -> list[str]:
    asked = ("ls-tree", "-r", "-z", "--name-only", "--full-tree", "--end-of-options", sha)
    ran = (host_git.run_confined(git_dir, *asked, readable=readable, persons=persons, timeout=timeout) if confined
           else host_git.run(git_dir, *asked, timeout=timeout))
    if ran.returncode != 0:
        raise GitError(f"the files of {sha} could not be read: {(ran.stderr or '').strip()[:300]}")
    return [p for p in ran.stdout.split("\0") if p]


# Returns the change from base to sha as a Diff (patch, files, lines_changed; its sha256 is
# the diff hash every approval compares). The one way Haskap reads a committed change.
# Inputs: confined: git_dir is one an agent can write, so git runs confined there, given readable too to read
#   (host_git.run_confined); without it Haskap's own git, for a repository Haskap made.
# Errors: GitError when git or the reading of a file fails, never an empty change in its place.
# A file git calls binary is read by its content (harness.runtime.changed): what is text is shown as any other,
# its lines counted, and the keys in what is none are in the Diff's keys.
def diff_between(git_dir: Path, base: str, sha: str, *, confined: bool = False, readable: Sequence[Path] = ()) -> Diff:
    from harness.runtime import changed

    span = ("--end-of-options", base, sha, "--")
    asked = [(*host_git.AS_IT_IS, "diff", *host_git.DIFF_FLAGS, *how, *span)
             for how in ((), ("--raw", "--no-abbrev", "-z"), ("--numstat",))]
    ran = (host_git.run_confined_each(git_dir, *asked, readable=readable) if confined
           else [host_git.run(git_dir, *a) for a in asked])
    if bad := next((p for p in ran if p.returncode != 0), None):
        raise GitError(f"the change from {base} to {sha} could not be read: {(bad.stderr or '').strip()[:300]}")
    patch, raw, numstat = (p.stdout for p in ran)
    # (":<mode> <mode> <id before> <id after> <what>", then the path.)
    parts = raw.split("\0")
    ids = {path: tuple(said.split(" ")[2:4]) for said, path in zip(parts[::2], parts[1::2], strict=False)}
    whole = changed.read(patch, changed.Contents(git_dir, confined=confined, readable=readable), ids)
    return Diff(patch=whole.patch, files=tuple(ids), lines_changed=_lines_changed(numstat) + whole.lines, keys=whole.keys)
