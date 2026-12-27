# adapters/_shared/injail/limit_watch.py
# Purpose: Ends an orchestrator's agents when the run has made more model requests than it may,
#   as Haskap counts them outside the jail (harness.entries.meter_service, which every Claude
#   Code session of it reports to): its program watches the count, so it stops its agents, keeps
#   what they made and says why, before Haskap stops the whole jail (LaunchPlan.meter_grace_s).
#   Watching changes nothing in the count, and Haskap's own stop does not depend on it.
#   On Windows, which has no process groups, signals or /proc, a process is ended with all it
#   started (its descendants among the processes of this jail's job), at once: Windows asks a
#   program to end only through a console it shares, which an agent's need not.
# Used by: adapters/bernstein_adapter/shim, adapters/ralph_orchestrator_adapter/shim. Standard
#   library only.

import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import time

# Haskap's sockets through socket.AF_UNIX, or Winsock's on Windows (unix_client.py).
try:
    from . import unix_client
except ImportError:
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))     # python -I leaves it out
    import unix_client

EVERY = 0.25
WINDOWS = sys.platform == "win32"


# Returns: The meter's answer to a read ({} when it cannot be reached).
def total(sock: str) -> dict:
    try:
        with unix_client.connect(sock, 10) as s:
            s.sendall(b'{"op": "total"}\n')
            data = b""
            while b"\n" not in data:
                chunk = s.recv(1 << 16)
                if not chunk:
                    break
                data += chunk
        got = json.loads(data or b"{}")
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


# Watches the count at ``sock`` ("" for no limit: never hit) and calls ``stop()`` once it is
# over the run's limit. ``hit`` says it was; ``why`` in words.
class Watch:

    def __init__(self, sock: str, stop) -> None:
        self.sock, self.stop = sock, stop
        self.hit = threading.Event()
        self.why = ""
        self._ended = threading.Event()
        if sock:
            threading.Thread(target=self._run, daemon=True, name="limit-watch").start()

    def _run(self) -> None:
        while not self._ended.wait(EVERY):
            got = total(self.sock)
            if not got.get("over"):
                continue
            self.why = (f"stopped: its agents made more than the {got.get('bound')} model "
                        "requests this run allows (counted by Haskap)")
            self.hit.set()
            # Until it is closed: one that was just being started is ended too.
            while not self._ended.is_set():
                with contextlib.suppress(Exception):
                    self.stop()
                self._ended.wait(EVERY)
            return

    def close(self) -> None:
        self._ended.set()


# Sends ``sig`` to process ``pid`` and its group (when the group is not this program's own).
def _send(pid: int, sig: int) -> None:
    if WINDOWS:
        _windows_end([pid])
        return
    with contextlib.suppress(ProcessLookupError, PermissionError):
        group = os.getpgid(pid)
        if group != os.getpgid(0):
            os.killpg(group, sig)
        else:
            os.kill(pid, sig)


# Returns: Whether ``pid`` still runs (one that ended and waits to be reaped does not).
def _runs(pid: int) -> bool:
    if WINDOWS:
        return _windows_runs(pid)
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return False


# Ends every process of ``pids`` and its group at once: all asked, then, when ``grace`` seconds
# have passed, killed. A group outlives its first process: it is killed whatever that one did.
def end(*pids: int, grace: float = 3.0) -> None:
    if WINDOWS:
        _windows_end(pids)
        return
    groups = []
    for pid in pids:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            groups.append(os.getpgid(pid))
        _send(pid, signal.SIGTERM)
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline and any(_runs(p) for p in pids):
        time.sleep(0.05)
    for pid in pids:
        _send(pid, signal.SIGKILL)
    for group in set(groups) - {os.getpgid(0)}:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(group, signal.SIGKILL)


# Returns: The processes of this jail that run ``program`` (an agent's own binary), however they
#   were started: an agent still being started, a retry or a resumed session too.
def running(program: str) -> list:
    want = os.path.realpath(program)
    if WINDOWS:
        want = os.path.normcase(want)
        return [p for p in _windows_jailed() if p != os.getpid()
                and os.path.normcase(_windows_image(p)) == want and _windows_runs(p)]
    out = []
    for d in os.listdir("/proc"):
        if d.isdigit() and int(d) != os.getpid():
            with contextlib.suppress(OSError):
                if os.path.realpath(f"/proc/{d}/exe") == want and _runs(int(d)):
                    out.append(int(d))
    return out


# Returns: The status of ``proc`` once it ends. Raises subprocess.TimeoutExpired after ``timeout``
#   seconds, a jump of the clock between two looks (the jail stood still) counted as one second.
def _wait(proc: subprocess.Popen, timeout: float) -> int:
    left, last = timeout, time.monotonic()
    while True:
        try:
            return proc.wait(timeout=max(0.0, min(1.0, left)))
        except subprocess.TimeoutExpired:
            now = time.monotonic()
            left -= now - last if now - last < 5 else 1.0
            last = now
            if left <= 0:
                raise


# Runs ``argv`` as subprocess.run does (``kw`` its Popen arguments), ended at ``timeout`` seconds
# or when ``sock``'s count is over the run's limit. Time the whole jail is held (a pause, a
# question the person is asked) is not counted.
# Returns: (its exit status, "timeout" or "limit", why it was stopped at the limit or "").
def run(argv: list, sock: str, timeout: float, **kw) -> tuple:
    proc = subprocess.Popen(argv, start_new_session=True, **kw)
    ended = threading.Event()

    def stop() -> None:
        # (One that had just ended by itself was not stopped.)
        if proc.poll() is None:
            ended.set()
            end(proc.pid)

    watch = Watch(sock, stop)
    try:
        code = _wait(proc, timeout)
    except subprocess.TimeoutExpired:
        end(proc.pid)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=5)
        code = "timeout"
    finally:
        watch.close()
    return ("limit", watch.why) if ended.is_set() else (code, "")


# Windows: kernel32, with the calls used here typed.
def _kernel():
    import ctypes
    from ctypes import wintypes as w

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = w.HANDLE
    k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    k.CloseHandle.argtypes = [w.HANDLE]
    k.TerminateProcess.argtypes = [w.HANDLE, ctypes.c_uint]
    k.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    k.WaitForSingleObject.restype = w.DWORD
    k.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR,
                                             ctypes.POINTER(w.DWORD)]
    k.QueryInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD,
                                            ctypes.POINTER(w.DWORD)]
    k.CreateToolhelp32Snapshot.restype = w.HANDLE
    return k


_SYNCHRONIZE, _QUERY_LIMITED, _TERMINATE = 0x00100000, 0x1000, 0x0001


# Returns: Whether process ``pid`` still runs (Windows).
def _windows_runs(pid: int) -> bool:
    k = _kernel()
    h = k.OpenProcess(_SYNCHRONIZE | _QUERY_LIMITED, False, pid)
    if not h:
        return False
    try:
        return k.WaitForSingleObject(h, 0) == 0x102       # WAIT_TIMEOUT: not signalled yet
    finally:
        k.CloseHandle(h)


# Returns: The program file process ``pid`` runs ("" when it cannot be asked) (Windows).
def _windows_image(pid: int) -> str:
    import ctypes
    from ctypes import wintypes as w

    k = _kernel()
    h = k.OpenProcess(_QUERY_LIMITED, False, pid)
    if not h:
        return ""
    try:
        size = w.DWORD(32768)
        buf = ctypes.create_unicode_buffer(size.value)
        return buf.value if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)) else ""
    finally:
        k.CloseHandle(h)


# Returns: The ids of the processes of this process's job (the jail's) (Windows); outside a job,
#   every process's (_parents).
def _job() -> list:
    import ctypes

    k = _kernel()
    room = 8192
    step = ctypes.sizeof(ctypes.c_size_t)
    # JOBOBJECT_BASIC_PROCESS_ID_LIST: two counts, then each id (a ULONG_PTR).
    buf = ctypes.create_string_buffer(8 + room * step)
    if not k.QueryInformationJobObject(None, 3, buf, len(buf), None):
        return list(_parents())
    listed = int.from_bytes(buf.raw[4:8], "little")
    return [int.from_bytes(buf.raw[8 + i * step:8 + (i + 1) * step], "little")
            for i in range(min(listed, room))]


# Returns: The ids of this jail's processes this process can reach (Windows): those of its job,
#   and every process it started and those started, from one snapshot (_parents). A venv's
#   python.exe (a launcher, as Bernstein's is) runs the interpreter in a job of its own that what
#   the interpreter starts silently leaves, so that job holds this process alone, and what it
#   starts is in the jail's job above it.
def _windows_jailed() -> set:
    found = set(_job())
    parents = _parents()
    children: dict = {}
    for pid, parent in parents.items():
        children.setdefault(parent, []).append(pid)
    seen, todo = {os.getpid()}, [os.getpid()]
    while todo:
        for child in children.get(todo.pop(), ()):
            if child not in seen:
                seen.add(child)
                found.add(child)
                todo.append(child)
    return found


# Returns: {pid: its parent's pid} of every process now, from one snapshot (Windows).
def _parents() -> dict:
    import ctypes
    from ctypes import wintypes as w

    class Entry(ctypes.Structure):
        _fields_ = [("dwSize", w.DWORD), ("cntUsage", w.DWORD), ("th32ProcessID", w.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", w.DWORD),
                    ("cntThreads", w.DWORD), ("th32ParentProcessID", w.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", w.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]

    k = _kernel()
    k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [w.HANDLE, ctypes.POINTER(Entry)]
    snap = k.CreateToolhelp32Snapshot(0x2, 0)         # TH32CS_SNAPPROCESS
    if not snap or snap == w.HANDLE(-1).value:
        return {}
    out = {}
    try:
        e = Entry()
        e.dwSize = ctypes.sizeof(Entry)
        ok = k.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            out[e.th32ProcessID] = e.th32ParentProcessID
            ok = k.Process32NextW(snap, ctypes.byref(e))
    finally:
        k.CloseHandle(snap)
    return out


# Ends every process of ``pids`` and all it started (its descendants among this jail's
# processes; never this program), parents first so none starts another meanwhile, and again
# until none is left (Windows).
def _windows_end(pids) -> None:
    k = _kernel()
    me = os.getpid()
    for _ in range(5):
        parents, ours = _parents(), _windows_jailed()
        found = [p for p in pids if p != me]
        grew = True
        while grew:
            more = [p for p, up in parents.items()
                    if up in found and p not in found and p in ours and p != me]
            found += more
            grew = bool(more)
        left = [p for p in found if _windows_runs(p)]
        if not left:
            return
        for pid in left:
            h = k.OpenProcess(_TERMINATE, False, pid)
            if h:
                k.TerminateProcess(h, 143)                  # 128 + SIGTERM, as a shell says
                k.CloseHandle(h)
        time.sleep(0.05)
