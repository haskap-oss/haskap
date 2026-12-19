# harness/runtime/windows_private.py
# Purpose: Keeps a run's grant from the commands its agent starts, in a Windows jail. Every
#   process of one AppContainer may by default open every other and read its memory and
#   environment, where an agent's grant token is. Haskap's launcher, which sees each process
#   before its first instruction (harness.runtime.windows_exec_guard), gives one whose
#   environment holds a grant an access list of its own: the other programs of the jail may see
#   that it runs, ask about it, wait for it and end it (an agent ends what it started by its
#   id), and nothing more: never read its memory, where the grant is, or copy its handles. The commands an agent starts are given no grant, so they stay as Windows makes them:
#   an agent whose own settings cannot keep one from them (Claude Code, OpenCode) names its
#   program in CLIENT_ENV, and the grants only it may hold (the variables HASKAP_CLIENT_ONLY
#   names, and HASKAP_MCP_*, from which it fills in its MCP servers' own) are blanked out of
#   every program it starts. (A .NET program, PowerShell among them, opens its own process to
#   ask about it, and ends at once where it cannot: so the jail's programs may ask.)
#   Each such program is given, too, a skill pack's own routes to its tools' providers under
#   their own names: the agent holds them as HASKAP_TOOL__<name> (harness.entries.run
#   .with_routes), so its own client never takes one for its own, and what it starts holds
#   <name> in their place, as adapters/_shared/injail/tool_shell.py gives a Linux command.
#   The console host Windows starts for a program is given a copy of its environment too, and
#   must stay open to it: the grant is blanked out of that copy, which it never reads.
#   A Python program is left to close itself (adapters/_shared/injail/confine.py,
#   protect_process: grant_guard, grant_run, agent_start): a child of its multiprocessing opens
#   its parent as Python makes it, so it is closed where its multiprocessing gives each child
#   what it would take instead (grant_guard's).
#   A virtual environment's python.exe is closed: it only starts the real one and waits, and
#   nothing opens it.
# Used by: harness.runtime.windows_launch; tests/native_runtime/test_windows_exec_guard.py.

from __future__ import annotations

import ctypes
import ntpath
import os
import re
from ctypes import wintypes as W

# A proxy grant token (harness.runtime.proxy.ProxyState.mint).
GRANT = re.compile(r"hx-[A-Za-z0-9_-]{32}")
# What the jail's other programs may do to a closed process: end it, wait for it, ask whether it
# runs and ask about it (PROCESS_QUERY_INFORMATION, which reads none of its memory).
_LEFT = 0x0001 | 0x1000 | 0x0400 | 0x00100000
_SE_KERNEL_OBJECT = 6
_DACL, _PROTECTED = 0x4, 0x80000000
_READ_CONTROL, _WRITE_DAC = 0x00020000, 0x00040000
# In an agent's environment: its own program's path, what it starts being given none of the
# grants only it may hold: those in the variables ONLY_ENV names, and in Haskap's own for its MCP
# servers' values.
CLIENT_ENV = "HASKAP_CLIENT_PROGRAM"
ONLY_ENV = "HASKAP_CLIENT_ONLY"
_MCP_VALUE = re.compile(r"HASKAP_MCP_[0-9]+_[0-9]+")
# A tool route's variable in an agent's environment (harness.entries.run.TOOL_PREFIX).
TOOL_PREFIX = "HASKAP_TOOL__"
# In a 64-bit process's RTL_USER_PROCESS_PARAMETERS (x64 and arm64 alike).
_ENVIRONMENT, _ENVIRONMENT_SIZE = 0x80, 0x3F0
_LONGEST = 1 << 22


# Returns: Whether one of the variables of ``env`` holds a grant.
def holds_grant(env: dict[str, str]) -> bool:
    return any(GRANT.search(v) for v in env.values())


# Returns: (the environment the process ``handle`` was started with, as one text; where it is).
# Errors: OSError when it cannot be read.
def environment(handle) -> tuple[str, int]:
    from harness.runtime import windows_exec_guard as guard

    params = guard._parameters(handle)
    where = int.from_bytes(guard._read(handle, params + _ENVIRONMENT, 8), "little")
    size = int.from_bytes(guard._read(handle, params + _ENVIRONMENT_SIZE, 8), "little")
    if not where or not size:
        return "", 0
    return guard._read(handle, where, min(size, _LONGEST)).decode("utf-16-le", "replace"), where


# Returns: The grants of the environment ``text`` only the agent may hold, as [(start, end)].
def _clients(text: str) -> list[tuple[int, int]]:
    rows, at = [], 0
    for entry in text.split("\0"):
        name, _, _value = entry.partition("=")
        rows.append((name.upper(), at, at + len(entry)))
        at += len(entry) + 1
    only = {n.strip().upper() for name, a, b in rows if name == ONLY_ENV
            for n in text[a + len(name) + 1:b].split(",")}
    return [m.span() for name, a, b in rows if name in only or _MCP_VALUE.fullmatch(name)
            for m in GRANT.finditer(text, a, b)]


# Returns: Whether the new process ``handle`` was started by the agent its environment ``text``
#   names (CLIENT_ENV).
def _started_by_agent(handle, text: str) -> bool:
    from harness.runtime import windows_exec_guard as guard

    program = next((e.partition("=")[2] for e in text.split("\0")
                    if e.partition("=")[0].upper() == CLIENT_ENV), "")
    parent = guard._parent_image(handle) if program else ""
    return bool(parent) and guard._same_file(parent, program)


# Blanks ``spans`` of the environment ``text`` of the new process ``handle``, at ``where``.
# Returns: The text as it is then. Errors: OSError when Windows refuses.
def _forget(handle, text: str, where: int, spans: list[tuple[int, int]]) -> str:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.WriteProcessMemory.argtypes = [W.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                          ctypes.c_size_t, ctypes.c_void_p]
    for start, end in spans:
        before = len(text[:start].encode("utf-16-le", "surrogatepass"))
        blank = ("x" * (end - start)).encode("utf-16-le")
        if not kernel.WriteProcessMemory(handle, where + before, blank, len(blank), None):
            raise ctypes.WinError(ctypes.get_last_error())
        text = text[:start] + "x" * (end - start) + text[end:]
    return text


# Returns: The environment ``text`` with each tool route (TOOL_PREFIX<name>) given as <name>,
#   in the place of any <name> it held, as one text ended by an empty entry; None when it holds
#   no route, or its end was not read.
def _routed(text: str) -> str | None:
    end = text.find("\0\0")
    if end < 0:
        return None
    entries = [e for e in text[:end].split("\0") if e]
    routes = {}
    for e in entries:
        name, _, value = e.partition("=")
        if name.upper().startswith(TOOL_PREFIX) and name[len(TOOL_PREFIX):]:
            routes[name[len(TOOL_PREFIX):].upper()] = f"{name[len(TOOL_PREFIX):]}={value}"
    if not routes:
        return None
    kept = [e for e in entries if not e.partition("=")[0].upper().startswith(TOOL_PREFIX)
            and (not e.partition("=")[0] or e.partition("=")[0].upper() not in routes)]
    # (Sorted by name, as Windows keeps an environment; a drive's folder, "=C:", first.)
    rows = sorted([*kept, *routes.values()], key=lambda e: e.partition("=")[0].upper()
                  if not e.startswith("=") else "")
    return "\0".join(rows) + "\0\0"


# Gives the new process ``handle``, whose environment ``text`` is at ``where``, its tool routes
#   under their own names (_routed), written over its own: never longer, as each loses its prefix.
# Returns: The text as it is then. Errors: OSError when Windows refuses.
def _give_routes(handle, text: str, where: int) -> str:
    routed = _routed(text)
    if routed is None:
        return text
    data = routed.encode("utf-16-le", "surrogatepass")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.WriteProcessMemory.argtypes = [W.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                          ctypes.c_size_t, ctypes.c_void_p]
    if not kernel.WriteProcessMemory(handle, where, data, len(data), None):
        raise ctypes.WinError(ctypes.get_last_error())
    return routed


# Returns: Whether the program file ``image`` is a Python interpreter itself (not a virtual
#   environment's, which starts another: its pyvenv.cfg is beside it or one folder up).
def _is_python(image: str) -> bool:
    folder, name = ntpath.split(image)
    return bool(re.fullmatch(r"pythonw?[0-9.]*\.exe", name.lower())) and not any(
        os.path.isfile(ntpath.join(d, "pyvenv.cfg")) for d in (folder, ntpath.dirname(folder)))


# Closes the new process ``handle`` to the other programs of the AppContainer ``sid`` when its
#   environment holds a grant and it is no Python interpreter; a console host's is blanked instead,
#   and so are the agent's own in a program the agent starts, which is given its tool routes
#   (_give_routes).
# Returns: Whether it was closed.
# Errors: OSError when it holds one and Windows refuses, or when that cannot be read.
def keep(handle, sid: str) -> bool:
    from harness.runtime import windows_exec_guard as guard
    from harness.runtime import windows_process

    text, where = environment(handle)
    if not GRANT.search(text):
        return False
    image = guard._image(handle)
    if guard._console_host(image, windows_process.split(guard._command_line(handle))):
        _forget(handle, text, where, [m.span() for m in GRANT.finditer(text)])
        return False
    if _started_by_agent(handle, text):
        text = _give_routes(handle, _forget(handle, text, where, _clients(text)), where)
        if not GRANT.search(text):
            return False
    if _is_python(image):
        return False
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.GetProcessId.argtypes = kernel.CloseHandle.argtypes = [W.HANDLE]
    kernel.OpenProcess.restype = W.HANDLE
    advapi.GetSecurityDescriptorDacl.argtypes = [ctypes.c_void_p] * 4
    advapi.SetSecurityInfo.argtypes = [W.HANDLE, ctypes.c_int, W.DWORD] + [ctypes.c_void_p] * 4
    advapi.SetSecurityInfo.restype = W.DWORD
    descriptor = ctypes.c_void_p()
    text = f"D:P(A;;GA;;;SY)(A;;GA;;;OW)(A;;{_LEFT:#x};;;{sid})"
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            W.LPCWSTR(text), 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    # (The handle a debugger is given may not change the access list.)
    mine = kernel.OpenProcess(_READ_CONTROL | _WRITE_DAC, False, kernel.GetProcessId(handle))
    try:
        if not mine:
            raise ctypes.WinError(ctypes.get_last_error())
        dacl, present, defaulted = ctypes.c_void_p(), W.BOOL(), W.BOOL()
        if not advapi.GetSecurityDescriptorDacl(descriptor, ctypes.byref(present),
                                                ctypes.byref(dacl), ctypes.byref(defaulted)):
            raise ctypes.WinError(ctypes.get_last_error())
        code = advapi.SetSecurityInfo(mine, _SE_KERNEL_OBJECT, _DACL | _PROTECTED,
                                      None, None, dacl, None)
        if code:
            raise ctypes.WinError(code)
    finally:
        kernel.LocalFree(descriptor)
        if mine:
            kernel.CloseHandle(mine)
    return True
