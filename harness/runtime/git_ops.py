# harness/runtime/git_ops.py
# Purpose: Git worktrees for builders, candidate commits, frozen candidates, and diffs computed from git, not reported by agents.
# Used by: harness.loop.engine, harness.agents.sdk_stages, harness.cli, harness.delegation.runner,
#   harness.decide.completeness, and 13 other modules.
# Builders' git worktrees, candidate commits, frozen candidates, exported trees and diffs.
# Worktree isolation is a thin wrapper over git worktree. Diff facts (file list, line
# counts, the patch whose sha256 approvals compare) are computed here from git, never
# reported by an agent, so a builder cannot understate its own change. git in the working
# copy or a worktree runs confined (_agent_git); git in a repository the harness owns (a
# frozen candidate, a temporary room) runs through host_git.run.

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import stat
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from harness.models import Diff
from harness.runtime import host_git
from harness.runtime.host_git import DIFF_FLAGS, GitError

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


# Returns stdout of git in a repository the harness owns (host_git.out, unconfined); never
# for the working copy or a worktree, which take _agent_git.
# Errors: GitError on a non-zero exit when check.
def _git(repo: Path, *args: str, check: bool = True) -> str:
    return host_git.out(repo, *args, check=check)


# Runs git confined (host_git.run_confined) in the working copy or a worktree, whose config,
# attributes and .git pointers builders can write.
# Inputs: writable is all that git, or a filter or driver the repository names, may change;
#   () for a read.
# Returns: stdout (not stripped).
# Errors: GitError on a non-zero exit when check; ConfinementRefused, GitUnsafe through
#   host_git.run_confined.
def _agent_git(repo: Path, *args: str, writable: tuple[Path, ...] = (),
               check: bool = True) -> str:
    proc = host_git.run_confined(repo, *args, writable=writable)
    if check and proc.returncode != 0:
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


# Creates a worktree for a builder on branch, cut at base_ref of the working copy repo.
# Inputs: root is the directory worktrees go under; the directory name is branch with "/"
#   replaced by "_". An existing directory of that name is removed first.
# Returns: The Worktree, with base_ref resolved to a commit sha.
# Errors: GitError through copy_git_dir or _agent_git (an unknown base_ref included);
#   ConfinementRefused through host_git.run_confined; OSError from mkdir.
# Side effects: Creates root and the worktree directory; creates or resets the branch in
#   the copy (git worktree add -B).
# Each builder gets its own checkout, so concurrent builders cannot see or overwrite each
# other's files, and a reviewer cannot learn authorship from another builder's tree.
def create_worktree(
    *, repo: Path, root: Path, branch: str, base_ref: str = "HEAD"
) -> Worktree:
    repo = repo.resolve()
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    path = root / branch.replace("/", "_")

    if path.exists():
        remove_worktree(repo=repo, path=path)

    git_dir = copy_git_dir(repo)
    base_sha = _agent_git(repo, "rev-parse", base_ref).strip()
    # -B, not -b: branch names are stable within a run, so a resumed run asks
    # for a branch that already exists even though its worktree is gone. -B
    # resets it to the base commit, which is what idempotent resumption means
    # here: the builder redoes its work from base rather than inheriting a
    # half-finished tree from the crashed attempt.
    # The directory is made first, so the confinement can name it: the
    # checkout runs whatever smudge filter the copy's config names, and it may
    # write this worktree and the git directory and nothing else.
    path.mkdir()
    _agent_git(repo, "worktree", "add", "--force", "-B", branch, str(path), base_sha,
               writable=(path, git_dir))
    return Worktree(path=path, branch=branch, base_ref=base_sha, git_dir=git_dir)


# Returns the commit branch holds on top of base in the copy, for a resumed run to adopt;
# None when the run that made the branch recorded a different base (or none), the branch
# does not exist, or it still sits at base.
# Inputs: recorded_base is the base the earlier run recorded building on. Requiring it to
#   equal base is stricter than an ancestry check on purpose: if the target moved back to
#   an ancestor, a commit built on the later base still descends from it, and adopting it
#   would put the commits between the two into the candidate's diff.
# Errors: ConfinementRefused, GitUnsafe through host_git.run_confined (read confined).
def candidate_commit(*, repo: Path, branch: str, base: str,
                     recorded_base: str | None) -> str | None:
    if recorded_base != base:
        return None
    tip = _agent_git(repo, "rev-parse", "--verify", "--quiet",
                     f"refs/heads/{branch}^{{commit}}", check=False).strip()
    return tip if tip and tip != base else None


# Fast-forwards a fresh worktree's branch to commit (git merge --ff-only, confined).
# The branch was just cut at the base and commit descends from it, so nothing is merged or
# rewritten and the diff against the base is exactly the commit's change.
# Errors: GitError through _agent_git when the merge is not a fast-forward.
def adopt_commit(*, worktree: Worktree, commit: str) -> None:
    _agent_git(worktree.path, "merge", "--ff-only", "--quiet", commit,
               writable=worktree.writable)


# Puts the work saved as commit back into a fresh worktree as uncommitted changes: the
# branch and index back at the base (git reset --mixed), the files as in commit. New files
# of the commit are left untracked. Used for a paused agent's worktree on resume.
# Errors: GitError through adopt_commit or _agent_git.
def restore_uncommitted(*, worktree: Worktree, commit: str) -> None:
    adopt_commit(worktree=worktree, commit=commit)
    _agent_git(worktree.path, "reset", "--quiet", "--mixed", worktree.base_ref,
               writable=worktree.writable)


# Deletes a worktree directory from the harness (no git runs in it: git worktree remove
# checks status first, which would run the copy's clean filters), then lets confined git
# prune the copy's record of it.
# Returns: Nothing.
# Errors: ConfinementRefused or GitUnsafe through host_git.run_confined; a GitError
#   (copy_git_dir) is suppressed. Deletion failures are ignored (rmtree ignore_errors).
# Side effects: Releases protected-input mounts under path (protected_fs.release_under),
#   restores modes under it (anchored at path.parent, links not followed), removes it.
def remove_worktree(*, repo: Path, path: Path) -> None:
    from harness.record.reclaim import restore_tree
    from harness.runtime import protected_fs

    if os.path.lexists(path):
        # Its protected inputs' read-only mounts first: a mount point cannot
        # be removed (harness.runtime.protected_fs).
        protected_fs.release_under(path)
        # Anchored at the worktree root, which the harness chose; nothing
        # below it is followed if it is a link (harness.record.reclaim).
        restore_tree(path, root=path.parent)
        shutil.rmtree(path, ignore_errors=True)
    with contextlib.suppress(GitError):
        _agent_git(repo, "worktree", "prune", writable=(copy_git_dir(repo),), check=False)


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
# and export (``.docs-base``, ``.docs``: harness.specialists.documentation).
_WORKTREE_NAME = re.compile(
    r"^harness_(?P<run>run-.+)-r\d+_[0-9a-f]+(?:\.(?:frozen|check|docs-base|docs))?$")


# Groups the directories under root whose names match _WORKTREE_NAME by run id.
# Returns: run id -> paths (sorted); includes the .frozen, .check, .docs-base and .docs
#   siblings. {} when root cannot be listed.
def worktrees_by_run(root: Path) -> dict[str, list[Path]]:
    out: dict[str, list[Path]] = {}
    try:
        entries = sorted(p for p in Path(root).iterdir() if p.is_dir())
    except OSError:
        return out
    for path in entries:
        m = _WORKTREE_NAME.match(path.name)
        if m:
            out.setdefault(m.group("run"), []).append(path)
    return out


# Removes every directory worktrees_by_run attributes to run_id under root: the worktrees
# and their .frozen, .check, .docs-base and .docs siblings.
# Returns: The paths removed (attempted; removal errors are ignored).
# Errors: Through remove_worktree.
# Side effects: Restores modes under each (an agent may have changed them), deletes it,
#   prunes the copy's worktree records. The committed work survives: it is on the branch,
#   which is not deleted.
def remove_run_worktrees(*, repo: Path, root: Path, run_id: str) -> list[Path]:
    from harness.record.reclaim import restore_tree

    removed: list[Path] = []
    for path in worktrees_by_run(root).get(run_id, []):
        # Removable even if an agent took its modes (harness.record.reclaim).
        restore_tree(path, root=root)
        remove_worktree(repo=repo, path=path)
        removed.append(path)
    return removed


# Returns the text of path at ref in a repository the harness owns (a frozen candidate), or
# None when git cannot show it (absent there, or any other git failure). Used to read the
# base version of a changed test file.
def file_at(repo: Path, ref: str, path: str) -> str | None:
    try:
        return _git(repo, "show", f"{ref}:{path}")
    except GitError:
        return None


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
# Inputs: git is the caller's confined git callable.
# Returns: The paths unstaged; [] when the base is not in this repository.
# Errors: GitError through git from the git rm step.
def _unstage_generated(git, base_ref: str) -> list[str]:
    try:
        listed = git("diff", "--cached", "--name-only", "--no-renames", "--diff-filter=A",
                     base_ref, "--")
    except GitError:
        # The base is not in this repository (a builder repointed `.git`):
        # the excludes on the `add` are what applies.
        return []
    new = [p for p in listed.splitlines() if p and is_generated(p)]
    for i in range(0, len(new), 500):
        git("rm", "-q", "-f", "--cached", "--", *(f":(literal){p}" for p in new[i:i + 500]))
    return new


# Stages and commits the worktree's changes, confined (staging runs the copy's clean
# filters, committing its signing program).
# Inputs: exclude are worktree-relative paths kept out of the commit (literal pathspecs).
# Returns: The sha of the new commit; or HEAD when nothing was staged but HEAD has moved
#   past the base (the builder committed its own work). The sha is a claim until freeze
#   has fetched that object into a repository the harness owns.
# Errors: GitError when nothing is staged and HEAD is still at the base (also when only
#   excluded files, set-aside files or untracked artifacts the add leaves out changed);
#   GitError through _agent_git for a git failure.
# Side effects: Changes the worktree's index and branch.
def commit_all(*, worktree: Worktree, message: str, exclude: tuple[str, ...] = ()) -> str:
    # Confined git in the worktree, writable the worktree and git_dir; returns stdout.
    def git(*args: str) -> str:
        return _agent_git(worktree.path, *args, writable=worktree.writable)

    git("add", "-A", "--", ".", *_ARTIFACT_EXCLUDES,
        *(f":(exclude,literal){p}" for p in exclude))
    _unstage_generated(git, worktree.base_ref)
    status = git("diff", "--cached", "--name-only")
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


# Returns the path that path is named as a backup of (x.bak, x.bakN, x.orig, x.rej, x~,
# .x.swp, .x.swo, .#x), in the same directory; "" when the name is not a backup name.
def _backup_of(path: str) -> str:
    head, _, name = path.rpartition("/")
    m = _BACKUP.match(name)
    if not m:
        return ""
    stem = m.group("swap") or m.group("lock") or m.group("stem") or ""
    return f"{head}/{stem}" if head else stem


# Classifies a file new since the base.
# Inputs: declared are the paths the accepted task names; present are the other files of
#   the candidate and of the base.
# Returns: ("keep", ""), ("set_aside", reason) or ("flag", reason). A declared file is always
#   kept. A backup name is set aside only when the file it backs up is present (also
#   checked without a leading scratch directory); otherwise it may be the only copy and is
#   flagged. A file under a scratch directory or named *.tmp is kept and flagged.
def classify_new_file(path: str, *, declared: frozenset[str],
                      present: frozenset[str]) -> tuple[str, str]:
    import fnmatch

    if path in declared:
        return "keep", ""
    stem = _backup_of(path)
    if stem:
        rel = stem.split("/", 1)[1] if stem.startswith(SCRATCH_DIRS) else stem
        original = next((x for x in (stem, rel) if x in present), "")
        if original:
            return "set_aside", f"a backup of {original}, which the change contains"
        return "flag", f"named like a backup of {stem}, which is not in the change"
    if path.startswith(SCRATCH_DIRS):
        return "flag", f"under {path.split('/', 1)[0]}/, often a scratch folder; kept"
    if any(fnmatch.fnmatchcase(path.rsplit("/", 1)[-1], pat) for pat in SCRATCH_NAMES):
        return "flag", "named like a temporary file; kept"
    return "keep", ""


# commit_all, with unambiguous backups (classify_new_file) kept out of the commit.
# Inputs: set_aside is a harness-owned directory outside the worktree; declared as for
#   classify_new_file.
# Returns: (sha, ((path, reason) set aside), ((path, reason) kept but flagged)).
# Errors: GitError through _agent_git or commit_all; OSError from copying.
# Side effects: Stages all changes; copies each set-aside regular file (never a link) into
#   set_aside, then unstages it; commits. A set-aside entry that is a link or not a regular
#   file is kept out of the commit but not copied. Nothing is deleted from the worktree.
# Only files new since the base are considered: a tracked file that matches a backup name
# is part of the project.
def commit_candidate(*, worktree: Worktree, message: str, set_aside: Path,
                     declared: frozenset[str] = frozenset(),
                     ) -> tuple[str, tuple[tuple[str, str], ...], tuple[tuple[str, str], ...]]:
    # Confined git in the worktree, writable the worktree and git_dir; returns stdout.
    def git(*args: str) -> str:
        return _agent_git(worktree.path, *args, writable=worktree.writable)

    git("add", "-A", "--", ".", *_ARTIFACT_EXCLUDES)
    _unstage_generated(git, worktree.base_ref)
    added = [p for p in git("diff", "--cached", "--name-only", "--no-renames",
                            "--diff-filter=A", worktree.base_ref, "--").splitlines() if p]
    staged = set(git("diff", "--cached", "--name-only", "--no-renames",
                     worktree.base_ref, "--").splitlines())
    tracked = set(git("ls-tree", "-r", "--name-only", worktree.base_ref).splitlines())
    aside: list[tuple[str, str]] = []
    flagged: list[tuple[str, str]] = []
    for p in added:
        verdict, why = classify_new_file(p, declared=declared,
                                         present=frozenset((staged | tracked) - {p}))
        if verdict == "set_aside":
            aside.append((p, why))
        elif verdict == "flag":
            flagged.append((p, why))
    if aside:
        root = Path(set_aside)
        for rel, _why in aside:
            src = worktree.path / rel
            if src.is_symlink() or not src.is_file():
                continue
            dst = root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst, follow_symlinks=False)
        git("reset", "-q", "--", *(p for p, _ in aside))
    sha = commit_all(worktree=worktree, message=message, exclude=tuple(p for p, _ in aside))
    return sha, tuple(aside), tuple(flagged)


# Returns HEAD of the working copy or a worktree, read with confined git and nothing
# writable; "" when git fails.
def head(repo: Path) -> str:
    return _agent_git(repo, "rev-parse", "HEAD", check=False).strip()


# --------------------------------------------------------------------------
# Freezing a candidate
# --------------------------------------------------------------------------

# `git hash-object -t tree /dev/null`: attributes read from here are none.
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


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
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    host_git.out(dest, "init", "-q", "--bare")
    host_git.out(dest, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                 "--end-of-options", str(Path(repo).resolve()),
                 f"+refs/heads/{branch}:refs/frozen/candidate")
    tip = host_git.out(dest, "rev-parse", "--verify", "refs/frozen/candidate^{commit}").strip()
    if tip != expect:
        raise GitError(f"{branch} moved to {tip[:12]} after it was committed at {expect[:12]}; "
                       "something changed it while the candidate was being taken")
    return dest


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
# Inputs: git_dir is the repository holding sha (a frozen candidate, or the working copy).
# Returns: dest.
# Errors: GitError when sha has no tree, git fails, or the export holds a link that resolves
#   outside dest (the exported files stay in dest in that case).
# Side effects: Replaces dest (releasing protected mounts under it first); writes a
#   temporary index beside dest and a temporary bare repository, both removed.
# Not git archive, which obeys the tree's own .gitattributes (export-ignore could hide
# tests). read-tree and checkout-index run in a fresh bare repository of the harness's own,
# with git_dir's objects as an alternate, attributes from the empty tree and autocrlf off,
# so no filter, eol conversion or export rule from git_dir applies. The two rev-parse calls
# that find the tree and git_dir's object store run unconfined in git_dir itself.
def export_tree(git_dir: Path, sha: str, dest: Path) -> Path:
    dest = Path(dest)
    if dest.exists():
        from harness.runtime import protected_fs

        protected_fs.release_under(dest)
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    index = dest.parent / f".{dest.name}.index"
    env = {"GIT_INDEX_FILE": str(index)}
    # Checked out in a repository of the harness's own, with git_dir's objects as
    # its alternate store: git_dir may be the working copy, whose config,
    # info/attributes and attributesFile an agent can write, and a filter named
    # there is a command checkout-index would run. Only its objects are used.
    tree = host_git.out(git_dir, "rev-parse", "--verify", "--end-of-options",
                        f"{sha}^{{tree}}").strip()
    common = Path(host_git.out(git_dir, "rev-parse", "--path-format=absolute",
                               "--git-common-dir").strip())
    room = Path(tempfile.mkdtemp(prefix="haskap-export-"))
    try:
        host_git.out(room, "init", "-q", "--bare")
        (room / "objects" / "info" / "alternates").write_text(f"{common / 'objects'}\n")
        # --work-tree: the repository is bare.
        for args in (("read-tree", tree), ("checkout-index", "--all", "--force")):
            proc = host_git.run(room, f"--attr-source={EMPTY_TREE}", "-c",
                                "core.autocrlf=false", "--work-tree", str(dest), *args,
                                extra_env=env)
            if proc.returncode != 0:
                raise GitError(f"could not export {sha}: {proc.stderr.strip()[:200]}")
    finally:
        index.unlink(missing_ok=True)
        shutil.rmtree(room, ignore_errors=True)
    real = dest.resolve()
    for link in (p for p in dest.rglob("*") if p.is_symlink()):
        if not link.resolve().is_relative_to(real):
            raise GitError(f"{link.relative_to(dest)} links outside the tree")
    return dest


# Whether every change from base to sha, outside paths ignore accepts, only removes content.
# Inputs: git_dir is a repository the harness owns (a frozen candidate); ignore(path) skips
#   a path.
# Returns: True when each path is a whole-file deletion (D), or a modification (M) of a
#   regular file with unchanged mode whose old and new blobs are text (no NUL, valid UTF-8)
#   and whose new lines are the old lines with some removed, in order. True also when
#   there is no change. False for anything else and whenever git fails.
# Decided from git's raw change list and the blobs, never from the absence of + lines,
# which a binary modification does not have.
def deletes_only(git_dir: Path, base: str, sha: str, *,
                 ignore: Callable[[str], bool] = lambda _p: False) -> bool:
    raw = host_git.run(git_dir, "diff", "--raw", "-z", "--no-renames", "--no-abbrev",
                       "--end-of-options", base, sha, "--", binary=True)
    if raw.returncode != 0:
        return False
    fields = raw.stdout.split(b"\0")
    i = 0
    while i + 1 < len(fields) and fields[i]:
        meta, path = fields[i].decode("ascii", "replace"), fields[i + 1].decode(
            "utf-8", "surrogateescape")
        i += 2
        if ignore(path):
            continue
        try:
            old_mode, new_mode, old_sha, new_sha, status = meta.lstrip(":").split()
        except ValueError:
            return False
        if status == "D":
            continue
        if status != "M" or old_mode != new_mode or old_mode not in ("100644", "100755"):
            return False
        old, new = (host_git.run(git_dir, "cat-file", "blob", s, binary=True)
                    for s in (old_sha, new_sha))
        if old.returncode or new.returncode:
            return False
        if b"\0" in old.stdout or b"\0" in new.stdout:
            return False
        try:
            old_lines = old.stdout.decode("utf-8").splitlines(keepends=True)
            new_lines = new.stdout.decode("utf-8").splitlines(keepends=True)
        except UnicodeDecodeError:
            return False
        remaining = iter(old_lines)
        if not all(any(line == kept for kept in remaining) for line in new_lines):
            return False
    return True


# Returns the change from base to sha as a Diff (patch, files, lines_changed; its sha256 is
# the diff hash every approval compares). The one way Haskap reads a committed change.
# Inputs: git(*args) -> CompletedProcess runs git (publish passes its clean room's);
#   default host_git.run in git_dir.
# Errors: GitError when any of the three diffs fails, never an empty change in its place.
# All three use DIFF_FLAGS (no external diff, no textconv, no renames).
def diff_between(git_dir: Path, base: str, sha: str, *, git=None) -> Diff:
    run = git or (lambda *args: host_git.run(git_dir, *args))

    # Returns stdout of run(*args); GitError on a non-zero exit.
    def out(*args: str) -> str:
        proc = run(*args)
        if proc.returncode != 0:
            raise GitError(f"git {' '.join(args)} failed: {(proc.stderr or '').strip()[:300]}")
        return proc.stdout
    span = ("--end-of-options", base, sha, "--")
    patch = out("diff", *DIFF_FLAGS, *span)
    names = out("diff", "--name-only", *DIFF_FLAGS, *span)
    numstat = out("diff", "--numstat", *DIFF_FLAGS, *span)
    return Diff(patch=patch, files=tuple(f.strip() for f in names.splitlines() if f.strip()),
                lines_changed=_lines_changed(numstat))
