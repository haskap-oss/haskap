# harness/runtime/windows_taskkill.py
# Purpose: What `taskkill` is asked in a Windows jail, done by the jail's launcher in its place.
#   Windows' own taskkill.exe finds processes through WMI, which no AppContainer may sign in to:
#   it ends nothing there, and then waits for a password on its input, for ever when that is a
#   pipe. It is how most programs end a tree of their own (`taskkill /pid N /T /F`: OpenCode,
#   Node's tools), so without it their children are never ended and they never finish. The
#   launcher sees each program start (harness.runtime.windows_exec_guard), so it reads that
#   command line, ends what it names, and gives taskkill's own words and exit code. Only
#   processes of the jail's own job are ever found or ended, never another on this PC.
# Used by: harness.runtime.windows_exec_guard; tests/native_runtime/test_windows_exec_guard.py.

from __future__ import annotations

import ctypes
import fnmatch
import ntpath
import os
from collections.abc import Callable
from ctypes import wintypes as W
from dataclasses import dataclass, field

from harness.runtime import windows_process

# taskkill's own exit codes: done, a failure, nothing found.
DONE, FAILED, NOT_FOUND = 0, 1, 128
# What taskkill ends a process with.
ENDED_WITH = 1
_WM_CLOSE = 0x0010
_ACCESS = 0x0001 | 0x0800 | 0x1000 | 0x00100000     # terminate, suspend, query (limited), wait


# One taskkill command: the process ids and image names it names, its filters (name, operator,
# value), and whether it ends each one's tree (/T) and by force (/F).
@dataclass
class Asked:
    pids: list[int] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    filters: list[tuple[str, str, str]] = field(default_factory=list)
    tree: bool = False
    force: bool = False


# Returns: Whether ``image`` (a program file's full path) is Windows' taskkill.
def is_taskkill(image: str) -> bool:
    folder, name = ntpath.split(ntpath.normcase(image))
    root = ntpath.normcase(os.environ.get("SystemRoot", r"C:\Windows"))
    return name == "taskkill.exe" and folder in (ntpath.join(root, "system32"),
                                                 ntpath.join(root, "syswow64"))


# Returns: What the command line ``argv`` asks, or why it cannot be done here, in words.
def asked(argv: list[str]) -> Asked | str:
    out = Asked()
    words = list(argv[1:])
    while words:
        word = words.pop(0)
        # (Node's programs on an MSYS shell write //pid; taskkill itself takes "-" as "/".)
        option = word.lower().lstrip("/-") if word[:1] in ("/", "-") else ""
        if option == "t":
            out.tree = True
        elif option == "f":
            out.force = True
        elif option in ("pid", "im", "fi") and words:
            value = words.pop(0)
            if option == "pid" and value.isdigit():
                out.pids.append(int(value))
            elif option == "im":
                out.names.append(value)
            elif option == "fi" and len(value.split(None, 2)) == 3:
                name, how, what = value.split(None, 2)
                if name.upper() not in ("PID", "IMAGENAME") or how.lower() not in _COMPARE or \
                        (name.upper() == "PID" and not what.isdigit()):
                    return f'The filter "{value}" is not available in Haskap\'s sandbox.'
                out.filters.append((name.upper(), how.lower(), what))
            else:
                return f"Invalid argument/option - '{value}'."
        else:
            return f"Invalid argument/option - '{word}'."
    if not (out.pids or out.names or out.filters):
        return "Invalid syntax. Neither /FI nor /PID nor /IM were specified."
    return out


_COMPARE: dict[str, Callable[[object, object], bool]] = {
    "eq": lambda a, b: a == b, "ne": lambda a, b: a != b, "gt": lambda a, b: a > b,
    "lt": lambda a, b: a < b, "ge": lambda a, b: a >= b, "le": lambda a, b: a <= b}


# Returns: Whether the process ``pid``, named ``name``, passes every one of ``filters``.
def _passes(pid: int, name: str, filters: list[tuple[str, str, str]]) -> bool:
    for what, how, value in filters:
        if what == "PID":
            ok = _COMPARE[how](pid, int(value))
        else:
            same = fnmatch.fnmatchcase(name.lower(), value.lower())
            ok = same if how == "eq" else not same
        if not ok:
            return False
    return True


# Returns: (taskkill's exit code, what it says on its output, what it says on its error output)
#   for the command line ``argv``, once what it asks is done. ``own``: the processes it may end,
#   by id, with their file names: the jail's.
def answer(argv: list[str], own: dict[int, str]) -> tuple[int, str, str]:
    want = asked(argv)
    if isinstance(want, str):
        return FAILED, "", f"ERROR: {want}\r\n"
    said: list[str] = []
    wrong: list[str] = []
    code = DONE
    found: list[int] = [p for p in want.pids if p in own and _passes(p, own[p], want.filters)]
    for pid in want.pids:
        if pid not in own:
            wrong.append(f'ERROR: The process "{pid}" not found.')
            code = NOT_FOUND
    for name in want.names:
        hits = [p for p, n in own.items() if fnmatch.fnmatchcase(n.lower(), name.lower())
                and _passes(p, n, want.filters)]
        if not hits:
            wrong.append(f'ERROR: The process "{name}" not found.')
            code = NOT_FOUND
        found += hits
    if want.filters and not (want.pids or want.names):
        found = [p for p, n in own.items() if _passes(p, n, want.filters)]
        if not found:
            said.append("INFO: No tasks running with the specified criteria.")
    for pid in dict.fromkeys(found):
        ended = _end(pid, want)
        if isinstance(ended, str):
            wrong.append(f"ERROR: The process with PID {pid} could not be terminated.\r\n"
                         f"Reason: {ended}")
            code = code or FAILED
        else:
            said += [f"SUCCESS: The process with PID {p} has been terminated." for p in ended]
    return code, "".join(s + "\r\n" for s in said), "".join(w + "\r\n" for w in wrong)


# Ends process ``pid`` as ``want`` asks: by force, with its tree or alone; or by asking its
# windows to close.
# Returns: The ids of what was ended, or why it was not, in taskkill's words.
def _end(pid: int, want: Asked) -> list[int] | str:
    if not want.force:
        return [pid] if _close_windows(pid) else \
            "This process can only be terminated forcefully (with /F option)."
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = W.HANDLE
    k.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
    k.TerminateProcess.argtypes = [W.HANDLE, W.UINT]
    k.CloseHandle.argtypes = [W.HANDLE]
    handle = k.OpenProcess(_ACCESS, False, pid)
    if not handle:
        return "There is no running instance of the task."
    try:
        if want.tree:
            return windows_process.end_tree(handle, code=ENDED_WITH) or \
                "There is no running instance of the task."
        return [pid] if k.TerminateProcess(handle, ENDED_WITH) else \
            "There is no running instance of the task."
    finally:
        k.CloseHandle(handle)


# Asks every window of process ``pid`` to close, whatever desktop it is on.
# Returns: Whether it has one.
def _close_windows(pid: int) -> bool:
    user = ctypes.WinDLL("user32", use_last_error=True)
    each = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    user.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    user.IsWindowVisible.argtypes = [W.HWND]
    user.EnumThreadWindows.argtypes = [W.DWORD, each, W.LPARAM]
    asked_one = False

    def close(window, _given) -> bool:
        nonlocal asked_one
        if user.IsWindowVisible(window) and user.PostMessageW(window, _WM_CLOSE, 0, 0):
            asked_one = True
        return True

    for thread in windows_process.threads(pid):
        user.EnumThreadWindows(thread, each(close), 0)
    return asked_one
