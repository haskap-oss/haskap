# tests/support/realhome.py
# Purpose: Guards the person's own Haskap places against writes from the test suite and reports changes to them.
# Used by: tests/conftest.py (protect at session start, changes and explain at the end),
#   tests/infra/test_test_isolation.py.
# tests/conftest.py points every place the product keeps things at the run's own directories. This
# checks that it worked, for this process and for every process the tests start:
# * protect() (at the session's start, before the isolation moves the environment) names the real
#   places (the data, configuration, state and cache directories, the ~/haskap-* folders,
#   the checkout's haskap-data and an exported HASKAP_HOME) and installs an audit hook that raises
#   PermissionError, naming the path, for a write-mode open, creation, removal, rename, chmod,
#   truncate, link or utime under them from this process. Reading is allowed: the pinned
#   toolchains are found where ./setup.sh installed them. The hook sees only this Python process;
#   a write by other means (a child process, a C extension) is not refused.
# * changes() (at the session's end) lists what appeared in or disappeared from those places
#   meanwhile, by name only (nothing is read): what a child process the hook cannot see did. The
#   session fails naming it.
# The real checkout's own haskap-data folder (and a $HASKAP_HOME the person exported) is where an
# installation keeps everything: a test subprocess that dropped the suite's isolation
# (HASKAP_LAYOUT, HASKAP_HOME) would land there. It is guarded more closely: every entry's type,
# size and modification time, compared at the end (inside toolchains/ only the first level is
# listed, since tests only read it), so a file changed in place is caught as well as one created
# or removed.

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from harness.runtime.legacy_names import LEGACY

APP = "haskap"
# (In the home directory itself: the earlier folders, and those a person opens.)
EARLIER_HOME = ("haskap-projects", "haskap-copies", "haskap-runs", "haskap-custom-entries", "haskap-gateway")

_protected: tuple[str, ...] = ()
_before: dict[str, frozenset[str]] = {}
_deep: dict[str, dict[str, tuple]] = {}    # places compared entry by entry (haskap-data)
_partial: set[str] = set()                 # places whose Haskap-named entries alone are compared
_since: list[float] = []                   # when protect() took the snapshot (explain())


# The names in a listing that are Haskap's (starting with "haskap"), plus the absent marker.
def _ours(names: frozenset[str]) -> frozenset[str]:
    return frozenset(n for n in names if n == "<absent>" or n.startswith(APP))


# The real checkout's haskap-data and an exported $HASKAP_HOME (relative to the checkout when not
# absolute): the folders a default or custom installation keeps everything in.
# Inputs: environ defaults to os.environ; HASKAP_REALHOME_CHECKOUT names a stand-in checkout for
#   the guard's own test.
def checkout_places(environ=None) -> list[Path]:
    env = os.environ if environ is None else environ
    # A test of this guard names a stand-in checkout (tests/infra/test_test_isolation.py).
    root = Path(env.get("HASKAP_REALHOME_CHECKOUT") or Path(__file__).resolve().parents[2])
    out = [root / "haskap-data"]
    if (env.get("HASKAP_HOME") or "").strip():
        custom = Path(env["HASKAP_HOME"].strip()).expanduser()
        out.append(custom if custom.is_absolute() else root / custom)
    return out


_SHALLOW = ("toolchains",)                 # only read by tests, and large: listed, not walked


# Every entry under `root` as (type, size, mtime) by relative path, inside toolchains/ only the
# first level. Nothing is read.
# Returns: {"<absent>": ()} when root does not exist.
def _snapshot(root: Path) -> dict[str, tuple]:
    out: dict[str, tuple] = {}
    if not os.path.lexists(root):
        return {"<absent>": ()}
    stack = [""]
    while stack:
        rel = stack.pop()
        try:
            entries = list(os.scandir(root / rel if rel else root))
        except OSError:
            continue
        for e in entries:
            r = f"{rel}/{e.name}" if rel else e.name
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            is_dir = e.is_dir(follow_symlinks=False)
            out[r] = ("d" if is_dir else "f", 0 if is_dir else st.st_size, st.st_mtime_ns)
            parts = r.split("/")
            if is_dir and not (parts[0] in _SHALLOW and len(parts) >= 2):
                stack.append(r)
    return out


# The differences between two snapshots of a closely guarded place: created, removed, or each
# entry that appeared, disappeared or (for files) changed; at most 50 lines.
def _deep_changes(where: str, was: dict, now: dict) -> list[str]:
    if was == now:
        return []
    if "<absent>" in was:
        return [f"{where}: created ({len(now)} entries)"]
    if "<absent>" in now:
        return [f"{where}: removed"]
    out = [f"{where}/{r}: appeared" for r in sorted(set(now) - set(was))]
    out += [f"{where}/{r}: disappeared" for r in sorted(set(was) - set(now))]
    out += [f"{where}/{r}: changed" for r in sorted(set(was) & set(now))
            if was[r] != now[r] and was[r][0] == "f"]
    return out[:50]


# Every real place the suite must not change, for `environ` and `home`: the haskap (and legacy)
# folders under each XDG directory and under the home's defaults, the earlier ~/haskap-* folders,
# HASKAP_DATA_HOME and checkout_places.
# Returns: absolute paths without duplicates.
def real_places(environ=None, home: Path | None = None) -> list[Path]:
    env = os.environ if environ is None else environ
    home = Path(home) if home is not None else Path.home()

    # The XDG directory `name` from the environment, else its default under home.
    def xdg(name: str, default: str) -> Path:
        return Path(env.get(name) or home / default)

    places = [xdg(var, default) / name for name in (APP, LEGACY)
              for var, default in (("XDG_DATA_HOME", ".local/share"), ("XDG_CONFIG_HOME", ".config"),
                                   ("XDG_STATE_HOME", ".local/state"), ("XDG_CACHE_HOME", ".cache"))]
    places += [home / n for n in EARLIER_HOME] + [home / n.replace(APP, LEGACY) for n in EARLIER_HOME]
    # The home directory's own places too, when the shell that started the run
    # exported other XDG_* (an agent's scratch): they are the person's still.
    places += [home / default / name for name in (APP, LEGACY)
               for default in (".local/share", ".config", ".local/state", ".cache")]
    if env.get("HASKAP_DATA_HOME"):
        places.append(Path(env["HASKAP_DATA_HOME"]))
    places += checkout_places(env)
    out = []
    for p in places:
        p = Path(os.path.abspath(p))
        if p not in out:
            out.append(p)
    return out


# The names in directory `p`, or the absent marker when it cannot be listed.
def _listing(p: Path) -> frozenset[str]:
    try:
        return frozenset(os.listdir(p))
    except OSError:
        return frozenset({"<absent>"})


# The absolute path when `path` lies in a protected place, else None.
def _under(path) -> str | None:
    try:
        s = os.path.abspath(os.fsdecode(path))
    except (TypeError, ValueError):
        return None
    for root in _protected:
        if s == root or s.startswith(root + os.sep):
            return s
    return None


_WRITE_EVENTS = {"os.mkdir": 0, "os.rmdir": 0, "os.remove": 0, "os.rename": (0, 1), "os.chmod": 0,
                 "os.truncate": 0, "os.symlink": 1, "os.link": 1, "shutil.rmtree": 0,
                 "shutil.move": (0, 1), "shutil.copytree": 1, "shutil.copyfile": 1, "os.utime": 0}


# The audit hook: raises PermissionError for an open in a writing mode, or any event of
# _WRITE_EVENTS, whose path argument lies in a protected place.
def _hook(event: str, args) -> None:
    if event == "open":
        path, mode, flags = (list(args) + [None, None, None])[:3]
        writing = (isinstance(mode, str) and any(c in mode for c in "wax+")) or \
            (isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))
        hit = writing and isinstance(path, (str, bytes, os.PathLike)) and _under(path)
    elif event in _WRITE_EVENTS:
        idx = _WRITE_EVENTS[event]
        hit = next((h for i in ((idx,) if isinstance(idx, int) else idx)
                    if i < len(args) and (h := _under(args[i]))), None)
    else:
        return
    if hit:
        raise PermissionError(f"the test suite never changes the person's own Haskap places: {event} {hit}")


# Names the real places (call before the environment is isolated), snapshots them and refuses
# changes to them from this process from then on (see the module comment). Once per process.
# Returns: the protected places.
# Side effects: installs a process-wide audit hook, which cannot be removed.
def protect() -> list[Path]:
    global _protected
    if _protected:
        return [Path(p) for p in _protected]
    places = real_places()
    _protected = tuple(str(p) for p in places)
    home = Path.home()
    _before.update({str(p): _listing(p) for p in places})
    for p in checkout_places():
        _deep[str(Path(os.path.abspath(p)))] = _snapshot(p)
    _since.append(time.time())
    # Beside them, only the entries named like Haskap's: the home directory's
    # (~/haskap-*) and the cache directory's (~/.cache/haskap*).
    cache = Path(os.environ.get("XDG_CACHE_HOME") or home / ".cache")
    for where in (home, cache):
        _partial.add(str(where))
        _before[str(where)] = _ours(_listing(where))
    sys.addaudithook(_hook)
    return places


# What appeared or disappeared in the real places since protect(), by name, plus the close
# comparison of the checkout's data folders.
# Returns: one line per change; empty when nothing changed.
def changes() -> list[str]:
    out = []
    for where, was in _before.items():
        now = _listing(Path(where))
        if where in _partial:
            now = _ours(now)
        if was == {"<absent>"} and now != was:
            out.append(f"{where}: created")
        elif now == {"<absent>"} and was != now:
            out.append(f"{where}: removed")
        else:
            out += [f"{where}/{n}: appeared" for n in sorted(now - was)]
            out += [f"{where}/{n}: disappeared" for n in sorted(was - now)]
    for where, was in _deep.items():
        out += _deep_changes(where, was, _snapshot(Path(where)))
    return out


# What a report of a change can say about it (nothing under the places is read)

# Time `t` in UTC and in local time, for a report.
def _stamp(t: float) -> str:
    return (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
            + time.strftime(" (%Y-%m-%d %H:%M:%S %Z local)", time.localtime(t)))


# When process `pid` started (seconds since the epoch), from /proc; None when unknown.
def _proc_started(pid: str) -> float | None:
    try:
        fields = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace").rsplit(")", 1)[1].split()
        boot = next(float(line.split()[1]) for line in Path("/proc/stat").read_text(encoding="utf-8").splitlines()
                    if line.startswith("btime "))
        return boot + int(fields[19]) / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError, StopIteration):
        return None


# The parent pid of `pid` from /proc, or None.
def _parent(pid: str) -> str | None:
    try:
        return Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace").rsplit(")", 1)[1].split()[1]
    except (OSError, IndexError):
        return None


# Whether `path` is `root` or lies under it.
def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


# The processes (this user's, from /proc, read-only) that may write in `roots`: Python started in
# `checkout` (a default installation keeps its data in the checkout's haskap-data) or any holding a
# file open under a root. The process tree under `exclude` (this test run) and this process's own
# ancestors are left out.
# Returns: one line each (pid, start, cwd, command line), at most 20.
def users(roots: list[str], checkout: str, *, exclude: int | None = None) -> list[str]:
    if not os.path.isdir("/proc"):
        return []                          # (macOS, Windows: no /proc to read them from)
    me, mine = str(os.getpid()), set()
    p = me
    while p and p not in mine and p != "0":
        mine.add(p)
        p = _parent(p)
    out = []
    for pid in sorted((d for d in os.listdir("/proc") if d.isdigit()), key=int):
        if pid in mine:
            continue
        chain, p = set(), pid
        while exclude is not None and p and p not in chain and p != "0":
            chain.add(p)
            p = _parent(p)
        if exclude is not None and str(exclude) in chain:
            continue
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd")
            argv = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        except OSError:
            continue                       # gone, or another user's
        held = []
        try:
            for fd in os.listdir(f"/proc/{pid}/fd"):
                try:
                    target = os.readlink(f"/proc/{pid}/fd/{fd}")
                except OSError:
                    continue
                if any(_within(target, r) for r in roots):
                    held.append(target)
        except OSError:
            pass
        # Haskap's writers are Python processes: a shell or an editor started
        # in the checkout is not listed unless it holds a file there.
        python = any(os.path.basename(a.decode(errors="replace")).startswith("python") for a in argv[:1])
        if not (held or (python and _within(cwd, checkout))):
            continue
        started = _proc_started(pid)
        cmd = " ".join(a.decode(errors="replace") for a in argv if a)[:200]
        out.append(f"pid {pid}, started {_stamp(started) if started else 'unknown'}, cwd {cwd}: {cmd}"
                   + (f"; open under the data: {', '.join(sorted(set(held))[:3])}" if held else ""))
    return out[:20]


# For a report of changes to the checkout's own data: when each changed or new file was last
# modified, a writers log beside it when there is one, the window the change fell in, and the
# processes outside this run that may have made it (users). By stat() and /proc only.
# Returns: the report lines; empty when no change is under the checkout's data.
def explain(changed: list[str], *, exclude: int | None = None) -> list[str]:
    roots = list(_deep)
    hits = [line.rsplit(": ", 1)[0] for line in changed
            if line.endswith((": changed", ": appeared")) and any(_within(line, r) for r in roots)]
    if not hits:
        return []
    out = []
    for path in hits:
        try:
            out.append(f"{path}: last modified {_stamp(os.stat(path).st_mtime)}")
        except OSError:
            out.append(f"{path}: gone again")
        # The sessions file's writers record themselves beside it
        # (harness/access/sessions.py): named here, not read.
        log = Path(path).with_name(Path(path).stem + ".writers.log")
        if log.exists() and str(log) not in hits:
            out.append(f"  which process wrote it, and why: {log}")
    if _since:
        out.append(f"watched from {_stamp(_since[0])} to {_stamp(time.time())}")
    checkout = str(Path(roots[0]).parent)
    found = users(roots, checkout, exclude=exclude)
    out += [("processes outside this run that may write there (Python started in the checkout, "
             "which may still choose other data, or any with a file open under it):")]
    out += [f"  {line}" for line in found] or ["  none now (the writer may have ended)"]
    return out
