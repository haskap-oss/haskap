# adapters/_shared/own_sessions.py
# Purpose: What the coding agents' own runs share, so each keeps its sessions between runs and
#   takes its project's own options from the task:
#   * the task's "<agent>:" lines ("claude: --effort high"), read as a shell would split them,
#     each option one the agent's adapter knows: given, or refused with the adapter's reason
#     (``read``). A line whose words do not start with an option is the task's own;
#   * the home the agent's sessions are kept in between runs (manifest sandbox.home), with
#     nothing else in it: what an earlier run left that the agent would read as its settings,
#     plugins or instructions is taken away first (``kept``);
#   * the name a project has in that home, the same for every working copy of it
#     (``project_key``), and the session a "last" means (``newest``; or Haskap's own note of each
#     project's last one: ``note_last``, ``last``).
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
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from harness.runtime import anchored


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


# Returns: A project's name in an agent's home: its folder's name and, where it is a git
#   repository, its first commit, so each working copy of it has the same one; else its path.
#   (Letters, digits, "-" and "_", at most 60.)
def project_key(workspace: Path) -> str:
    ws = Path(workspace).resolve()
    first = ""
    if (ws / ".git").exists():
        from harness.runtime import host_git

        try:
            # (A run writes in that repository, and its own configuration can name a program for git to
            # start: the confined git, which starts none and reaches nothing outside.)
            got = host_git.run_confined(ws, "-c", "safe.directory=*", "rev-list", "--max-parents=0", "HEAD", timeout=30)
            first = (got.stdout.split() or [""])[-1] if got.returncode == 0 else ""
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            pass
    if first:
        return f"git-{first[:40]}"
    slug = re.sub(r"[^A-Za-z0-9_]+", "-", ws.name).strip("-")[:30] or "project"
    return f"{slug}-{hashlib.sha256(str(ws).encode()).hexdigest()[:20]}"


# Returns: The models ``names`` (each bare or after its provider) as a LaunchPlan's role_models: the
#   run's grant lets the agent ask for each by its bare name, checked at launch to be one the run's
#   connection serves (harness.runtime.proxy.name_role_models). The run's own ``model`` needs none.
def other_models(model: str, names) -> dict[str, str]:
    run = model.split("/", 1)[-1]
    bare = [n.strip().removeprefix(model.split("/", 1)[0] + "/") if "/" in model else n.strip()
            for n in names]
    return {n: n for n in bare if n and n != run}


# Makes folder ``name`` of entry ``entry_id``'s home (harness.entries.homes) ready for a run: only
# what ``keep`` (a pattern of whole names) allows stays, and no link or pipe.
# Returns: The folder.
def kept(entry_id: str, name: str, keep: re.Pattern) -> Path:
    from harness.entries import homes

    home = homes.home(entry_id)
    only(home, name, keep)
    return home / name


# Makes folder ``rel`` of ``home``, one a run could be writing in at this moment, hold only what ``keep``
#   (a pattern of whole names) allows, and no link or pipe.
# Returns: The folder.
def only(home: Path, rel: str, keep: re.Pattern) -> Path:
    return anchored.swept(home, rel, lambda name, st: not keep.fullmatch(name) or not (
        stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)), mode=0o700)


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


# Returns: Whether the SQLite database ``db``, in a folder a run could write, can be opened: it is there, and
#   neither it nor a file SQLite reads beside it is a link or a pipe (which would be waited for).
def database(db: Path) -> bool:
    def plain(p: Path) -> bool:
        return p.is_file() and not p.is_symlink()

    beside = [db.with_name(db.name + x) for x in ("-wal", "-shm", "-journal")]
    return plain(db) and all(plain(p) for p in beside if os.path.lexists(p))


# Yields SQLite database ``db``, in a folder a run could be writing in at this moment, open to be read.
# Errors: FileNotFoundError when ``database`` says no, anchored.UnsafePath when a link leads to it or something
#   else was put in its place; sqlite3.Error.
@contextlib.contextmanager
def reading(db: Path, wait: float):
    import sqlite3

    if not database(db):
        raise FileNotFoundError(errno.ENOENT, "no database there", str(db))
    with anchored.parent_of(db.parent, db.name) as (d, name):
        con = sqlite3.connect(f"{db.absolute().as_uri()}?mode=ro", uri=True, timeout=wait)
        try:
            # (SQLite goes by the name: what it opened is to be the very file that is there without a link.
            # On Windows the folders held cannot be replaced.)
            if os.name == "posix":
                here, held = anchored.lstat_at(d, name), set()
                for fd in os.listdir("/dev/fd"):
                    with contextlib.suppress(OSError):
                        got = os.fstat(int(fd))
                        held.add((got.st_dev, got.st_ino))
                if (here.st_dev, here.st_ino) not in held:
                    raise anchored.UnsafePath(errno.ELOOP, f"{name} was replaced")
            con.execute("PRAGMA trusted_schema=OFF")
            yield con
        finally:
            con.close()


# Returns: The text of the file ``rel`` of ``folder``, one a run could write in: "" for none, and
#   for a link, which could lead to a file of the person's.
def text(folder: Path, rel: str) -> str:
    try:
        return (anchored.read_bytes(folder, rel) or b"").decode("utf-8", "surrogateescape")
    except OSError:
        return ""


# Writes ``text`` as the file ``rel`` of ``folder``, one a run could write in: a link left there
#   is replaced, never followed.
def put(folder: Path, rel: str, text: str) -> None:
    anchored.put_bytes(folder, rel, text.encode("utf-8", "surrogateescape"), mode=0o600)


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


# Returns: Haskap's note ({project key: session id, "": the last of all}) for entry ``entry_id``,
#   each id one ``shape`` (a pattern of whole ids) allows.
def _noted(entry_id: str, shape: re.Pattern) -> dict:
    from harness.entries import homes

    try:
        got = json.loads((homes.home(entry_id) / LAST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in got.items() if isinstance(v, str) and shape.fullmatch(v)} \
        if isinstance(got, dict) else {}


# Notes session ``sid`` as the last one of the project in ``workspace``, when it is a session's id.
def note_last(entry_id: str, workspace: Path, sid: str, shape: re.Pattern) -> None:
    from harness.entries import homes

    if shape.fullmatch(sid or ""):
        (homes.home(entry_id) / LAST).write_text(json.dumps(
            {**_noted(entry_id, shape), project_key(workspace): sid, "": sid}), encoding="utf-8")


# Returns: The last session noted of the project in ``workspace``, else the last of all, else "".
def last(entry_id: str, workspace: Path, shape: re.Pattern) -> str:
    known = _noted(entry_id, shape)
    return known.get(project_key(workspace)) or known.get("", "")
