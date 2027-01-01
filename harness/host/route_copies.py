# harness/host/route_copies.py
# Purpose: The working copies of routes that run at the same time, and how their changes are
#   brought together. Each route works in a whole copy of the run's working copy, so nothing one
#   route writes is seen by another while both run; when they have ended, each route's change is
#   merged into the run's working copy, one route after another, by Git's three-way merge against
#   the state they all started from.
# Used by: harness.host.routes, tests/security/test_snapshots_of_a_copy.py.
#
# Every copy is written by agents, so nothing in it decides how Git runs. Haskap keeps the
# snapshots in bare repositories of its own, in the routes' folder: <name>.git for a route and
# run.git for the run's working copy. A copy's own .git folder, config and filters are never used
# (info/attributes in Haskap's repositories turns filters and line-ending changes off), but a
# repository inside a copy (a folder with a .git of its own) has its own, and Git asks it what
# changed there: its filters run. So:
#   - every Git here runs confined (harness.runtime.host_git.run_confined: no network, writes only
#     where Haskap says, reads only these folders), none with Haskap's own rights;
#   - the Git that looks at a copy may write objects and its index (<name>.git/copy), and the copy
#     itself where a merge is written into it; never the settings, refs or anything else of Haskap's
#     repository, which would decide what the next Git there starts (a merge driver);
#   - before each use those settings are put back as Haskap means them and all else is taken out
#     (_ready): a run kept from an older Haskap may hold changed ones.
#
# A snapshot is a copy's files as Git would commit them: the files its .gitignore leaves out
# (installed packages, build output) stay behind, but a file the project already tracks is taken
# even when it is ignored.

from __future__ import annotations

import contextlib
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from harness.runtime import anchored, file_lock, host_git

# The run's own repository of snapshots, and the ref a snapshot is kept under.
RUN = "run"
REF = "refs/haskap/snapshot"
# Nothing in a copy converts a file on its way in or out.
ATTRIBUTES = "* -filter -ident -text -eol -working-tree-encoding\n"
IDENTITY = {"GIT_AUTHOR_NAME": "haskap", "GIT_AUTHOR_EMAIL": "haskap@localhost",
            "GIT_COMMITTER_NAME": "haskap", "GIT_COMMITTER_EMAIL": "haskap@localhost"}
# What a snapshot repository holds: its settings, objects and refs, and in COPY what Git keeps of the
# working copy (the index), for a Git whose shared folder is the repository (as a linked worktree's is).
COPY = "copy"
HEAD = b"ref: refs/heads/haskap\n"
KEEPS = frozenset({"HEAD", "config", "info", "objects", "refs", "packed-refs", COPY})
# A gc that a fetch starts ends with it: one left running would be stopped half way.
WAITS = ("-c", "gc.autoDetach=false", "-c", "maintenance.autoDetach=false")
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
# Returns: What plain_copy.settle_indexes takes, for the caller to give it before anything runs in the copy: once for all
#   the copies it makes, since that can wait for a second.
# Errors: CopiesError when it cannot be copied (what was copied is removed).
def copy_tree(src: Path, dest: Path) -> tuple[Path, Path, float]:
    from harness.runtime import plain_copy
    from harness.runtime.run_env import subprocess_env

    src, dest, began = Path(src), Path(dest), time.time()
    dest.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin" and shutil.which("cp"):
        got = subprocess.run(["cp", "-cRp", str(src), str(dest)], check=False, env=subprocess_env(),
                             capture_output=True, text=True, errors="replace")
        if got.returncode == 0:
            return src, dest, began
        file_lock.rmtree(dest, ignore_errors=True)
    try:
        plain_copy.copy_tree(src, dest)
    except OSError as exc:
        file_lock.rmtree(dest, ignore_errors=True)
        raise CopiesError(f"the working copy could not be copied: {exc}") from exc
    return src, dest, began


# The snapshots and merges of one group of routes, kept in ``folder``. ``leave_out`` names files
# at a copy's top that are never taken into a snapshot (the keys for runs in .env).
class Copies:

    def __init__(self, folder: Path, leave_out: tuple[str, ...] = ()) -> None:
        self.folder = Path(folder)
        self.leave_out = leave_out
        # Folders outside ``folder`` that the run's repository borrows objects from (harness.host.kept_copies).
        self.objects_from: tuple[Path, ...] = ()
        self._config: bytes | None = None
        # Routes at work at the same time each look at the run's repository too.
        self._one = threading.Lock()

    # Returns: The settings Git gives a new repository in ``folder`` (what the file system there can do), with
    #   line-ending changes off. Asked of Git once, in a new folder nobody else has.
    def _settings(self) -> bytes:
        if self._config is None:
            with tempfile.TemporaryDirectory(prefix=".settings-", dir=self.folder) as new:
                host_git.out(new, "init", "-q", "--bare", "--template=")
                host_git.out(new, "config", "core.bare", "false")
                host_git.out(new, "config", "core.autocrlf", "false")
                self._config = (Path(new) / "config").read_bytes()
        return self._config

    # Returns: The bare repository of ``name``'s snapshots, made when it is not there, its settings as Haskap
    #   means them (_ready). A route's reads the run's objects, so a file nobody changed is kept once.
    # Errors: CopiesError.
    def _repo(self, name: str) -> Path:
        self.folder.mkdir(parents=True, exist_ok=True)
        borrowed = self.objects_from if name == RUN else (self._repo(RUN) / "objects",)
        with self._one:
            self._ready(f"{name}.git", b"".join(os.fsencode(f"{at}\n") for at in borrowed))
        return self.folder / f"{name}.git"

    # Makes snapshot repository ``rel`` ready for use: what decides how Git runs in it is put there as Haskap
    #   means it and anything else is taken out (settings, hooks, a commondir, indexes that are said to be made
    #   from its objects), whoever put it there. Each file and folder is opened as itself, never through a link,
    #   and a file that is right already is left, since another route may be reading it.
    # Errors: CopiesError when it cannot be done.
    def _ready(self, rel: str, borrowed: bytes) -> None:
        exclude = "".join(f"/{n}\n" for n in self.leave_out).encode()
        want = {"config": self._settings(), "HEAD": HEAD, "info/attributes": ATTRIBUTES.encode(),
                "info/exclude": exclude, f"{COPY}/HEAD": HEAD, f"{COPY}/commondir": b"..\n",
                **({"objects/info/alternates": borrowed} if borrowed else {})}
        keeps = {"": KEEPS, "info": {"attributes", "exclude"}, COPY: {"HEAD", "commondir", "index"},
                 "objects/info": {"alternates"} if borrowed else set()}
        try:
            for part in ("info", COPY, "objects/info", "objects/pack", "refs"):
                anchored.folder(self.folder, f"{rel}/{part}")
            self._index_of_an_older_haskap(rel)
            for part, keep in keeps.items():
                with anchored.parent_of(self.folder, "/".join(p for p in (rel, part, "x") if p)) as (d, _):
                    for name in anchored.names_at(d):
                        if name not in keep:
                            anchored.remove_at(d, name)
            with anchored.parent_of(self.folder, f"{rel}/objects/pack/x") as (d, _):
                for name in anchored.names_at(d):
                    if name.startswith("multi-pack-index") or name.endswith(".bitmap"):
                        anchored.remove_at(d, name)
            for file, data in want.items():
                self._put(f"{rel}/{file}", data)
        except OSError as exc:
            raise CopiesError(f"the snapshots cannot be kept: {exc}") from exc

    # Puts ``data`` at ``rel``, whatever is there (a folder too), unless it is there already.
    def _put(self, rel: str, data: bytes) -> None:
        with contextlib.suppress(OSError):
            if anchored.read_bytes(self.folder, rel, len(data) + 1) == data:
                return
        with anchored.own_way(self.folder, rel) as (d, name), contextlib.suppress(FileNotFoundError):
            if stat.S_ISDIR(anchored.lstat_at(d, name).st_mode):
                anchored.remove_at(d, name)
        anchored.put_bytes(self.folder, rel, data)

    # An older Haskap kept the index beside the settings: a merge it began is finished with it (settle).
    def _index_of_an_older_haskap(self, rel: str) -> None:
        if os.path.lexists(self.folder / rel / COPY / "index"):
            return
        with contextlib.suppress(OSError):
            data = anchored.read_bytes(self.folder, f"{rel}/index")
            if data:
                anchored.put_bytes(self.folder, f"{rel}/{COPY}/index", data)

    # Returns: The folders a Git that reads these snapshots may read.
    def reads(self) -> list[Path]:
        return [self.folder.resolve(), *self.objects_from]

    # Runs git on working copy ``ws`` with ``repo`` as its repository, confined to writing objects, its index
    #   and ``writable``.
    # Returns: Its output.
    # Errors: CopiesError when it fails.
    def _git(self, repo: Path, ws: Path, *args: str, writable=()) -> str:
        repo = repo.resolve()
        got = host_git.run_confined(ws, f"--git-dir={repo / COPY}", f"--work-tree={Path(ws).resolve()}", *args,
                                    writable=[repo / "objects", repo / COPY, *writable], readable=self.reads())
        return self._said(args[0], got)

    # Runs git in snapshot repository ``repo`` alone, confined: no working copy is in reach, and of what an
    #   agent wrote it reads objects only, by the settings _ready put there. ``but``: settings for this call.
    # Returns: Its output.
    # Errors: CopiesError when it fails.
    def _own(self, repo: Path, *args: str, but: tuple[str, ...] = ()) -> str:
        return self._said(args[0], host_git.run_confined(repo, *but, *args, writable=[self._whole(repo)],
                                                         readable=self.reads(), extra_env=IDENTITY))

    # Returns: The repository ``repo`` is, or is the part COPY of.
    @staticmethod
    def _whole(repo: Path) -> Path:
        repo = repo.resolve()
        return repo.parent if repo.name == COPY else repo

    @staticmethod
    def _said(name: str, got) -> str:
        if got.returncode:
            raise CopiesError(f"git {name} failed: {got.stderr.strip()[:400]}")
        return got.stdout

    # Returns: The tree of commit ``commit`` of ``name``'s snapshots, exported to ``dest``.
    # Errors: CopiesError; harness.runtime.git_ops.export_tree's.
    def export(self, name: str, commit: str, dest: Path) -> Path:
        from harness.runtime import git_ops

        return git_ops.export_tree(self._repo(name), commit, dest, readable=self.reads())

    # Returns: The change from commit ``a`` to ``b`` of ``name``'s snapshots, a harness.models.Diff.
    # Errors: CopiesError; harness.runtime.git_ops.diff_between's.
    def diff(self, name: str, a: str, b: str):
        from harness.runtime import git_ops

        return git_ops.diff_between(self._repo(name), a, b, confined=True, readable=self.reads())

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
        repo = self._repo(name)
        tree = self._own(repo / COPY, "write-tree").strip()
        commit = self._own(repo, "commit-tree", tree, *(["-p", parent] if parent else []), "-m", name).strip()
        self._own(repo, "update-ref", REF, commit)
        return commit

    # Returns: The files that differ between commits ``a`` and ``b`` of ``name``'s snapshots.
    def changed(self, name: str, a: str, b: str) -> tuple[str, ...]:
        got = self._own(self._repo(name), "diff", *host_git.DIFF_FLAGS, "--name-only", "-z", a, b, but=host_git.AS_IT_IS)
        return tuple(p for p in got.split("\0") if p)

    # Returns: What working copy ``ws`` of route ``name`` changed since commit ``base``, as a patch.
    # Errors: CopiesError.
    def patch(self, name: str, ws: Path, base: str) -> str:
        return self.between(name, base, self.snapshot(name, ws, base))

    # Returns: What changed between commits ``a`` and ``b`` of ``name``'s snapshots, as a patch.
    # Errors: CopiesError.
    def between(self, name: str, a: str, b: str) -> str:
        try:
            return self.diff(name, a, b).patch
        except host_git.GitError as exc:
            raise CopiesError(str(exc)) from exc

    # Brings route ``name``'s snapshot ``theirs`` into the run's working copy ``ws``: a three-way
    #   merge with ``base``, the snapshot both started from. Only the files that change are
    #   written. A file both changed in the same place is left with Git's conflict marks.
    #   ``planned`` is called with the merged state's commit and conflicts before anything is written, so a
    #   merge cut short can be finished (settle).
    # Returns: What it did (Merged).
    # Errors: CopiesError; nothing in ``ws`` was changed when it was raised before writing.
    def merge(self, name: str, theirs: str, base: str, ws: Path, planned=None) -> Merged:
        ours = self.snapshot(RUN, ws, base)
        source, repo = self._repo(name).resolve(), self._repo(RUN)
        if sys.platform == "win32":
            # (There Git starts upload-pack by its sh, which cannot start in Windows' sandbox; a bundle it reads
            # itself. The next _ready takes it out.)
            bundle = source / COPY / "bundle"
            self._own(source, "bundle", "create", "--quiet", str(bundle), REF)
            source = bundle
        self._own(repo, "fetch", "-q", "--no-tags", "--no-write-fetch-head", "--end-of-options", str(source),
                  f"+{REF}:refs/haskap/routes/{name}", but=WAITS)
        got = host_git.run_confined(repo, "merge-tree", "--write-tree", "--name-only", "--no-messages",
                                    "-z", ours, theirs, writable=[repo.resolve()], readable=self.reads())
        parts = got.stdout.split("\0")
        if got.returncode not in (0, 1) or not parts[0].strip():
            raise CopiesError(f"git merge-tree failed: {got.stderr.strip()[:400]}")
        tree = parts[0].strip()
        conflicts = tuple(p for p in parts[1:] if p)
        merged = self._own(repo, "commit-tree", tree, "-p", ours, "-p", theirs, "-m", f"with {name}").strip()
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
