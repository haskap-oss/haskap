# harness/runtime/windows_exec_guard.py
# Purpose: The exec check on Windows, what harness.runtime.execve_guard is on Linux: every
#   program a catalog entry's jail starts is held before it runs a single instruction of its
#   own, its program and command line are read, and Haskap's safety check decides on it (the
#   same decision as on Linux: execve_guard.Decisions, with its allow-cache, deterministic step
#   and risk service). A refused program is ended before it runs (exit code EXIT_REFUSED, one
#   line on its standard error saying why). Every start is written to the same JSONL audit
#   record. The "execve-audit" delivery of the risky_commands control on Windows, run by the
#   jail's launcher (harness.runtime.windows_launch, plan "exec_check") around its program.
# Used by: harness.runtime.windows_launch, harness.entries.broker (asks for it in the plan),
#   harness.entries.support (problem); tests/native_runtime/test_windows_exec_guard.py.
#
# How it works:
# - The launcher starts the program as its debugger (windows_sandbox.start debug=True:
#   DEBUG_PROCESS), so the launcher's thread debugs every process of the tree. A new process
#   reports CREATE_PROCESS_DEBUG_EVENT from its first thread as that thread starts, before it
#   runs any code of its own (not even the loader's), and waits until the event is continued.
#   Windows lets an ordinary user debug the processes they start: no administrator, no driver.
# - At that event the guard reads the program's file (QueryFullProcessImageNameW), its command
#   line (ProcessCommandLineInformation, split as CommandLineToArgvW splits it) and its working
#   directory (its process parameters), and decides as on Linux on the command a hook would
#   have seen: a shell's script (sh -c, BusyBox's sh, cmd /c, PowerShell -Command), or the
#   program's name and its arguments. The program is known by its file's name, its path's and
#   argv[0]'s, without ".exe" and in lower case (Windows does not tell names apart by case).
# - A decision the cache and the deterministic step cannot make (the risk service, which may
#   ask a model) runs on a thread of its own while the debug loop goes on: the held process
#   stays held (its event is not continued) and every other process of the tree runs on.
# - Allowed: the event is continued. Refused, or any failure to read or decide: the process is
#   ended (TerminateProcess) before its event is continued, so it never ran.
# - Out of sight: a debugged process may turn off its children's inheritance of its debugger
#   (ProcessDebugFlags), or debug a child itself. The jail's job reports each process that
#   joins it as it is made (its completion port); one this guard's debug object does not hold
#   ends the whole jail (the job is killed) and is recorded ("escaped"). That one check is
#   after the fact: such a process may run for the moment before the kill, as an exec on a
#   Linux kernel without the killable wait may (execve_guard).
# - Trusted without a check: the jail's own program (the first process, which Haskap starts),
#   an argv the launch trusts exactly, and the console host Windows starts for a console
#   program (System32\conhost.exe with only its handle argument).
# - Being debugged: a program sees a debugger (IsDebuggerPresent); _NO_DEBUG_HEAP=1 keeps
#   Windows from giving it the slow debug heap; every exception is passed back unhandled
#   (first and second chance), so its own handlers run and a crash is the crash it would have
#   been. But one: Windows raises an exception in a debugged process alone when it closes a
#   handle that is not one, or one that may not be closed (CloseHandle: "If the application is
#   running under a debugger, the function will throw an exception"). Undebugged the call only
#   fails, and so it does here (_debugger_only): passed back, it ended the program with that
#   exception's code, as cmd.exe did at its end in a jail, so Claude Code read "Exit code 8"
#   (0xC0000008's low byte) for every command its PowerShell tool ran through cmd.
#   When the launcher ends, every process it debugs ends (kill on exit), as its job does.
# - A launch whose programs name their pipes as they like (windows_sandbox.new_pipe_names) has
#   each process given its device map at the same event (``each``); one with no exec check is
#   debugged for that alone (``WindowsExecGuard.unchecked``): nothing is decided, recorded or
#   refused.
# - A process whose environment holds the run's grant is closed to the jail's other programs at
#   the same event (``keep``: harness.runtime.windows_private); one that cannot be is ended.
# - A launch whose programs check mail addresses themselves (manifest network.mail) has each
#   process's calls for them carried to the jail's mail relay (``calls``:
#   harness.runtime.windows_mail_calls), put right at its loader's breakpoint, and the
#   breakpoints of its stubs answered here; so are a program's own public web connections, for a
#   launch whose programs take no proxy setting (manifest sandbox.windows_web_calls), each module
#   it loads told to them as it is loaded (``loaded``).
# - Windows' taskkill cannot work in an AppContainer: once allowed, what it asks is done here in
#   its place, for this jail's processes only (harness.runtime.windows_taskkill), and it ends
#   with that answer without running.
# Limits: the process that starts another holds a handle to it with every access, so it could
#   change the new process's command line after the check, as it could do anything else
#   itself (it is already running and was checked when it started). A script's contents are
#   not read (as on Linux: a script is checked by its name and arguments).

from __future__ import annotations

import base64
import collections
import contextlib
import ctypes
import ntpath
import os
import queue
import shlex
import sys
import threading
import time
from ctypes import wintypes as W

from harness.runtime import execve_guard

# What a refused program exits with (as a POSIX shell reports a command it may not run).
EXIT_REFUSED = 126
# What the jail exits with when a process escaped the check (the whole jail was ended).
EXIT_ESCAPED = 126
# How long the debug loop waits for an event before looking at decisions made meanwhile, in ms.
POLL_MS = 20
# The variable that keeps Windows from giving a debugged program the debug heap.
NO_DEBUG_HEAP = ("_NO_DEBUG_HEAP", "1")

_CREATE_PROCESS, _EXIT_PROCESS, _LOAD_DLL, _EXCEPTION = 3, 5, 6, 1
_DBG_CONTINUE, _DBG_EXCEPTION_NOT_HANDLED = 0x00010002, 0x80010001
# The loader's breakpoint in each new process (and WOW64's second one): the debugger's own.
_LOADER_BREAKS = (0x80000003, 0x4000001F)
# What Windows raises from ntdll in a debugged process alone, where an undebugged call returns
# the error: a handle closed that is not one (STATUS_INVALID_HANDLE), or one that may not be
# closed (STATUS_HANDLE_NOT_CLOSABLE).
_DEBUGGER_ONLY = (0xC0000008, 0xC0000235)
# In a PE image: where the offset of its NT headers is, and where in those its SizeOfImage is.
_PE_HEADERS_AT, _PE_IMAGE_SIZE = 0x3C, 24 + 56
_PROCESS_QUERY_INFORMATION, _PROCESS_VM_READ, _PROCESS_DUP_HANDLE = 0x0400, 0x0010, 0x0040
_DUPLICATE_SAME_ACCESS = 0x2
_ProcessBasicInformation, _ProcessDebugObjectHandle, _ProcessCommandLine = 0, 30, 60
_JobObjectAssociateCompletionPortInformation = 7
_JOB_OBJECT_MSG_NEW_PROCESS = 6
_STATUS_SUCCESS = 0
# In a 64-bit process's PEB and RTL_USER_PROCESS_PARAMETERS (x64 and arm64 alike).
_PEB_PARAMETERS, _PARAMS_STDOUT, _PARAMS_STDERR, _PARAMS_CWD = 0x20, 0x28, 0x30, 0x38
# The longest command line Windows allows, in characters.
_MAX_LINE = 32_768


class _ExcRecord(ctypes.Structure):
    _fields_ = [("code", W.DWORD), ("flags", W.DWORD), ("record", ctypes.c_void_p),
                ("address", ctypes.c_void_p), ("count", W.DWORD),
                ("info", ctypes.c_size_t * 15)]


class _ExcInfo(ctypes.Structure):
    _fields_ = [("record", _ExcRecord), ("first", W.DWORD)]


class _CreateInfo(ctypes.Structure):
    _fields_ = [("file", W.HANDLE), ("process", W.HANDLE), ("thread", W.HANDLE),
                ("base", ctypes.c_void_p), ("offset", W.DWORD), ("size", W.DWORD),
                ("tls", ctypes.c_void_p), ("start", ctypes.c_void_p),
                ("name", ctypes.c_void_p), ("unicode", W.WORD)]


class _DllInfo(ctypes.Structure):
    _fields_ = [("file", W.HANDLE), ("base", ctypes.c_void_p), ("offset", W.DWORD),
                ("size", W.DWORD), ("name", ctypes.c_void_p), ("unicode", W.WORD)]


class _Info(ctypes.Union):
    _fields_ = [("exception", _ExcInfo), ("create", _CreateInfo), ("dll", _DllInfo),
                ("exit_code", W.DWORD)]


class _DebugEvent(ctypes.Structure):
    _fields_ = [("code", W.DWORD), ("pid", W.DWORD), ("tid", W.DWORD), ("u", _Info)]


class _BasicInfo(ctypes.Structure):
    _fields_ = [("exit_status", ctypes.c_long), ("peb", ctypes.c_void_p),
                ("affinity", ctypes.c_size_t), ("priority", ctypes.c_long),
                ("pid", ctypes.c_size_t), ("parent", ctypes.c_size_t)]


class _PortInfo(ctypes.Structure):
    _fields_ = [("key", ctypes.c_void_p), ("port", W.HANDLE)]


_API = None


def _api():
    global _API
    if _API is None:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        nt = ctypes.WinDLL("ntdll")
        for fn, res, args in (
                (k.WaitForDebugEvent, W.BOOL, [ctypes.POINTER(_DebugEvent), W.DWORD]),
                (k.ContinueDebugEvent, W.BOOL, [W.DWORD, W.DWORD, W.DWORD]),
                (k.TerminateProcess, W.BOOL, [W.HANDLE, W.UINT]),
                (k.TerminateJobObject, W.BOOL, [W.HANDLE, W.UINT]),
                (k.CloseHandle, W.BOOL, [W.HANDLE]),
                (k.OpenProcess, W.HANDLE, [W.DWORD, W.BOOL, W.DWORD]),
                (k.GetCurrentProcess, W.HANDLE, []),
                (k.ReadProcessMemory, W.BOOL, [W.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                               ctypes.c_size_t,
                                               ctypes.POINTER(ctypes.c_size_t)]),
                (k.DuplicateHandle, W.BOOL, [W.HANDLE, W.HANDLE, W.HANDLE,
                                             ctypes.POINTER(W.HANDLE), W.DWORD, W.BOOL,
                                             W.DWORD]),
                (k.WriteFile, W.BOOL, [W.HANDLE, ctypes.c_void_p, W.DWORD,
                                       ctypes.POINTER(W.DWORD), ctypes.c_void_p]),
                (k.QueryFullProcessImageNameW, W.BOOL, [W.HANDLE, W.DWORD, W.LPWSTR,
                                                        ctypes.POINTER(W.DWORD)]),
                (k.CreateIoCompletionPort, W.HANDLE, [W.HANDLE, W.HANDLE, ctypes.c_size_t,
                                                      W.DWORD]),
                (k.GetQueuedCompletionStatus, W.BOOL, [W.HANDLE, ctypes.POINTER(W.DWORD),
                                                       ctypes.POINTER(ctypes.c_size_t),
                                                       ctypes.POINTER(ctypes.c_void_p),
                                                       W.DWORD]),
                (k.PostQueuedCompletionStatus, W.BOOL, [W.HANDLE, W.DWORD, ctypes.c_size_t,
                                                        ctypes.c_void_p]),
                (k.SetInformationJobObject, W.BOOL, [W.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                     W.DWORD]),
                (nt.NtQueryInformationProcess, ctypes.c_long,
                 [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.ULONG, ctypes.POINTER(W.ULONG)]),
                (nt.NtCompareObjects, ctypes.c_long, [W.HANDLE, W.HANDLE]),
                (nt.DbgUiGetThreadDebugObject, W.HANDLE, [])):
            fn.restype, fn.argtypes = res, args
        _API = (k, nt)
    return _API


_NTDLL = None


# Returns: (first, past the last) address of ntdll.dll, read from its image's own headers in this
#   process: Windows maps it at the same place in every 64-bit process until it restarts.
def _ntdll_span() -> tuple[int, int]:
    global _NTDLL
    if _NTDLL is None:
        _k, nt = _api()
        base = int(nt._handle)
        headers = base + ctypes.c_uint32.from_address(base + _PE_HEADERS_AT).value
        _NTDLL = (base, base + ctypes.c_uint32.from_address(headers + _PE_IMAGE_SIZE).value)
    return _NTDLL


# Returns: Whether the exception ``record`` (``first``: at its first chance) is one Windows raises
#   only because the process is debugged (_DEBUGGER_ONLY, from ntdll's handling of the call's
#   status), which, continued, has the call fail as it would undebugged. One a program raises
#   itself (RaiseException, elsewhere than in ntdll) is not.
def _debugger_only(record, first) -> bool:
    if not first or (int(record.code) & 0xFFFFFFFF) not in _DEBUGGER_ONLY:
        return False
    low, high = _ntdll_span()
    return low <= int(record.address or 0) < high


# Returns: Whether the exception ``record`` (``first``: at its first chance) in process ``pid``
#   is the loader's breakpoint that process raises once at its start (or WOW64's, once, in a
#   32-bit one), which the debugger takes as its own; ``seen`` holds the (pid, code) already
#   taken. A later breakpoint is the program's own (an int3 of a failed check), passed back as
#   it would end the program undebugged, never stepped over.
def _loader_break(record, first, pid: int, seen: set) -> bool:
    code = int(record.code) & 0xFFFFFFFF
    if not first or code not in _LOADER_BREAKS or (pid, code) in seen:
        return False
    seen.add((pid, code))
    return True


# Returns: Why this computer cannot run the Windows exec check ("" when it can): not Windows,
#   not a 64-bit Python (the process parameters are read at their 64-bit places), or no
#   NtCompareObjects (before Windows 10 1607).
def problem() -> str:
    if sys.platform != "win32":
        return "the Windows exec check runs only on Windows"
    if ctypes.sizeof(ctypes.c_void_p) != 8:
        return "the Windows exec check needs a 64-bit Python"
    try:
        _api()
    except (OSError, AttributeError) as exc:
        return f"this Windows does not offer what the exec check needs ({exc})"
    return ""


# Returns: ``name`` (a program's file name or path) as programs are classified: its file name
#   without ".exe" or ".com", in lower case.
def plain_name(name: str) -> str:
    base = ntpath.basename(str(name)).lower()
    root, ext = ntpath.splitext(base)
    return root if ext in (".exe", ".com") else base


# Returns: The script a Windows shell runs as ``argv`` (cmd's /c, /k or /r; PowerShell's
#   -Command or -EncodedCommand), or None. ``name`` is its plain name. cmd reads its switches
#   as written, however they are run together: "/c", "/C", "/d/s/c" and "/cdel x" (the
#   command glued to the switch) all start the command after it, so each is read so here too
#   (a switch read only as a word of its own would let "cmd /cdel x" past the check).
def windows_script(name: str, argv: list[str]) -> str | None:
    if name == "cmd":
        for i, a in enumerate(argv[1:], 1):
            if not a.startswith("/"):
                continue
            parts = a.split("/")[1:]
            for k, part in enumerate(parts):
                if part[:1].lower() in ("c", "k", "r"):
                    glued = "/".join([part[1:], *parts[k + 1:]])
                    return " ".join(x for x in (glued, *argv[i + 1:]) if x)
        return None
    if name in ("powershell", "pwsh"):
        for i, a in enumerate(argv[1:], 1):
            low = a.lower()
            if low[:1] not in ("-", "/") or len(low) < 2:
                continue
            word = "-" + low[1:]
            if word in ("-e", "-ec") or (len(word) >= 3 and "-encodedcommand".startswith(word)):
                try:
                    return base64.b64decode(argv[i + 1]).decode("utf-16-le")
                except (IndexError, ValueError):
                    return " ".join(argv[i + 1:])
            if "-command".startswith(word):
                return " ".join(argv[i + 1:])
        return None
    return None


class _Program(execve_guard._Program):

    # Returns: Its plain name (plain_name of its file's, else its path's).
    @property
    def name(self) -> str:
        return plain_name(self.real or self.shown)


# The exec check over one jail's tree of processes: run(started) is its debug loop, on the
# thread that started the program.
class WindowsExecGuard(execve_guard.Decisions):

    def __init__(self, *, decide=None, record=None, agent: str = "", enforce: bool = True,
                 trusted=(), each=None, keep=None, check: bool = True, calls=None) -> None:
        # Called with each new process's handle before it runs (None: nothing is); one whose
        # ``keep`` fails never runs (harness.runtime.windows_private).
        self._each = each
        self._keep = keep
        # The calls carried for each process (windows_mail_calls.MailCalls), or None.
        self._calls = calls
        self._check = check
        self.decide = decide
        self.agent = agent
        self.enforce = enforce
        self._trusted = {tuple(str(a) for a in argv) for argv in trusted}
        self._cache: collections.OrderedDict[str, None] = collections.OrderedDict()
        self._cache_lock = threading.Lock()
        self._refused: dict[tuple[int, str], tuple[float, str]] = {}
        self._write_lock = threading.Lock()
        self._out = None if record is None else os.open(
            os.fspath(record), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_BINARY, 0o600)
        self.counts = collections.Counter()
        # Decisions made off the debug loop: (pid, tid, allowed, reason, shown name).
        self._made: queue.Queue = queue.Queue()
        # The (pid, tid) of each taskkill whose answer is given, to be let go by the debug loop.
        self._answered: queue.Queue = queue.Queue()
        # The processes whose start this guard saw (their debug event), by pid.
        self._seen: set[int] = set()
        self._seen_lock = threading.Lock()
        self._escaped = threading.Event()
        self._job = None
        self._port = None
        self._ours = None
        self._exempt: set[int] = set()
        # The deterministic step's classifier takes a second to import: begun now, beside the
        # program's own start, never in its first program's wait.
        if check:
            threading.Thread(target=_load_classifier, name="exec-check-load",
                             daemon=True).start()

    # Returns: A guard as a launch plan's "exec_check" asks for it: {"enforce", "record",
    #   "risk" (the risk service's socket), "agent"}; ``trusted`` its exactly trusted argvs,
    #   ``each`` and ``keep`` called with each new process's handle before it runs, ``calls``
    #   the calls carried for each process.
    @classmethod
    def from_plan(cls, check: dict, trusted=(), each=None, keep=None,
                  calls=None) -> WindowsExecGuard:
        risk = str(check.get("risk") or "")
        record = str(check.get("record") or "")
        return cls(decide=execve_guard.service(risk) if risk else None,
                   record=record or None, agent=str(check.get("agent") or ""),
                   enforce=bool(check.get("enforce", True)), trusted=trusted, each=each,
                   keep=keep, calls=calls)

    # Returns: The debugger of a launch with no exec check, for ``each``, ``keep`` and
    #   ``calls`` alone.
    @classmethod
    def unchecked(cls, each, keep=None, calls=None) -> WindowsExecGuard:
        return cls(enforce=False, each=each, keep=keep, check=False, calls=calls)

    def _names(self, prog, argv: list[str]) -> list[str]:
        return [plain_name(n) for n in super()._names(prog, argv) if n]

    def _shell_script(self, name: str, argv: list[str]) -> str | None:
        script = windows_script(name, argv)
        if script is not None:
            return script
        if name == "busybox" and argv:
            # BusyBox-w32 is busybox.exe: its applet is argv[1] (or argv[0]'s plain name).
            argv = [plain_name(argv[0]), *argv[1:]]
        return execve_guard.shell_script(name, argv)

    def _command_of(self, name: str, argv: list[str]) -> str:
        script = self._shell_script(name, argv)
        if script is not None:
            return script
        if name == "busybox" and len(argv) > 1 and plain_name(argv[0]) == "busybox":
            return shlex.join(argv[1:])
        return shlex.join([name or (argv[0] if argv else ""), *argv[1:]])

    def _cwd(self, cwd_link: str) -> str:
        return cwd_link

    # Runs the debug loop over ``started`` (windows_sandbox.start with debug=True, from this
    #   thread) until its program ends. ``exempt``: processes of its job that are not of its
    #   tree (the jail's forwarder, started before it).
    # Returns: The program's exit code (EXIT_ESCAPED when a process escaped the check and the
    #   jail was ended).
    def run(self, started, exempt=()) -> int:
        k, nt = _api()
        first = int(started.pid)
        self._job = started.job_handle
        self._ours = nt.DbgUiGetThreadDebugObject()
        if not self._ours:
            raise OSError("this thread debugs no process (start it with debug=True here)")
        self._exempt = {int(p) for p in exempt} - {first}
        if self._check:
            self._watch_job()
        ev = _DebugEvent()
        code = None
        # The loader's breakpoint (and WOW64's) each process raises once at its start, seen.
        loader_seen: set = set()
        try:
            while code is None:
                self._answer_made()
                if not k.WaitForDebugEvent(ctypes.byref(ev), POLL_MS):
                    continue
                go = _DBG_CONTINUE
                if ev.code == _CREATE_PROCESS:
                    if self._calls is not None:
                        self._calls.started(ev.pid, ev.u.create.process, ev.u.create.base or 0)
                    if not self._created(ev, first):
                        continue                    # held: answered from _made later
                elif ev.code == _LOAD_DLL:
                    if ev.u.dll.file:
                        k.CloseHandle(ev.u.dll.file)
                    if self._calls is not None and hasattr(self._calls, "loaded"):
                        # (A module its carried calls may need to reach: ws2_32.dll.)
                        self._calls.loaded(ev.pid, ev.u.dll.base or 0)
                elif ev.code == _EXCEPTION:
                    record = ev.u.exception.record
                    # (Taken first: the loader's comes before any code of the process runs.)
                    loader = _loader_break(record, ev.u.exception.first, ev.pid, loader_seen)
                    if (record.code == _LOADER_BREAKS[0] and self._calls is not None
                            and self._calls.trap(ev.pid, ev.tid, record.address or 0)):
                        pass                        # the loader's, or a carried call's
                    elif _debugger_only(record, ev.u.exception.first):
                        pass                        # the call fails, as it would undebugged
                    elif not loader:
                        go = _DBG_EXCEPTION_NOT_HANDLED
                elif ev.code == _EXIT_PROCESS:
                    loader_seen.discard((ev.pid, _LOADER_BREAKS[0]))
                    loader_seen.discard((ev.pid, _LOADER_BREAKS[1]))
                    if self._calls is not None:
                        self._calls.ended(ev.pid)
                    if ev.pid == first:
                        code = int(ev.u.exit_code)
                k.ContinueDebugEvent(ev.pid, ev.tid, go)
        finally:
            if self._port:
                k.PostQueuedCompletionStatus(self._port, 0, 1, None)
        return EXIT_ESCAPED if self._escaped.is_set() and self.enforce else code

    # Ends the record. Safe to call twice.
    def close(self) -> None:
        with self._write_lock:
            out, self._out = self._out, None
        if out is not None:
            os.close(out)

    # Takes one process's start: decides at once when it can (returns True: continue it now),
    # else holds it while a thread of its own decides (returns False).
    def _created(self, ev: _DebugEvent, first: int) -> bool:
        k, _nt = _api()
        info = ev.u.create
        if info.file:
            k.CloseHandle(info.file)
        pid, tid, handle = int(ev.pid), int(ev.tid), info.process
        with self._seen_lock:
            self._seen.add(pid)
        if self._each is not None:
            try:
                self._each(handle)
            except OSError as exc:
                # (It runs as it would have without: in the same sandbox, its pipes refused.)
                print(f"haskap: a program of the jail could not be given its pipe names: {exc}",
                      file=sys.stderr)
        if self._keep is not None:
            try:
                self._keep(handle)
            except OSError as exc:
                _tell(handle, "haskap: a program of the jail could not be closed to its commands, "
                              f"so it was not run: {exc}\n")
                k.TerminateProcess(handle, EXIT_REFUSED)
                return True
        if not self._check:
            return not self._stood_in(pid, tid, handle)
        started = time.monotonic()
        try:
            line = _command_line(handle)
            image = _image(handle)
            cwd = _working_dir(handle)
        except OSError as exc:
            self._end(pid, handle, _Program(""), [], "", "unreadable",
                      f"its program or command line could not be read ({exc})", started)
            return True
        from harness.runtime import windows_process

        argv = windows_process.split(line) or [line]
        prog = _Program(argv[0])
        prog.real = image
        if pid == first or self._trusted_launch(argv, image) or _console_host(image, argv):
            self._allow(pid, prog, argv, self._command_of(prog.name, argv), "launch",
                        "started by Haskap", started)
            return not self._stood_in(pid, tid, handle)

        def decide() -> None:
            try:
                allowed, reason, via, command = self._decide(prog, argv, cwd, pid)
            except Exception as exc:  # noqa: BLE001 - a refusal, never an unchecked start
                allowed, reason, via, command = (False, f"the check failed ({type(exc).__name__})",
                                                 "error", self._command_of(prog.name, argv))
            self._made.put((pid, tid, handle, prog, argv, command, via, reason,
                            allowed, started))

        threading.Thread(target=decide, name=f"exec-check-{pid}", daemon=True).start()
        return False

    # Continues or ends each process decided off the loop, and lets each taskkill answered in
    # its place go.
    def _answer_made(self) -> None:
        k, _nt = _api()
        with contextlib.suppress(queue.Empty):
            while True:
                k.ContinueDebugEvent(*self._answered.get_nowait(), _DBG_CONTINUE)
        while True:
            try:
                pid, tid, handle, prog, argv, command, via, reason, allowed, started = \
                    self._made.get_nowait()
            except queue.Empty:
                return
            if allowed or not self.enforce:
                self._allow(pid, prog, argv, command, via, reason, started, allowed=allowed)
                if self._stood_in(pid, tid, handle):
                    continue
            else:
                self._end(pid, handle, prog, argv, command, via, reason, started)
            k.ContinueDebugEvent(pid, tid, _DBG_CONTINUE)

    # Does what a taskkill held at its start (process ``pid``, its thread ``tid``) asks in its
    # place (windows_taskkill), on a thread of its own: what it ends is debugged here too, and
    # ends only while the debug loop goes on.
    # Returns: Whether it is one (it stays held: its thread ends it with the answer).
    def _stood_in(self, pid: int, tid: int, handle) -> bool:
        from harness.runtime import windows_process, windows_sandbox, windows_taskkill

        try:
            if not windows_taskkill.is_taskkill(_image(handle)):
                return False
            argv = windows_process.split(_command_line(handle))
        except OSError:
            return False
        if any(a.lower().lstrip("/-") in ("s", "?") for a in argv[1:]):
            return False                # another computer's processes, or its help: its own
        k, _nt = _api()

        def stand_in() -> None:
            try:
                own = {}
                for p in windows_sandbox._job_pids(self._job):
                    if p != pid and p not in self._exempt:
                        own[p] = ntpath.basename(_image_of(p))
                code, said, wrong = windows_taskkill.answer(argv, own)
            except Exception as exc:  # noqa: BLE001 - said, and the program goes on
                code, said, wrong = 1, "", f"ERROR: {exc}\r\n"
            if said:
                _tell(handle, said, _PARAMS_STDOUT)
            if wrong:
                _tell(handle, wrong)
            k.TerminateProcess(handle, code)
            self._answered.put((pid, tid))

        threading.Thread(target=stand_in, name=f"taskkill-{pid}", daemon=True).start()
        return True

    def _allow(self, pid, prog, argv, command, via, reason, started, *, allowed=True) -> None:
        ms = round((time.monotonic() - started) * 1000, 3)
        if not self.enforce:
            self._write(self._row(pid, "allow", prog, argv, command, via, reason, ms,
                                  would="ask" if via == "audit" else
                                  "allow" if allowed else "deny"))
        else:
            self._write(self._row(pid, "allow", prog, argv, command, via, reason, ms))
        self.counts["allow"] += 1

    # Refuses one held process: says why on its standard error, ends it (it never ran) and
    # writes its row.
    def _end(self, pid, handle, prog, argv, command, via, reason, started) -> None:
        k, _nt = _api()
        ms = round((time.monotonic() - started) * 1000, 3)
        if not self.enforce:
            self._write(self._row(pid, "allow", prog, argv, command, via, reason, ms,
                                  would="deny"))
            self.counts["allow"] += 1
            return
        _tell(handle, f"haskap: {prog.name or prog.shown or 'a program'} was not run "
                      f"(refused by Haskap's exec check): {reason}\n")
        k.TerminateProcess(handle, EXIT_REFUSED)
        self._write(self._row(pid, "deny", prog, argv, command, via, reason, ms))
        self.counts["deny"] += 1

    # Whether this start is one Haskap trusts exactly: its argv, and its file the one argv[0]
    # names.
    def _trusted_launch(self, argv: list[str], image: str) -> bool:
        key = tuple(argv)
        if key not in self._trusted:
            return False
        want = argv[0] if ntpath.splitext(argv[0])[1] else argv[0] + ".exe"
        return _same_file(want, image)

    # Watches the job for a process this guard's debug object does not hold (a thread of its
    # own, on the job's completion port).
    def _watch_job(self) -> None:
        k, _nt = _api()
        port = k.CreateIoCompletionPort(W.HANDLE(-1), None, 0, 1)
        if not port:
            raise ctypes.WinError(ctypes.get_last_error())
        info = _PortInfo(None, port)
        if not k.SetInformationJobObject(self._job, _JobObjectAssociateCompletionPortInformation,
                                         ctypes.byref(info), ctypes.sizeof(info)):
            err = ctypes.get_last_error()
            k.CloseHandle(port)
            raise ctypes.WinError(err)
        self._port = port
        threading.Thread(target=self._job_loop, name="exec-check-job", daemon=True).start()

    def _job_loop(self) -> None:
        k, _nt = _api()
        msg, key, data = W.DWORD(), ctypes.c_size_t(), ctypes.c_void_p()
        try:
            while k.GetQueuedCompletionStatus(self._port, ctypes.byref(msg), ctypes.byref(key),
                                              ctypes.byref(data), 0xFFFFFFFF):
                if key.value == 1:
                    return                          # run() ended
                if msg.value == _JOB_OBJECT_MSG_NEW_PROCESS:
                    pid = int(data.value or 0)
                    if pid and pid not in self._exempt and not self._held_by_us(pid):
                        self._escape(pid)
        finally:
            k.CloseHandle(self._port)

    # Returns: Whether process ``pid`` is debugged by this guard (its debug object is ours),
    #   or was seen starting here; a process that is gone and was never seen was not.
    def _held_by_us(self, pid: int) -> bool:
        k, nt = _api()
        h = k.OpenProcess(_PROCESS_QUERY_INFORMATION, False, pid)
        if not h:
            with self._seen_lock:
                return pid in self._seen
        try:
            dbg = W.HANDLE()
            status = nt.NtQueryInformationProcess(h, _ProcessDebugObjectHandle,
                                                  ctypes.byref(dbg), ctypes.sizeof(dbg), None)
            if status != _STATUS_SUCCESS:
                return False
            try:
                return nt.NtCompareObjects(self._ours, dbg) == _STATUS_SUCCESS
            finally:
                k.CloseHandle(dbg)
        finally:
            k.CloseHandle(h)

    # A process joined the jail out of this guard's sight: the whole jail is ended (when
    # enforcing) and it is recorded.
    def _escape(self, pid: int) -> None:
        k, _nt = _api()
        line = ""
        with contextlib.suppress(Exception):
            from harness.runtime import windows_process

            line = windows_process.cmdline(pid)
        reason = ("it was started out of the exec check's sight (its parent turned off the "
                  "check's hold on its children)")
        prog = _Program(line.split(" ")[0] if line else "")
        if self.enforce:
            self._escaped.set()
            k.TerminateJobObject(self._job, EXIT_ESCAPED)
            self._write(self._row(pid, "deny", prog, [line] if line else [], line, "escaped",
                                  reason + "; the whole jail was ended"))
            with contextlib.suppress(OSError):
                os.write(2, f"haskap: a program of the jail {reason}; the whole jail was "
                            "ended\n".encode("utf-8", "replace"))
            self.counts["deny"] += 1
        else:
            self._write(self._row(pid, "allow", prog, [line] if line else [], line, "escaped",
                                  reason, would="deny"))


def _load_classifier() -> None:
    with contextlib.suppress(Exception):
        from harness.runtime import risk_checker  # noqa: F401 - imported for its cost alone


# Returns: The command line of the process ``handle`` was started with.
# Errors: OSError when it cannot be read.
def _command_line(handle) -> str:
    _k, nt = _api()
    buf = ctypes.create_string_buffer(16 + 2 * _MAX_LINE + 16)
    got = W.ULONG()
    status = nt.NtQueryInformationProcess(handle, _ProcessCommandLine, buf, len(buf),
                                          ctypes.byref(got))
    if status != _STATUS_SUCCESS:
        raise OSError(f"NtQueryInformationProcess: status {status & 0xFFFFFFFF:#x}")
    length = int.from_bytes(buf.raw[0:2], "little")
    where = int.from_bytes(buf.raw[8:16], "little")
    return ctypes.wstring_at(where, length // 2) if length else ""


# Returns: The full path of the program file of the process ``handle``.
# Errors: OSError when it cannot be read.
def _image(handle) -> str:
    k, _nt = _api()
    buf = ctypes.create_unicode_buffer(_MAX_LINE)
    size = W.DWORD(len(buf))
    if not k.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
        raise ctypes.WinError(ctypes.get_last_error())
    return buf.value


# Returns: The full path of the program file of the process that started the process ``handle``
#   ("" when it has ended, cannot be asked, or is this launcher).
def _parent_image(handle) -> str:
    _k, nt = _api()
    info = _BasicInfo()
    status = nt.NtQueryInformationProcess(handle, _ProcessBasicInformation, ctypes.byref(info),
                                          ctypes.sizeof(info), None)
    if status != _STATUS_SUCCESS or not info.parent or info.parent == os.getpid():
        return ""
    return _image_of(int(info.parent))


# Returns: The full path of the program file of process ``pid`` ("" when it has ended).
def _image_of(pid: int) -> str:
    k, _nt = _api()
    handle = k.OpenProcess(_PROCESS_QUERY_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        return _image(handle)
    except OSError:
        return ""
    finally:
        k.CloseHandle(handle)


def _read(handle, where: int, size: int) -> bytes:
    k, _nt = _api()
    buf = ctypes.create_string_buffer(size)
    got = ctypes.c_size_t()
    if not k.ReadProcessMemory(handle, ctypes.c_void_p(where), buf, size, ctypes.byref(got)) \
            or got.value != size:
        raise ctypes.WinError(ctypes.get_last_error())
    return buf.raw


# Returns: The address of the process parameters of the process ``handle``.
def _parameters(handle) -> int:
    _k, nt = _api()
    info = _BasicInfo()
    status = nt.NtQueryInformationProcess(handle, _ProcessBasicInformation, ctypes.byref(info),
                                          ctypes.sizeof(info), None)
    if status != _STATUS_SUCCESS or not info.peb:
        raise OSError(f"NtQueryInformationProcess: status {status & 0xFFFFFFFF:#x}")
    return int.from_bytes(_read(handle, info.peb + _PEB_PARAMETERS, 8), "little")


# Returns: The working directory the process ``handle`` was started in ("" when unreadable).
def _working_dir(handle) -> str:
    try:
        params = _parameters(handle)
        raw = _read(handle, params + _PARAMS_CWD, 16)
        length = int.from_bytes(raw[0:2], "little")
        where = int.from_bytes(raw[8:16], "little")
        return _read(handle, where, length).decode("utf-16-le") if length else ""
    except OSError:
        return ""


# Writes ``text`` on the standard error of the (held) process ``handle`` (or the stream whose
# place in its parameters is ``stream``), best effort and never for long: from a thread of its
# own, given half a second.
def _tell(handle, text: str, stream: int = _PARAMS_STDERR) -> None:
    k, _nt = _api()

    def write() -> None:
        mine = W.HANDLE()
        try:
            params = _parameters(handle)
            theirs = int.from_bytes(_read(handle, params + stream, 8), "little")
            if not theirs or not k.DuplicateHandle(handle, W.HANDLE(theirs), k.GetCurrentProcess(),
                                                   ctypes.byref(mine), 0, False,
                                                   _DUPLICATE_SAME_ACCESS):
                return
            data = text.encode("utf-8", "replace")
            done = W.DWORD()
            k.WriteFile(mine, data, len(data), ctypes.byref(done), None)
        except OSError:
            return
        finally:
            if mine.value:
                k.CloseHandle(mine)

    t = threading.Thread(target=write, name="exec-check-tell", daemon=True)
    t.start()
    t.join(0.5)


# Returns: Whether ``image`` is the console host Windows starts for a console program:
#   System32\conhost.exe given only its handle argument ("0x4").
def _console_host(image: str, argv: list[str]) -> bool:
    root = os.environ.get("SystemRoot", r"C:\Windows")
    host = ntpath.join(root, "System32", "conhost.exe")
    return (ntpath.normcase(image) == ntpath.normcase(host) and len(argv) == 2
            and argv[1].lower().startswith("0x")
            and all(c in "0123456789abcdef" for c in argv[1][2:].lower()))


# Returns: Whether paths ``a`` and ``b`` are one file.
def _same_file(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return ntpath.normcase(os.path.abspath(a)) == ntpath.normcase(os.path.abspath(b))
