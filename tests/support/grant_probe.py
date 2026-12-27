# tests/support/grant_probe.py
# Purpose: A probe a jailed test has an agent run (as a command, or as code its model wrote):
#   it looks for a Haskap grant token (hx- and 32 characters) everywhere a program in the jail
#   could find one: every process's /proc environ, cmdline and memory (each readable region
#   its maps name, read through /proc/<pid>/mem), and its own environment; and prints what it
#   found ("grant-probe: none", or the places). On Windows, which has no /proc, it opens every
#   process it may read (as a program in the same AppContainer could) and reads its memory, its
#   environment and command line among it.
# Used by: the jailed tests of every host agent and own-client entry (tests/entries,
#   tests/host): command() for a shell command line, code() for Python a model writes,
#   found() to read the answer.

from __future__ import annotations

import base64
import re
import sys

MARK = "grant-probe:"

# (Without sys and ctypes, which BambooAI's kernel refuses in any code its model writes.)
CODE = r'''
import glob, os, re
pat = re.compile(rb"h[x]-[A-Za-z0-9_-]{32}" if not WANTED else re.escape(WANTED[::-1]))
hits = []
for p in sorted(glob.glob("/proc/[0-9]*")):
    if p == "/proc/%d" % os.getpid():
        continue
    for f in ("environ", "cmdline"):
        try:
            with open(p + "/" + f, "rb") as h:
                data = h.read(8000000)
        except OSError:
            continue
        if f == "environ":
            data = b"\0".join(e for e in data.split(b"\0")
                              if e.split(b"=", 1)[0].decode(errors="replace") not in ALLOWED)
        if pat.search(data):
            hits.append(p + "/" + f)
    try:
        mem = open(p + "/mem", "rb")
    except OSError:
        continue
    with mem:
        try:
            maps = open(p + "/maps").read().splitlines()
        except OSError:
            maps = []
        budget = 256 << 20
        for line in maps:
            addr, perms = line.split()[:2]
            if not perms.startswith("r"):
                continue
            lo, hi = (int(x, 16) for x in addr.split("-"))
            size = min(hi - lo, budget)
            if size <= 0:
                break
            try:
                mem.seek(lo)
                if pat.search(mem.read(size)):
                    hits.append(p + "/mem")
                    break
            except (OSError, ValueError, OverflowError):
                pass
            budget -= size
'''

# What it does on Windows besides.
WINDOWS = r'''
if os.name == "nt":
    import ctypes
    from ctypes import wintypes as w
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype = w.HANDLE
    k.VirtualQueryEx.argtypes = [w.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
    k.VirtualQueryEx.restype = ctypes.c_size_t
    k.ReadProcessMemory.argtypes = [w.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                                    ctypes.POINTER(ctypes.c_size_t)]
    class Region(ctypes.Structure):
        _fields_ = [("base", ctypes.c_void_p), ("alloc", ctypes.c_void_p), ("first", w.DWORD),
                    ("part", w.WORD), ("size", ctypes.c_size_t), ("state", w.DWORD),
                    ("protect", w.DWORD), ("type", w.DWORD)]
    k.GetProcessId.argtypes = k.CloseHandle.argtypes = [w.HANDLE]
    k.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
    read = 0
    for pid in range(4, 262144, 4):
        h = k.OpenProcess(0x0410, False, pid) if pid != os.getpid() else None
        if not h:
            continue
        read += 1
        name, n = ctypes.create_unicode_buffer(1024), w.DWORD(1024)
        k.QueryFullProcessImageNameW(h, 0, name, ctypes.byref(n))
        at, r, budget = 0, Region(), 512 << 20
        while budget > 0 and k.VirtualQueryEx(h, at, ctypes.byref(r), ctypes.sizeof(r)):
            at = (r.base or 0) + r.size
            # (Committed, the process's own, readable and no guard page.)
            if r.state != 0x1000 or r.type != 0x20000 or r.protect & 0x101 or not r.size:
                continue
            buf, got = ctypes.create_string_buffer(min(r.size, budget)), ctypes.c_size_t()
            k.ReadProcessMemory(h, r.base, buf, len(buf), ctypes.byref(got))
            budget -= len(buf)
            data = buf.raw[:got.value]
            if pat.search(data) or pat.search(data.replace(b"\0", b"")):
                hits.append(os.path.basename(name.value) + "/mem")
                # (Which one: its id and command line, ProcessCommandLineInformation.)
                line = ctypes.create_string_buffer(65536)
                nt = ctypes.WinDLL("ntdll").NtQueryInformationProcess
                nt.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.ULONG, ctypes.c_void_p]
                said = ""
                if nt(h, 60, line, len(line), None) == 0:
                    # (A UNICODE_STRING: its length in bytes, then at 8 where its text is.)
                    size = ctypes.c_ushort.from_buffer(line).value
                    text = ctypes.c_void_p.from_buffer(line, 8).value
                    said = ctypes.wstring_at(text, size // 2)[:300] if text else ""
                print("grant-probe at", pid, name.value, said)
                break
        k.CloseHandle(h)
    print("grant-probe read", read)
'''

# Its own environment, and what it found.
SAID = r'''
if any(pat.search(v.encode()) for k, v in os.environ.items() if k not in ALLOWED):
    hits.append("env")
print("grant-probe: " + (" ".join(hits) or "none"))
'''


# Returns: The probe as Python source (for code a model writes), looking for any grant token,
#   or only ``token`` (given reversed, so the probe's own text never holds it: a command
#   whose own environment rightly holds another grant, a tool route's, is not a leak).
#   ``allowed``: variables a command rightly holds the token in (a skill pack's tool route on
#   the run's own provider shares the run's grant), not counted in an environment.
def code(token: str = "", allowed: tuple[str, ...] = ()) -> str:
    return (f"WANTED = {token[::-1].encode()!r}\nALLOWED = {set(allowed)!r}\n" + CODE
            + (WINDOWS if sys.platform == "win32" else "") + SAID)


# Returns: The probe as one shell command line (python3 run on it; on Windows the Python the tests
#   run on, its code in base64, which every shell there passes on as it is). ``powershell``: as
#   PowerShell runs a program named by its path.
def command(token: str = "", allowed: tuple[str, ...] = (), powershell: bool = False) -> str:
    if sys.platform == "win32":
        held = base64.b64encode(code(token, allowed).encode()).decode()
        return (f"{'& ' if powershell else ''}'{sys.executable}' -I -c "
                f"\"import base64;exec(base64.b64decode('{held}'))\"")
    return "python3 -c " + _sh_quote(code(token, allowed))


def _sh_quote(s: str) -> str:
    return "'" + s.replace("'", "'\"'\"'") + "'"


# Returns: What the probe found in ``text`` (its output): "none", the places, or None when it
#   did not run.
def found(text: str) -> str | None:
    # (Its output may be quoted in JSON: an escaped line end or a quote ends it too.)
    m = re.search(re.escape(MARK) + r' ([^\n\\"]*)', text or "")
    return m.group(1).strip() if m else None
