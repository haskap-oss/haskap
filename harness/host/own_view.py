# harness/host/own_view.py
# Purpose: What an agent changed in a run's working copy, seen by a Git of Haskap's own: its settings, its index and its
#   attributes, in a folder of the run that no agent can write. The copy's own .git folder is the agent's, and git believes
#   it: a file marked "assume unchanged" or "skip worktree" there, a filter that gives back the old text, another base in
#   the place of the real one, an exclude line, are all ways to a change nobody is shown. Here they say nothing. What is
#   left out on purpose (the project's .gitignore, a repository inside the copy) is named, not passed over.
# Used by: harness.host.cli (begin), harness.host.deliverables (the change view), harness.host.checks (what a checked
#   change does not hold), tests/host/test_own_view.py.
#
# Its folder, <run>/host/own-view, holds an index that stays from one look to the next, so git reads only the files that
# changed since. It begins as the one Haskap's own clone wrote, taken before any step ran. What the copy's files are now is
# compared with it to the nanosecond before each look (native git_index.distrust), since git itself does so by the second.
# Not told apart from the run's base: an object an agent forged in the copy's .git, where the project's own repository
# no longer holds the base (its objects are used wherever it does).

from __future__ import annotations

import contextlib
import os
import shutil
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from harness.platform import native
from harness.runtime import file_lock, git_ops, host_git

FOLDER = "own-view"
# Why a file is not in the change (the page's words for each: page/entry_run.js, erLeftOut).
IGNORED, INSIDE, UNREAD, NOT_TAKEN = "ignored", "own_repository", "unread", "not_taken"
# (The programs a filter names are not run; every other attribute only says how a file is shown.)
ATTRIBUTES = "* -filter\n"
_one = threading.Lock()


# What a look found: ``patch`` of the files the base has, ``new`` the paths of others, ``changed`` the paths of both, and
# ``left`` [(path, why)] what is left out.
@dataclass(frozen=True)
class Look:
    patch: str
    new: tuple[str, ...]
    changed: tuple[str, ...]
    left: tuple[tuple[str, str], ...]


# Keeps the index of the new working copy ``workspace``, which no step has run in yet, for the looks to come.
# Errors: None: without it the first look reads every file.
def begin(host_dir: Path, workspace: Path) -> None:
    index = Path(host_dir) / FOLDER / "index"
    with contextlib.suppress(OSError):
        index.parent.mkdir(mode=0o700)
        shutil.copy2(Path(workspace) / ".git" / "index", index)
        if sys.platform != "win32":
            # (All that changes from now on has another time to the nanosecond.)
            now = int(time.time()) + 1
            os.utime(index, (now, now))


# Returns: How working copy ``workspace`` stands against commit ``base``. ``repo``: the project it is of, if any;
#   ``hidden``: names at its top that are Haskap's (the keys for runs), of which nothing is said.
# Errors: GitError when git cannot read it; host_git.run_confined's.
def look(host_dir: Path, workspace: Path, base: str, *, repo: Path | str = "", hidden: tuple[str, ...] = ()) -> Look:
    folder, workspace = Path(host_dir) / FOLDER, Path(workspace).resolve()
    own = [Path(repo).resolve() / ".git" / "objects"] if repo else []
    places = [p for p in own if p.is_dir()] + [git_ops.copy_git_dir(workspace) / "objects"]
    with _locked(folder):
        # (As it stands first; made anew where it cannot be used: a base the project no longer holds, a damaged index.)
        ways = [(objects, keep) for keep in (True, False) for objects in places]
        for objects, keep in ([(None, True)] if _held(folder) == base else []) + ways:
            try:
                if objects is not None:
                    _make(folder, base, objects, keep=keep)
                return _look(folder, workspace, base, hidden)
            except (host_git.GitError, OSError) as exc:
                why = exc
    raise host_git.GitError(f"git could not read the working copy: {why}")


# Holds ``folder``, made when it is not there: one look at a time, of all programs.
@contextlib.contextmanager
def _locked(folder: Path):
    folder.mkdir(mode=0o700, exist_ok=True)
    with _one:
        fd = os.open(folder / "lock", os.O_WRONLY | os.O_CREAT | file_lock.NOFOLLOW | file_lock.CLOEXEC, 0o600)
        try:
            file_lock.flock(fd, file_lock.LOCK_EX)
            yield
        finally:
            os.close(fd)


# Returns: The commit the repository in ``folder`` was made for, or "".
def _held(folder: Path) -> str:
    with contextlib.suppress(OSError):
        return (folder / "repo" / "HEAD").read_text(encoding="ascii").strip()
    return ""


# Makes the repository in ``folder``, HEAD at ``base``, reading the objects in folder ``objects``. ``keep``: with the index
# kept there (begin).
# Errors: GitError; OSError.
def _make(folder: Path, base: str, objects: Path, *, keep: bool) -> None:
    room = Path(tempfile.mkdtemp(prefix="new-", dir=folder))
    try:
        host_git.out(room, "init", "-q", "--bare", "--template=")
        host_git.out(room, "config", "core.bare", "false")
        # (On Windows the person's git may have written the copy's lines as Windows does.)
        host_git.out(room, "config", "core.autocrlf", "input" if sys.platform == "win32" else "false")
        (room / "info").mkdir(exist_ok=True)
        (room / "info" / "attributes").write_text(ATTRIBUTES, encoding="ascii")
        (room / "objects" / "info").mkdir(exist_ok=True)
        (room / "objects" / "info" / "alternates").write_bytes(os.fsencode(f"{objects.resolve()}\n"))
        if keep and (folder / "index").is_file():
            shutil.copy2(folder / "index", room / "index")
        (room / "HEAD").write_text(f"{base}\n", encoding="ascii")
        file_lock.rmtree(folder / "repo", ignore_errors=True)
        file_lock.replace(room, folder / "repo")
    finally:
        file_lock.rmtree(room, ignore_errors=True)


def _look(folder: Path, workspace: Path, base: str, hidden: tuple[str, ...]) -> Look:
    repo = (folder / "repo").resolve()
    index = repo / "index"
    (repo / "index.lock").unlink(missing_ok=True)       # (Of a look cut off: this one alone is at work.)
    if sys.platform != "win32" and index.exists() and not native.part("git_index").distrust(index, workspace):
        index.unlink()
    own = (f"--git-dir={repo}", f"--work-tree={workspace}")
    # (A repository inside the copy is asked for its commit alone: git would run its filters to say more.)
    asked = [(*own, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored=matching",
              "--ignore-submodules=dirty", "--no-renames"),
             (*own, "diff", *host_git.DIFF_FLAGS, "--ignore-submodules=dirty", "--end-of-options", base, "--", ".",
              *(f":(exclude,top,literal){h}" for h in hidden)),
             # What the copy's own index takes though the project ignores it: a commit made there takes it as well.
             ("ls-files", "--cached", "--ignored", "--exclude-standard", "-z")]
    if not index.exists():
        asked.insert(0, (*own, "read-tree", base))
    got = host_git.run_confined_each(workspace, *asked, timeout=120, writable=[repo],
                                     readable=[Path((repo / "objects/info/alternates").read_text("utf-8").strip())])
    status, diff, forced = got[-3:]
    if diff.returncode:
        raise host_git.GitError(diff.stderr.strip()[:300])
    changed, new, left = [], [], []
    ignored = [p for p in forced.stdout.split("\0") if p] if not forced.returncode else []
    for line in status.stdout.split("\0"):
        how, path = line[:2], line[3:]
        if not path or path in hidden:
            continue
        if how == "!!":
            taken = [p for p in ignored if p == path or path.endswith("/") and p.startswith(path)]
            new += taken
            left += [] if taken == [path] else [(path, IGNORED)]
        elif how != "??":
            changed.append(path)
        elif path.endswith("/"):
            left.append((path, INSIDE))
        else:
            new.append(path)
    return Look(patch=diff.stdout, new=tuple(new), changed=(*changed, *new), left=tuple(left))
