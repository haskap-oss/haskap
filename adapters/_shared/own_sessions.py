# adapters/_shared/own_sessions.py
# Purpose: What the coding agents' own runs share, so each keeps its sessions between runs and
#   takes its project's own options from the task:
#   * the task's "<agent>:" lines ("claude: --effort high"), read as a shell would split them,
#     each option one the agent's adapter knows: given, or refused with the adapter's reason
#     (``read``). A line whose words do not start with an option is the task's own;
#   * the home the agent's sessions are kept in between runs (manifest sandbox.home), with
#     nothing else in it: what an earlier run left that the agent would read as its settings,
#     plugins or instructions is taken away first (``kept``);
#   * the name a project has in that home, the same for every run on it (``place``), what is kept
#     under it (``project_folder``), and the session a "last" means (``newest``; or Haskap's own
#     note of each project's last one: ``note_last``, ``last``).
#   * the other models an agent is given for its helpers (a fallback, an advisor), each one the
#     run's own connection serves (``other_models``).
#   What each agent's options, files and sessions are stays in its adapter.
# Used by: the coding agents' adapters (adapters/<id>_adapter/runner.py, own_runs.py);
#   tests/entries/test_own_sessions.py.

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

from harness.runtime import anchored, file_lock


# What a task's "<agent>:" lines give: its options in order ((flag, value), None for one that
# takes none) and its variables.
@dataclass
class Given:

    options: list[tuple[str, str | None]] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)

    # Returns: The last value of option ``flag`` ("" given without one), or None when not given.
    def value(self, flag: str) -> str | None:
        found = [v or "" for f, v in self.options if f == flag]
        return found[-1] if found else None

    # Returns: Every value of option ``flag``.
    def values(self, flag: str) -> list[str]:
        return [v or "" for f, v in self.options if f == flag]

    # Returns: The value of ``flag`` as ``value`` gives it, the option taken out.
    def pop(self, flag: str) -> str | None:
        got = self.value(flag)
        self.options = [(f, v) for f, v in self.options if f != flag]
        return got

    # Returns: The options as the program's own arguments (``--flag=value``, so a value that
    #   starts with a dash is one; a short form apart).
    def args(self) -> list[str]:
        return [x for f, v in self.options
                for x in ((f,) if v is None else (f"{f}={v}",) if f.startswith("--") else (f, v))]


# Reads the "``name``:" lines of task ``text``. ``valued``, ``alone`` and ``either`` are the
# options that take a value, that take none, and that may go without; ``aliases`` the short
# forms ({"-c": "--continue"}); ``refused`` {option: why it is not given}; ``variables`` the
# environment variables a line may set (NAME=value). With ``files``, a line may also name files
# as "@<path>" (each an option "@"); with ``others``, an option not known is taken as one that
# may go without a value (the agent's own extensions' ones).
# Returns: (what they give, the text without them).
# Errors: ValueError, naming the option, for one that is refused, not known, or wrongly given.
def read(text: str, name: str, valued=(), alone=(), either=(), aliases: dict | None = None,
         refused: dict | None = None, variables=(), files: bool = False,
         others: bool = False) -> tuple[Given, str]:
    out, kept = Given(), []
    aliases, refused = aliases or {}, refused or {}
    line_of = re.compile(rf"^[ \t]*{re.escape(name)}[ \t]*:[ \t]*(.+?)[ \t]*\r?\n?$",
                         re.IGNORECASE)
    for line in text.splitlines(keepends=True):
        m = line_of.match(line)
        words = m.group(1) if m else ""
        if not words.startswith("-") and not (files and re.match(r"@\S", words)) and not any(words.startswith(v + "=") for v in variables):
            kept.append(line)
            continue
        try:
            args = shlex.split(words)
        except ValueError as exc:
            raise ValueError(f"the task's {name}: line cannot be read: {exc}") from None
        i = 0
        while i < len(args):
            flag, eq, value = args[i].partition("=")
            i += 1
            if flag in variables:
                out.env[flag] = value
                continue
            if files and args[i - 1].startswith("@"):
                out.options.append(("@", args[i - 1][1:]))
                continue
            flag = aliases.get(flag, flag)
            if flag in refused:
                raise ValueError(f"the task's {name}: line gives {flag}: {refused[flag]}")
            if flag in alone:
                if eq:
                    raise ValueError(f"the task's {name}: line gives {flag} a value it does not "
                                     "take")
                out.options.append((flag, None))
                continue
            if flag not in valued and flag not in either \
                    and not (others and re.fullmatch(r"--[a-z][\w-]*", flag)):
                raise ValueError(f"the task's {name}: line gives {flag}, which Haskap does not "
                                 f"know ({', '.join(sorted((*valued, *alone, *either)))})")
            if not eq:
                more = i < len(args) and (flag in valued or not args[i].startswith("-"))
                if not more and flag in valued:
                    raise ValueError(f"the task's {name}: line gives {flag} with no value")
                value = args[i] if more else ""
                i += 1 if more else 0
                eq = "=" if more else ""
            out.options.append((flag, value if eq else None))
    return out, "".join(kept).strip("\n") + ("\n" if "".join(kept).strip() else "")


# Where a run's agent keeps what is its project's: the project by the name Haskap made of the
# person's own folder of it (harness.entries.project_names), never one read from the working copy,
# which a run can write; the names it had in earlier versions; and this run's working copy.
@dataclass(frozen=True)
class Place:

    entry: str
    workspace: Path
    name: str
    before: tuple[str, ...] = ()

    # Returns: The home Haskap keeps for the agent.
    @property
    def home(self) -> Path:
        from harness.entries import homes

        return homes.home(self.entry)


# Returns: The place of run ``ctx``. One that was told no project keeps its working copy's.
def place(ctx) -> Place:
    from harness.entries import project_names

    return Place(ctx.entry.id, Path(ctx.workspace), getattr(ctx, "project", "")
                 or project_names.of(ctx.workspace), tuple(getattr(ctx, "project_before", ())))


# Returns: The folder of ``parent`` (a folder of the home at ``at`` with one folder a project) that is
#   the project's, made. The first time, what is there under its earlier names is copied to it, the
#   one written last over the others: those stay as they are (another clone of the project may have
#   had the same name). A copy that was cut off is begun again. ``named``: how the agent spells a name.
def project_folder(at: Place, parent: Path, named=str) -> Path:
    folder = parent / named(at.name)
    if folder.is_dir() and not folder.is_symlink():
        return folder
    # (``parent`` may be in a folder a run writes in, which could put a link in its place at any moment.)
    top, within = parent.parent, parent.name
    with _locked(at.home):
        if not folder.is_dir() or folder.is_symlink():
            making = f"{within}/{named(MAKING + at.name)}"
            anchored.remove(top, f"{within}/{folder.name}")
            anchored.remove(top, making)
            anchored.folder(top, making)
            found = [p for p in (parent / named(n) for n in at.before)
                     if p.is_dir() and not p.is_symlink()]
            for old in sorted(found, key=_changed):
                anchored.put_tree(top, top, making, f"{within}/{old.name}")
            file_lock.replace(top / making, folder)
    return folder


# Where an agent that keeps every project's sessions together (one folder of them, one database) has
# each project's apart: one folder a project, the only one a run on it is given.
APART = "by-project"
# What a folder that is still being made for a project is called before its name: no project's name starts
# with a dash (harness.entries.project_names.of).
MAKING = "-making-"


# Returns: The folder of the agent's home that holds what is the project's alone, there or not (own).
def own_folder(at: Place) -> Path:
    return at.home / APART / at.name


# Returns: The folder of the agent's home that holds what is the project's alone (APART), made. The
#   first time, ``bring`` (this place, the folder being made) copies to it what was kept of the project
#   while every project's was together in the home, which stays as it is, given to no run. One that was
#   cut off is begun again.
def own(at: Place, bring) -> Path:
    folder = own_folder(at)
    if folder.is_dir() and not folder.is_symlink():
        return folder
    at.home.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _locked(at.home):
        if not folder.is_dir() or folder.is_symlink():
            making = anchored.folder(at.home, APART, mode=0o700) / (MAKING + at.name)
            for p in (folder, making):
                remove(p)
            making.mkdir(mode=0o700)
            bring(at, making)
            file_lock.replace(making, folder)
    return folder


# Returns: Whether a session that names ``folder`` as where it worked is the project's: it is a working
#   copy one of its runs had, or in one.
def worked_in(at: Place, folder: str) -> bool:
    from harness.entries import project_names

    if not folder or not Path(folder).is_absolute():
        return False
    return any(project_names.of(p) in at.before for p in (Path(folder), *Path(folder).parents))


# Copies file or folder ``rel`` of ``source``, one a run could write in, to the same place in ``folder``, or to
#   ``to`` there; nothing for what is not there, or is a link. What cannot be read, or be put in its place (a
#   folder where a file belongs), is left out: a run could have left it, and it would fail every start.
# Errors: OSError when the disk is full or broken.
def brought(source: Path, rel: str, folder: Path, to: str = "") -> None:
    from_, to = source / rel, to or rel
    try:
        with anchored.parent_of(source, rel) as (d, name):
            mode = anchored.lstat_at(d, name).st_mode
    except (FileNotFoundError, anchored.UnsafePath):
        return
    if stat.S_ISDIR(mode):
        try:
            anchored.put_tree(source, folder, to, rel)
        except OSError as exc:
            _fault_of_ours(exc)
            for p in sorted(from_.rglob("*")):
                if not p.is_symlink() and p.is_file():
                    brought(source, p.relative_to(source).as_posix(), folder,
                            f"{to}/{p.relative_to(from_).as_posix()}")
    elif stat.S_ISREG(mode):
        try:
            anchored.put_file(source, rel, folder, to)
        except OSError as exc:
            _fault_of_ours(exc)


# Errors: ``exc`` when it is the disk's, not of what a run left.
def _fault_of_ours(exc: OSError) -> None:
    if exc.errno in (errno.ENOSPC, errno.EDQUOT, errno.EIO, errno.EROFS):
        raise exc


# Holds the home to itself: what is read and written in it meanwhile, no other run's start or end changes.
#   (own, project_folder, fetched and note_last do so themselves: none of them in it.)
@contextlib.contextmanager
def alone(at: Place):
    at.home.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _locked(at.home):
        yield


# Holds the lock of the entry's home ``home``, across processes. (No run is given the folder it is in.)
@contextlib.contextmanager
def _locked(home: Path):
    held = anchored.lock_file(home, "projects.lock")
    try:
        file_lock.flock(held, file_lock.LOCK_EX)
        yield
    finally:
        os.close(held)


# The runs going on now, a file each in this folder of the home: the run's working copy and the session it
# goes on with, written when it started. The process of Haskap's that the run is of holds it locked, so
# one that was cut off counts no longer.
GOING = "going"
_held: dict[tuple[str, str], IO[str]] = {}


# Notes that a run in ``at``'s working copy starts now (what is kept is ready for it), on session ``sid``
#   (when Haskap knows it), and is going on until ``over``.
def going(at: Place, sid: str = "") -> None:
    here = str(at.workspace.resolve())
    over(at)
    with alone(at):
        file = anchored.folder(at.home, GOING, mode=0o700) / hashlib.sha256(os.fsencode(here)).hexdigest()
        held = open(file, "w", encoding="utf-8", errors="surrogateescape")  # noqa: SIM115 - held until over
        file_lock.flock(held.fileno(), file_lock.LOCK_EX)
        held.write(json.dumps([here, sid]))
        held.flush()
        _held[at.entry, here] = held


# Notes that it is over.
def over(at: Place) -> None:
    held = _held.pop((at.entry, str(at.workspace.resolve())), None)
    if held is not None:
        with alone(at):
            Path(held.name).unlink(missing_ok=True)
            held.close()


# Returns: The agent's other runs that are going on now, {its working copy: (when it started, in
#   nanoseconds; the session it goes on with)}.
def others(at: Place) -> dict[str, tuple[int, str]]:
    out, here = {}, str(at.workspace.resolve())
    if not (at.home / GOING).is_dir():
        return out
    with alone(at):
        for file in list((at.home / GOING).iterdir()):
            with open(file, "r+", encoding="utf-8", errors="surrogateescape") as f:
                try:
                    file_lock.flock(f.fileno(), file_lock.LOCK_EX | file_lock.LOCK_NB)
                    file.unlink()
                except BlockingIOError:
                    folder, sid = json.loads(f.read())
                    out[folder] = os.fstat(f.fileno()).st_mtime_ns, sid
    out.pop(here, None)
    return out


# Returns: Whether ``words`` name one of ``folders`` (working copies), or something in one.
def names(words: str, folders) -> bool:
    return any(re.search(re.escape(f) + r"(?![\w-]|\.\w)", words) for f in folders)


# Returns: Whether one of the runs ``going_on`` (others') is working in session ``sid``, so it is that run's
#   to write in: it goes on with it, or ``words`` of it name that run's working copy (as ``spelled``) and it
#   wrote in ``file`` of it since it started.
def used(going_on: dict[str, tuple[int, str]], sid: str, words: str, file: Path, spelled=str) -> bool:
    try:
        wrote = file.lstat().st_mtime_ns
    except OSError:
        wrote = 0
    return any(sid == on or wrote > since and names(words, (spelled(folder),))
               for folder, (since, on) in going_on.items())


# ---- What an agent keeps of the person themselves

# It is every project's: a folder of the home that no run is given, and in each project's own folder a
# copy, which its runs change (``newer`` before one, ``shared_again`` after it). What of the two was the
# same last is noted beside that copy, where no run can write: so what a run changed or took away is
# told from what another project's run made meanwhile, and what was taken away from what is new.
COPIED = "haskap-copied.json"


# Returns: {path in ``folder``: digest} of the files in its folder ``rel``, no link followed ("" for one
#   that cannot be read).
def _files(folder: Path, rel: str) -> dict[str, str]:
    out = {}
    if (folder / rel).is_symlink() or not (folder / rel).is_dir():
        return out
    for p in sorted((folder / rel).rglob("*")):
        at = p.relative_to(folder).as_posix()
        try:
            if not p.is_symlink() and p.is_file():
                out[at] = anchored.digest(folder, at)
        except FileNotFoundError:
            continue
        except OSError:
            out[at] = ""
    return out


# Yields {path: digest} of what folder ``rel`` of a project's copy ``mine`` had the same as every
#   project's; what is changed in it is noted. No other run's end or start changes either meanwhile.
@contextlib.contextmanager
def _copied(mine: Path, rel: str):
    own = next(p for p in (mine, *mine.parents) if p.parent.name == APART)
    with _locked(own.parent.parent):
        try:
            noted = json.loads(text(own, COPIED) or "{}")
        except ValueError:
            noted = {}
        key = (mine / rel).relative_to(own).as_posix()
        was = dict(noted.get(key) or {})
        yield was
        if was != noted.get(key):
            put(own, COPIED, json.dumps({**noted, key: was}, indent=1))


# Copies file ``at`` of ``source`` to ``to``, and notes in ``was`` that both have it (``shared``: the one of
#   the two that no run can write).
def _copy(source: Path, at: str, to: Path, shared: Path, was: dict[str, str]) -> None:
    # (Gone meanwhile, or a folder in its way: it stays as it was.)
    with contextlib.suppress(FileNotFoundError, anchored.UnsafePath):
        brought(source, at, to)
        was[at] = anchored.digest(shared, at)


# Returns: Whether file ``at`` of ``one`` was changed after that of ``other``.
def _later(one: Path, other: Path, at: str) -> bool:
    try:
        return (one / at).lstat().st_mtime_ns > (other / at).lstat().st_mtime_ns
    except FileNotFoundError:
        return False


# Gives folder ``rel`` of ``to``, a project's copy of what is every project's in ``source``, what is new or
#   changed there, and takes away what is gone there. What a run of the project changed stays, for
#   ``shared_again``; of a file changed in both, the one changed last.
def newer(source: Path, to: Path, rel: str) -> None:
    with _copied(to, rel) as was:
        mine, shared = _files(to, rel), _files(source, rel)
        for at in sorted({*was, *shared}):
            here, there, had = mine.get(at), shared.get(at), was.get(at)
            if "" in (here, there):
                continue
            if there is None:
                if here is not None and here == had:
                    anchored.unlink(to, at)
                if here is None or here == had:
                    was.pop(at)
            elif here == there:
                was[at] = there
            elif there != had and (here in (None, had) or _later(source, to, at)):
                _copy(source, at, to, source, was)


# Gives folder ``rel`` of ``shared``, what is every project's, what a run changed in its project's copy of it
#   in ``mine`` (as ``newer`` had it): its new and changed files, and what it took away is taken away there.
#   What another run changed there meanwhile stays; of a file both changed, the one changed last.
def shared_again(mine: Path, shared: Path, rel: str) -> None:
    if (mine / rel).is_symlink():
        return
    with _copied(mine, rel) as was:
        now, theirs = _files(mine, rel), _files(shared, rel)
        for at in sorted({*was, *now}):
            here, there, had = now.get(at), theirs.get(at), was.get(at)
            if "" in (here, there):
                continue
            if here is None:
                if there == had:
                    anchored.unlink(shared, at)
                was.pop(at)
            elif here == there:
                was[at] = here
            elif here != had and (there in (None, had) or _later(mine, shared, at)):
                _copy(mine, at, shared, shared, was)


# Returns: The JSON value ``now`` with what was changed in a copy of it made when it was ``was`` and is
#   ``mine`` now: each key of an object and each item of a list by itself, so that what others added
#   since stays.
def merged(was, mine, now):
    if isinstance(mine, dict) and isinstance(now, dict):
        was = was if isinstance(was, dict) else {}
        out = {k: v for k, v in now.items() if k in mine or k not in was}
        for k, v in mine.items():
            if k not in now:
                if k not in was or was[k] != v:
                    out[k] = v
            elif k not in was or was[k] != v:
                out[k] = merged(was.get(k), v, now[k])
        return out
    if isinstance(mine, list) and isinstance(now, list):
        before, here, there = ({json.dumps(x, sort_keys=True) for x in (y if isinstance(y, list) else ())}
                               for y in (was, mine, now))
        return [*(x for x in now if (s := json.dumps(x, sort_keys=True)) in here or s not in before),
                *(x for x in mine if (s := json.dumps(x, sort_keys=True)) not in there and s not in before)]
    return mine


# Adds to ``folder``'s file ``rel`` the lines of ``source``'s (one JSON document a line, one a run could
#   write in) that ``mine`` (a function of the document) says are the project's.
def lines_of(source: Path, rel: str, folder: Path, mine) -> None:
    out = []
    for line in text(source, rel).splitlines(keepends=True):
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        if isinstance(doc, dict) and mine(doc):
            out.append(line)
    if out:
        put(folder, rel, text(folder, rel) + "".join(out))


# Returns: The folders of the home that may hold a session the project's own folder ``mine`` has not: the
#   home itself, where every project's were together, and the other projects' own.
def elsewhere(at: Place, mine: Path) -> list[Path]:
    apart = at.home / APART
    others = sorted(p for p in apart.iterdir() if p.is_dir() and not p.is_symlink()) \
        if apart.is_dir() else []
    return [at.home, *(p for p in others if p != mine and not p.name.startswith(MAKING))]


# Brings the project the session ``rel`` (its file or folder in the project's own folder ``mine``) that
#   the person named by its whole id and that is kept elsewhere, with what else of it is in the files
#   ``more``: a copy of it, there whole or not at all.
# Returns: Whether it is there now.
def fetched(at: Place, mine: Path, rel: str, *more: str) -> bool:
    if (mine / rel).exists():
        return True
    with _locked(at.home):
        making = at.home / APART / (MAKING + at.name)
        try:
            for place in elsewhere(at, mine):
                remove(making)
                making.mkdir(mode=0o700)
                brought(place, rel, making)
                if (making / rel).exists():
                    for other in more:
                        brought(place, other, making)
                    # (The session itself last: with it, it is all there.)
                    for part in (*more, rel):
                        if (making / part).exists():
                            anchored.move_in(making / part, mine, part)
                    break
        finally:
            remove(making)
    return (mine / rel).exists()


# How long one database may take to be copied (one a run wrote could hold a query without an end).
DATABASE_S = 900


# Copies SQLite database ``source``, one a run could write in, to ``to`` with only what is of the
#   sessions ``ids``: of each table ``columns`` names, the rows whose column there is one of them ("*": the
#   column of that name in every other table that has it). ``then``: what else is to be done to the copy
#   (SQL statements; one about a table it has not is left out). Nothing is copied of a file that is no
#   sound database.
# Errors: OSError when it cannot be read or copied.
def only_of(source: Path, to: Path, columns: dict[str, str], ids, then=()) -> None:
    import sqlite3
    import time
    from contextlib import closing

    until = time.monotonic() + DATABASE_S
    try:
        with _database(source, 30) as a, closing(sqlite3.connect(to)) as b:
            a.backup(b)
            b.set_progress_handler(lambda: time.monotonic() > until, 100_000)
            b.execute("PRAGMA trusted_schema=OFF")
            b.execute("CREATE TEMP TABLE haskap_kept (id TEXT PRIMARY KEY)")
            b.executemany("INSERT OR IGNORE INTO haskap_kept VALUES (?)", [(i,) for i in ids])
            for table in _tables(b):
                column = columns.get(table) or columns.get("*")
                if column in _columns(b, table):
                    b.execute(f'DELETE FROM main."{table}" WHERE "{column}" IS NULL OR "{column}" '
                              "NOT IN (SELECT id FROM haskap_kept)")
            for sql in then:
                try:
                    b.execute(sql)
                except sqlite3.OperationalError as exc:
                    if "no such table" not in str(exc):
                        raise
            b.commit()
            # (Nothing of the others is left in its free pages.)
            b.execute("VACUUM")
    except (FileNotFoundError, anchored.UnsafePath):
        return
    except sqlite3.Error as exc:
        remove(to)
        if type(exc) is sqlite3.DatabaseError:
            return
        raise OSError(f"{source.name} cannot be read: {exc}") from None


# Returns: (the folder no run can replace, the place in it) of ``path``, one a run could write in: the home of the
#   entry it is in, else two folders up. What is done from there follows no link on the way.
def inside(path: Path) -> tuple[Path, str]:
    from harness.entries import homes

    path = Path(path)
    top = next((p for p in path.parents if p.parent.name == homes.FOLDER), path.parents[1])
    return top, path.relative_to(top).as_posix()


# Yields SQLite database ``db``, one a run could write in, open to be read (``write``: to be written too).
# Errors: FileNotFoundError when it is not there; anchored.UnsafePath when it is no file, a link leads to it
#   or something else was put in its place; sqlite3.Error.
@contextlib.contextmanager
def _database(db: Path, wait: float, write: bool = False):
    import sqlite3

    top, rel = inside(db)
    with anchored.parent_of(top, rel) as (d, name):
        if not stat.S_ISREG(anchored.lstat_at(d, name).st_mode):
            raise anchored.UnsafePath(errno.EINVAL, f"{name} is a link or no file")
        c = sqlite3.connect(f"{db.absolute().as_uri()}?mode={'rw' if write else 'ro'}", uri=True, timeout=wait)
        try:
            # (SQLite goes by the name: what it opened is to be the very file that is there without a link.)
            if sys.platform.startswith("linux"):
                here, held = os.stat(name, dir_fd=d, follow_symlinks=False), set()
                for fd in os.listdir("/proc/self/fd"):
                    with contextlib.suppress(OSError):
                        got = os.fstat(int(fd))
                        held.add((got.st_dev, got.st_ino))
                if (here.st_dev, here.st_ino) not in held:
                    raise anchored.UnsafePath(errno.ELOOP, f"{name} was replaced")
            yield c
        finally:
            c.close()


# Returns: The rows ``query`` gives with ``values`` in SQLite database ``db``, one a run could write in, read
#   as it is; none for one that cannot be read.
def rows(db: Path, query: str, values: tuple = ()) -> list[tuple]:
    import sqlite3

    try:
        with _database(db, 5) as c:
            c.execute("PRAGMA trusted_schema=OFF")
            return c.execute(query, values).fetchall()
    except (sqlite3.Error, OSError):
        return []


def _tables(db, schema: str = "main") -> list[str]:
    return [n for (n,) in db.execute(f"SELECT name FROM {schema}.sqlite_master WHERE type='table'")
            if '"' not in n and not n.startswith("sqlite_")]


def _columns(db, table: str, schema: str = "main") -> list[str]:
    return [r[1] for r in db.execute(f'PRAGMA {schema}.table_info("{table}")') if '"' not in r[1]]


# Gives the sessions of SQLite database ``db`` (one only_of made) whose id is among ``taken`` another one, in
#   every column ``columns`` ({table: its columns}, "*": every other table) names one in.
# Errors: OSError when that cannot be done.
def renamed(db: Path, taken: set[str], columns: dict[str, tuple[str, ...]]) -> None:
    import sqlite3
    import uuid
    from contextlib import closing

    try:
        with closing(sqlite3.connect(db)) as b, b:
            b.execute("PRAGMA trusted_schema=OFF")
            ids = {str(v) for t in _tables(b) if t in columns
                   for (v,) in b.execute(f'SELECT "{columns[t][0]}" FROM "{t}"')}
            for old in sorted(ids & taken):
                new = f"{old}-{uuid.uuid4().hex[:8]}"
                for t in _tables(b):
                    for c in columns.get(t, columns["*"]):
                        if c in _columns(b, t):
                            b.execute(f'UPDATE "{t}" SET "{c}" = ? WHERE "{c}" = ?', (new, old))
    except sqlite3.Error as exc:
        raise OSError(f"{db.name} cannot be written: {exc}") from None


# Adds to SQLite database ``to`` every row of ``extra`` (one only_of made, of sessions it has not), but
#   those it has: its own stay as they are. ``anew``: the tables whose "id" is only a count, which goes on
#   from its own.
# Errors: OSError when that cannot be done; ``to`` is then as it was.
def added(extra: Path, to: Path, anew=()) -> None:
    import sqlite3

    try:
        with _database(to, 30, write=True) as b:
            b.execute("PRAGMA trusted_schema=OFF")
            b.execute("ATTACH DATABASE ? AS extra", (str(extra),))
            here = set(_tables(b))
            with b:
                for table in _tables(b, "extra"):
                    both = [c for c in _columns(b, table, "extra") if c in _columns(b, table)
                            and not (table in anew and c == "id")] \
                        if table in here else []
                    if both:
                        names = ", ".join(f'"{c}"' for c in both)
                        b.execute(f'INSERT OR IGNORE INTO main."{table}" ({names}) '
                                  f'SELECT {names} FROM extra."{table}"')
    except sqlite3.Error as exc:
        raise OSError(f"{to.name} cannot be written: {exc}") from None


# Returns: When something in ``folder`` was changed last.
def _changed(folder: Path) -> float:
    times = [0.0]
    for p in folder.rglob("*"):
        try:
            if not p.is_symlink() and p.is_file():
                times.append(p.stat().st_mtime)
        except OSError:
            continue
    return max(times)


# Returns: The models ``names`` (each bare or after its provider) as a LaunchPlan's role_models: the
#   run's grant lets the agent ask for each by its bare name, checked at launch to be one the run's
#   connection serves (harness.runtime.proxy.name_role_models). The run's own ``model`` needs none.
def other_models(model: str, names) -> dict[str, str]:
    run = model.split("/", 1)[-1]
    bare = [n.strip().removeprefix(model.split("/", 1)[0] + "/") if "/" in model else n.strip()
            for n in names]
    return {n: n for n in bare if n and n != run}


# Makes folder ``name`` of ``home`` (an entry's: harness.entries.homes) ready for a run: only what
# ``keep`` (a pattern of whole names) allows stays, and no link.
# Returns: The folder.
def kept(home: Path, name: str, keep: re.Pattern) -> Path:
    return anchored.swept(home, name, lambda n, st: stat.S_ISLNK(st.st_mode) or not keep.fullmatch(n),
                          mode=0o700)


# Makes folder ``rel`` of ``home`` and those on the way to it, private; a link or a file a run left in the place
#   of one is taken away first.
# Returns: The folder.
def folder(home: Path, rel: str) -> Path:
    way = ""
    for part in Path(rel).parts:
        way = f"{way}/{part}" if way else part
        try:
            anchored.folder(home, way, mode=0o700)
        except anchored.UnsafePath:
            anchored.remove(home, way)
            anchored.folder(home, way, mode=0o700)
    return Path(home, rel)


# Takes away file, link or folder ``p``, if it is there: one of a folder that no run can put another in the
#   place of (anchored.remove takes away one further in).
def remove(p: Path) -> None:
    if p.is_dir() and not p.is_symlink():
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)


# Returns: The text of the file ``rel`` of ``folder``, one a run could write in: "" for none, and
#   for a link, which could lead to a file of the person's.
def text(folder: Path, rel: str) -> str:
    try:
        return (anchored.read_bytes(folder, rel) or b"").decode("utf-8", "surrogateescape")
    except OSError:
        return ""


# Returns: The JSON document in the first line of such a file ({} for none).
def first_line(folder: Path, rel: str) -> dict:
    try:
        doc = json.loads((anchored.read_bytes(folder, rel, 16 << 20) or b"").partition(b"\n")[0])
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


# Writes ``text`` as the file ``rel`` of ``folder``, one a run could write in: a link left there
#   is replaced, never followed.
def put(folder: Path, rel: str, text: str) -> None:
    anchored.put_bytes(folder, rel, text.encode("utf-8", "surrogateescape"), mode=0o600)


# Puts ``change`` of its text in place of the file ``rel`` of ``folder``, one a run could write in and may be
#   adding to now, of which nothing is lost; a link, or nothing there, is left as it is.
def rewritten(folder: Path, rel: str, change) -> None:
    with contextlib.suppress(FileNotFoundError, anchored.UnsafePath):
        anchored.rewrite(folder, rel, lambda had: change(had.decode("utf-8", "surrogateescape")).encode(
            "utf-8", "surrogateescape"), mode=0o600)


# Copies session ``file``, kept in a folder below ``top``, to ``rel`` of ``folder``, no link a run
#   left on either way followed.
# Errors: OSError when it is a link out of ``top``, or cannot be copied.
def copied(file: Path, top: Path, folder: Path, rel: str) -> None:
    anchored.put_file(top, file.relative_to(top).as_posix(), folder, rel)


# Returns: The file changed last among ``files``, or None.
def newest(files) -> Path | None:
    found = []
    for f in files:
        try:
            if not f.is_symlink() and f.is_file():
                found.append((f.stat().st_mtime, str(f), f))
        except OSError:
            continue
    return max(found)[2] if found else None


# Where Haskap notes, in an agent's home, which session was each project's last.
LAST = "last-sessions.json"


# Returns: Haskap's note ({project's name: session id}) in the home at ``at``, each id one ``shape``
#   (a pattern of whole ids) allows.
def _noted(at: Place, shape: re.Pattern) -> dict:
    try:
        got = json.loads(text(at.home, LAST))
    except ValueError:
        return {}
    return {k: v for k, v in got.items() if isinstance(v, str) and shape.fullmatch(v)} \
        if isinstance(got, dict) else {}


# Notes session ``sid`` as the last one of its project, when it is a session's id.
def note_last(at: Place, sid: str, shape: re.Pattern) -> None:
    if shape.fullmatch(sid or ""):
        with _locked(at.home):
            put(at.home, LAST, json.dumps({**_noted(at, shape), at.name: sid}))


# Returns: The last session noted of the project (under its earlier names while it has none under its
#   own), else "": never another project's.
def last(at: Place, shape: re.Pattern) -> str:
    known = _noted(at, shape)
    return next((known[n] for n in (at.name, *reversed(at.before)) if n in known), "")
