# adapters/roo_cli_adapter/shim/windows_wmic.py
# Purpose: The `wmic` Roo Code CLI finds on its PATH on Windows. After every command it runs, the
#   Roo Code extension lists the command's processes with ps-tree 1.2.0 (its ExecaTerminalProcess),
#   which on Windows starts `wmic.exe PROCESS GET Name,ProcessId,ParentProcessId,Status` with no
#   handler for a failed start: on a Windows without WMIC (Windows 11 24H2 and later, where it is
#   an optional feature, off) that start fails, Node throws the error, and Roo Code's print mode
#   stops with status 1 at its first command. This program answers that one query as WMIC
#   does: a header, then one row per process of this PC that Windows lets it list (its
#   Toolhelp snapshot: name, process id, parent's id; Status, always empty in WMIC's answer),
#   the columns in WMIC's order (by name) and widths. Any other query is answered as WMIC
#   answers one it does not know, on standard error, with status 1 (Roo Code's other use of it,
#   its operating system's name for its prompt, then asks PowerShell, as it does without WMIC).
#   It changes nothing and reads nothing else.
# Used by: the wmic.exe adapters/roo_cli_adapter/runner.py writes on Windows (write_wmic),
#   inside the entry's jail; tests/entries/test_roo_cli_adapter.py. Standard library only.

from __future__ import annotations

import ctypes
import sys

# The properties this answers, as WMIC names them, each with its value of a process
# (name, process id, parent's id).
PROPERTIES = {"name": ("Name", lambda p: p[0]),
              "parentprocessid": ("ParentProcessId", lambda p: str(p[2])),
              "processid": ("ProcessId", lambda p: str(p[1])),
              "status": ("Status", lambda p: "")}


# Returns: The properties ``args`` (wmic's arguments) asks for, in WMIC's column order (by
#   name), or None when they are not `PROCESS GET <properties>` with properties this answers.
def asked(args: list[str]) -> list[str] | None:
    if len(args) != 3 or args[0].lower() != "process" or args[1].lower() != "get":
        return None
    names = [n.strip().lower() for n in args[2].split(",")]
    if not names or any(n not in PROPERTIES for n in names):
        return None
    return sorted(set(names), key=lambda n: PROPERTIES[n][0])


# Returns: [(name, process id, parent's id)] of each process Windows lets this one list (its
#   Toolhelp snapshot); [] when it lets it list none.
def processes() -> list[tuple[str, int, int]]:
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        return []
    out: list[tuple[str, int, int]] = []
    try:
        e = Entry()
        e.dwSize = ctypes.sizeof(Entry)
        ok = k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            out.append((e.szExeFile, int(e.th32ProcessID), int(e.th32ParentProcessID)))
            ok = k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        k32.CloseHandle(snap)
    return out


# Returns: WMIC's answer to a query for ``names`` (asked) about ``procs``: a header and a row a
#   process, each column as wide as its widest value and two spaces, then an empty line.
def table(names: list[str], procs: list[tuple[str, int, int]]) -> str:
    heads = [PROPERTIES[n][0] for n in names]
    rows = [[PROPERTIES[n][1](p) for n in names] for p in procs]
    widths = [max([len(h), *(len(r[i]) for r in rows)]) + 2 for i, h in enumerate(heads)]
    lines = ["".join(v.ljust(w) for v, w in zip(row, widths)) for row in (heads, *rows)]
    return "\r\n".join(lines) + "\r\n\r\n"


# Answers wmic's arguments ``args``: the table for a query this answers, on standard output
# (UTF-8); for any other, WMIC's kind of error on standard error.
# Returns: its exit status (0, or 1 for a query it does not answer).
def main(args: list[str]) -> int:
    names = asked(args)
    if names is None:
        sys.stderr.write("ERROR:\nDescription = Haskap's wmic answers only PROCESS GET with "
                         "Name, ProcessId, ParentProcessId and Status.\n")
        return 1
    sys.stdout.buffer.write(table(names, processes()).encode("utf-8", "replace"))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
