# harness/host/own_view.py
# Purpose: What an agent changed in a run's working copy, seen by a Git of Haskap's own: its settings, its index and its
#   attributes, in a folder of the run that no agent can write. The copy's own .git folder is the agent's, and git believes
#   it: a file marked "assume unchanged" or "skip worktree" there, a filter that gives back the old text, another base in
#   the place of the real one, an exclude line, are all ways to a change nobody is shown. Here they say nothing. What is
#   left out on purpose (the project's .gitignore, a repository inside the copy) or cannot be read is named, not passed over.
# Used by: harness.host.cli and harness.host.go_back (begin), harness.host.deliverables (the change view),
#   harness.host.checks (what a checked change does not hold), tests/host/test_own_view.py.
#
# Its folder, <run>/host/own-view, holds an index that stays from one look to the next, and "begun", a file as old as the
# moment before the first step ran. Each file that the system says changed since then is read at every look (native
# git_index.distrust): one written through a memory map has the time of the first such write alone, so a look that
# believed the time of the look before would miss the writes after it. The index begins as the one Haskap's own clone
# wrote. The base is read from the project's own repository, which no agent can write, and from the copy's only where
# the project does not hold it (Look.copied says so): an object an agent forged there is a base that is not the real one.

from __future__ import annotations

import contextlib
import os
import re
import shutil
import stat
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from harness.platform import native
from harness.runtime import anchored, file_lock, git_ops, host_git

FOLDER = "own-view"
BEGUN = "begun"
# Why a file is not in the change (the page's words for each: page/entry_run.js, erLeftOut).
IGNORED, INSIDE, UNREAD = "ignored", "own_repository", "unread"
# (Of a checked change: what the copy holds and it does not, and what it holds otherwise than the copy.)
NOT_TAKEN, OTHERWISE = "not_taken", "otherwise"
# (The programs a filter names are not run; every other attribute only says how a file is shown.)
ATTRIBUTES = "* -filter\n"
# How much of a path is told (one that git finds too long to open can be of any length).
PATH_CHARS = 300
# How long the names beside a folder that git cannot look into may be together, to be told to it one by one.
BESIDE_CHARS = 50_000
_UNLISTED = "warning: could not open directory '"


# What a look found: ``patch`` of the files the base has, ``new`` the paths of others, ``changed`` the paths of both,
# ``left`` [(path, why)] what is left out, and ``copied`` whether the base itself was read from the agent's copy.
@dataclass(frozen=True)
class Look:
    patch: str
    new: tuple[str, ...]
    changed: tuple[str, ...]
    left: tuple[tuple[str, str], ...]
    copied: bool = False


# Keeps the index of the new working copy ``workspace``, which no step has run in yet, for the looks to come. ``earlier``:
# the host folder of the run whose files it goes on from, whose own index is taken: an agent wrote the copy's.
# Errors: None: without it every look reads every file.
def begin(host_dir: Path, workspace: Path, earlier: Path | None = None) -> None:
    folder = Path(host_dir) / FOLDER
    was = [Path(workspace) / ".git" / "index"] if earlier is None else [
        Path(earlier) / FOLDER / "repo" / "index", Path(earlier) / FOLDER / "index"]
    with contextlib.suppress(OSError):
        folder.mkdir(mode=0o700)
        if index := next((p for p in was if p.is_file()), None):
            shutil.copyfile(index, folder / "index")
        (folder / BEGUN).touch()


# Returns: How working copy ``workspace`` stands against commit ``base``. ``repo``: the project it is of, if any;
#   ``hidden``: names at its top that are Haskap's (the keys for runs), of which nothing is said.
# Errors: GitError when git cannot read it; host_git.run_confined's.
def look(host_dir: Path, workspace: Path, base: str, *, repo: Path | str = "", hidden: tuple[str, ...] = ()) -> Look:
    folder, workspace = Path(host_dir) / FOLDER, Path(workspace).resolve()
    with _locked(folder):
        # (As it stands first; made anew where it cannot be used: a project that was moved, a damaged index.)
        for keep in (None, True, False):
            try:
                if keep is not None:
                    _make(folder, base, workspace, repo, keep=keep)
                elif _held(folder) != base:
                    continue
                return _look(folder, workspace, base, hidden)
            except (host_git.GitError, OSError) as exc:
                why = exc
    raise host_git.GitError(f"git could not read the working copy: {why}")


# Returns: The repository of the run with folder ``host_dir`` that the last look used, and the folders of objects it reads.
def repository(host_dir: Path) -> tuple[Path, list[Path]]:
    repo = (Path(host_dir) / FOLDER / "repo").resolve()
    return repo, _borrowed(repo)


# Holds ``folder``, made when it is not there: one look at a run at a time, of all programs.
@contextlib.contextmanager
def _locked(folder: Path):
    folder.mkdir(mode=0o700, exist_ok=True)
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


# Returns: The folder that repository ``repo`` of the person's keeps its objects in (that of the main one, for a linked
#   worktree); None where there is none.
def _objects_of(repo: Path | str) -> Path | None:
    if not repo or not Path(repo).is_dir():
        return None
    got = host_git.run(repo, "rev-parse", "--path-format=absolute", "--git-path", "objects")
    objects = Path(got.stdout.rstrip("\n"))
    return objects.resolve() if not got.returncode and objects.is_dir() else None


# Returns: The folders of objects that the repository in ``repo`` reads: the one it names, and what each borrows from. Of
#   one that reads the agent's copy, the copy's own folder alone: a copy is made to borrow from nowhere, so what it names
#   there, or a link in that folder's place, is the agent's word.
def _borrowed(repo: Path) -> list[Path]:
    out, todo, copied = [], [repo / "objects"], (repo / "copied").exists()
    while todo and len(out) < 20:
        at = todo.pop(0)
        with contextlib.suppress(OSError, ValueError):
            for line in os.fsdecode(anchored.read_bytes(at, "info/alternates", 65536) or b"").splitlines():
                place = (at / line).resolve()
                if line and not line.startswith("#") and place not in out and (not copied or place == at / line):
                    out.append(place)
                    todo += [] if copied else [place]
    return out


# Makes the repository in ``folder``, HEAD at ``base``, reading the objects of project ``repo``, and those of
# ``workspace`` only where the project does not hold the base. ``keep``: with the index kept there (begin).
# Errors: GitError; OSError.
def _make(folder: Path, base: str, workspace: Path, repo: Path | str, *, keep: bool) -> None:
    room = Path(tempfile.mkdtemp(prefix="new-", dir=folder))
    try:
        host_git.out(room, "init", "-q", "--bare", "--template=")
        host_git.out(room, "config", "core.bare", "false")
        # (On Windows the person's git may have written the copy's lines as Windows does.)
        host_git.out(room, "config", "core.autocrlf", "input" if sys.platform == "win32" else "false")
        (room / "info").mkdir(exist_ok=True)
        (room / "info" / "attributes").write_text(ATTRIBUTES, encoding="ascii")
        (room / "objects" / "info").mkdir(exist_ok=True)
        lent, objects = room / "objects" / "info" / "alternates", _objects_of(repo)
        if objects is not None:
            lent.write_bytes(os.fsencode(f"{objects}\n"))
        if objects is None or host_git.run(room, "cat-file", "-e", f"{base}^{{commit}}").returncode:
            lent.write_bytes(os.fsencode(f"{git_ops.copy_git_dir(workspace) / 'objects'}\n"))
            (room / "copied").touch()
        if keep and (folder / "index").is_file():
            shutil.copyfile(folder / "index", room / "index")
        (room / "HEAD").write_text(f"{base}\n", encoding="ascii")
        file_lock.rmtree(folder / "repo", ignore_errors=True)
        file_lock.replace(room, folder / "repo")
    finally:
        file_lock.rmtree(room, ignore_errors=True)


# Has git read again what changed in ``workspace`` since the run of ``folder`` began, whatever its ``index`` holds.
def _prepare(folder: Path, index: Path, workspace: Path) -> None:
    if sys.platform == "win32" or not index.exists():
        return
    try:
        since = (folder / BEGUN).stat().st_mtime_ns
    except OSError:
        since = 0
    if not native.part("git_index").distrust(index, workspace, since):
        index.unlink()
        return
    # (Newer than every file: git would read those of the second it was written in once more.)
    now = int(time.time()) + 1
    os.utime(index, (now, now))


# Returns: Whether git can read what stands at ``path`` in ``workspace``, or need not (a link, a folder, nothing at all).
def _readable(workspace: Path, path: str) -> bool:
    try:
        mode = os.lstat(workspace / path).st_mode
        if stat.S_ISREG(mode):
            anchored.read_bytes(workspace, path, 1)
        return stat.S_ISREG(mode) or stat.S_ISLNK(mode) or stat.S_ISDIR(mode)
    except FileNotFoundError:
        return True
    except (OSError, ValueError):
        return False


# Returns: The folders of ``workspace`` ("" for its top) whose .gitignore is a named pipe: git waits at one without an end.
def _piped(workspace: Path) -> list[str]:
    out = []
    for at, folders, files in os.walk(workspace):
        folders[:] = [f for f in folders if f != ".git"]
        if ".gitignore" in files and host_git._is_pipe(os.path.join(at, ".gitignore"), links=False):
            out.append("" if Path(at) == workspace else Path(at).relative_to(workspace).as_posix())
    return out


# Returns: What of ``workspace`` is in none of its folders ``shut``, each path that holds none of them told once. (Git opens
#   the .gitignore of a folder it was told to leave out, but of none beside those it was told to look at.)
def _beside(workspace: Path, shut: list[str]) -> list[str]:
    out, todo = [], [""]
    while todo:
        at = todo.pop()
        if at in shut:
            continue
        if at and not any(p.startswith(f"{at}/") for p in shut):
            out.append(at)
            continue
        with contextlib.suppress(OSError):
            todo += [f"{at}/{n}".lstrip("/") for n in os.listdir(workspace / at) if n != ".git"]
    return out


def _look(folder: Path, workspace: Path, base: str, hidden: tuple[str, ...]) -> Look:
    repo = (folder / "repo").resolve()
    index = repo / "index"
    (repo / "index.lock").unlink(missing_ok=True)       # (Of a look cut off: this one alone is at work.)
    # What git cannot read, found when it fails: ``shut`` files, and ``piped`` folders whose new files it cannot list.
    shut, piped, beside, whole = [], [], [], True
    while True:
        _prepare(folder, index, workspace)
        status, diff, forced = _ask(repo, workspace, base, [*hidden, *shut], None if "" in piped else beside, whole=whole)
        if not diff.returncode:
            break
        if "is a named pipe" in diff.stderr:
            found = [p for p in _piped(workspace) if p not in piped]
            piped += found
            beside = _beside(workspace, piped) if piped else []
            if piped and (not beside or sum(map(len, beside)) > BESIDE_CHARS):
                piped, beside = list(dict.fromkeys([*piped, ""])), []
            # (None there: it is in the copy's own .git.)
            again, whole = bool(found) or whole, whole and bool(found)
        else:
            found = [p for p in _paths(status.stdout)[0] if p not in shut and not _readable(workspace, p)]
            shut += found
            again = bool(found)
        if not again:
            raise host_git.GitError(diff.stderr.strip()[:300])
    # (The paths first, as they are, then the patch.)
    raw, _, patch = diff.stdout.partition("\0\0") if diff.stdout.startswith(":") else ("", "", diff.stdout)
    changed = dict.fromkeys(raw.split("\0")[1::2])
    seen, others, gone = _paths(status.stdout)
    ignored = [p for p in forced.stdout.split("\0") if p] if not forced.returncode else []
    new, left = [], [(p, UNREAD) for p in (*shut, *(f"{p or '.'}/" for p in piped))]
    for path in gone:
        taken = [p for p in ignored if p == path or path.endswith("/") and p.startswith(path)]
        new += taken
        left += [] if taken == [path] else [(path, IGNORED)]
    for path in others:
        if path.endswith("/"):
            left.append((path, INSIDE))
        else:
            new.append(path)
    left += [(p, UNREAD) for p in seen if p not in changed and p not in shut]
    left += [(f"{p}/", UNREAD) for p in _unlisted(status.stderr)]
    left += [(f"{p}/", INSIDE) for p in _filled(index, workspace)]
    kept = dict.fromkeys((p if len(p) <= PATH_CHARS else p[:PATH_CHARS] + "…", why) for p, why in left
                         if p not in hidden)
    new = [p for p in new if p not in hidden]
    return Look(patch=patch, new=tuple(new), changed=tuple(dict.fromkeys((*changed, *new))), left=tuple(kept),
                copied=(repo / "copied").exists())


# Returns: What git says of ``workspace``, asked with repository ``repo`` of Haskap's own: its status, its difference from
#   ``base`` (each path, then the patch), and what the copy's own index takes though the project ignores it (a commit
#   made there takes it as well). ``out`` are paths left out of the difference; ``beside`` the paths to list new files in
#   (all of it when empty, nowhere for None); ``whole``: the copy's own repository is asked too.
def _ask(repo: Path, workspace: Path, base: str, out: list[str], beside: list[str] | None, *, whole: bool) -> list:
    # (Which attributes the files have is the base's to say: an agent's .gitattributes could hide what a file holds.)
    own = (f"--git-dir={repo}", f"--work-tree={workspace}", f"--attr-source={base}")
    listed = ("--untracked-files=no",) if beside is None else ("--untracked-files=all", "--ignored=matching")
    # (A repository inside the copy is asked for its commit alone: git would run its filters to say more.)
    asked = [(*own, "status", "--porcelain=v1", "-z", *listed, "--ignore-submodules=dirty", "--no-renames", "--",
              *([f":(top,literal){p}" for p in beside] if beside else ".")),
             (*own, "diff", "--raw", "-p", "-z", "--full-index", *host_git.DIFF_FLAGS, "--ignore-submodules=dirty", "--end-of-options",
              base, "--", ".", *(f":(exclude,top,literal){p}" for p in out)),
             ("ls-files", "--cached", "--ignored", "--exclude-standard", "-z") if whole else ("version",)]
    if not (repo / "index").exists():
        asked.insert(0, (*own, "read-tree", base))
    got = host_git.run_confined_each(workspace, *asked, timeout=120, writable=[repo], readable=_borrowed(repo),
                                     extra_env={"LC_ALL": "C"})[-3:]
    if not whole:
        got[2].stdout = ""
    return got


# Returns: The paths that ``status`` (git's, by NUL) names: changed, not in the base, ignored.
def _paths(status: str) -> tuple[list[str], list[str], list[str]]:
    changed, others, ignored = [], [], []
    for line in status.split("\0"):
        if line[3:]:
            (ignored if line[:2] == "!!" else others if line[:2] == "??" else changed).append(line[3:])
    return changed, others, ignored


# Returns: The folders git's ``said`` names as ones it could not open. (It cuts a long one off, and then says no more of it.)
def _unlisted(said: str) -> list[str]:
    return [(m[1] if (m := re.match(r"(.*?)/?': [^\n]*\n", x, re.DOTALL)) else x.rstrip("\n"))
            for x in said.split(_UNLISTED)[1:]]


# Returns: The folders of ``workspace`` that the base has as another project's (a submodule), and that are not empty: git
#   says nothing of what is in one. (Not known on Windows.)
def _filled(index: Path, workspace: Path) -> list[str]:
    out = []
    for path in native.part("git_index").inner(index) if sys.platform != "win32" else ():
        with contextlib.suppress(OSError):
            if stat.S_ISDIR(os.lstat(workspace / path).st_mode) and os.listdir(workspace / path):
                out.append(path)
    return out
