# harness/host/route_copies.py
# Purpose: The working copies of routes that run at the same time, and how their changes are
#   brought together. Each route works in a whole copy of the run's working copy, so nothing one
#   route writes is seen by another while both run; when they have ended, each route's change is
#   merged into the run's working copy, one route after another, by Git's three-way merge against
#   the state they all started from.
# Used by: harness.host.routes, tests/host/test_route_copies.py.
#
# Every copy is written by agents, so nothing in it decides how Git runs. Haskap keeps the
# snapshots in bare repositories of its own, in the routes' folder: <name>.git for a route and
# run.git for the run's working copy. Git reads and writes a copy only confined (harness.runtime
# .host_git.run_confined: no network, writes only where Haskap says), and a copy's own .git folder,
# config and filters are never used (info/attributes in Haskap's repositories turns filters and
# line-ending changes off).
#
# A snapshot is a copy's files as Git would commit them: the files its .gitignore leaves out
# (installed packages, build output) stay behind, but a file the project already tracks is taken
# even when it is ignored.

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from harness.runtime import file_lock, host_git

# The run's own repository of snapshots, and the ref a snapshot is kept under.
RUN = "run"
REF = "refs/haskap/snapshot"
# Nothing in a copy converts a file on its way in or out.
ATTRIBUTES = "* -filter -ident -text -eol -working-tree-encoding\n"
IDENTITY = {"GIT_AUTHOR_NAME": "haskap", "GIT_AUTHOR_EMAIL": "haskap@localhost",
            "GIT_COMMITTER_NAME": "haskap", "GIT_COMMITTER_EMAIL": "haskap@localhost"}
# The most paths given to one git command.
PATHS = 400


# The copies cannot be made or brought together; the message says why.
class CopiesError(RuntimeError):
    pass


# What merging one route's change did: the files it changed, and those both it and what was
# merged before it changed in a way Git cannot put together (left marked in the working copy).
@dataclass(frozen=True)
class Merged:
    files: tuple[str, ...]
    conflicts: tuple[str, ...]


# Copies the working copy ``src`` whole to ``dest`` (which must not exist), links as links. On a
#   file system that shares unchanged data between copies (Btrfs, XFS, APFS) it takes almost no
#   room or time.
# Errors: CopiesError when it cannot be copied (what was copied is removed).
def copy_tree(src: Path, dest: Path) -> None:
    from harness.runtime import plain_copy
    from harness.runtime.run_env import subprocess_env

    src, dest = Path(src), Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin" and shutil.which("cp"):
        got = subprocess.run(["cp", "-cRp", str(src), str(dest)], check=False, env=subprocess_env(),
                             capture_output=True, text=True, errors="replace")
        if got.returncode == 0:
            return
        file_lock.rmtree(dest, ignore_errors=True)
    try:
        plain_copy.copy_tree(src, dest)
    except OSError as exc:
        file_lock.rmtree(dest, ignore_errors=True)
        raise CopiesError(f"the working copy could not be copied: {exc}") from exc


# The snapshots and merges of one group of routes, kept in ``folder``. ``leave_out`` names files
# at a copy's top that are never taken into a snapshot (the keys for runs in .env).
class Copies:

    def __init__(self, folder: Path, leave_out: tuple[str, ...] = ()) -> None:
        self.folder = Path(folder)
        self.leave_out = leave_out
        # Folders outside ``folder`` that the run's repository borrows objects from (harness.host.kept_copies).
        self.objects_from: tuple[Path, ...] = ()

    # Returns: The bare repository of ``name``'s snapshots, made when it is not there. A route's
    #   reads the run's objects, so a file nobody changed is kept once.
    def _repo(self, name: str) -> Path:
        repo = self.folder / f"{name}.git"
        if (repo / "HEAD").is_file():
            return repo
        repo.mkdir(parents=True, exist_ok=True)
        host_git.out(repo, "init", "-q", "--bare")
        host_git.out(repo, "config", "core.bare", "false")
        host_git.out(repo, "config", "core.autocrlf", "false")
        info = repo / "info"
        info.mkdir(exist_ok=True)
        (info / "attributes").write_text(ATTRIBUTES, encoding="utf-8")
        (info / "exclude").write_text("".join(f"/{n}\n" for n in self.leave_out),
                                      encoding="utf-8")
        if name != RUN:
            (repo / "objects" / "info").mkdir(parents=True, exist_ok=True)
            (repo / "objects" / "info" / "alternates").write_bytes(
                f"{self._repo(RUN) / 'objects'}\n".encode())
        return repo

    # Runs git on working copy ``ws`` with ``repo`` as its repository, confined to writing
    #   ``writable``.
    # Returns: Its output.
    # Errors: CopiesError when it fails.
    def _git(self, repo: Path, ws: Path, *args: str, writable=()) -> str:
        got = host_git.run_confined(ws, f"--git-dir={repo.resolve()}",
                                    f"--work-tree={Path(ws).resolve()}", *args,
                                    writable=[repo.resolve(), *writable],
                                    readable=[self.folder.resolve(), *self.objects_from])
        if got.returncode:
            raise CopiesError(f"git {args[0]} failed: {got.stderr.strip()[:400]}")
        return got.stdout

    # Returns: The files the project tracks in ``ws`` although its .gitignore names them; [] for
    #   a folder that is no Git repository.
    def _tracked_but_ignored(self, ws: Path) -> list[str]:
        if not (Path(ws) / ".git").exists():
            return []
        got = host_git.run_confined(ws, "ls-files", "-ci", "--exclude-standard", "-z")
        return [p for p in got.stdout.split("\0") if p] if got.returncode == 0 else []

    # Takes a snapshot of working copy ``ws`` for ``name``, on top of commit ``parent``.
    # Returns: Its commit.
    # Errors: CopiesError.
    def snapshot(self, name: str, ws: Path, parent: str = "") -> str:
        repo = self._repo(name)
        self._git(repo, ws, "add", "-A", "--", ".")
        ignored = [p for p in self._tracked_but_ignored(ws)
                   if p not in self.leave_out and os.path.lexists(Path(ws) / p)]
        for k in range(0, len(ignored), PATHS):
            self._git(repo, ws, "--literal-pathspecs", "add", "-f", "--",
                      *ignored[k:k + PATHS])
        try:
            tree = host_git.out(repo, "write-tree").strip()
            commit = host_git.out(repo, "commit-tree", tree, *(["-p", parent] if parent else []),
                                  "-m", name, extra_env=IDENTITY).strip()
            host_git.out(repo, "update-ref", REF, commit)
        except host_git.GitError as exc:
            raise CopiesError(str(exc)[:400]) from exc
        return commit

    # Returns: The files that differ between commits ``a`` and ``b`` of ``name``'s snapshots.
    def changed(self, name: str, a: str, b: str) -> tuple[str, ...]:
        got = host_git.out(self._repo(name), "diff", *host_git.DIFF_FLAGS, "--name-only", "-z",
                           a, b)
        return tuple(p for p in got.split("\0") if p)

    # Returns: What working copy ``ws`` of route ``name`` changed since commit ``base``, as a patch.
    # Errors: CopiesError.
    def patch(self, name: str, ws: Path, base: str) -> str:
        return self.between(name, base, self.snapshot(name, ws, base))

    # Returns: What changed between commits ``a`` and ``b`` of ``name``'s snapshots, as a patch.
    # Errors: CopiesError.
    def between(self, name: str, a: str, b: str) -> str:
        try:
            return host_git.out(self._repo(name), "diff", *host_git.DIFF_FLAGS, a, b)
        except host_git.GitError as exc:
            raise CopiesError(str(exc)[:400]) from exc

    # Brings route ``name``'s snapshot ``theirs`` into the run's working copy ``ws``: a three-way
    #   merge with ``base``, the snapshot both started from. Only the files that change are
    #   written. A file both changed in the same place is left with Git's conflict marks.
    #   ``planned`` is called with the merged state's commit and conflicts before anything is written, so a
    #   merge cut short can be finished (settle).
    # Returns: What it did (Merged).
    # Errors: CopiesError; nothing in ``ws`` was changed when it was raised before writing.
    def merge(self, name: str, theirs: str, base: str, ws: Path, planned=None) -> Merged:
        ours = self.snapshot(RUN, ws, base)
        repo = self._repo(RUN)
        try:
            host_git.out(repo, "fetch", "-q", "--no-tags", "--no-write-fetch-head",
                         "--end-of-options", str(self._repo(name).resolve()),
                         f"+{REF}:refs/haskap/routes/{name}")
        except host_git.GitError as exc:
            raise CopiesError(str(exc)[:400]) from exc
        got = host_git.run(repo, "merge-tree", "--write-tree", "--name-only", "--no-messages",
                           "-z", ours, theirs)
        parts = got.stdout.split("\0")
        if got.returncode not in (0, 1) or not parts[0].strip():
            raise CopiesError(f"git merge-tree failed: {got.stderr.strip()[:400]}")
        tree = parts[0].strip()
        conflicts = tuple(p for p in parts[1:] if p)
        merged = host_git.out(repo, "commit-tree", tree, "-p", ours, "-p", theirs, "-m",
                              f"with {name}", extra_env=IDENTITY).strip()
        if planned is not None:
            planned(merged, conflicts)
        # The index is the one the snapshot just made, so Git writes only what differs.
        self._git(repo, ws, "read-tree", "-m", "-u", ours, merged,
                  writable=[Path(ws).resolve()])
        return Merged(files=self.changed(name, base, theirs), conflicts=conflicts)

    # Finishes writing merged state ``merged`` into ``ws`` after a merge cut short.
    # Errors: CopiesError.
    def settle(self, merged: str, ws: Path) -> None:
        self._git(self._repo(RUN), ws, "read-tree", "--reset", "-u", merged,
                  writable=[Path(ws).resolve()])


# Returns: Which of ``files`` in ``ws`` still hold Git's conflict marks (a link is not followed).
def still_marked(ws: Path, files) -> list[str]:
    out = []
    for rel in files:
        p = Path(ws) / rel
        if p.is_symlink() or not p.is_file():
            continue
        lines = p.read_bytes().splitlines()
        if any(ln.startswith(b"<<<<<<< ") for ln in lines) \
                and any(ln.startswith(b">>>>>>> ") for ln in lines):
            out.append(rel)
    return out
