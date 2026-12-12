# harness/runtime/macos_process.py
# Purpose: Darwin process identity and exit observation (kqueue), with group signals only to a verified live leader.
# Used by: harness.entries.broker, harness.entries.signin_hold, harness.runtime.macos_jail,
#   harness.runtime.macos_seatbelt, harness.runtime.macos_sockets, harness.runtime.memory_limit and
#   5 other modules.

"""Darwin process identity and exit observation; no /proc or Linux syscalls.

A kqueue observes the lifetime of the registered process. Start times are checked
before and after registration and before signalling. Unlike Linux pidfds Darwin
has no atomic identity-bound kill API; group signals are restricted to a live
verified leader. Sandboxed descendants cannot call setsid or setpgid, but
posix_spawn's SETSID and SETPGROUP flags still move a child out of the group,
so a group or a parent-pid walk does not find every process of a launch: each
launch's policy carries a mark of its own instead (``jail_members``, ``sweep``).
This module is stdlib-only so isolated supervision scripts can load it by path.
"""

from __future__ import annotations

import ctypes
import os
import re
import select
import struct
import threading
import time


class BSDInfo(ctypes.Structure):
    _fields_ = (
        [
            (name, ctypes.c_uint32)
            for name in (
                "flags",
                "status",
                "xstatus",
                "pid",
                "ppid",
                "uid",
                "gid",
                "ruid",
                "rgid",
                "svuid",
                "svgid",
                "reserved",
            )
        ]
        + [("comm", ctypes.c_char * 16), ("name", ctypes.c_char * 32)]
        + [
            (name, ctypes.c_uint32)
            for name in ("nfiles", "pgid", "jobc", "tdev", "tpgid")
        ]
        + [
            ("nice", ctypes.c_int32),
            ("seconds", ctypes.c_uint64),
            ("microseconds", ctypes.c_uint64),
        ]
    )


_lib = None
_pins: dict[int, dict] = {}
_lock = threading.RLock()


def library():
    global _lib
    if _lib is None:
        _lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        _lib.proc_pidinfo.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint64,
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        _lib.proc_listpids.argtypes = [
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_int,
        ]
    return _lib


def boot_id() -> str:
    buf = (ctypes.c_long * 2)()
    size = ctypes.c_size_t(ctypes.sizeof(buf))
    if library().sysctlbyname(
        b"kern.boottime", ctypes.byref(buf), ctypes.byref(size), None, 0
    ):
        return ""
    return f"darwin-{buf[0]}-{buf[1]}"


def stat(pid: int) -> dict | None:
    info = BSDInfo()
    if pid <= 0 or library().proc_pidinfo(
        int(pid), 3, 0, ctypes.byref(info), ctypes.sizeof(info)
    ) != ctypes.sizeof(info):
        return None
    try:
        session = os.getsid(pid)
    except OSError:
        session = 0
    return {
        "state": {5: "Z", 4: "T"}.get(info.status, "S"),
        "ppid": info.ppid,
        "pgrp": info.pgid,
        "session": session,
        "start": str(info.seconds * 1000000 + info.microseconds),
        "uid": info.uid,
    }


def pids() -> list[int]:
    lib = library()
    needed = lib.proc_listpids(1, 0, None, 0)
    if needed <= 0:
        return []
    buf = (ctypes.c_int * (needed // 4 + 512))()
    count = lib.proc_listpids(1, 0, buf, ctypes.sizeof(buf))
    return [int(pid) for pid in buf[: max(0, count) // 4] if pid > 0]


def table() -> dict[int, dict]:
    return {pid: row for pid in pids() if (row := stat(pid)) is not None}


def args_environment(pid: int) -> tuple[list[bytes], list[bytes]]:
    # KERN_PROCARGS2 is read internally for the run token only. Never log its
    # contents: an unrelated process may hold credentials in its environment.
    mib = (ctypes.c_int * 3)(1, 49, int(pid))
    buf = ctypes.create_string_buffer(1024 * 1024)
    size = ctypes.c_size_t(len(buf))
    if library().sysctl(mib, 3, buf, ctypes.byref(size), None, 0) != 0:
        return [], []
    raw = buf.raw[: size.value]
    if len(raw) < 4:
        return [], []
    argc = struct.unpack_from("i", raw)[0]
    if not 0 <= argc <= 65536:
        return [], []
    end = raw.find(b"\0", 4)
    if end < 0:
        return [], []
    pos = end + 1
    while pos < len(raw) and raw[pos] == 0:
        pos += 1
    fields = raw[pos:].split(b"\0")
    return fields[:argc], [field for field in fields[argc:] if field]


def carries(pid: int, token: str, name: str = "HASKAP_RUN_TOKEN") -> bool:
    return bool(token) and (name + "=" + token).encode() in args_environment(pid)[1]


def pin(
    pid: int, start: str, boot: str, token: str = "", *, zombie=False
) -> int | None:
    if boot != boot_id():
        return None
    before = stat(pid)
    if (
        not before
        or before["start"] != start
        or (before["state"] == "Z" and not zombie)
    ):
        return None
    queue = select.kqueue()
    try:
        queue.control(
            [
                select.kevent(
                    pid,
                    filter=select.KQ_FILTER_PROC,
                    flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                    fflags=select.KQ_NOTE_EXIT,
                )
            ],
            0,
            0,
        )
        after = stat(pid)
        if not after or after["start"] != start or (token and not carries(pid, token)):
            return None
        fd = os.dup(queue.fileno())
        with _lock:
            _pins[fd] = {
                "pid": pid,
                "start": start,
                "boot": boot,
                "ended": after["state"] == "Z",
            }
        return fd
    except OSError:
        return None
    finally:
        queue.close()


def ended(fd: int, wait: float = 0) -> bool:
    with _lock:
        row = _pins.get(fd)
        if not row:
            return True
        if row["ended"]:
            return True
        queue = select.kqueue.fromfd(os.dup(fd))
        try:
            events = queue.control(None, 1, max(0, wait))
        finally:
            queue.close()
        current = stat(row["pid"])
        row["ended"] = (
            bool(events)
            or not current
            or current["start"] != row["start"]
            or current["state"] == "Z"
        )
        return row["ended"]


def signal_pin(fd: int, sig: int, *, group=False) -> bool:
    with _lock:
        row = _pins.get(fd)
        if not row or ended(fd) or row["boot"] != boot_id():
            return False
        current = stat(row["pid"])
        if not current or current["start"] != row["start"]:
            return False
        if group and current["pgrp"] != row["pid"]:
            return False
        try:
            (os.killpg if group else os.kill)(row["pid"], sig)
            return True
        except (ProcessLookupError, PermissionError):
            return False


def send(pid: int, start: str, sig: int) -> bool:
    fd = pin(pid, start, boot_id())
    if fd is None:
        return False
    try:
        return signal_pin(fd, sig)
    finally:
        os.close(fd)


# A launch's Seatbelt mark (harness.runtime.macos_seatbelt.mark_rules): its policy denies
# reading MARK_PROBE, as every policy built here does, and allows reading one path no other
# policy names, ``mark_path(mark)``. Both are real empty files of this user's
# (macos_seatbelt.MARK_DIR): sandbox_check answers "denied" for a path that does not exist. A policy cannot be dropped or changed
# by the process it confines and is inherited by everything it starts, whatever group or
# session that moves to, so the mark finds every process of the launch, from outside.
# The same paths as macos_seatbelt.MARK_PREFIX and MARK_PROBE, worked out here: this module
# is also loaded by file path, with no package to import (macos_seatbelt.supervise, run as a
# script).
# The home as macos_seatbelt._mark_dir finds it (inside a jail, where getpwuid raises KeyError,
# $HOME, else "/var/empty").
def _mark_dir() -> str:
    try:
        import pwd  # not on Windows, where this module is only imported

        home = pwd.getpwuid(os.getuid()).pw_dir
    except (ImportError, KeyError):
        home = os.environ.get("HOME") or ""
        if not os.path.isabs(home):
            home = "/var/empty"
    return os.path.realpath(os.path.join(home, "Library", "Caches", "org.haskap.jail-marks"))


MARK_PREFIX = _mark_dir() + "/jail-"
MARK_PROBE = MARK_PREFIX + "probe"
MARK_OPERATION = "file-read-data"
_MARK = re.compile(r"[0-9a-f]{32}")
# sandbox.h: SANDBOX_FILTER_PATH; the library's own SANDBOX_CHECK_NO_REPORT (so a check
# writes nothing to the log) is read from it when it is there.
SANDBOX_FILTER_PATH = 1
_check = None


# Returns: The path only the policy marked ``mark`` (32 lowercase hex) allows reading.
# Errors: ValueError for anything else, so no policy is ever marked with a guessable name.
def mark_path(mark: str) -> str:
    if not isinstance(mark, str) or not _MARK.fullmatch(mark):
        raise ValueError("a launch's mark is 32 lowercase hex digits")
    return MARK_PREFIX + mark


def _sandbox_check():
    global _check
    if _check is None:
        lib = library()
        fn = lib.sandbox_check
        # Variadic: arm64 needs the fixed arguments declared before ctypes can place the
        # path in its vararg slot.
        fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
        fn.restype = ctypes.c_int
        flags = SANDBOX_FILTER_PATH
        try:
            flags |= ctypes.c_int.in_dll(lib, "SANDBOX_CHECK_NO_REPORT").value
        except (ValueError, OSError):
            pass
        _check = (fn, flags)
    return _check


# Returns: sandbox_check's answer for process ``pid`` reading ``path`` (MARK_OPERATION): 0
#   allowed, 1 denied, -1 when it cannot be asked (no such process).
def path_check(pid: int, path: str) -> int:
    fn, flags = _sandbox_check()
    return int(fn(ctypes.c_int(int(pid)), MARK_OPERATION.encode(), ctypes.c_int(flags),
                  ctypes.c_char_p(os.fsencode(path))))


# Returns: Whether process ``pid`` runs under the policy marked ``mark``: it is sandboxed by a
#   policy of Haskap's (MARK_PROBE denied) that allows ``mark_path(mark)``. An unconfined
#   process is allowed both, any other policy denies both, and a process that cannot be asked
#   is not counted.
def in_jail(pid: int, mark: str) -> bool:
    own = mark_path(mark)
    return path_check(pid, MARK_PROBE) == 1 and path_check(pid, own) == 0


# Returns: pid to its row (``stat``) for every live process of this user under the policy
#   marked ``mark`` (``in_jail``); never this process. ``rows`` is the table to read (``table``
#   when not given).
def jail_members(mark: str, rows: dict[int, dict] | None = None) -> dict[int, dict]:
    mark_path(mark)
    rows = table() if rows is None else rows
    uid, me = os.getuid(), os.getpid()
    out = {}
    for pid, row in rows.items():
        if pid == me or pid <= 1 or row.get("state") == "Z" or row.get("uid") != uid:
            continue
        if in_jail(pid, mark):
            out[pid] = row
    return out


# Sends ``sig`` to ``pid`` only while it is the process read (its start time, held by a kqueue
#   registration as ``pin`` does) and still under the policy marked ``mark``: a pid reused in
#   between is never signalled. Returns: whether it was sent.
def signal_member(pid: int, start: str, mark: str, sig: int) -> bool:
    fd = pin(pid, start, boot_id())
    if fd is None:
        return False
    try:
        if not in_jail(pid, mark):
            return False
        return signal_pin(fd, sig)
    finally:
        with _lock:
            _pins.pop(fd, None)
        os.close(fd)


# Sends ``sig`` to every process under the policy marked ``mark`` (``jail_members``).
# Returns: the pids it was sent to.
def signal_members(mark: str, sig: int) -> list[int]:
    return [pid for pid, row in jail_members(mark).items()
            if signal_member(pid, row["start"], mark, sig)]


# Kills every process under the policy marked ``mark`` and reads again, until none is left or
#   ``rounds`` readings have passed (a process that started another between a reading and its
#   kill is found by the next). Returns: the pids still there after the last round, [] when the
#   launch has none left.
def sweep(mark: str, *, rounds: int = 100, pause: float = 0.02) -> list[int]:
    import signal

    left: dict[int, dict] = {}
    for _ in range(max(1, rounds)):
        left = jail_members(mark)
        if not left:
            # Nothing it marked is left: its mark's file goes too (never the probe).
            try:
                os.unlink(mark_path(mark))
            except OSError:
                pass
            return []
        for pid, row in left.items():
            signal_member(pid, row["start"], mark, signal.SIGKILL)
        time.sleep(pause)
    return sorted(jail_members(mark))
