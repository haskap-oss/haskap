# harness/runtime/repo_copy.py
# Purpose: The reused working copy of the target repository a run works in, so the original is never touched.
# Used by: harness.cli, harness.github.publish, harness.runtime.workcopy_state, harness.runtime.newer_base,
#   harness.ui.working_copy, and 2 other modules.
# The working copy of the target repository a run works in, so the original is never
# written. Builders work in worktrees inside the copy; the copy keeps candidate branches out
# of the original's branch namespace and is a folder a person can open. The copy is reused
# across runs (a fresh clone per run costs a checkout and every builder's environment); a run
# that finds it held by another run works in a sibling copy (place_for); --fresh-copy makes a
# clean one. Reuse means the starting state is not implicitly correct:
# prepare reads the target commit first, forces the copy to it and verifies HEAD against it,
# raising instead of proceeding on a mismatch. Nothing here pushes; the only remote this
# module configures is the local original.

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import socket
import stat
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from harness.runtime import file_lock, host_git

# Written into a copy while a run holds it. Same shape and the same
# one-directional reasoning as a ticket claim: a live holder is proof, and
# anything ambiguous leaves the copy alone.
LOCK_NAME = ".haskap-lock"

# Set by the supervisor of a sandboxed run: the folder its new copy goes in (place_for),
# the one the sandbox binds writable.
PLACE_ENV = "HASKAP_RUN_COPY"

# The pytest configuration file Haskap keeps at the top of each folder of working copies,
# worktrees, snapshots and projects that lies inside Haskap's own checkout (the checkout data
# layout, <checkout>/haskap-data): pytest looks for its configuration and conftest.py files in
# the folders above the one it tests and stops at the first configuration file, so a copy's
# tests (its own config first, when it has one) never load Haskap's conftest.py or its
# pyproject.toml settings. The sandbox shows the file inside too (harness.runtime.sandbox).
PYTEST_BOUNDARY = "pytest.ini"
BOUNDARY_TEXT = ("# Written by Haskap. The working copies below are other projects: pytest stops\n"
                 "# here, so their tests never load Haskap's own conftest.py or settings above.\n"
                 "[pytest]\n")


# Writes the pytest boundary (PYTEST_BOUNDARY) at the top of root when root lies inside
# Haskap's own checkout; a folder elsewhere has no Haskap files above it and gets none.
# Returns: the file, or None (outside the checkout, or it cannot be written: a read-only
#   folder inside a sandbox, whose supervisor wrote it).
def pytest_boundary(root: Path | str) -> Path | None:
    from harness import paths

    checkout = paths.checkout_root()
    try:
        root = Path(root).expanduser().resolve()
        if checkout is None or not root.is_relative_to(checkout.resolve()) \
                or root == checkout.resolve():
            return None
        f = root / PYTEST_BOUNDARY
        if f.is_file() and not f.is_symlink() and f.read_text() == BOUNDARY_TEXT:
            return f
        root.mkdir(parents=True, exist_ok=True)
        tmp = root / f".{PYTEST_BOUNDARY}.{os.getpid()}"
        tmp.write_text(BOUNDARY_TEXT)
        os.replace(tmp, f)
        return f
    except OSError:
        return None

# Worktrees live inside the copy, excluded from git locally so they never
# appear as untracked content in the copy's own status or diffs.
WORKTREE_DIR = ".haskap-worktrees"

_SAFE = re.compile(r"[^A-Za-z0-9._-]+")
_SHA = re.compile(r"[0-9a-f]{40}")


# Raised when the copy cannot be put into the state the run requires.
class CopyError(RuntimeError):
    pass


# A prepared working copy: its folder, the resolved origin, the base commit the run works
# on, and whether an existing copy was reused. Immutable.
@dataclass(frozen=True)
class Copy:

    path: Path
    origin: Path
    base_sha: str
    reused: bool
    # The origin had no commits, and base_sha is the empty base commit the
    # harness made in this copy (empty_base_commit), not a commit of the origin.
    empty_base: bool = False
    # The origin's HEAD when the copy was prepared. The same as base_sha,
    # except for a resumed run whose origin moved on during the pause: the
    # run keeps its own base, and this says where the origin is now.
    origin_head: str = ""
    # The author of an empty base commit ({"name", "email"}: the connected GitHub account
    # the run started with), None when it was made by LOCAL_AUTHOR.
    base_identity: dict | None = None

    # The directory builders' worktrees go in: <copy>/WORKTREE_DIR.
    @property
    def worktree_root(self) -> Path:
        return self.path / WORKTREE_DIR


# Returns the copy folder name for a target repository: its basename (characters outside
# [A-Za-z0-9._-] replaced, "repo" when empty) plus the first 10 hex digits of the sha256 of
# its resolved path, so two repositories with the same basename get different folders.
def key_for(origin: Path) -> str:
    origin = Path(origin).resolve()
    digest = hashlib.sha256(str(origin).encode()).hexdigest()[:10]
    return f"{_SAFE.sub('-', origin.name) or 'repo'}-{digest}"


# A working copy is written by builders: its config, attributes and hooks are
# theirs. Changing or reading it with git (`_copy_git`, `_has_commit`,
# `copy_head`, `present_result`) is confined as a builder is, writable at most
# the copy; reading its branches (`candidate_branches`, `unmerged_branches`) is
# a fetch into a temporary repository the harness owns, which takes nothing from
# the served repository's config. `_git` is for the original repository and a
# copy the harness has just cloned. `empty_base_commit` for a reused copy makes
# the commit in a temporary repository the harness owns and fetches it into the
# copy confined. See host_git.


# Runs git with host_git.run (unconfined) and returns stripped stdout.
# Errors: CopyError on a non-zero exit when check.
def _git(cwd: Path, *args: str, check: bool = True) -> str:
    proc = host_git.run(cwd, *args)
    if check and proc.returncode != 0:
        raise CopyError(
            f"git {' '.join(args)} failed in {cwd}: "
            f"{(proc.stderr or proc.stdout).strip()[:300]}")
    return proc.stdout.strip()


# Runs git confined in the working copy and returns stripped stdout.
# Inputs: write=True lets git (and whatever the copy's config makes it run) write the whole
#   copy, its .git included; write=False lets it write nothing.
# Errors: CopyError on a non-zero exit when check; ConfinementRefused, GitUnsafe through
#   host_git.run_confined.
def _copy_git(path: Path, *args: str, check: bool = True, write: bool = True) -> str:
    proc = host_git.run_confined(path, *args, writable=(path,) if write else ())
    if check and proc.returncode != 0:
        raise CopyError(
            f"git {' '.join(args)} failed in {path}: "
            f"{(proc.stderr or proc.stdout).strip()[:300]}")
    return proc.stdout.strip()


# Context manager yielding a temporary bare repository that holds the copy's harness/*
# branches, and the copy's HEAD as refs/copy/HEAD when base is given.
# Side effects: Creates the room in the system temp directory and removes it on exit. The
#   fetch runs git-upload-pack in the copy, unconfined (host_git.run);
#   tests/security/test_git_boundary.py checks that it runs no command the copy's config names.
# Errors: CopyError when the room's git init fails, or when the fetch fails (the copy cannot
#   be read): an empty room would read as a copy with no branches, which callers take as
#   nothing to protect. A folder with no .git at all is no repository, and its room is
#   left empty.
@contextlib.contextmanager
def _branches_room(copy_path: Path, base: str = ""):
    room = Path(tempfile.mkdtemp(prefix="haskap-branches-"))
    try:
        _git(room, "init", "-q", "--bare")
        if not os.path.lexists(Path(copy_path) / ".git"):
            yield room
            return
        proc = host_git.run(room, "fetch", "--quiet", "--no-tags", "--no-recurse-submodules",
                            "--no-write-fetch-head", "--end-of-options",
                            str(Path(copy_path).resolve()),
                            "+refs/heads/harness/*:refs/heads/harness/*",
                            *(["+HEAD:refs/copy/HEAD"] if base else []))
        if proc.returncode != 0:
            raise CopyError(f"the branches of {copy_path} could not be read: "
                            f"{(proc.stderr or proc.stdout).strip()[:300]}")
        yield room
    finally:
        shutil.rmtree(room, ignore_errors=True)


# Returns the commit repo's HEAD is on, or "" when it has none (unborn) or git fails.
# Runs unconfined: for the original repository, not the copy. The result must look like a
# 40-hex sha because git rev-parse HEAD prints the literal "HEAD" when it fails.
def head_of(repo: Path) -> str:
    out = _git(Path(repo), "rev-parse", "HEAD", check=False)
    return out if _SHA.fullmatch(out) else ""


# Returns the working copy's HEAD, read with confined git that may write nothing; "" when it
# is not a 40-hex sha.
def copy_head(path: Path) -> str:
    out = _copy_git(Path(path), "rev-parse", "HEAD", check=False, write=False)
    return out if _SHA.fullmatch(out) else ""


# Returns the JSON object in the copy's lock file, or None when it is absent, unreadable,
# not a regular file (anchored.read_bytes: no link followed, no FIFO blocked on) or not a
# JSON object.
def lock_holder(copy_path: Path) -> dict | None:
    from harness.runtime import anchored

    try:
        # Never through a link, never blocking on a FIFO planted in its place.
        raw = json.loads(anchored.read_bytes(Path(copy_path), LOCK_NAME) or b"")
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


# Says whether a live run holds the copy: True, False only when provably not, None when it
# cannot be told (callers treat None as held).
# Returns: False without the lock file. For a lock written with flock on this host: True
#   when a shared flock cannot be taken, False when it can, None on any other error. Otherwise: None for an unreadable lock, a
#   lock from another host or a bad pid; False when the pid does not exist; True when it
#   exists (including one owned by another user).
# Side effects: Briefly takes and drops a shared flock on the lock file.
def is_in_use(copy_path: Path) -> bool | None:
    lock = Path(copy_path) / LOCK_NAME
    if not lock.exists():
        return False
    holder = lock_holder(copy_path)
    if holder is not None and holder.get("flock") and holder.get("host") == socket.gethostname():
        # Held by a kernel lock for the holder's lifetime: proof either way, in
        # any PID namespace. (Inside the sandbox every run is pid 2, so a pid
        # read back from the file says nothing.)
        try:
            fd = os.open(lock, os.O_RDONLY | file_lock.NOFOLLOW
                         | file_lock.NONBLOCK | file_lock.CLOEXEC)
        except OSError:
            return None
        try:
            file_lock.flock(fd, file_lock.SH)
        except BlockingIOError:
            os.close(fd)
            return True
        except OSError:
            os.close(fd)
            return None
        # Let it go before closing: Windows expects a locked byte unlocked first.
        with contextlib.suppress(OSError):
            file_lock.flock(fd, file_lock.UN)
        os.close(fd)
        return False
    if holder is None:
        # A lock file that will not parse. "No readable holder" is not "no
        # holder": something wrote it, and the run behind it may still be
        # working. Unknown, which protects it.
        return None
    if holder.get("host") != socket.gethostname():
        return None                      # another machine's pid says nothing
    try:
        pid = int(holder.get("pid", 0))
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    if sys.platform == "win32":
        # Never os.kill(pid, 0) there: signal 0 is CTRL_C_EVENT on Windows, sent to the
        # console's processes (this one included), not a liveness check. The lock is the
        # copy's, which confined work in it can write, so its pid is anyone's.
        from harness.runtime import windows_sandbox

        return windows_sandbox.process_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False                     # the holder is provably gone
    except PermissionError:
        return True                      # exists, owned by someone else
    except OSError:
        return None
    return True


# Copies this process holds, by path: the open descriptor carrying the flock.
_HELD: dict[str, int] = {}


# Returns the folder a new run's copy of origin goes in under copy_root: key_for(origin) when
# no live run holds it (is_in_use False, or no folder yet), else the first of key_for(origin)-2
# to -99 that no live run holds. Each is a copy like the first, reused by later runs, so a run
# never waits for another run's copy.
# Errors: CopyError when every one of them is held.
def place_for(origin: Path, copy_root: Path) -> Path:
    root = Path(copy_root).expanduser().resolve()
    key = key_for(origin)
    for n in range(1, 100):
        path = root / (key if n == 1 else f"{key}-{n}")
        if not path.exists() or is_in_use(path) is False:
            return path
    raise CopyError(f"every working copy of {Path(origin).resolve()} under {root} is in use")


# Says who holds a copy, in words: "run <id>" (named as the page names it by
# harness.ui.run_naming.named_text), or "another run" when the lock does not say.
def holder_words(copy_path: Path) -> str:
    rid = str((lock_holder(copy_path) or {}).get("run_id") or "")
    return f"run {rid}" if re.fullmatch(r"run-[A-Za-z0-9][\w.-]*", rid) else "another run"


# Takes the copy for this run: an exclusive non-blocking flock on the lock file, held until
# release or until this process exits.
# Errors: CopyError when the lock file is not a regular file or another process holds the
#   flock; OSError from open (a link at the lock's place included: O_NOFOLLOW).
# Side effects: Creates or truncates the lock file and writes run_id, pid, host, time and
#   "flock": true; keeps the descriptor in _HELD.
def _write_lock(copy_path: Path, run_id: str) -> None:
    # O_NOFOLLOW: confined copy maintenance can write the copy's top level, so
    # a link planted here must not turn this truncate into one of something
    # else's.
    fd = os.open(copy_path / LOCK_NAME, os.O_RDWR | os.O_CREAT | file_lock.NOFOLLOW
                 | file_lock.NONBLOCK | file_lock.CLOEXEC, 0o644)
    # Windows has no O_NOFOLLOW (file_lock.NOFOLLOW): what was opened must be the file at the
    # lock's place itself, never what a link there (checked out from the repository) leads to.
    try:
        here = os.lstat(copy_path / LOCK_NAME)
    except OSError:
        here = None
    if (not stat.S_ISREG(os.fstat(fd).st_mode) or here is None
            or not stat.S_ISREG(here.st_mode) or not os.path.samestat(os.fstat(fd), here)):
        os.close(fd)
        raise CopyError(f"{copy_path / LOCK_NAME} is not a regular file")
    try:
        file_lock.flock(fd, file_lock.EX)
    except BlockingIOError:
        os.close(fd)
        raise CopyError(f"{holder_words(copy_path)} is working in {copy_path}") from None
    os.ftruncate(fd, 0)
    os.write(fd, json.dumps({
        "run_id": run_id, "pid": os.getpid(), "host": socket.gethostname(),
        "since": time.time(), "flock": True,
    }).encode())
    _HELD[str(copy_path)] = fd


# Checks out branch in the copy (confined, writable the copy), so opening the folder shows
# the accepted work. Not a merge: the original is untouched and nothing is pushed. The
# caller calls it only when the gate accepted; this function does not check that.
# Returns: (True, branch), or (False, the last line of git's error output).
# Errors: ConfinementRefused, GitUnsafe through host_git.run_confined.
def present_result(copy_path: Path, branch: str) -> tuple[bool, str]:
    path = Path(copy_path)
    # Confined: the checkout runs the smudge filters the copy's config names.
    proc = host_git.run_confined(path, "checkout", "--quiet", branch, writable=(path,))
    if proc.returncode != 0:
        return False, ((proc.stderr or proc.stdout).strip().splitlines() or [""])[-1]
    return True, branch


# Releases the copy only if this process holds it (in _HELD): removes the lock file,
# unlocks and closes the descriptor. Idempotent: a second call does nothing, so it cannot
# remove a lock another run has taken since.
def release(copy_path: Path) -> None:
    fd = _HELD.pop(str(copy_path), None)
    if fd is None:
        return
    if sys.platform == "win32":
        # Windows deletes no file that is open (os.open shares no delete), so the lock is let
        # go first; a run that opened the file meanwhile keeps it open, and the delete then
        # fails and leaves that run's lock file in place.
        with contextlib.suppress(OSError):
            file_lock.flock(fd, file_lock.UN)
        os.close(fd)
        with contextlib.suppress(OSError):
            (Path(copy_path) / LOCK_NAME).unlink(missing_ok=True)
        return
    (Path(copy_path) / LOCK_NAME).unlink(missing_ok=True)
    with contextlib.suppress(OSError):
        file_lock.flock(fd, file_lock.UN)
    os.close(fd)


# Returns the repository the copy names as remote.origin.url, when that is an existing
# directory; else None.
# Read with git config --file on the copy's .git/config (run from the filesystem root;
# --file follows no includes). The copy's config is agent-written, so the answer is the
# copy's claim, not verified.
def origin_of(copy_path: Path) -> Path | None:
    # Read from the config file alone (`--file` follows no includes and runs
    # nothing). The copy's config is agent-written, so this is its claim.
    url = _git(Path(copy_path).anchor, "config", "--file",
               str(Path(copy_path) / ".git" / "config"), "--get", "remote.origin.url",
               check=False)
    return Path(url) if url and Path(url).is_dir() else None


# Returns every harness/* branch of the copy, read through _branches_room.
# Errors: CopyError through _branches_room when the copy cannot be read.
def candidate_branches(copy_path: Path) -> list[str]:
    with _branches_room(Path(copy_path)) as room:
        out = _git(room, "for-each-ref", "--format=%(refname:short)",
                   "refs/heads/harness/", check=False)
    return [b for b in out.splitlines() if b.strip()]


# Returns the copy's harness/* branches whose tip is not an ancestor of base.
# A branch merged into base is a duplicate and safe to delete on reuse; one that is not is
# the only place that work exists. A merge-base check that fails (base unknown in the room,
# for example) keeps the branch in the result, which protects it.
# Errors: CopyError through _branches_room when the copy's branches cannot be read.
def unmerged_branches(copy_path: Path, base: str) -> list[str]:
    path = Path(copy_path)
    out = []
    with _branches_room(path, base) as room:
        listed = _git(room, "for-each-ref", "--format=%(refname:short)",
                      "refs/heads/harness/", check=False)
        for branch in (b for b in listed.splitlines() if b.strip()):
            proc = host_git.run(room, "merge-base", "--is-ancestor", branch, base)
            if proc.returncode != 0:
                out.append(branch)
    return out


# The base a run of an empty repository starts from: no files, a neutral message
# (INITIAL_MESSAGE) and fixed dates, so one author gives the same commit in every copy and
# every run. Its author and committer are the connected GitHub account the run starts with
# (base_identity, given by the caller from harness.github.identity.resolve()), else
# LOCAL_AUTHOR (no email): the run works without an account. No git config, local or
# global, is read for it. The run's base is never published as it is: publishing into an
# empty repository makes its first commit anew, by the authorized identity
# (empty_base_sha(), harness.github.stages), which is the run's base only when the run
# started with that account. Publishing recognises this commit by its tree, no parent, its
# message and its dates (harness.github.publish.is_empty_base).
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
INITIAL_MESSAGE = "Initial commit"
EMPTY_BASE_DATE = "2000-01-01T00:00:00Z"
EMPTY_BASE_EPOCH = 946684800
LOCAL_AUTHOR = {"name": "Local working copy", "email": ""}


# Returns: The git environment of an empty base commit by identity ({"name", "email"}) at
#   EMPTY_BASE_DATE.
def _base_env(identity: dict) -> dict[str, str]:
    return {"GIT_AUTHOR_NAME": identity["name"], "GIT_AUTHOR_EMAIL": identity["email"],
            "GIT_COMMITTER_NAME": identity["name"], "GIT_COMMITTER_EMAIL": identity["email"],
            "GIT_AUTHOR_DATE": EMPTY_BASE_DATE, "GIT_COMMITTER_DATE": EMPTY_BASE_DATE}


# Returns: The sha of the empty base commit by identity ({"name", "email"}) that
#   empty_base_commit() makes, computed without git.
def empty_base_sha(identity: dict) -> str:
    who = f"{identity['name']} <{identity['email']}> {EMPTY_BASE_EPOCH} +0000"
    body = (f"tree {EMPTY_TREE}\nauthor {who}\ncommitter {who}\n\n"
            f"{INITIAL_MESSAGE}\n").encode()
    return hashlib.sha1(b"commit %d\0" % len(body) + body).hexdigest()


# Writes the empty base commit (EMPTY_TREE, INITIAL_MESSAGE, fixed dates, by identity, else
# LOCAL_AUTHOR, so the same sha results everywhere for one author) into the repository at
# path and returns its sha.
# Inputs: agent_written says path is a reused working copy, whose config, hooks and
#   attributes an earlier run's builders could write. The commit is then made in a
#   temporary repository the harness owns and fetched into the copy with confined git
#   (_copy_git): commit-tree run unconfined in the copy would write wherever the copy's
#   git directory leads (an object store replaced by a link, for one) with the harness's
#   authority, under the copy's own config. Otherwise (a copy the harness has just
#   cloned) it is made in place, unconfined.
# Errors: CopyError when git fails or prints no sha; ConfinementRefused, GitUnsafe through
#   host_git.run_confined.
def empty_base_commit(path: Path, *, agent_written: bool = False,
                      identity: dict | None = None) -> str:
    who = identity or LOCAL_AUTHOR
    if not agent_written:
        return _empty_base_in(Path(path), who)
    room = Path(tempfile.mkdtemp(prefix="haskap-empty-base-"))
    try:
        _git(room, "init", "-q", "--bare")
        sha = _empty_base_in(room, who)
        _git(room, "update-ref", "refs/heads/empty-base", sha)
        _copy_git(Path(path), "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                  "--end-of-options", str(room), "refs/heads/empty-base")
    finally:
        shutil.rmtree(room, ignore_errors=True)
    return sha


# Runs git commit-tree for the empty base in repo (unconfined, host_git.run: a repository
# whose config the harness wrote) by who, and returns the sha.
# Errors: CopyError when git fails or prints no sha.
def _empty_base_in(repo: Path, who: dict) -> str:
    proc = host_git.run(repo, "-c", "commit.gpgSign=false", "commit-tree", EMPTY_TREE,
                        "-m", INITIAL_MESSAGE, extra_env=_base_env(who))
    sha = proc.stdout.strip()
    if proc.returncode != 0 or not _SHA.fullmatch(sha):
        raise CopyError(f"could not make the empty base commit: {(proc.stderr or '').strip()[:200]}")
    return sha


# Makes a run's recorded empty base commit base again in the repository at path: by
# identity (the author the run recorded), else by LOCAL_AUTHOR, whichever gives base.
# Returns: (the sha of the last one made: base when one matched, its author as given or None).
# Errors: as empty_base_commit.
def remake_empty_base(path: Path, base: str, *, agent_written: bool = False,
                      identity: dict | None = None) -> tuple[str, dict | None]:
    sha = ""
    for who in ((identity, None) if identity else (None,)):
        sha = empty_base_commit(path, agent_written=agent_written, identity=who)
        if sha == base:
            return sha, who
    return sha, None


# Whether repo is a git repository with no commits yet (rev-parse --git-dir succeeds and
# head_of is ""). Runs unconfined: for the original.
def is_unborn(repo: Path) -> bool:
    return (_git(Path(repo), "rev-parse", "--git-dir", check=False) != ""
            and not head_of(repo))


# Whether the copy holds commit sha (git cat-file -e, confined, nothing writable).
def _has_commit(path: Path, sha: str) -> bool:
    proc = host_git.run_confined(path, "cat-file", "-e", f"{sha}^{{commit}}")
    return proc.returncode == 0


# Puts a working copy of origin at the run's base commit, verifies it, and locks it.
# Inputs: copy_root is where copies live (folder key_for(origin)); fresh deletes an existing
#   copy first; path is the copy a resume continues in (verified elsewhere,
#   workcopy_state), never made fresh; base is the commit a resumed run started from and
#   empty_base says it was the empty base commit. Without base the target is the origin's
#   HEAD; with it, the run keeps its base whatever the origin holds now. base_identity is
#   the author of an empty base commit made here (empty_base_commit; None: LOCAL_AUTHOR); a
#   recorded empty base is made again as it was (remake_empty_base). place is the folder a
#   new run's copy goes in (place_for, chosen by the sandbox's supervisor); without it and
#   without path, place_for(origin, copy_root).
# Returns: The Copy (base_sha is the commit the copy was verified at; origin_head is the
#   origin's HEAD now).
# Errors: CopyError when: fresh with path; path is missing; the origin has no commits and is
#   not an unborn repository; a recorded base is not a sha; another run holds the copy or
#   its lock cannot be evaluated (said with holder_words, never a process id); a recorded
#   base is in neither the copy nor the origin; the clone fails; the empty base cannot be made again with the recorded sha; the copy's
#   HEAD is not the target afterwards; the lock cannot be taken. ConfinementRefused and
#   GitUnsafe through host_git.
# Side effects: Restores file modes under an existing copy. Reuse: sets the copy's origin
#   URL, fetches, checks out and hard-resets to the target, removes untracked files except
#   the worktree and lock folders (git clean -fd), deletes harness/* branches already
#   contained in the target. New copy: clones the origin (no hardlinks) and checks out
#   the target. Both: creates WORKTREE_DIR, writes .git/info/exclude and the copy id, takes
#   the lock (_write_lock). For an origin with no commits, makes the empty base commit in
#   the copy (never in the origin).
# The verification at the end is the point: a reused copy is only as good as its reset,
# and reviewing a stale tree as current is worse than a failed run.
def prepare(*, origin: Path, copy_root: Path, run_id: str,
            fresh: bool = False, path: Path | None = None,
            base: str = "", empty_base: bool = False,
            base_identity: dict | None = None, place: Path | None = None) -> Copy:
    origin = Path(origin).resolve()
    if path is None and place is not None:
        # A new run's own folder (place_for), chosen where the sandbox is set up.
        copy_root, path = Path(place).resolve().parent, Path(place).resolve()
    elif path is not None:
        if fresh:
            raise CopyError("a resumed run continues in its own working copy; a fresh copy "
                            "would discard the work it holds")
        path = Path(path).resolve()
        if not path.is_dir():
            raise CopyError(f"the run's working copy {path} is not there")
        copy_root = path.parent
    else:
        copy_root = Path(copy_root).expanduser().resolve()
        path = place_for(origin, copy_root)

    origin_head = head_of(origin)
    target = origin_head
    empty = not target
    made_by = base_identity
    if empty and not is_unborn(origin):
        raise CopyError(f"{origin} is not a git repository with a branch to copy")
    kept = bool(base or empty_base)
    if kept:
        # A resume: the commit the run started from, not the origin's HEAD now.
        empty, target = bool(empty_base), ("" if empty_base else base)
        if not empty and not _SHA.fullmatch(target):
            raise CopyError(f"the run recorded a base that is not a commit id ({target[:60]!r})")
    gone = (f"the commit this run started from, {base[:12]}, is no longer in {origin} or in "
            "its working copy (the repository's history was rewritten since the pause). The "
            "run continues only on the commit it started from; start it again from the "
            "newer commit instead")

    if path.exists():
        # A builder of an earlier run could take the modes on the copy (it can
        # write only its worktree and the git dir, and change modes on what it
        # can reach). Access is restored before the copy is reused or deleted
        # (harness.record.reclaim).
        from harness.record.reclaim import restore_tree

        restore_tree(path, root=copy_root)
    in_use = is_in_use(path)
    if path.exists() and in_use is not False:
        # Not a process id: inside the sandbox every run is pid 2.
        raise CopyError(f"{holder_words(path)} is working in {path}; this run continues "
                        "once that run has finished")

    if fresh and path.exists():
        shutil.rmtree(path, ignore_errors=True)

    # An empty folder is no copy: the run's sandbox mounts its own copy's
    # folder, made empty by its supervisor for a copy not yet cloned (and a
    # fresh copy cannot remove the mount point itself, only what is in it).
    reused = path.exists() and any(path.iterdir())
    if reused:
        # Confined: the copy's config and attributes are a previous run's
        # builders'. What lands is checked below against the target sha.
        _copy_git(path, "remote", "set-url", "origin", str(origin), check=False)
        _copy_git(path, "fetch", "--quiet", "origin")
        if empty and kept and base:
            target, made_by = ((base, base_identity) if _has_commit(path, base) else
                               remake_empty_base(path, base, agent_written=True,
                                                 identity=base_identity))
        elif empty:
            target = empty_base_commit(path, agent_written=True, identity=base_identity)
        elif kept and not _has_commit(path, target):
            raise CopyError(gone)
        # --hard: a previous run's builders may have changed tracked files in the
        # main tree; none of it is wanted.
        _copy_git(path, "checkout", "--quiet", "--detach", target)
        _copy_git(path, "reset", "--hard", "--quiet", target)
        # Untracked files go too, except the worktree folder and lock: their paused
        # runs' worktrees are not this run's to delete. The ones an unsupported
        # development version left under the earlier name are never read, and kept
        # (legacy_names): what is in them is not this run's to delete either.
        from harness.runtime import legacy_names

        _copy_git(path, "clean", "-qfd", "-e", WORKTREE_DIR, "-e", LOCK_NAME,
                  "-e", legacy_names.LEGACY_WORKTREE_DIR, "-e", legacy_names.LEGACY_COPY_LOCK)
        # Candidate branches accumulate across runs. Only the ones the target
        # commit already contains go: a branch carrying other work is the only
        # copy of that work, and deleting it here would quietly discard a result
        # a person was told to go and look at.
        # Branches that cannot be read are not deleted (nothing is known to be redundant).
        try:
            redundant = [b for b in candidate_branches(path)
                         if b not in unmerged_branches(path, target)]
        except CopyError:
            redundant = []
        for branch in redundant:
            _copy_git(path, "branch", "-D", branch, check=False)
    else:
        copy_root.mkdir(parents=True, exist_ok=True)
        proc = host_git.run(copy_root, "clone", "--quiet", "--no-hardlinks", "--",
                            str(origin), str(path))
        if proc.returncode != 0:
            raise CopyError(f"could not copy {origin} to {path}: "
                            f"{(proc.stderr or proc.stdout).strip()[:300]}")
        if empty:
            # An empty origin: the copy is empty too, and the run's base is a
            # commit made here. The origin is not written to.
            if kept and base:
                target, made_by = remake_empty_base(path, base, identity=base_identity)
            else:
                target = empty_base_commit(path, identity=base_identity)
        elif kept and host_git.run(path, "cat-file", "-e", f"{target}^{{commit}}").returncode:
            shutil.rmtree(path, ignore_errors=True)      # just made here, and of no use
            raise CopyError(gone)
        _git(path, "checkout", "--quiet", "--detach", target)

    if kept and empty and base and target != base:
        raise CopyError("the run's empty base commit could not be made again")
    landed = copy_head(path)
    if landed != target:
        raise CopyError(
            f"{path} is at {landed[:12]} but the run's base is {target[:12]}. "
            "The copy was not reset to the commit under review; refusing to "
            "run against a tree that is not what it claims to be.")

    worktrees = path / WORKTREE_DIR
    worktrees.mkdir(exist_ok=True)
    _exclude_locally(path)
    # Which copy this is, so a resume can tell it from another folder.
    from harness.runtime import workcopy_state

    workcopy_state.ensure_copy_id(path)
    _write_lock(path, run_id)
    return Copy(path=path, origin=origin, base_sha=target, reused=reused, empty_base=empty,
                origin_head=origin_head, base_identity=made_by if empty else None)


# Adds the worktree folder and the lock file to the copy's .git/info/exclude (not
# .gitignore, which would put a harness file into every diff reviewers judge).
# Side effects: Rewrites .git/info/exclude through anchored (no link followed); an OSError
#   is swallowed (the worktrees then show as untracked in the copy's own status).
def _exclude_locally(path: Path) -> None:
    # Anchored: builders write the git directory, and `.git/info` replaced
    # with a link would otherwise take this write wherever it points.
    from harness.runtime import anchored

    try:
        current = (anchored.read_bytes(path, ".git/info/exclude") or b"").decode(
            "utf-8", errors="replace")
        wanted = [f"/{WORKTREE_DIR}/", f"/{LOCK_NAME}"]
        missing = [w for w in wanted if w not in current]
        if missing:
            anchored.write_bytes(path, ".git/info/exclude", (
                current.rstrip("\n") + "\n" + "\n".join(missing) + "\n").encode())
    except OSError:
        # Not fatal: the worktrees would show as untracked in the copy's own
        # status, which is untidy rather than wrong: builders work in their
        # worktrees, and nothing commits from the copy's main tree.
        return
