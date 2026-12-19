# adapters/codex_security_adapter/shim/haskap_private_folder.py
# Purpose: Codex Security's check that its private folders are the person's alone, as it can be
#   made inside Haskap's Windows jail (an AppContainer). Before it uses its credential home, a
#   staging folder or a folder of captures it reads, in PowerShell, the access list of the folder,
#   of each folder above it and of everything in it, and refuses one that lets in anyone but the
#   person, SYSTEM and the Administrators; a folder that inherits its list it closes with icacls
#   first. In the jail that cannot be answered as it asks: the jail may look at the folders above
#   its own but not read their access lists, may not change a list, and is itself an identity of
#   its own (the container's) in the list of every folder it is given. So shim/
#   haskap_private_folders.cjs answers those calls, and no other, with this program:
#   * read PATH RECORD: prints what its script prints, the access list of each folder above PATH
#     from the drive down, of PATH and of everything in it, each read as it is, or, where the jail
#     may not read it, as Haskap's runner read it outside just before the run (RECORD, a file the
#     jail cannot change). One thing alone is left out: the entry of the jail this runs in, which
#     is Codex Security itself. Any other identity is printed, and Codex Security judges it.
#   * protect PATH: gives the new, empty folder PATH a list of its own (the person, SYSTEM, the
#     Administrators and this jail, nothing inherited) by making it again with that list.
#   * make PATH: makes the folder PATH with that list; prints the Windows error (0 for none).
#   Whatever it cannot read or do ends it with an error, and Codex Security then refuses to run.
# Used by: adapters/codex_security_adapter/shim/haskap_private_folders.cjs (in the jail);
#   adapters/codex_security_adapter/runner.py (``record``, outside it);
#   tests/entries/test_codex_security_adapter.py. Windows only; standard library only.

import ctypes
import json
import os
import re
import stat
import sys
from ctypes import wintypes

OWNER_GROUP_DACL = 0x1 | 0x2 | 0x4
# The rights a jail has on a folder it may write (harness.runtime.windows_sandbox ace_plan).
JAIL_WRITE = 0x1301BF
CHANGED = 2        # its script's own exit code for "something in the folder changed: read again"
COMPLETE = "CODEX_SECURITY_ACL_COMPLETE:"


# Returns: The Windows functions this uses, with their types.
def _api():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    ptr = ctypes.POINTER(ctypes.c_void_p)
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CreateDirectoryW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p]
    adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                     ctypes.POINTER(wintypes.HANDLE)]
    adv.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ptr]
    adv.GetNamedSecurityInfoW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD,
                                          ptr, ptr, ptr, ptr, ptr]
    adv.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ptr, ctypes.c_void_p]
    adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ptr, ctypes.c_void_p]
    return k32, adv


# Returns: The SID this process's token names as ``what`` (1: its user; 31: its AppContainer),
#   "" for none.
def _token_sid(what: int) -> str:
    k32, adv = _api()
    token = wintypes.HANDLE()
    if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        need = wintypes.DWORD()
        adv.GetTokenInformation(token, what, None, 0, ctypes.byref(need))
        buf = ctypes.create_string_buffer(max(need.value, 8))
        if not adv.GetTokenInformation(token, what, buf, len(buf), ctypes.byref(need)):
            raise ctypes.WinError(ctypes.get_last_error())
        sid = ctypes.c_void_p.from_buffer(buf).value
        if not sid:
            return ""
        out = ctypes.c_void_p()
        if not adv.ConvertSidToStringSidW(sid, ctypes.byref(out)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.wstring_at(out.value)
        finally:
            k32.LocalFree(out)
    finally:
        k32.CloseHandle(token)


# Returns: The owner, group and access list of ``path`` as SDDL, as PowerShell's Get-Acl gives it.
# Errors: OSError when it cannot be read.
def descriptor(path: str) -> str:
    k32, adv = _api()
    sd, out = ctypes.c_void_p(), ctypes.c_void_p()
    none = [ctypes.byref(ctypes.c_void_p()) for _ in range(4)]
    status = adv.GetNamedSecurityInfoW(path, 1, OWNER_GROUP_DACL, *none, ctypes.byref(sd))
    if status:
        raise ctypes.WinError(status)
    try:
        if not adv.ConvertSecurityDescriptorToStringSecurityDescriptorW(
                sd, 1, OWNER_GROUP_DACL, ctypes.byref(out), None):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.wstring_at(out.value)
        finally:
            k32.LocalFree(out)
    finally:
        k32.LocalFree(sd)


# Returns: ``sddl`` without the allow entries of the container ``sid`` (none when it is "").
def without(sddl: str, sid: str) -> str:
    return re.sub(rf"\(A;[^;()]*;[^;()]*;;;{re.escape(sid)}\)", "", sddl) if sid else sddl


# Returns: ``path`` as the record names it: absolute, with no \\?\ and in lower case.
def _key(path: str) -> str:
    return os.path.normcase(os.path.abspath(path.removeprefix("\\\\?\\")))


# Returns: The folders above ``path``, its drive's root first.
def above(path: str) -> list[str]:
    out, at = [], os.path.abspath(path.removeprefix("\\\\?\\"))
    while os.path.dirname(at) != at:
        at = os.path.dirname(at)
        out.append(at)
    return out[::-1]


# Writes to ``target`` the access list of the folder ``path`` and of each one above it, for a
# jail that may not read them itself (called outside it).
# Errors: OSError when one cannot be read.
def record(path: str, target) -> None:
    with open(target, "w", encoding="utf-8") as fh:
        json.dump({_key(p): descriptor(p) for p in [*above(path), path]}, fh)


# Prints what Codex Security's own script prints of ``path`` (see above).
# Returns: The exit code: 0, or CHANGED.
def read(path: str, recorded: str) -> int:
    with open(recorded, encoding="utf-8") as fh:
        outside = json.load(fh)
    me, count = _token_sid(31), 0
    for folder in above(path):
        try:
            got = without(descriptor(folder), me)
        except PermissionError:
            if _key(folder) not in outside:
                raise
            got = outside[_key(folder)]
        print(got)
        count += 1
    todo = [path]
    print(without(descriptor(path), me))
    count += 1
    while todo:
        try:
            with os.scandir(todo.pop()) as entries:
                held = list(entries)
            for e in held:
                st = e.stat(follow_symlinks=False)
                if getattr(st, "st_reparse_tag", 0) in (stat.IO_REPARSE_TAG_SYMLINK,
                                                        stat.IO_REPARSE_TAG_MOUNT_POINT):
                    sys.stderr.write("Windows credential home contains a symbolic link or "
                                     "junction\n")
                    return 1
                print(without(descriptor(e.path), me))
                count += 1
                if stat.S_ISDIR(st.st_mode):
                    todo.append(e.path)
        except FileNotFoundError:
            return CHANGED
    print(f"{COMPLETE}{count}")
    return 0


# Returns: The Windows error (0 for none) of making the folder ``path`` with a list of its own:
#   the person, SYSTEM, the Administrators and this jail, inherited by what is put in it.
def make(path: str) -> int:
    k32, adv = _api()
    me = _token_sid(31)
    sddl = (f"D:P(A;OICI;FA;;;{_token_sid(1)})(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)"
            + (f"(A;OICI;{JAIL_WRITE:#x};;;{me})" if me else ""))
    sd = ctypes.c_void_p()
    if not adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(sd),
                                                                    None):
        return ctypes.get_last_error()

    class Attributes(ctypes.Structure):
        _fields_ = [("length", wintypes.DWORD), ("descriptor", ctypes.c_void_p),
                    ("inherit", wintypes.BOOL)]

    try:
        attrs = Attributes(ctypes.sizeof(Attributes), sd, False)
        return 0 if k32.CreateDirectoryW(path, ctypes.byref(attrs)) else ctypes.get_last_error()
    finally:
        k32.LocalFree(sd)


# Gives the empty folder ``path`` a list of its own (``make``).
# Errors: OSError when it is not empty or cannot be made again.
def protect(path: str) -> None:
    os.rmdir(path)  # (refused when it holds anything, or is not a folder)
    error = make(path)
    if error:
        raise ctypes.WinError(error)


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    what, path, *rest = argv
    if what == "read":
        return read(path, rest[0])
    if what == "protect":
        protect(path)
        return 0
    if what == "make":
        print(make(path))
        return 0
    return 64


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
