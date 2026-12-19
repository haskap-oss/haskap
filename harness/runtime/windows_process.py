# harness/runtime/windows_process.py
# Purpose: What harness.runtime.run_control (and harness.install, harness.runtime.switchgate)
#   read of processes on Linux from /proc and on macOS from harness.runtime.macos_process, read
#   on Windows: this boot's id, every process with its parent and creation time, a process's
#   command line, the process listening on a loopback port, and a "pin": a handle to a process
#   checked to be the one meant (its creation time), through which it is ended, paused or
#   resumed, never a later process given its pid. Also the computer's memory, which Linux and
#   macOS give through os.sysconf.
# Used by: harness.runtime.run_control, harness.install, harness.runtime.switchgate,
#   harness.compute.resources, harness.voice.runtime, tests/native_runtime/test_windows_process.py.
#
# A process's identity here is its pid with its creation time (100 ns ticks since 1601, which no
# later process with the pid shares) and the boot id. Windows has no process groups or sessions
# as Linux has; each process is reported as the leader of its own (pgrp and session are its pid),
# so a run's tree is found by descent alone and nothing unrelated is ever taken for one of its
# members. A pin is a C runtime descriptor wrapping the process handle (os.close closes it), as
# run_control closes a Linux pidfd. Windows signals nothing but a process's end: SIGSTOP and
# SIGCONT suspend and resume it (NtSuspendProcess, NtResumeProcess); every other signal ends it
# (TerminateProcess, exit code 128 + the signal, as a shell reports a signalled process).
# Everything Windows-only is loaded on first use, so this module imports anywhere.

from __future__ import annotations

import contextlib
import ctypes
import os
import signal
import sys
import time

STOP = getattr(signal, "SIGSTOP", 19)
CONT = getattr(signal, "SIGCONT", 18)

_PROCESS_TERMINATE = 0x0001
_PROCESS_VM_READ = 0x0010
_PROCESS_SUSPEND_RESUME = 0x0800
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SYNCHRONIZE = 0x00100000
_TH32CS_SNAPPROCESS = 0x2
_TH32CS_SNAPTHREAD = 0x4
_WAIT_OBJECT_0, _WAIT_TIMEOUT = 0, 0x102
_INVALID_HANDLE = ctypes.c_void_p(-1).value
_ProcessCommandLineInformation = 60
_TCP_TABLE_OWNER_PID_LISTENER, _TCP_TABLE_OWNER_PID_ALL = 3, 5
_MIB_TCP_STATE_ESTAB = 5
_AF_INET, _AF_INET6 = 2, 23

_API = None


def _api():
    global _API
    if _API is not None:
        return _API
    if sys.platform != "win32":
        raise OSError("Windows processes are only on Windows")
    from ctypes import wintypes as w

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", w.DWORD), ("cntUsage", w.DWORD), ("th32ProcessID", w.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", w.DWORD),
                    ("cntThreads", w.DWORD), ("th32ParentProcessID", w.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", w.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    nt = ctypes.WinDLL("ntdll")
    ip = ctypes.WinDLL("iphlpapi")
    k32.CreateToolhelp32Snapshot.restype = w.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
    k32.Process32FirstW.argtypes = [w.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32NextW.argtypes = [w.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.OpenProcess.restype = w.HANDLE
    k32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    k32.CloseHandle.argtypes = [w.HANDLE]
    k32.GetProcessTimes.argtypes = [w.HANDLE] + [ctypes.POINTER(w.FILETIME)] * 4
    k32.WaitForSingleObject.restype = w.DWORD
    k32.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    k32.TerminateProcess.argtypes = [w.HANDLE, w.UINT]
    k32.GetProcessId.restype = w.DWORD
    k32.GetProcessId.argtypes = [w.HANDLE]
    nt.NtSuspendProcess.argtypes = [w.HANDLE]
    nt.NtResumeProcess.argtypes = [w.HANDLE]
    nt.NtQueryInformationProcess.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.ULONG,
                                             ctypes.POINTER(w.ULONG)]
    ip.GetExtendedTcpTable.argtypes = [ctypes.c_void_p, ctypes.POINTER(w.DWORD), w.BOOL, w.ULONG,
                                       ctypes.c_int, w.ULONG]
    ns = type("WinProcAPI", (), {})()
    ns.k32, ns.nt, ns.ip, ns.w, ns.Entry = k32, nt, ip, w, PROCESSENTRY32W
    _API = ns
    return ns


# Returns: This boot's id: Windows' own boot counter (PrefetchParameters BootId, raised by one at
#   every start), or "" when it cannot be read.
def boot_id() -> str:
    if sys.platform != "win32":
        return ""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SYSTEM\CurrentControlSet\Control\Session Manager"
                            r"\Memory Management\PrefetchParameters") as key:
            return f"win-{int(winreg.QueryValueEx(key, 'BootId')[0])}"
    except (OSError, ValueError):
        return ""


# Returns: This computer's physical memory in bytes (GlobalMemoryStatusEx), or 0 when it cannot
#   be read (or off Windows).
def memory_bytes() -> int:
    if sys.platform != "win32":
        return 0
    from ctypes import wintypes as w

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [("dwLength", w.DWORD), ("dwMemoryLoad", w.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    m = MEMORYSTATUSEX()
    m.dwLength = ctypes.sizeof(m)
    if not ctypes.WinDLL("kernel32").GlobalMemoryStatusEx(ctypes.byref(m)):
        return 0
    return int(m.ullTotalPhys)


# Returns: The ids of the threads of process ``pid`` ([] when it has ended).
def threads(pid: int) -> list[int]:
    api = _api()

    class THREADENTRY32(ctypes.Structure):
        _fields_ = [("dwSize", api.w.DWORD), ("cntUsage", api.w.DWORD),
                    ("th32ThreadID", api.w.DWORD), ("th32OwnerProcessID", api.w.DWORD),
                    ("tpBasePri", ctypes.c_long), ("tpDeltaPri", ctypes.c_long),
                    ("dwFlags", api.w.DWORD)]

    snap = api.k32.CreateToolhelp32Snapshot(_TH32CS_SNAPTHREAD, 0)
    if not snap or snap == _INVALID_HANDLE:
        return []
    out = []
    try:
        e = THREADENTRY32(dwSize=ctypes.sizeof(THREADENTRY32))
        ok = api.k32.Thread32First(api.w.HANDLE(snap), ctypes.byref(e))
        while ok:
            if e.th32OwnerProcessID == pid:
                out.append(int(e.th32ThreadID))
            ok = api.k32.Thread32Next(api.w.HANDLE(snap), ctypes.byref(e))
    finally:
        api.k32.CloseHandle(snap)
    return out


# Returns: {pid: parent pid} of every process running now.
def parents() -> dict[int, int]:
    api = _api()
    snap = api.k32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snap or snap == _INVALID_HANDLE:
        return {}
    out: dict[int, int] = {}
    try:
        e = api.Entry()
        e.dwSize = ctypes.sizeof(e)
        ok = api.k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            out[int(e.th32ProcessID)] = int(e.th32ParentProcessID)
            ok = api.k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        api.k32.CloseHandle(snap)
    return out


# Returns: The pids of every process running now.
def pids() -> list[int]:
    return sorted(parents())


def _open(pid: int, access: int) -> int:
    if int(pid) <= 0:
        return 0
    return _api().k32.OpenProcess(access, False, int(pid)) or 0


# Returns: (creation time as a decimal string, whether it has ended) of the process ``handle``
#   holds, or None when its times cannot be read.
def _created(handle: int) -> tuple[str, bool] | None:
    api = _api()
    t = [api.w.FILETIME() for _ in range(4)]
    if not api.k32.GetProcessTimes(handle, *(ctypes.byref(x) for x in t)):
        return None
    ended = api.k32.WaitForSingleObject(handle, 0) == _WAIT_OBJECT_0
    return str((t[0].dwHighDateTime << 32) | t[0].dwLowDateTime), ended


# Returns: run_control.proc_stat's dict for ``pid`` ({"state", "ppid", "pgrp", "session",
#   "start"}: state "R", or "Z" for one that has ended while a handle keeps it; pgrp and session
#   its own pid), or None when there is no such process or it cannot be opened. ``table``: a
#   parents() snapshot to read the parent from (one is taken otherwise).
def stat(pid: int, table: dict[int, int] | None = None) -> dict | None:
    h = _open(pid, _PROCESS_QUERY_LIMITED_INFORMATION | _SYNCHRONIZE)
    if not h:
        return None
    try:
        got = _created(h)
    finally:
        _api().k32.CloseHandle(h)
    if got is None:
        return None
    start, ended = got
    ppid = (table if table is not None else parents()).get(int(pid), 0)
    return {"state": "Z" if ended else "R", "ppid": ppid, "pgrp": int(pid),
            "session": int(pid), "start": start}


# Returns: {"pid", "start", "state"} of the process the handle ``handle`` holds (a Popen's own,
#   which names that process and no later one given its pid), or None when it cannot be read.
def handle_stat(handle: int) -> dict | None:
    got = _created(handle)
    pid = _api().k32.GetProcessId(handle)
    if got is None or not pid:
        return None
    return {"pid": int(pid), "start": got[0], "state": "Z" if got[1] else "R"}


# Returns: stat() of every process, by pid, from one snapshot.
def table() -> dict[int, dict]:
    snap = parents()
    out = {}
    for pid in snap:
        st = stat(pid, snap)
        if st is not None:
            out[pid] = st
    return out


# Returns: A pin for the process ``pid`` that is the one started at ``start`` in boot ``boot``
#   (a C runtime descriptor holding its handle; the caller closes it with os.close), or None when
#   the boot differs, it cannot be opened, it has another creation time, or it has ended (unless
#   ``zombie``: one that ended while something holds it).
def pin(pid: int, start: str, boot: str, *, zombie: bool = False) -> int | None:
    if not boot or boot != boot_id():
        return None
    h = _open(pid, _PROCESS_QUERY_LIMITED_INFORMATION | _SYNCHRONIZE | _PROCESS_TERMINATE
              | _PROCESS_SUSPEND_RESUME)
    if not h:
        return None
    got = _created(h)
    if got is None or got[0] != str(start) or (got[1] and not zombie):
        _api().k32.CloseHandle(h)
        return None
    # The C runtime gives no descriptor for a process handle: the descriptor is one of the null
    # device's, and the handle is kept beside it (as macos_process keeps its kqueue's process).
    fd = os.open(os.devnull, os.O_RDONLY)
    with _lock:
        _release_closed()
        old = _pins.pop(fd, None)
        if old is not None:
            _api().k32.CloseHandle(old)
        _pins[fd] = h
    return fd


# Pins by descriptor: the process handle each holds.
_pins: dict[int, int] = {}
_lock = __import__("threading").Lock()


# Closes the handles of pins whose descriptor the caller has closed (run_control closes a pin
# with os.close, as a pidfd). A descriptor number opened again since is found when it is pinned
# again (pin closes the handle it held).
def _release_closed() -> None:
    for fd in list(_pins):
        try:
            os.fstat(fd)
        except OSError:
            _api().k32.CloseHandle(_pins.pop(fd))


def _handle(fd: int) -> int:
    with _lock:
        h = _pins.get(fd)
    if h is None:
        raise ProcessLookupError("no process is pinned by this descriptor")
    return h


# Returns: Whether the process pinned by ``fd`` has ended, waiting up to ``wait`` seconds.
def ended(fd: int, wait: float = 0) -> bool:
    ms = max(0, int(wait * 1000))
    try:
        h = _handle(fd)
    except ProcessLookupError:
        return True
    return _api().k32.WaitForSingleObject(h, ms) != _WAIT_TIMEOUT


# Returns: The pids descending from ``pid`` (started at ``start``) now: each process whose parent
#   is ``pid`` or one of these and that was created no earlier than its parent (an older process
#   names a parent whose pid was reused since).
def descendants(pid: int, start: str) -> list[int]:
    return list(_descent(pid, start))


# Returns: descendants' pids, each with its creation time as seen (in the order found).
def _descent(pid: int, start: str) -> dict[int, int]:
    snap = parents()
    born: dict[int, int] = {int(pid): int(start)}
    kids: dict[int, list[int]] = {}
    for p, pp in snap.items():
        kids.setdefault(pp, []).append(p)
    out: dict[int, int] = {}
    todo = [int(pid)]
    while todo:
        parent = todo.pop()
        for c in kids.get(parent, []):
            if c in born or c == parent:
                continue
            st = stat(c, snap)
            if st is None or int(st["start"]) < born[parent]:
                continue
            born[c] = int(st["start"])
            out[c] = born[c]
            todo.append(c)
    return out


# Ends the process ``handle`` holds and every process descending from it, including those they
#   start while this runs. Returns: the pids it ended (the root's first).
# Windows does not re-parent a process whose parent ends, so a tree ended process by process
# loses track of children started meanwhile. So nothing is ended until the whole tree is held:
# each process found is suspended, and the tree scanned again, until a scan finds none not held
# (a suspended process starts nothing, and while none has ended every one is found through its
# parent); then each is ended. A job cannot gather the tree instead: Windows refuses to move a
# process already in a job of its own (a virtual environment's python.exe puts the interpreter
# in one) into a job beside others that are not. The scans stop after ``gather`` seconds at the
# latest, for a tree whose processes cannot be suspended. ``code``: the status each ends with.
def end_tree(handle: int, wait: float = 5.0, gather: float = 10.0,
             code: int = 128 + 9) -> list[int]:
    root = handle_stat(handle)
    if root is None or root["state"] == "Z":
        return []
    k32 = _api().k32
    access = _PROCESS_TERMINATE | _PROCESS_SUSPEND_RESUME | _PROCESS_QUERY_LIMITED_INFORMATION         | _SYNCHRONIZE
    held: dict[int, int] = {root["pid"]: int(handle)}     # pid -> a handle checked to be it
    try:
        with contextlib.suppress(OSError):
            _apply(int(handle), STOP)
        until = time.monotonic() + gather
        while time.monotonic() < until:
            fresh = 0
            for pid, start in _descent(root["pid"], root["start"]).items():
                if pid in held:
                    continue
                h = _open(pid, access)
                got = _created(h) if h else None
                if got is None or int(got[0]) != start:     # ended, or its pid is another's now
                    if h:
                        k32.CloseHandle(h)
                    continue
                held[pid] = h
                fresh += 1
                with contextlib.suppress(OSError):
                    _apply(h, STOP)
            if not fresh:
                break
        for h in reversed(list(held.values())):
            with contextlib.suppress(OSError):
                _apply(h, 9, code)
        deadline = time.monotonic() + wait
        for h in held.values():
            k32.WaitForSingleObject(h, int(max(0.0, deadline - time.monotonic()) * 1000))
        return list(held)
    finally:
        for pid, h in held.items():
            if pid != root["pid"]:
                k32.CloseHandle(h)


# Applies ``sig`` to the process ``handle`` holds: suspended (STOP), resumed (CONT), or ended
#   (with the status ``code``, else 128 and the signal, as a POSIX shell reports one).
# Errors: ProcessLookupError when it has ended; OSError when Windows refuses.
def _apply(handle: int, sig: int, code: int | None = None) -> None:
    api = _api()
    if api.k32.WaitForSingleObject(handle, 0) == _WAIT_OBJECT_0:
        raise ProcessLookupError("the process has ended")
    if sig == STOP:
        status = api.nt.NtSuspendProcess(handle)
    elif sig == CONT:
        status = api.nt.NtResumeProcess(handle)
    else:
        if not api.k32.TerminateProcess(handle, 128 + int(sig) if code is None else code):
            err = ctypes.get_last_error()
            # Windows refuses to end a process that is already ending (access denied): it
            # has ended once it is signalled.
            if api.k32.WaitForSingleObject(handle, 1000) == _WAIT_OBJECT_0:
                raise ProcessLookupError("the process has ended")
            raise ctypes.WinError(err)
        return
    if status < 0:
        raise OSError(f"Windows refused to {'suspend' if sig == STOP else 'resume'} the "
                      f"process (status {status & 0xFFFFFFFF:#x})")


# Applies ``sig`` (STOP, CONT, or any other: end) to the process pinned by ``fd`` and, with
#   ``group`` or for STOP and CONT, first to every process descending from it (Windows has no
#   process group: its descendants stand for it). Returns: True when it was applied.
# Errors: ProcessLookupError when the pinned process has ended (and, with group, nothing
#   descending from it is left).
def signal_pin(fd: int, sig: int, *, group: bool = False) -> bool:
    handle = _handle(fd)
    did = False
    # A pause or resume reaches what it started too: on Windows a program is often a launcher
    # waiting on the process that does the work (a virtual environment's python.exe is one).
    if group or sig in (STOP, CONT):
        got = _created(handle)
        pid = _api().k32.GetProcessId(handle)
        if got is not None and pid:
            for child in reversed(descendants(int(pid), got[0])):
                h = _open(child, _PROCESS_TERMINATE | _PROCESS_SUSPEND_RESUME | _SYNCHRONIZE)
                if h:
                    try:
                        _apply(h, sig)
                        did = True
                    except OSError:
                        pass
                    finally:
                        _api().k32.CloseHandle(h)
    try:
        _apply(handle, sig)
        return True
    except ProcessLookupError:
        if did:
            return True
        raise


# Applies ``sig`` to the process ``pid`` only while it is the one started at ``start``.
# Returns: True when it was applied; False when it is not that process or has ended.
def send(pid: int, start: str, sig: int) -> bool:
    fd = pin(pid, start, boot_id())
    if fd is None:
        return False
    try:
        return signal_pin(fd, sig)
    except ProcessLookupError:
        return False
    finally:
        os.close(fd)


# Returns: The command line process ``pid`` was started with (as Windows keeps it, one string),
#   or "" when it cannot be read (another user's process, one that ended).
def cmdline(pid: int) -> str:
    api = _api()
    h = _open(pid, _PROCESS_QUERY_LIMITED_INFORMATION)
    if not h:
        return ""
    try:
        size = api.w.ULONG(0)
        api.nt.NtQueryInformationProcess(h, _ProcessCommandLineInformation, None, 0,
                                         ctypes.byref(size))
        if not size.value:
            return ""
        buf = ctypes.create_string_buffer(size.value)
        if api.nt.NtQueryInformationProcess(h, _ProcessCommandLineInformation, buf, size,
                                            ctypes.byref(size)) < 0:
            return ""

        # A UNICODE_STRING: its length in bytes, then a pointer to its characters (in buf).
        class _US(ctypes.Structure):
            _fields_ = [("Length", ctypes.c_ushort), ("MaximumLength", ctypes.c_ushort),
                        ("Buffer", ctypes.c_void_p)]

        us = _US.from_buffer(buf)
        return ctypes.wstring_at(us.Buffer, us.Length // 2) if us.Buffer else ""
    finally:
        api.k32.CloseHandle(h)


# Returns: This PC's TCP sockets as Windows lists them with their owners (GetExtendedTcpTable:
#   ``listening`` only those listening, else every one), each {"local": (address, port),
#   "remote": (address, port), "state", "pid"}; none when the table cannot be read.
def tcp_rows(*, listening: bool = False) -> list[dict]:
    import ipaddress

    api, out = _api(), []
    kind = _TCP_TABLE_OWNER_PID_LISTENER if listening else _TCP_TABLE_OWNER_PID_ALL
    for family in (_AF_INET, _AF_INET6):
        size = api.w.DWORD(0)
        api.ip.GetExtendedTcpTable(None, ctypes.byref(size), False, family, kind, 0)
        if not size.value:
            continue
        buf = ctypes.create_string_buffer(size.value + 4096)     # room for sockets made since
        size = api.w.DWORD(len(buf))
        if api.ip.GetExtendedTcpTable(buf, ctypes.byref(size), False, family, kind, 0) != 0:
            continue
        raw = buf.raw

        def word(at: int, raw: bytes = raw) -> int:
            return int.from_bytes(raw[at:at + 4], "little")

        def port(at: int, raw: bytes = raw) -> int:     # network order in the low 16 bits
            return int.from_bytes(raw[at:at + 2], "big")

        count = word(0)
        for i in range(count):
            # MIB_TCPROW_OWNER_PID: state, local addr, local port, remote addr, remote port,
            # pid (6 DWORDs). MIB_TCP6ROW_OWNER_PID: local addr (16), scope, port, remote addr
            # (16), scope, port, state, pid.
            if family == _AF_INET:
                at = 4 + i * 24
                out.append({"state": word(at),
                            "local": (ipaddress.IPv4Address(raw[at + 4:at + 8]), port(at + 8)),
                            "remote": (ipaddress.IPv4Address(raw[at + 12:at + 16]), port(at + 16)),
                            "pid": word(at + 20)})
            else:
                at = 4 + i * 56
                out.append({"state": word(at + 48),
                            "local": (ipaddress.IPv6Address(raw[at:at + 16]), port(at + 20)),
                            "remote": (ipaddress.IPv6Address(raw[at + 24:at + 40]), port(at + 44)),
                            "pid": word(at + 52)})
    return out


# Returns: Process ``pid``'s arguments, its command line split as Windows' programs split it
#   (CommandLineToArgvW); [] when it cannot be read.
def argv(pid: int) -> list[str]:
    return split(cmdline(pid))


# Returns: Command line ``line`` split as Windows' programs split theirs (CommandLineToArgvW,
#   which reads back what subprocess.list2cmdline writes); [] for an empty line or off Windows.
def split(line: str) -> list[str]:
    if not line or sys.platform != "win32":
        return []
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    shell.CommandLineToArgvW.restype = ctypes.POINTER(ctypes.c_wchar_p)
    shell.CommandLineToArgvW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int)]
    n = ctypes.c_int(0)
    got = shell.CommandLineToArgvW(line, ctypes.byref(n))
    if not got:
        return []
    try:
        return [got[i] for i in range(n.value)]
    finally:
        ctypes.WinDLL("kernel32").LocalFree(got)


# Returns: The pid of the process listening on TCP ``port`` of this PC's loopback (127.0.0.1,
#   ::1 or any address), or None when nothing listens there or the table cannot be read.
def listener(port: int) -> int | None:
    for row in tcp_rows(listening=True):
        if row["local"][1] == int(port):
            return int(row["pid"])
    return None


# Returns: The loopback ports (127.0.0.1 or ::1) that a process of ``pids`` listens on, sorted.
def listening_ports(pids: set[int]) -> list[int]:
    return sorted({r["local"][1] for r in tcp_rows(listening=True)
                   if r["pid"] in pids and r["local"][0].is_loopback})


# Returns: "" when the server side of our loopback connection ``sock`` is held by a process of
#   ``pids()`` (read again on each try), waiting up to ``wait`` seconds for it to be accepted;
#   else "other" (another process holds it) or "not_found" (no holder found), as
#   harness.runtime.macos_sockets.owner_problem.
def owner_problem(sock, pids, *, wait: float = 2.0) -> str:
    server, mine = sock.getpeername()[1], sock.getsockname()[1]
    deadline = time.monotonic() + wait
    while True:
        held = [r["pid"] for r in tcp_rows() if r["state"] == _MIB_TCP_STATE_ESTAB
                and r["local"][1] == server and r["remote"][1] == mine]
        if held and set(held) <= pids():
            return ""
        if time.monotonic() >= deadline:
            return "other" if held else "not_found"
        time.sleep(0.01)


# Waits up to ``timeout`` seconds for nothing to listen on ``port``.
# Returns: Whether the port is free.
def wait_port_free(port: int, timeout: float) -> bool:
    end = time.monotonic() + timeout
    while listener(port) is not None:
        if time.monotonic() >= end:
            return False
        time.sleep(0.1)
    return True
