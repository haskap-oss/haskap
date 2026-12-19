# tests/support/testroot.py
# Purpose: What a test run owns: one run-scoped root, and everything under it (processes, ports, outside dirs).
# Used by: scripts/run_tests.py, tests/support/rootplugin.py, tests/support/standin.py,
#   tests/support/browser.py, tests/support/pypi_standin.py and 36 other test modules.
# The suite creates directories, sockets, browsers and servers. Left in the system temporary
# directory they would outlive their runs (a kept haskap-tests-* after every failure, a
# haskap-claude-* socket directory per sign-in stand-in, a headless Chrome whose test timed out)
# until /tmp was full or a stale page answered a later test's stand-in. This module is the one
# place that decides what is the suite's own, so that only that is ever removed.
# * A root is a directory `<base>/haskap-tests-<id>` with an ownership marker (.haskap-test-owner:
#   the creator's pid and start time, host, boot id, a uuid, the root's own path). Only a directory
#   with a valid marker is ever deleted, and only when its creator is gone (or the creator itself is
#   finishing). scripts/run_tests.py creates one per invocation; a plain pytest creates one in
#   tests/support/rootplugin.py. $TMPDIR points into it, so every tempfile use of the code under
#   test lands in it.
# * A registry (procs.jsonl) records each child process the tests start (pid, start time, boot
#   id, command line hash). Cleanup signals a process only through a pidfd opened before the check
#   that its pid, start time and boot still match the record (its command line too, as an extra
#   check), or that its environment carries the root's mark and it started after the root's
#   creator: never by name or by command line, never a pid or group number taken over since.
#   Where that cannot be shown, nothing is signalled.
# * Quarantine (ports/): a port a stand-in server bound is not handed out again for an hour
#   (QUARANTINE_SECONDS), so a page that outlives its test and keeps polling a dead port cannot
#   reach a later test's server. When every port offered is quarantined, the oldest is used.
# * An ending removes the root; after a failed run it keeps only the failing tests' directories
#   and the logs, and prune_stale keeps the newest KEEP_FAILED of those.
# Standard library and harness.runtime.run_control (standard library only): scripts/run_tests.py
# uses it without pytest.

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import shutil
import signal
import socket
import socketserver
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import uuid
from pathlib import Path

from harness.runtime import file_lock, run_control

OWNER_FILE = ".haskap-test-owner"
# The platform this process runs on, read once: many tests set sys.platform to another's to
# reach its branches, and the worker's watcher thread (rootplugin._watch) runs meanwhile; read
# then, a Windows worker would look for its run's creator in /proc, not find it, and end itself.
_PLATFORM = sys.platform
PREFIX = "haskap-tests-"
ENV_ROOT = "HASKAP_TEST_ROOT"          # a run's root, set for its workers
ENV_BASE = "HASKAP_TEST_TMP"           # where roots are made (default: the temp dir)
ENV_MIN_FREE = "HASKAP_TEST_MIN_FREE_GB"
DEFAULT_MIN_FREE_GB = 6.0
LOW_FREE_GB = 2.0                      # during a run: said once when the free space falls below
STOP_FREE_GB = 0.5                     # during a run: the run stops, before the disk fills
KEEP_FAILED = 2                        # failed runs' roots kept, newest first
QUARANTINE_SECONDS = 3600.0
MAX_TRIES = 200                        # ports offered before a quarantined one is accepted
KEEP_AT_END = (OWNER_FILE, "logs", "failed")   # what a failed run's root keeps besides test dirs
# The signal that ends a process at once: Windows has no SIGKILL (its SIGTERM is the same end).
KILL = getattr(signal, "SIGKILL", signal.SIGTERM)

# ------------------------------------------------------------------ processes


# The bytes of a file, or None when it cannot be read.
def _read(path: str) -> bytes | None:
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return None


# State, parent, process group, session and start time (clock ticks since boot) of `pid` from
# /proc; None when it is gone.
def _stat(pid: int) -> dict | None:
    raw = _read(f"/proc/{pid}/stat")
    if not raw:
        return None
    try:
        rest = raw[raw.rindex(b")") + 2:].split()
        return {"state": rest[0].decode(), "ppid": int(rest[1]), "pgid": int(rest[2]), "sid": int(rest[3]),
                "start": int(rest[19])}
    except (ValueError, IndexError):
        return None


_EMPTY = hashlib.sha1(b"").hexdigest()[:16]


# A short SHA-1 of `pid`'s command line, or None when it is gone.
def _cmd_hash(pid: int) -> str | None:
    raw = _read(f"/proc/{pid}/cmdline")
    return hashlib.sha1(raw).hexdigest()[:16] if raw is not None else None


# Windows: `pid`'s creation time (100 ns ticks since 1601, which no later process with the number
# shares), or None when it has ended or cannot be opened. Windows has no /proc; this is the start
# time identity() compares there.
def _windows_start(pid: int) -> int | None:
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k32.OpenProcess(0x1000 | 0x00100000, False, pid)   # QUERY_LIMITED_INFORMATION|SYNCHRONIZE
    if not h:
        return None
    try:
        if k32.WaitForSingleObject(h, 0) != 0x102:            # WAIT_TIMEOUT: it still runs
            return None
        times = [wintypes.FILETIME() for _ in range(4)]
        if not k32.GetProcessTimes(h, *(ctypes.byref(t) for t in times)):
            return None
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    finally:
        k32.CloseHandle(h)


# Windows: whether process `pid` exists but this process is refused opening it (a run from a
# sandboxed or lower-privileged shell, which cannot open the other runs' processes; an ended
# process gives "invalid parameter" instead).
def _windows_denied(pid: int) -> bool:
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k32.OpenProcess(0x1000, False, pid)                  # QUERY_LIMITED_INFORMATION
    if h:
        k32.CloseHandle(h)
        return False
    return ctypes.get_last_error() == 5                      # ERROR_ACCESS_DENIED


# What makes `pid` this process and not a later one with the same number: its start time and
# command line (with its group and session).
# Inputs: settle waits up to about 0.1 s for a process just started, whose command line reads
#   empty for a moment while the kernel finishes its exec.
# Returns: the identity dict, or None when it is gone or a zombie.
def identity(pid: int, *, settle: bool = False) -> dict | None:
    if _PLATFORM == "win32":
        start = _windows_start(pid)
        return None if start is None else {"pid": pid, "start": start, "cmd": "", "pgid": 0,
                                           "sid": 0}
    st = _stat(pid)
    if st is None or st["state"] in ("Z", "X"):
        return None
    cmd = _cmd_hash(pid)
    for _ in range(50 if settle else 0):
        if cmd != _EMPTY:
            break
        time.sleep(0.002)
        cmd = _cmd_hash(pid)
    return None if cmd is None else {"pid": pid, "start": st["start"], "cmd": cmd, "pgid": st["pgid"],
                                     "sid": st["sid"]}


# This boot's id from the kernel ("" when unreadable).
def _boot_id() -> str:
    return (_read("/proc/sys/kernel/random/boot_id") or b"").decode().strip()


# The first 200 characters of `pid`'s command line.
def _head(pid: int) -> str:
    raw = _read(f"/proc/{pid}/cmdline") or b""
    return raw.replace(b"\0", b" ").decode(errors="replace").strip()[:200]


# ---------------------------------------------------------------------- roots


# Where roots are made: $HASKAP_TEST_TMP, else the temp directory; on macOS /tmp, since its
# per-user $TMPDIR (/var/folders/..../T) leaves too little of the 103 bytes a Unix socket's
# path may have for the sockets the tests make.
def base_dir() -> Path:
    if os.environ.get(ENV_BASE):
        return Path(os.environ[ENV_BASE])
    return Path("/tmp") if _PLATFORM == "darwin" else Path(tempfile.gettempdir())


# Writes `data` as JSON to `path` atomically (a temp file, then rename).
def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


# Creates a new root under `base` with its ownership marker, owned by this process.
# Returns: the root's resolved path.
def create_root(base: Path | str | None = None, *, kind: str = "run") -> Path:
    base = Path(base) if base else base_dir()
    base.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix=PREFIX, dir=base)).resolve()
    me = identity(os.getpid()) or {"start": 0}
    _write_json(root / OWNER_FILE, {
        "version": 1, "uuid": uuid.uuid4().hex, "pid": os.getpid(), "start": me["start"],
        "boot": _boot_id(), "host": socket.gethostname(), "created": time.time(), "kind": kind,
        "argv": sys.argv[:6], "root": str(root), "status": "running", "ended": None,
        "failed": [], "kept": []})
    return root


# The marker of `root`, when `root` is a real directory (not a link) named like a root, the marker
# a regular file, and the marker says it is this very path.
# Returns: the marker dict, or None for anything else.
def read_owner(root: Path | str) -> dict | None:
    root = Path(root)
    try:
        if root.is_symlink() or not root.is_dir() or not root.name.startswith(PREFIX):
            return None
        marker = root / OWNER_FILE
        if not stat.S_ISREG(os.lstat(marker).st_mode):
            return None
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("pid"), int) or not data.get("uuid"):
        return None
    if data.get("root") != str(root.resolve()):
        return None                    # a copy of a root, or a moved one: not ours to delete
    return data


# Rewrites the root's marker with `fields` changed (nothing when the marker is not valid).
def update_owner(root: Path | str, **fields) -> None:
    owner = read_owner(root)
    if owner is not None:
        _write_json(Path(root) / OWNER_FILE, {**owner, **fields})


# Whether the process that made the root still runs. Another host's, or an unreadable one, counts
# as alive: it is not for this host to delete; a different boot id counts as dead.
def owner_alive(owner: dict) -> bool:
    if owner.get("host") != socket.gethostname():
        return True
    if owner.get("boot") and owner["boot"] != _boot_id():
        return False                   # the machine restarted: no pid survives
    ident = identity(int(owner["pid"]))
    if ident is None and _PLATFORM == "win32" and _windows_denied(int(owner["pid"])):
        return True                    # it runs, but this process may not open it (a sandbox's)
    return ident is not None and ident["start"] == owner.get("start")


# The root this process works in: $HASKAP_TEST_ROOT, when it is a valid root; else None.
def current_root() -> Path | None:
    value = os.environ.get(ENV_ROOT)
    return Path(value) if value and read_owner(value) is not None else None


# The owned roots under `base` (path, owner, alive, status), and the haskap-tests-* directories
# without a valid marker (older runs' kept directories, which this module never touches).
def list_roots(base: Path | str | None = None) -> tuple[list[dict], list[Path]]:
    base = Path(base) if base else base_dir()
    owned, unmarked = [], []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return [], []
    for name in names:
        path = base / name
        if not name.startswith(PREFIX) or path.is_symlink() or not path.is_dir():
            continue
        owner = read_owner(path)
        if owner is None:
            unmarked.append(path)
        else:
            owned.append({"path": path, "owner": owner, "alive": owner_alive(owner),
                          "status": owner.get("status", "running")})
    return owned, unmarked


# Bytes under `path` (what du would count, give or take), stopping after `budget` seconds: a size
# for a message, not an accounting.
def size_of(path: Path, budget: float = 2.0) -> int:
    total, stop = 0, time.monotonic() + budget
    stack = [str(path)]
    while stack and time.monotonic() < stop:
        try:
            with os.scandir(stack.pop()) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


# shutil.rmtree that makes a read-only directory inside `path` writable to remove it (never one
# outside it, never through a link).
def _rmtree(path: Path) -> None:
    top = str(path)

    # The rmtree error handler: makes the entry and its parent writable when inside, then retries.
    def fix(func, p, exc):
        p = os.fspath(p)  # shutil hands a Path when it was given one
        with contextlib.suppress(OSError):
            parent = os.path.dirname(p)
            if p != top and parent.startswith(top) and not os.path.islink(parent):
                os.chmod(parent, 0o700)
            if not os.path.islink(p) and p.startswith(top):
                os.chmod(p, 0o700)
            if func is os.open:
                # A folder it could not open (an overlay's work/work, made mode 000 by the
                # kernel): opened again from the start, now that it may be.
                if os.path.isdir(p) and not os.path.islink(p):
                    shutil.rmtree(p, onexc=fix)
                else:
                    os.unlink(p)
                return
            func(p)

    shutil.rmtree(path, onexc=fix)


# Removes `root`, its recorded processes and outside directories first.
# Returns: True when the root is gone; False for a directory without a valid marker, or one whose
#   creator still runs unless `mine` and that creator is this process.
def remove_root(root: Path | str, *, mine: bool = False) -> bool:
    root = Path(root)
    owner = read_owner(root)
    if owner is None:
        return False
    if owner_alive(owner) and not (mine and owner["pid"] == os.getpid()):
        return False
    stop_recorded(root)
    remove_external(root)
    _rmtree(root)
    return not root.exists()


# Removes the owned roots of dead runs: those a kill left (status still running) and, beyond the
# newest `keep_failed`, the failed runs' and the --keep-tmp ones (all of them with `everything`).
# Returns: what it removed, or with `dry_run` every dead root it would consider, removing nothing.
def prune_stale(base: Path | str | None = None, *, keep_failed: int = KEEP_FAILED,
                everything: bool = False, dry_run: bool = False) -> list[Path]:
    owned, _ = list_roots(base)
    dead = [r for r in owned if not r["alive"]]
    left = sorted((r for r in dead if r["status"] in ("failed", "kept")),
                  key=lambda r: r["owner"].get("ended") or r["owner"].get("created", 0), reverse=True)
    spared = {r["path"] for r in left[:keep_failed]} if not everything else set()
    victims = [r["path"] for r in dead if dry_run or r["path"] not in spared]
    if dry_run:
        return victims
    return [p for p in victims if remove_root(p)]


# -------------------------------------------------------------------- registry


_mine: tuple[int, int] = (0, 0)


# This process's start time, cached per pid (so a fork recomputes it).
def _my_start() -> int:
    global _mine
    if _mine[0] != os.getpid():
        _mine = (os.getpid(), (identity(os.getpid()) or {"start": 0})["start"])
    return _mine[1]


# The root's process registry file.
def _registry(root: Path) -> Path:
    return root / "procs.jsonl"


# Records `pid` (its identity now) in the current root's registry, for cleanup.
# Returns: True when recorded; False without a root, for a process already gone, or on a write error.
def register_process(pid: int, label: str = "", root: Path | None = None) -> bool:
    root = root or current_root()
    ident = identity(pid, settle=True) if root is not None else None
    if ident is None:
        return False
    entry = {**ident, "boot": _boot_id(), "label": label, "head": _head(pid),
             "leader": ident["pgid"] == pid, "by": os.getpid(), "by_start": _my_start(),
             "t": round(time.time(), 2)}
    line = (json.dumps(entry, separators=(",", ":")) + "\n").encode()
    try:
        fd = os.open(_registry(root), os.O_WRONLY | os.O_APPEND | os.O_CREAT | file_lock.BINARY, 0o600)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
    except OSError:
        return False
    return True


# The recorded processes of `root` (only those `by` recorded, when given); malformed lines skipped.
def recorded(root: Path | str, by: int | None = None) -> list[dict]:
    out = []
    try:
        text = _registry(Path(root)).read_text(encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict) and isinstance(e.get("pid"), int) and (by is None or e.get("by") == by):
            out.append(e)
    return out


# Whether the recorded process still runs, and not a later one with its pid.
def _same(e: dict) -> bool:
    ident = identity(e["pid"])
    return ident is not None and ident["start"] == e.get("start") and ident["cmd"] == e.get("cmd")


# The live processes of group `pgid` (that started at clock tick `since` or later, when given: not a
# later group that reused the number).
def _group_members(pgid: int, since: int | None = None) -> list[int]:
    out = []
    for name in os.listdir("/proc"):
        if name.isdigit():
            st = _stat(int(name))
            if st and st["pgid"] == pgid and st["state"] not in ("Z", "X") \
                    and (since is None or st["start"] >= since):
                out.append(int(name))
    return out


# Whether the environment of `pid` (fixed when it started) holds every entry of `marks`
# (b"NAME=value").
def _carries(pid: int, marks: list[bytes]) -> bool:
    env = (_read(f"/proc/{pid}/environ") or b"").split(b"\0")
    return all(m in env for m in marks)


# The environment entries that make a process this root's (and, for a worker stopping its own
# children, this worker's): every process the run starts inherits them.
def _marks(root: Path, *, worker: bool = False) -> list[bytes]:
    out = [f"{ENV_ROOT}={root}".encode()]
    if worker and os.environ.get("HASKAP_TEST_WORKER"):
        out.append(f"HASKAP_TEST_WORKER={os.environ['HASKAP_TEST_WORKER']}".encode())
    return out


# This process and its ancestors' pids.
def _ancestors() -> set[int]:
    out, pid = set(), os.getpid()
    while pid > 1 and pid not in out:
        out.add(pid)
        st = _stat(pid)
        if not st:
            break
        pid = st["ppid"]
    return out


# The processes whose environment names `root` and that started at clock tick `since` or later:
# descendants of its run that the registry did not see (a browser the code under test started
# itself).
# Returns: (pid, start time) of each; zombies left out.
def _marked(root: Path, since: int = 0) -> list[tuple[int, int]]:
    marks = _marks(root)
    out = []
    for name in os.listdir("/proc"):
        if name.isdigit() and _carries(int(name), marks):
            st = _stat(int(name))
            if st is not None and st["state"] not in ("Z", "X") and st["start"] >= since:
                out.append((int(name), st["start"]))
    return out


# Sends `sig` to the process at `pid` only when it is the one meant: a pidfd is opened first, then
# the process behind it must run (not a zombie) with start time `start`, and, when given, a command
# line of hash `cmd` and an environment holding every entry of `marks`. With `group`, a process that
# leads its own group gets the signal for the whole group, through that pidfd
# (run_control.signal_group): never a group that took the number later.
# Returns: True when the signal was sent; False when the process is not the one meant or has ended.
# Side effects: signals the process (or its group).
def signal_verified(pid: int, start: int, sig: int, *, group: bool = False, cmd: str | None = None,
                    marks: list[bytes] | None = None) -> bool:
    if _PLATFORM == "win32":
        return False        # no pidfd to verify through: a worker's job ends what it left
    try:
        fd = os.pidfd_open(pid)
    except OSError:
        return False
    try:
        st = _stat(pid)
        if st is None or st["state"] in ("Z", "X") or st["start"] != start:
            return False
        if (cmd is not None and _cmd_hash(pid) != cmd) or (marks and not _carries(pid, marks)):
            return False
        if group and st["pgid"] == pid:
            run_control.signal_group(fd, pid, sig)
        else:
            signal.pidfd_send_signal(fd, sig)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


# Sends SIGTERM, then after `grace` seconds SIGKILL, to the processes recorded in `root` that still
# match their record (pid, start time, boot, command line), and to the group of one that led its
# own. With `by` None it also stops the processes that carry the root's mark in their environment
# and started after the root's creator (_marked). A recorded leader that has gone leaves its group's
# members; those are stopped only when they carry the mark (and, for a worker stopping its own
# children, its worker number) and while no other process holds the leader's pid. Never this
# process, its ancestors or its group; nothing at all for a root of another boot. Every signal goes
# through signal_verified.
# Returns: what it signalled, as (pid, command line).
def stop_recorded(root: Path | str, *, by: int | None = None, grace: float = 3.0) -> list[tuple[int, str]]:
    if _PLATFORM == "win32":
        return []           # nothing can be verified by pid there: each worker's job ends it all
    root = Path(root)
    owner = read_owner(root) or {}
    boot = _boot_id()
    if not boot or owner.get("boot", boot) != boot:
        return []                      # the machine restarted: no pid of the record is the run's
    since = int(owner.get("start") or 0)
    entries = [e for e in recorded(root, by) if e.get("boot", boot) == boot]
    safe, my_group = _ancestors(), os.getpgrp()
    root_marks, mine = _marks(root), _marks(root, worker=by is not None)
    signalled: dict[int, str] = {}

    # The members of a gone leader's group that started after it and carry the marks; none while a
    # process with another start time holds the leader's pid (the number may be its group's now).
    def orphans(e: dict) -> list[tuple[int, int]]:
        if not e.get("leader") or e["pid"] in safe or e["pid"] == my_group or _same(e):
            return []
        holder = _stat(e["pid"])
        if holder is not None and holder["start"] != e.get("start"):
            return []
        out = []
        for p in _group_members(e["pid"], max(since, int(e.get("start") or 0))):
            st = _stat(p)
            if p not in safe and st is not None and _carries(p, mine):
                out.append((p, st["start"]))
        return out

    # The processes to signal now: pid -> (start time, whether to signal its group, command
    # line hash to check, marks to check).
    def targets() -> dict[int, tuple]:
        found = {e["pid"]: (e["start"], bool(e.get("leader")), e.get("cmd"), None)
                 for e in entries if e["pid"] not in safe and _same(e)}
        if by is None:
            for p, start in _marked(root, since):
                if p not in safe and p not in found:
                    found[p] = (start, False, None, root_marks)
        for e in entries:
            for p, start in orphans(e):
                found.setdefault(p, (start, False, None, mine))
        return found

    # Signals every target with `sig`.
    # Returns: how many were signalled.
    def send(sig: int) -> int:
        n = 0
        for pid, (start, leader, cmd, marks) in targets().items():
            head = _head(pid)
            if signal_verified(pid, start, sig, group=leader and pid != my_group, cmd=cmd, marks=marks):
                n += 1
                signalled.setdefault(pid, head)
        return n

    if not send(signal.SIGTERM):
        return []
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline and targets():
        time.sleep(0.05)
    if targets():
        send(KILL)
        time.sleep(0.05)
    return list(signalled.items())


# Windows: ends `proc` (a subprocess.Popen of this process, still unreaped, so its pid is surely
# its own: the Popen holds its handle) and, with `tree`, every process it started (taskkill /T).
# Windows has no signals but a process's end, so SIGTERM and SIGKILL both end it; whatever a
# test leaves beyond that ends with its worker's job (scripts/run_tests.py).
# Returns: True when it was running.
def _end_tree(proc: subprocess.Popen, tree: bool) -> bool:
    if proc.poll() is not None:
        return False
    if tree:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True,
                       check=False, timeout=30)
    with contextlib.suppress(OSError):
        proc.kill()
    return True


_own_job: list[int] = []


# Windows: puts this process in a job that ends every process still in it when this process
# exits (run_control.kill_on_close_job): what scripts/run_tests.py does for its workers, for a
# plain pytest, whose leftovers stop_recorded cannot end there (no pid can be verified). The
# job's handle stays open for the life of the process; Windows closes it at the exit. Once per
# process; nothing elsewhere, or when Windows refuses.
def end_children_with_this_process() -> None:
    if _PLATFORM != "win32" or _own_job:
        return
    try:
        job = run_control.kill_on_close_job()
    except OSError:
        return
    try:
        run_control.join_job(job, types.SimpleNamespace(pid=os.getpid()))
    except OSError:
        run_control.close_job(job)
        return
    _own_job.append(job)


# A pidfd for `proc` (a subprocess.Popen of this process) taken while it was surely this
# process's own: track's, duplicated, or one taken now while proc is still unreaped
# (run_control.pin_child).
# Returns: (the pidfd, which the caller closes, and the process's start time), or None when proc
#   was reaped before it was pinned: its pid, and the group number it led, may be another's now.
def _pin(proc: subprocess.Popen) -> tuple[int, int] | None:
    held = getattr(proc, "_hx_pin", None)
    if held is not None:
        with contextlib.suppress(OSError):
            return os.dup(held[0]), held[1]
    pinned = run_control.pin_child(proc) if proc.returncode is None else None
    return (pinned[0], int(pinned[1].start)) if pinned else None


# Closes the pidfd track() took for `proc`, if any.
def _unpin(proc: subprocess.Popen) -> None:
    held = getattr(proc, "_hx_pin", None)
    proc._hx_pin = None                                              # type: ignore[attr-defined]
    if held is not None:
        with contextlib.suppress(OSError):
            os.close(held[0])


# Whether `proc` (pinned by `fd`, started at clock tick `born`) leads its own process group: read
# from /proc while the pid still shows that start time, else what track() saw.
def _leads(proc: subprocess.Popen, born: int) -> bool:
    st = _stat(proc.pid)
    if st is not None and st["start"] == born:
        return st["pgid"] == proc.pid and proc.pid != os.getpgrp()
    return bool(getattr(proc, "_hx_leader", False))


# Whether the group led by the process pinned by `fd` (pid `pid`, started at `born`) still has a
# member that runs: the kernel finds the group through the pidfd (never a later group with the
# number), and a member that is not a zombie shows in /proc.
def _group_left(fd: int, pid: int, born: int) -> bool:
    try:
        signal.pidfd_send_signal(fd, 0, None, run_control.PIDFD_SIGNAL_PROCESS_GROUP)
    except ProcessLookupError:
        return False
    except OSError as exc:
        if exc.errno != errno.EINVAL:                # EPERM: a member is there
            return bool(_group_members(pid, born))
        if run_control._ended(fd):                   # no group flag: the number is sure only while
            return False                             # the process runs
    return bool(_group_members(pid, born))


# Sends `sig` to `proc` (a subprocess.Popen of this process) and, with `group` when it leads its own
# process group, to that whole group, through a pidfd taken while proc was this process's
# (_pin): never to a process or group that took its number since.
# Returns: True when the signal was sent; False when proc was reaped before it was pinned, or it
#   has ended (and, with group, its group too).
# Side effects: signals the process or its group.
def signal_child(proc: subprocess.Popen, sig: int, *, group: bool = True) -> bool:
    if _PLATFORM == "win32":
        return _end_tree(proc, group)
    pin = _pin(proc)
    if pin is None:
        return False
    fd, born = pin
    try:
        if group and _leads(proc, born):
            if not _group_left(fd, proc.pid, born) and run_control._ended(fd):
                return False
            run_control.signal_group(fd, proc.pid, sig)
            return True
        if run_control._ended(fd):
            return False
        signal.pidfd_send_signal(fd, sig)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


# Stops `proc` the way a test's own child must be stopped: SIGTERM to its group (when it leads one:
# started with start_new_session), SIGKILL after `grace` seconds to whatever of the group remains,
# and reaps it. Every signal goes through a pidfd taken while proc was this process's (_pin); a proc
# reaped before it could be pinned is only reaped (its numbers may be another's now).
# Inputs: group forces or forbids the group treatment; None decides from the process.
def stop_process(proc: subprocess.Popen, grace: float = 3.0, *, group: bool | None = None) -> None:
    if _PLATFORM == "win32":
        _end_tree(proc, group is not False)
        with contextlib.suppress(Exception):
            proc.wait(timeout=10)
        return
    pin = _pin(proc)
    if pin is None:
        with contextlib.suppress(Exception):
            proc.wait(timeout=10)
        return
    fd, born = pin
    try:
        pid = proc.pid
        if group is None:
            group = _leads(proc, born)

        # Whether something of it still runs: a member of its group, or the process.
        def left() -> bool:
            return _group_left(fd, pid, born) if group else not run_control._ended(fd)

        # Signals the group (while it has members) or the process (while it runs).
        def send(sig: int) -> None:
            with contextlib.suppress(OSError):
                if group:
                    if left():
                        run_control.signal_group(fd, pid, sig)
                elif not run_control._ended(fd):
                    signal.pidfd_send_signal(fd, sig)

        send(signal.SIGTERM)
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            proc.poll()
            if not left():
                break
            time.sleep(0.05)
        send(KILL)
        with contextlib.suppress(Exception):
            proc.wait(timeout=10)
    finally:
        os.close(fd)


# Children the process started with `track`: stopped by their test's end, and
# at exit.
_tracked: list[dict] = []
_tracked_lock = threading.Lock()


# Remembers `proc` for stop_tracked, pinned with a pidfd while it is surely this process's child
# (with its start time and whether it leads its own group); `group` when it leads its own.
# Returns: proc.
def track(proc: subprocess.Popen, kind: str, *, group: bool = False) -> subprocess.Popen:
    pinned = run_control.pin_child(proc) if proc.returncode is None else None
    proc._hx_pin = (pinned[0], int(pinned[1].start)) if pinned else None   # type: ignore[attr-defined]
    proc._hx_start = proc._hx_pin[1] if pinned else None                    # type: ignore[attr-defined]
    proc._hx_leader = bool(pinned) and _leads(proc, proc._hx_start)         # type: ignore[attr-defined]
    with _tracked_lock:
        _tracked.append({"proc": proc, "kind": kind, "group": group})
    return proc


# The number of children tracked so far, to pass as `since` to stop_tracked.
def tracked_mark() -> int:
    with _tracked_lock:
        return len(_tracked)


# Whether a tracked child, or with `group` a member of the group it led, still runs (through its
# pidfd; False when it was never pinned and has been reaped).
def _tracked_runs(proc: subprocess.Popen, group: bool) -> bool:
    if proc.poll() is None:
        return True
    held = getattr(proc, "_hx_pin", None)
    return bool(group and held is not None and _group_left(held[0], proc.pid, held[1]))


# Stops the tracked children (of `kind`) tracked after mark `since` that still run, and forgets
# (and unpins) those that have ended.
# Returns: how many were stopped.
def stop_tracked(kind: str | None = None, since: int = 0, grace: float = 3.0) -> int:
    with _tracked_lock:
        todo = [t for t in _tracked[since:] if kind in (None, t["kind"])]
    stopped = 0
    for t in todo:
        proc = t["proc"]
        if _tracked_runs(proc, t["group"]):
            stop_process(proc, grace, group=t["group"] or None)
            stopped += 1
    with _tracked_lock:
        rest = _tracked[since:]
        keep = [t for t in rest if not any(t is d for d in todo) or t["proc"].poll() is None]
        _tracked[since:] = keep
    for t in rest:
        if not any(t is k for k in keep):
            _unpin(t["proc"])
    return stopped


# subprocess.run(capture_output=True, text=True) for a program that starts helpers (a browser):
# in its own group, which is stopped when the program ends, times out or the test is interrupted.
# Returns: the completed process.
# Errors: subprocess.TimeoutExpired and any interruption are re-raised after stopping the group.
def run_in_group(cmd: list[str], *, timeout: float, kind: str = "chrome", **kw) -> subprocess.CompletedProcess:
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            start_new_session=True, **kw)
    track(proc, kind, group=True)
    try:
        out, err = proc.communicate(timeout=timeout)
    except BaseException:
        stop_process(proc, group=True)
        raise
    stop_process(proc, group=True)
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


_tracker_installed = False


# Makes every subprocess.Popen this process creates record itself in the current root
# (register_process), so that a killed run's children can be found and stopped. Idempotent.
# Side effects: replaces subprocess.Popen.__init__ for the process.
def install_process_tracker() -> None:
    global _tracker_installed
    if _tracker_installed:
        return
    _tracker_installed = True
    original = subprocess.Popen.__init__

    # Popen's constructor, then the registration (its errors ignored).
    def init(self, *args, **kwargs):
        original(self, *args, **kwargs)
        pid = getattr(self, "pid", None)
        if pid:
            with contextlib.suppress(Exception):
                register_process(pid, "popen")

    init.__wrapped__ = original
    subprocess.Popen.__init__ = init


# ----------------------------------------------------------- outside the root


# Appends one outside path to the root's external.jsonl.
def _record_external(root: Path, entry: dict) -> None:
    fd = os.open(root / "external.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT | file_lock.BINARY, 0o600)
    try:
        os.write(fd, (json.dumps(entry) + "\n").encode())
    finally:
        os.close(fd)


# Records a directory this run made outside its root (one that must be inside the checkout, for
# the sandbox to see it) for removal with the root. A marker file inside names the root's uuid,
# and removal needs it.
# Returns: the path.
def own_external(path: Path | str) -> Path:
    root = current_root()
    if root is not None:
        owner = read_owner(root) or {}
        (Path(path) / ".haskap-test-external").write_text(owner.get("uuid", ""), encoding="utf-8")
        _record_external(root, {"path": str(Path(path).resolve()), "kind": "dir"})
    return Path(path)


# A tool server's socket path, as the plan path makes them: in /tmp (on Windows this user's local
# application data, as harness.entries.rehost_tools), named haskap-tools-* (the sandbox binds it
# by that name). It is recorded for removal with the root, as a socket only.
def tools_socket(tag: str = "") -> Path:
    where = (Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir())
             if _PLATFORM == "win32" else Path("/tmp"))
    path = where / f"haskap-tools-{tag + '-' if tag else ''}{uuid.uuid4().hex[:12]}.sock"
    root = current_root()
    if root is not None:
        _record_external(root, {"path": str(path), "kind": "sock"})
    return path


# Returns: whether path is a Unix socket file (on Windows a reparse point of AF_UNIX's tag).
def _is_socket(path: Path) -> bool:
    st = os.lstat(path)
    return stat.S_ISSOCK(st.st_mode) or getattr(st, "st_reparse_tag", 0) == 0x80000023


# Removes the root's recorded outside paths: sockets named haskap-tools-* that are sockets, and
# directories whose marker names this root. Links and relative paths are skipped.
# Returns: what it removed.
def remove_external(root: Path | str) -> list[Path]:
    root = Path(root)
    owner = read_owner(root) or {}
    removed = []
    try:
        lines = (root / "external.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return removed
    for line in lines:
        try:
            entry = json.loads(line)
            path = Path(entry["path"])
            if not path.is_absolute() or path.is_symlink():
                continue
            if entry.get("kind") == "sock":
                if path.name.startswith("haskap-tools-") and _is_socket(path):
                    path.unlink()
                    removed.append(path)
            elif path.is_dir() and owner.get("uuid") and (path / ".haskap-test-external").read_text(encoding="utf-8") == owner["uuid"]:
                _rmtree(path)
                removed.append(path)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return removed


# ----------------------------------------------------------------------- ports

_recent: dict[int, float] = {}


# The current root's ports/ directory, or None without a root.
def _ports_dir() -> Path | None:
    root = current_root()
    return root / "ports" if root else None


# Marks `port` as bound or just released, so it is not bound again soon (in this process and in
# the root's ports/ for the run's other processes).
def note_port(port: int) -> None:
    _recent[port] = time.time()
    where = _ports_dir()
    if where is not None:
        with contextlib.suppress(OSError):
            where.mkdir(exist_ok=True)
            (where / str(port)).touch()


# Seconds since `port` was last bound or released in this run (infinite when it never was).
def quarantine_age(port: int) -> float:
    last = _recent.get(port, 0.0)
    where = _ports_dir()
    if where is not None:
        with contextlib.suppress(OSError):
            last = max(last, (where / str(port)).stat().st_mtime)
    return time.time() - last if last else float("inf")


# Whether `port` was bound or released in this run within `seconds`.
def quarantined(port: int, seconds: float = QUARANTINE_SECONDS) -> bool:
    return quarantine_age(port) < seconds


# When every port the kernel offered is in the quarantine (a run of more servers than the kernel
# has ports to give in an hour): keeps the one quarantined longest ago and closes the others.
# Returns: its socket.
def _oldest(offered: list[tuple[float, socket.socket]]) -> socket.socket:
    best = max(range(len(offered)), key=lambda i: offered[i][0])
    keep = offered.pop(best)[1]
    for _, s in offered:
        s.close()
    return keep


_reserved: list[socket.socket] = []     # free_port's reservations, for the life of the process


# An ephemeral port that no server of this run has bound lately, for a server that must be told its
# port number (a child process, a container, a restart on the same port). The port stays reserved
# for the rest of this process: a TCP socket stays bound to it with SO_REUSEADDR and never listens.
# So the kernel gives it to no socket that connects out or asks for port 0 on `host` or on every
# address (one on another address could still get it), and a server that also sets SO_REUSEADDR
# (Python's socketserver, OpenSSH, Go programs) can bind and listen on it, here or in another
# process, again after a restart too. A server that binds without SO_REUSEADDR gets EADDRINUSE.
# While no server listens, a connection to the port is refused.
def free_port(host: str = "127.0.0.1") -> int:
    held: list[tuple[float, socket.socket]] = []
    for _ in range(MAX_TRIES):
        s = socket.socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, 0))
        port = s.getsockname()[1]
        if not quarantined(port):
            for _, h in held:
                h.close()
            break
        held.append((quarantine_age(port), s))      # held bound, so the next try gets another port
    else:
        s = _oldest(held)
        port = s.getsockname()[1]
    _reserved.append(s)
    note_port(port)
    return port


_ports_installed = False


# Makes a socketserver server asking for port 0 (every stand-in and the UI are
# ThreadingHTTPServers) bind a port outside the quarantine, and quarantines its port when it is
# bound and again when it is closed. Idempotent.
# Side effects: replaces socketserver.TCPServer.server_bind and server_close for the process.
def install_port_quarantine() -> None:
    global _ports_installed
    if _ports_installed:
        return
    _ports_installed = True
    orig_bind = socketserver.TCPServer.server_bind
    orig_close = socketserver.TCPServer.server_close

    # Binds; for port 0, asks again (holding each quarantined port bound) until a port outside the
    # quarantine comes, else takes the oldest.
    def server_bind(self):
        host, port = self.server_address[:2]
        if port != 0:
            return orig_bind(self)
        offered: list[tuple[float, socket.socket]] = []
        try:
            for attempt in range(MAX_TRIES):
                orig_bind(self)
                chosen = self.socket.getsockname()[1]
                if not quarantined(chosen):
                    note_port(chosen)
                    break
                offered.append((quarantine_age(chosen), self.socket))
                if attempt < MAX_TRIES - 1:          # hold it bound, and ask for another
                    self.socket = socket.socket(self.address_family, self.socket_type)
                    self.server_address = (host, 0) + tuple(self.server_address[2:])
            else:
                self.socket = _oldest(offered)
                offered = []
                self.server_address = self.socket.getsockname()
                note_port(self.server_address[1])
        finally:
            for _, s in offered:                     # the quarantined ones, released
                s.close()
        return None

    # Closes the server and quarantines its port.
    def server_close(self):
        port = None
        with contextlib.suppress(OSError):
            port = self.socket.getsockname()[1]
        orig_close(self)
        if port:
            note_port(port)

    socketserver.TCPServer.server_bind = server_bind
    socketserver.TCPServer.server_close = server_close


# --------------------------------------------------------------- ending a run


# Removes everything under `root` but the marker, the logs, the failed records and the directories
# in `keep` (and the path to each).
def keep_failed(root: Path, keep: list[Path]) -> None:
    top = Path(root).resolve()
    leaves = {p.resolve() for p in keep if inside(p, top)}
    ancestors = {a for p in leaves for a in p.parents if inside(a, top) and a != top}

    # Removes what is not kept in `directory`, walking into the ancestors of kept directories.
    def walk(directory: Path) -> None:
        for child in sorted(directory.iterdir()):
            real = child.resolve() if not child.is_symlink() else child
            if directory == top and child.name in KEEP_AT_END:
                continue
            if real in leaves:
                continue
            if real in ancestors and child.is_dir() and not child.is_symlink():
                walk(child)
            elif child.is_dir() and not child.is_symlink():
                _rmtree(child)
            else:
                with contextlib.suppress(OSError):
                    child.unlink()

    walk(top)


# Whether `path` resolves to a place under `root`.
def inside(path: Path, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


# Ends this process's `root`: its recorded processes stopped and outside paths removed, and then
# * passed / interrupted: the root removed;
# * failed: only the marker, the logs and the failing tests' directories (`keep`) left, marked
#   failed for prune_stale;
# * kept: everything left, marked kept (--keep-tmp).
# Returns: the root when something is left; None otherwise, or when the root is not this process's.
def finish(root: Path, outcome: str, *, keep: list[Path] | None = None,
           failed: list[str] | None = None) -> Path | None:
    owner = read_owner(root)
    if owner is None or owner["pid"] != os.getpid():
        return None
    stop_recorded(root)
    remove_external(root)
    if outcome in ("passed", "interrupted"):
        _rmtree(root)
        return None
    if outcome == "failed":
        keep_failed(root, list(keep or []))
    for name in ("procs.jsonl", "external.jsonl"):
        (root / name).unlink(missing_ok=True)
    kept = [str(p) for p in (keep or []) if inside(p, root) and Path(p).exists()]
    update_owner(root, status=outcome, ended=time.time(), failed=list(failed or [])[:200], kept=kept[:200])
    # This is now one of the newest `KEEP_FAILED`: older ones beyond that go.
    with contextlib.suppress(Exception):
        prune_stale(root.parent, keep_failed=KEEP_FAILED - 1)
    return root


# What the workers of a run recorded for its failing tests (tests/support/rootplugin.py).
# Returns: (the directories to keep, the node ids), each without duplicates.
def failing_dirs(root: Path | str) -> tuple[list[Path], list[str]]:
    keep, ids = [], []
    for f in sorted((Path(root) / "failed").glob("*.jsonl")):
        for line in f.read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError, KeyError):
                row = json.loads(line)
                keep.append(Path(row["path"]))
                ids.append(row["nodeid"])
    return list(dict.fromkeys(keep)), list(dict.fromkeys(ids))


# ------------------------------------------------------------------- preflight


# The free space a run needs: `override` GB, else $HASKAP_TEST_MIN_FREE_GB, else 6 GB.
def min_free_bytes(override: float | None = None) -> int:
    env = os.environ.get(ENV_MIN_FREE, "")
    try:
        gb = override if override is not None else float(env) if env else DEFAULT_MIN_FREE_GB
    except ValueError:
        gb = DEFAULT_MIN_FREE_GB
    return int(gb * 1024 ** 3)


# Checks the free space under `base` while a run goes (the temp directory is shared with other
#   tools, and a full one fails every worker at once with ENOSPC). ``said``: the levels already
#   said in this run (filled in here, so each is said once).
# Returns: (what to say, or "", and whether to stop the run now).
def space_check(base: Path | str, said: set, *, free: int | None = None) -> tuple[str, bool]:
    gb = 1024 ** 3
    if free is None:
        try:
            free = shutil.disk_usage(base).free
        except OSError:
            return "", False
    if free < STOP_FREE_GB * gb:
        return (f"stopping: only {free / gb:.2f} GB free under {base}, and a full disk fails "
                f"every test at once. Free some space (or set {ENV_BASE} to another disk) and "
                "run again."), True
    if free < LOW_FREE_GB * gb and "low" not in said:
        said.add("low")
        return (f"only {free / gb:.1f} GB free under {base}; the run stops below "
                f"{STOP_FREE_GB:g} GB."), False
    return "", False


# Checks that `base` has the free space a run needs.
# Returns: None when it has; else the message that says why the run does not start, and which owned
#   stale roots could be pruned (scripts/run_tests.py --prune-stale).
def preflight(base: Path | str | None = None, *, min_free_gb: float | None = None) -> str | None:
    base = Path(base) if base else base_dir()
    need = min_free_bytes(min_free_gb)
    try:
        free = shutil.disk_usage(base if base.exists() else base.parent).free
    except OSError as exc:
        return f"cannot read the free space under {base}: {exc}"
    if free >= need:
        return None
    gb = 1024 ** 3
    lines = [(f"only {free / gb:.1f} GB free under {base}; a run needs {need / gb:.1f} GB "
              f"(set {ENV_MIN_FREE} or --min-free-gb to change it, {ENV_BASE} to use another disk).")]
    owned, unmarked = list_roots(base)
    stale = [r for r in owned if not r["alive"]]
    if stale:
        lines.append("Stale roots of finished or killed runs (only these are the suite's own; "
                     "`scripts/run_tests.py --prune-stale` removes them):")
        lines += [f"  {r['path']}  {size_of(r['path']) / gb:.2f} GB  {r['status']}" for r in stale]
    else:
        lines.append("No stale root of the suite's own is here to prune.")
    if unmarked:
        lines.append(f"{len(unmarked)} older {PREFIX}* director{'y' if len(unmarked) == 1 else 'ies'} "
                     "carry no ownership marker, so they are not touched; remove them by hand if they are yours.")
    return "\n".join(lines)
