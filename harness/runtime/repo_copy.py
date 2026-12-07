# harness/runtime/repo_copy.py
# Purpose: The reused working copy of the target repository a run works in, so the original is never touched.
# Used by: harness.runtime.sandbox.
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
import os
import re
import sys
from pathlib import Path

from harness.runtime import file_lock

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


# A working copy is written by builders: its config, attributes and hooks are
# theirs. Changing or reading it with git (`_copy_git`, `_has_commit`,
# `copy_head`, `present_result`) is confined as a builder is, writable at most
# the copy; reading its branches (`candidate_branches`, `unmerged_branches`) is
# a fetch into a temporary repository the harness owns, which takes nothing from
# the served repository's config. `_git` is for the original repository and a
# copy the harness has just cloned. `empty_base_commit` for a reused copy makes
# the commit in a temporary repository the harness owns and fetches it into the
# copy confined. See host_git.


# Copies this process holds, by path: the open descriptor carrying the flock.
_HELD: dict[str, int] = {}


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


