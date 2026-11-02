# harness/runtime/macos_process.py
# Purpose: Darwin process identity and exit observation (kqueue), with group signals only to a verified live leader.
# Used by: harness.agents.confined_terminal, harness.runtime.run_control, harness.runtime.switchgate, harness.ui.server.

"""Darwin process identity and exit observation; no /proc or Linux syscalls.

A kqueue observes the lifetime of the registered process. Start times are checked
before and after registration and before signalling. Unlike Linux pidfds Darwin
has no atomic identity-bound kill API; group signals are restricted to a live
verified leader. Sandboxed descendants cannot change groups or sessions.
This module is stdlib-only so isolated supervision scripts can load it by path.
"""

from __future__ import annotations

import ctypes
import os
import select
import struct
import threading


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
