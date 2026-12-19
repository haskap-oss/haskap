# harness/runtime/windows_sandbox.py
# Purpose: The Win32 layer of Haskap's native Windows sandbox, through ctypes only: an
#   AppContainer profile per launch (no capabilities: no network, none of the user's files),
#   access-list entries for its SID on exactly the paths a jail is given (and taken off again),
#   a job object holding every process of the launch (killed when the job is closed, with
#   memory, process-count and desktop limits), the start of a program inside both, pause,
#   resume and stop of a whole job (also by name, from another process), and the readiness
#   probe (``available``) that runs real controls in a real AppContainer before anything is
#   allowed to run.
# Used by: harness.runtime.windows_launch (the trusted launcher a jail starts through),
#   harness.runtime.windows_jail, the broker (job_pids / job_signal), and
#   tests/native_runtime/test_windows_sandbox.py (with the Win32 layer faked).
#
# Everything Windows-only is loaded on first use (``_api``), so this module imports anywhere;
# off Windows ``problem`` says so and nothing else can be called. Every Win32 call has explicit
# argument and result types sized for 64-bit Windows (a HANDLE is a pointer, SIZE_T is size_t),
# and every failure is a WindowsSandboxError naming the call and Windows' own message.
#
# What the probe proves is what the design rests on, and it refuses with the first control
# that fails, never approximating: see ``CONTROLS``. Every control passes on a real Windows 11
# PC (build 26300, x64); not yet run on Windows 10 or on Arm.

from __future__ import annotations

import contextlib
import ctypes
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field

ONLY_WINDOWS = "Windows sandboxing is only on Windows"
PROFILE_PREFIX = "haskap.jail."
# Windows 10 1809: the first with AppContainer job lists, AF_UNIX and the loopback filter.
MIN_BUILD = 17763
PROBE_TIMEOUT = 60.0

# ---- Win32 types, sized for 64-bit Windows (LLP64): never c_long / c_ulong for pointers ----
HANDLE = ctypes.c_void_p
LPVOID = ctypes.c_void_p
PSID = ctypes.c_void_p
PACL = ctypes.c_void_p
DWORD = ctypes.c_uint32
WORD = ctypes.c_uint16
BOOL = ctypes.c_int32
UINT = ctypes.c_uint32
HRESULT = ctypes.c_int32
NTSTATUS = ctypes.c_int32
SIZE_T = ctypes.c_size_t
ULONG_PTR = ctypes.c_size_t
LARGE_INTEGER = ctypes.c_int64
ULONGLONG = ctypes.c_uint64
LPCWSTR = ctypes.c_wchar_p
SOCKET = ctypes.c_size_t
INVALID_SOCKET = (1 << (ctypes.sizeof(SOCKET) * 8)) - 1

# ---- Access rights and access-list values ----
FILE_GENERIC_READ = 0x00120089
FILE_GENERIC_EXECUTE = 0x001200A0
FILE_GENERIC_WRITE = 0x00120116
FILE_DELETE_CHILD = 0x00000040
DELETE = 0x00010000
GRANT_ACCESS = 1
NO_INHERITANCE = 0
SUB_CONTAINERS_AND_OBJECTS_INHERIT = 0x3     # OBJECT_INHERIT_ACE | CONTAINER_INHERIT_ACE
ACCESS_ALLOWED_ACE_TYPE, ACCESS_DENIED_ACE_TYPE = 0, 1
INHERIT_ONLY_ACE = 0x8
INHERITED_ACE = 0x10
ACL_REVISION = 2
SDDL_REVISION_1 = 1
# Accesses that take access away rather than give it. Windows does not apply a deny entry that
# names an AppContainer's SID (seen on a real Windows 11 PC: such an entry on a folder, or on
# the file itself, left both readable), so these are made of allow entries only: the path's
# access list is protected from inheritance, without the container's entries, and with only
# what the access leaves it (``protected_aces``); the list it had is restored on revoke.
PROTECTING = ("deny", "seal", "pin")
SE_FILE_OBJECT = 1
DACL_SECURITY_INFORMATION = 0x4
PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
UNPROTECTED_DACL_SECURITY_INFORMATION = 0x20000000
SE_DACL_PROTECTED = 0x1000
SE_DACL_AUTO_INHERITED = 0x0400
TRUSTEE_IS_SID = 0
ACL_SIZE_INFORMATION_CLASS = 2

# ---- Jobs and processes ----
JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x00000400
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_UILIMIT_READCLIPBOARD = 0x00000002
JOB_OBJECT_UILIMIT_WRITECLIPBOARD = 0x00000004
JOB_OBJECT_UILIMIT_SYSTEMPARAMETERS = 0x00000008
JOB_OBJECT_UILIMIT_DISPLAYSETTINGS = 0x00000010
JOB_OBJECT_UILIMIT_GLOBALATOMS = 0x00000020
JOB_OBJECT_UILIMIT_DESKTOP = 0x00000040
JOB_OBJECT_UILIMIT_EXITWINDOWS = 0x00000080
JOB_OBJECT_UILIMIT_HANDLES = 0x00000001
UI_RESTRICTIONS = (JOB_OBJECT_UILIMIT_DESKTOP | JOB_OBJECT_UILIMIT_GLOBALATOMS
                   | JOB_OBJECT_UILIMIT_READCLIPBOARD | JOB_OBJECT_UILIMIT_WRITECLIPBOARD
                   | JOB_OBJECT_UILIMIT_SYSTEMPARAMETERS | JOB_OBJECT_UILIMIT_DISPLAYSETTINGS
                   | JOB_OBJECT_UILIMIT_EXITWINDOWS | JOB_OBJECT_UILIMIT_HANDLES)
JobObjectBasicProcessIdList = 3
JobObjectBasicUIRestrictions = 4
JobObjectExtendedLimitInformation = 9
JOB_OBJECT_ASSIGN_PROCESS = 0x0001
JOB_OBJECT_SET_ATTRIBUTES = 0x0002
JOB_OBJECT_QUERY = 0x0004
JOB_OBJECT_TERMINATE = 0x0008
JOB_OBJECT_ALL_ACCESS = 0x1F001F
DEBUG_PROCESS = 0x00000001
CREATE_SUSPENDED = 0x00000004
CREATE_UNICODE_ENVIRONMENT = 0x00000400
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
CREATE_NO_WINDOW = 0x08000000
STARTF_USESTDHANDLES = 0x00000100
PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009
PROC_THREAD_ATTRIBUTE_JOB_LIST = 0x0002000D
PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016
# The internetClient capability: connections out to the internet, and nothing else.
INTERNET_SID = "S-1-15-3-1"
SE_GROUP_ENABLED = 0x00000004
PROCESS_TERMINATE = 0x0001
PROCESS_SUSPEND_RESUME = 0x0800
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SYNCHRONIZE = 0x00100000
FILE_READ_ATTRIBUTES = 0x0080
FILE_LIST_DIRECTORY = 0x0001
DUPLICATE_SAME_ACCESS = 0x2
HANDLE_FLAG_INHERIT = 0x1
STD_HANDLES = (-10, -11, -12)                # STD_INPUT_HANDLE, STD_OUTPUT_HANDLE, STD_ERROR
INFINITE = 0xFFFFFFFF
WAIT_OBJECT_0, WAIT_TIMEOUT = 0x0, 0x102
WAIT_ABANDONED = 0x80
STILL_ACTIVE = 259
ERROR_ACCESS_DENIED = 5
ERROR_INVALID_PARAMETER = 87
ERROR_INSUFFICIENT_BUFFER = 122
ERROR_MORE_DATA = 234
ERROR_ALREADY_EXISTS = 183
HRESULT_ALREADY_EXISTS = -2147024713          # HRESULT_FROM_WIN32(ERROR_ALREADY_EXISTS)
HRESULT_NOT_FOUND = -2147024894               # HRESULT_FROM_WIN32(ERROR_FILE_NOT_FOUND)
MAPPINGS_KEY = (r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion"
                r"\AppContainer\Mappings")


class WindowsSandboxError(OSError):
    pass


# Returns: The error for Win32 call ``name`` that failed with Windows error ``code``, carrying
#   Windows' own message and (on Windows) the code as ``winerror``.
def _error(name: str, code: int, path: str | None = None) -> WindowsSandboxError:
    text = ctypes.FormatError(code).strip() if hasattr(ctypes, "FormatError") else ""
    return WindowsSandboxError(0, f"{name} failed: {text or 'error'} ({code:#x})", path, code)


# ---- Structures (plain ctypes: they import, and have their Windows sizes, on 64-bit Linux) ----
class IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ULONGLONG) for n in ("ReadOperationCount", "WriteOperationCount",
                                        "OtherOperationCount", "ReadTransferCount",
                                        "WriteTransferCount", "OtherTransferCount")]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", LARGE_INTEGER), ("PerJobUserTimeLimit", LARGE_INTEGER),
                ("LimitFlags", DWORD), ("MinimumWorkingSetSize", SIZE_T),
                ("MaximumWorkingSetSize", SIZE_T), ("ActiveProcessLimit", DWORD),
                ("Affinity", ULONG_PTR), ("PriorityClass", DWORD), ("SchedulingClass", DWORD)]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", IO_COUNTERS), ("ProcessMemoryLimit", SIZE_T),
                ("JobMemoryLimit", SIZE_T), ("PeakProcessMemoryUsed", SIZE_T),
                ("PeakJobMemoryUsed", SIZE_T)]


class JOBOBJECT_BASIC_UI_RESTRICTIONS(ctypes.Structure):
    _fields_ = [("UIRestrictionsClass", DWORD)]


class SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", PSID), ("Attributes", DWORD)]


class SECURITY_CAPABILITIES(ctypes.Structure):
    _fields_ = [("AppContainerSid", PSID), ("Capabilities", ctypes.POINTER(SID_AND_ATTRIBUTES)),
                ("CapabilityCount", DWORD), ("Reserved", DWORD)]


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [("cb", DWORD), ("lpReserved", LPCWSTR), ("lpDesktop", LPCWSTR),
                ("lpTitle", LPCWSTR), ("dwX", DWORD), ("dwY", DWORD), ("dwXSize", DWORD),
                ("dwYSize", DWORD), ("dwXCountChars", DWORD), ("dwYCountChars", DWORD),
                ("dwFillAttribute", DWORD), ("dwFlags", DWORD), ("wShowWindow", WORD),
                ("cbReserved2", WORD), ("lpReserved2", LPVOID), ("hStdInput", HANDLE),
                ("hStdOutput", HANDLE), ("hStdError", HANDLE)]


class STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", LPVOID)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", HANDLE), ("hThread", HANDLE), ("dwProcessId", DWORD),
                ("dwThreadId", DWORD)]


class TRUSTEE_W(ctypes.Structure):
    _fields_ = [("pMultipleTrustee", LPVOID), ("MultipleTrusteeOperation", ctypes.c_int),
                ("TrusteeForm", ctypes.c_int), ("TrusteeType", ctypes.c_int),
                ("ptstrName", LPVOID)]


class EXPLICIT_ACCESS_W(ctypes.Structure):
    _fields_ = [("grfAccessPermissions", DWORD), ("grfAccessMode", ctypes.c_int),
                ("grfInheritance", DWORD), ("Trustee", TRUSTEE_W)]


class ACL_SIZE_INFORMATION(ctypes.Structure):
    _fields_ = [("AceCount", DWORD), ("AclBytesInUse", DWORD), ("AclBytesFree", DWORD)]


class ACE_HEADER(ctypes.Structure):
    _fields_ = [("AceType", ctypes.c_uint8), ("AceFlags", ctypes.c_uint8), ("AceSize", WORD)]


class SOCKADDR_UN(ctypes.Structure):
    _fields_ = [("sun_family", ctypes.c_uint16), ("sun_path", ctypes.c_char * 108)]


# ---- Loading the Win32 layer ----
_API = None
_API_LOCK = threading.Lock()

# (dll, name, restype, argtypes, check): check is "bool" (nonzero), "handle" (non-null),
# "hresult" (>= 0), "status" (the result is the Windows error, 0 = success) or None (the caller
# looks at the result itself).
_BINDINGS = [
    ("kernel32", "CloseHandle", BOOL, [HANDLE], "bool"),
    ("kernel32", "CreateJobObjectW", HANDLE, [LPVOID, LPCWSTR], "handle"),
    ("kernel32", "OpenJobObjectW", HANDLE, [DWORD, BOOL, LPCWSTR], None),
    ("kernel32", "SetInformationJobObject", BOOL, [HANDLE, ctypes.c_int, LPVOID, DWORD], "bool"),
    ("kernel32", "QueryInformationJobObject", BOOL,
     [HANDLE, ctypes.c_int, LPVOID, DWORD, ctypes.POINTER(DWORD)], None),
    ("kernel32", "TerminateJobObject", BOOL, [HANDLE, UINT], "bool"),
    ("kernel32", "AssignProcessToJobObject", BOOL, [HANDLE, HANDLE], "bool"),
    ("kernel32", "InitializeProcThreadAttributeList", BOOL,
     [LPVOID, DWORD, DWORD, ctypes.POINTER(SIZE_T)], None),
    ("kernel32", "UpdateProcThreadAttribute", BOOL,
     [LPVOID, DWORD, SIZE_T, LPVOID, SIZE_T, LPVOID, ctypes.POINTER(SIZE_T)], "bool"),
    ("kernel32", "DeleteProcThreadAttributeList", None, [LPVOID], None),
    ("kernel32", "CreateProcessW", BOOL,
     [LPCWSTR, ctypes.POINTER(ctypes.c_wchar), LPVOID, LPVOID, BOOL, DWORD, LPVOID, LPCWSTR,
      ctypes.POINTER(STARTUPINFOEXW), ctypes.POINTER(PROCESS_INFORMATION)], "bool"),
    ("kernel32", "ResumeThread", DWORD, [HANDLE], None),
    ("kernel32", "TerminateProcess", BOOL, [HANDLE, UINT], None),
    ("kernel32", "WaitForSingleObject", DWORD, [HANDLE, DWORD], None),
    ("kernel32", "CreateMutexW", HANDLE, [LPVOID, BOOL, LPCWSTR], "handle"),
    ("kernel32", "ReleaseMutex", BOOL, [HANDLE], "bool"),
    ("kernel32", "GetExitCodeProcess", BOOL, [HANDLE, ctypes.POINTER(DWORD)], "bool"),
    ("kernel32", "OpenProcess", HANDLE, [DWORD, BOOL, DWORD], None),
    ("kernel32", "GetCurrentProcess", HANDLE, [], None),
    ("kernel32", "GetStdHandle", HANDLE, [DWORD], None),
    ("kernel32", "DuplicateHandle", BOOL,
     [HANDLE, HANDLE, HANDLE, ctypes.POINTER(HANDLE), DWORD, BOOL, DWORD], "bool"),
    ("kernel32", "SetHandleInformation", BOOL, [HANDLE, DWORD, DWORD], "bool"),
    ("kernel32", "LocalFree", LPVOID, [LPVOID], None),
    ("kernel32", "GetLogicalDrives", DWORD, [], None),
    ("kernel32", "QueryDosDeviceW", DWORD, [LPCWSTR, ctypes.POINTER(ctypes.c_wchar), DWORD], None),
    ("advapi32", "ConvertSidToStringSidW", BOOL, [PSID, ctypes.POINTER(LPVOID)], "bool"),
    ("advapi32", "ConvertStringSidToSidW", BOOL, [LPCWSTR, ctypes.POINTER(PSID)], "bool"),
    ("advapi32", "GetNamedSecurityInfoW", DWORD,
     [LPCWSTR, ctypes.c_int, DWORD, ctypes.POINTER(PSID), ctypes.POINTER(PSID),
      ctypes.POINTER(PACL), ctypes.POINTER(PACL), ctypes.POINTER(LPVOID)], "status"),
    ("advapi32", "SetNamedSecurityInfoW", DWORD,
     [LPCWSTR, ctypes.c_int, DWORD, PSID, PSID, PACL, PACL], "status"),
    ("advapi32", "SetEntriesInAclW", DWORD,
     [ctypes.c_uint32, ctypes.POINTER(EXPLICIT_ACCESS_W), PACL, ctypes.POINTER(PACL)], "status"),
    ("advapi32", "SetFileSecurityW", BOOL, [LPCWSTR, DWORD, LPVOID], "bool"),
    ("advapi32", "InitializeSecurityDescriptor", BOOL, [LPVOID, DWORD], "bool"),
    ("advapi32", "SetSecurityDescriptorDacl", BOOL, [LPVOID, BOOL, PACL, BOOL], "bool"),
    ("advapi32", "SetSecurityDescriptorControl", BOOL, [LPVOID, WORD, WORD], "bool"),
    ("advapi32", "GetSecurityDescriptorControl", BOOL,
     [LPVOID, ctypes.POINTER(WORD), ctypes.POINTER(DWORD)], "bool"),
    ("advapi32", "GetAclInformation", BOOL, [PACL, LPVOID, DWORD, ctypes.c_int], "bool"),
    ("advapi32", "GetAce", BOOL, [PACL, DWORD, ctypes.POINTER(LPVOID)], "bool"),
    ("advapi32", "EqualSid", BOOL, [PSID, PSID], None),
    ("advapi32", "InitializeAcl", BOOL, [LPVOID, DWORD, DWORD], "bool"),
    ("advapi32", "AddAce", BOOL, [PACL, DWORD, DWORD, LPVOID, DWORD], "bool"),
    ("advapi32", "AddAccessAllowedAceEx", BOOL, [PACL, DWORD, DWORD, DWORD, PSID], "bool"),
    ("advapi32", "OpenProcessToken", BOOL, [HANDLE, DWORD, ctypes.POINTER(HANDLE)], "bool"),
    ("advapi32", "GetTokenInformation", BOOL,
     [HANDLE, ctypes.c_int, LPVOID, DWORD, ctypes.POINTER(DWORD)], None),
    ("advapi32", "GetLengthSid", DWORD, [PSID], None),
    ("advapi32", "ConvertSecurityDescriptorToStringSecurityDescriptorW", BOOL,
     [LPVOID, DWORD, DWORD, ctypes.POINTER(LPVOID), ctypes.POINTER(DWORD)], "bool"),
    ("advapi32", "ConvertStringSecurityDescriptorToSecurityDescriptorW", BOOL,
     [LPCWSTR, DWORD, ctypes.POINTER(LPVOID), ctypes.POINTER(DWORD)], "bool"),
    ("advapi32", "GetSecurityDescriptorDacl", BOOL,
     [LPVOID, ctypes.POINTER(BOOL), ctypes.POINTER(PACL), ctypes.POINTER(BOOL)], "bool"),
    ("advapi32", "FreeSid", LPVOID, [PSID], None),
    ("user32", "CreateDesktopW", HANDLE, [LPCWSTR, LPCWSTR, LPVOID, DWORD, DWORD, LPVOID],
     "handle"),
    ("user32", "CloseDesktop", BOOL, [HANDLE], "bool"),
    ("user32", "GetProcessWindowStation", HANDLE, [], "handle"),
    ("user32", "GetUserObjectInformationW", BOOL,
     [HANDLE, ctypes.c_int, LPVOID, DWORD, ctypes.POINTER(DWORD)], "bool"),
    ("userenv", "CreateAppContainerProfile", HRESULT,
     [LPCWSTR, LPCWSTR, LPCWSTR, LPVOID, DWORD, ctypes.POINTER(PSID)], None),
    ("userenv", "DeleteAppContainerProfile", HRESULT, [LPCWSTR], None),
    ("userenv", "DeriveAppContainerSidFromAppContainerName", HRESULT,
     [LPCWSTR, ctypes.POINTER(PSID)], "hresult"),
    ("ntdll", "NtCreateDirectoryObject", NTSTATUS,
     [ctypes.POINTER(HANDLE), DWORD, LPVOID], None),
    ("ntdll", "NtCreateSymbolicLinkObject", NTSTATUS,
     [ctypes.POINTER(HANDLE), DWORD, LPVOID, LPVOID], None),
    ("ntdll", "NtSetInformationProcess", NTSTATUS, [HANDLE, ctypes.c_int, LPVOID, DWORD], None),
    ("ntdll", "NtSuspendProcess", NTSTATUS, [HANDLE], None),
    ("ntdll", "NtResumeProcess", NTSTATUS, [HANDLE], None),
    ("ws2_32", "WSAStartup", ctypes.c_int, [WORD, LPVOID], None),
    ("ws2_32", "WSAGetLastError", ctypes.c_int, [], None),
    ("ws2_32", "socket", SOCKET, [ctypes.c_int, ctypes.c_int, ctypes.c_int], None),
    ("ws2_32", "bind", ctypes.c_int, [SOCKET, LPVOID, ctypes.c_int], None),
    ("ws2_32", "listen", ctypes.c_int, [SOCKET, ctypes.c_int], None),
    ("ws2_32", "accept", SOCKET, [SOCKET, LPVOID, LPVOID], None),
    ("ws2_32", "recv", ctypes.c_int, [SOCKET, LPVOID, ctypes.c_int, ctypes.c_int], None),
    ("ws2_32", "closesocket", ctypes.c_int, [SOCKET], None),
]


def _checker(name: str, kind: str):
    def check(result, _func, _args):
        if kind == "status":
            if result != 0:
                raise _error(name, result)
            return result
        if kind == "hresult":
            if result < 0:
                raise _error(name, result & 0xFFFFFFFF)
            return result
        if not result:
            raise _error(name, ctypes.get_last_error())
        return result
    return check


# Returns: The loaded Win32 functions (one namespace, made once).
# Errors: WindowsSandboxError off Windows; AttributeError/OSError naming a function or library
#   this Windows lacks.
def _api():
    global _API
    if _API is not None:
        return _API
    if sys.platform != "win32":
        raise WindowsSandboxError(0, ONLY_WINDOWS)
    with _API_LOCK:
        if _API is None:
            dlls: dict = {}
            ns = type("Win32", (), {})()
            for dll, name, restype, argtypes, check in _BINDINGS:
                if dll not in dlls:
                    dlls[dll] = ctypes.WinDLL(dll, use_last_error=True)
                fn = getattr(dlls[dll], name)
                fn.restype = restype
                fn.argtypes = argtypes
                if check:
                    fn.errcheck = _checker(name, check)
                setattr(ns, name, fn)
            _API = ns
    return _API


# Returns: Why this computer cannot give the Windows sandbox at all, or "" when it can: Windows
#   10 version 1809 (build 17763) or newer, with every Win32 function the sandbox uses present.
def problem() -> str:
    if sys.platform != "win32":
        return ONLY_WINDOWS
    build = sys.getwindowsversion().build
    if build < MIN_BUILD:
        return (f"Windows sandboxing needs Windows 10 version 1809 or newer (this is build "
                f"{build})")
    try:
        _api()
    except (AttributeError, OSError) as exc:
        return f"a Windows function the sandbox needs is missing: {exc}"
    return ""


# ---- SIDs ----
# Returns: The SID at ``psid`` as an "S-1-..." string.
def _sid_string(psid: int) -> str:
    api = _api()
    out = LPVOID()
    api.ConvertSidToStringSidW(psid, ctypes.byref(out))
    try:
        return ctypes.wstring_at(out.value)
    finally:
        api.LocalFree(out)


@contextlib.contextmanager
def _sid(sid: str):
    api = _api()
    out = PSID()
    api.ConvertStringSidToSidW(sid, ctypes.byref(out))
    try:
        yield out.value
    finally:
        api.LocalFree(out)


# ---- AppContainer profiles ----
@dataclass
class Container:
    name: str
    sid: str

    # Deletes the profile (by name: this works for a Container rebuilt from a ledger with no
    #   SID). Nothing happens when it is already gone.
    # Errors: WindowsSandboxError when Windows refuses.
    def delete(self) -> None:
        hr = _api().DeleteAppContainerProfile(self.name)
        if hr < 0 and hr != HRESULT_NOT_FOUND:
            raise _error("DeleteAppContainerProfile", hr & 0xFFFFFFFF)


# Returns: The job name the launch of ``container`` uses (what ``sweep`` looks for).
def job_name_for(container: Container) -> str:
    return "Local\\" + container.name


# Returns: A new AppContainer profile with no capabilities, named ``name`` (default
#   "haskap.jail.<16 random hex>"); a profile left by an earlier launch of the same name is
#   reused (its SID is derived from the name, so it is the same container).
# Errors: WindowsSandboxError when Windows cannot create it.
def new_container(name: str | None = None) -> Container:
    api = _api()
    name = name or PROFILE_PREFIX + secrets.token_hex(8)
    psid = PSID()
    hr = api.CreateAppContainerProfile(name, name, "Haskap sandbox for one run", None, 0,
                                       ctypes.byref(psid))
    if hr == HRESULT_ALREADY_EXISTS:
        api.DeriveAppContainerSidFromAppContainerName(name, ctypes.byref(psid))
    elif hr < 0:
        raise _error("CreateAppContainerProfile", hr & 0xFFFFFFFF)
    try:
        return Container(name=name, sid=_sid_string(psid.value))
    finally:
        api.FreeSid(psid)


# Returns: How many leftover profiles named ``prefix``... were deleted: those whose launch is
#   gone (no job of their name is open any more) and older than a minute (so a launch between
#   making its profile and its job is never swept). Never raises: a profile that cannot be
#   read or deleted is left for the next sweep. ACEs a dead launch left on folders are not
#   found here (they name a SID that no longer exists and grant nothing); the launcher's ledger
#   (windows_launch.undo_ledger) takes them off.
def sweep(prefix: str = PROFILE_PREFIX) -> int:
    if problem():
        return 0
    import winreg

    api = _api()
    count = 0
    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, MAPPINGS_KEY)
    except OSError:
        return 0
    with root:
        sids = []
        with contextlib.suppress(OSError):
            for i in range(winreg.QueryInfoKey(root)[0]):
                sids.append(winreg.EnumKey(root, i))
        now = (time.time() + 11644473600) * 10_000_000     # FILETIME units
        for sid in sids:
            try:
                with winreg.OpenKey(root, sid) as key:
                    moniker = str(winreg.QueryValueEx(key, "Moniker")[0])
                    changed = winreg.QueryInfoKey(key)[2]
            except OSError:
                continue
            if not moniker.startswith(prefix) or now - changed < 60 * 10_000_000:
                continue
            job = api.OpenJobObjectW(JOB_OBJECT_QUERY, False, "Local\\" + moniker)
            if job:
                api.CloseHandle(job)
                continue
            if api.DeleteAppContainerProfile(moniker) >= 0:
                count += 1
    return count


# ---- Access lists ----
@dataclass(frozen=True)
class AcePlan:
    mode: int           # GRANT_ACCESS
    ace_type: int       # ACCESS_ALLOWED_ACE_TYPE
    mask: int
    inheritance: int


# Returns: The ACE ``grant`` adds for ``access`` ("read", "write" or "use") on a folder
#   (``folder``: inherited by everything in it) or a file. Specific file rights, never GENERIC_*
#   (NTFS keeps generic bits unmapped in an explicit ACE). The accesses that take access away
#   (PROTECTING) are not single entries: see ``protected_aces``.
# Errors: ValueError for any other ``access``.
def ace_plan(access: str, folder: bool) -> AcePlan:
    inherit = SUB_CONTAINERS_AND_OBJECTS_INHERIT if folder else NO_INHERITANCE
    read = FILE_GENERIC_READ | FILE_GENERIC_EXECUTE
    if access == "read":
        return AcePlan(GRANT_ACCESS, ACCESS_ALLOWED_ACE_TYPE, read, inherit)
    if access == "write":
        # No FILE_DELETE_CHILD: with it, a folder's children could be deleted whatever their own
        # access lists say, so a sealed place inside (``seal``) could be removed and replaced.
        # Each file is deletable through its own inherited DELETE instead.
        return AcePlan(GRANT_ACCESS, ACCESS_ALLOWED_ACE_TYPE,
                       read | FILE_GENERIC_WRITE | DELETE, inherit)
    if access == "attrs":
        # A folder on the way to one given (its ancestors): its attributes and times may be
        # read (a stat, as Landlock and Seatbelt allow everywhere: git, pytest and Node look
        # at every folder above where they run), never what is in it. This folder alone.
        return AcePlan(GRANT_ACCESS, ACCESS_ALLOWED_ACE_TYPE, FILE_READ_ATTRIBUTES | SYNCHRONIZE,
                       NO_INHERITANCE)
    if access == "list":
        # A folder whose names may be listed (Landlock's listing-only grant, confine.LIST_ONLY):
        # its entries and attributes, never what any of them holds. This folder alone.
        return AcePlan(GRANT_ACCESS, ACCESS_ALLOWED_ACE_TYPE,
                       FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES | SYNCHRONIZE, NO_INHERITANCE)
    if access == "use":
        # A single file used in place (the way out's socket): read and write it, never delete
        # or rename it, so it cannot be swapped for another.
        return AcePlan(GRANT_ACCESS, ACCESS_ALLOWED_ACE_TYPE, read | FILE_GENERIC_WRITE,
                       NO_INHERITANCE)
    raise ValueError(f"unknown access {access!r} (read, write, use, attrs, list, deny, seal or pin)")


# Returns: The allow entries, as (mask, ACE flags), the container keeps on a path given
#   ``access`` (one of PROTECTING) once its access list no longer inherits, from the allow
#   entries ``held`` (mask, ACE flags) that named the container there before:
#   - "deny": none (hidden: covered empty, as on Linux);
#   - "seal": only their reading (bound again read-only inside a writable place, Linux's
#     --ro-bind inside --bind: no write, attribute change or delete here or below);
#   - "pin": a folder on the way from a writable place to a sealed one: this folder keeps what
#     it held but DELETE (and FILE_DELETE_CHILD), so it cannot be renamed and the sealed place
#     moved away and replaced; what is inside it keeps all of it (inherit-only).
#   The inherited flag is cleared (the entries are the path's own once it does not inherit).
# Errors: ValueError for any other ``access``.
def protected_aces(access: str, held: list[tuple[int, int]]) -> list[tuple[int, int]]:
    own = [(mask, flags & ~INHERITED_ACE) for mask, flags in held]
    if access == "deny":
        return []
    if access == "seal":
        read = FILE_GENERIC_READ | FILE_GENERIC_EXECUTE
        return [(mask & read, flags) for mask, flags in own if mask & read]
    if access == "pin":
        here = 0
        for mask, flags in own:
            if not flags & INHERIT_ONLY_ACE:
                here |= mask
        out = []
        if here & ~(DELETE | FILE_DELETE_CHILD):
            out.append((here & ~(DELETE | FILE_DELETE_CHILD), NO_INHERITANCE))
        out += [(mask, flags | INHERIT_ONLY_ACE) for mask, flags in own
                if flags & SUB_CONTAINERS_AND_OBJECTS_INHERIT]
        return out
    raise ValueError(f"{access!r} does not take access away ({', '.join(PROTECTING)})")


@contextlib.contextmanager
def _dacl(path: str):
    # Yields: (dacl pointer, the SetNamedSecurityInfoW flag keeping its protection as it is).
    api = _api()
    dacl, sd = PACL(), LPVOID()
    try:
        api.GetNamedSecurityInfoW(path, SE_FILE_OBJECT, DACL_SECURITY_INFORMATION, None, None,
                                  ctypes.byref(dacl), None, ctypes.byref(sd))
    except WindowsSandboxError as exc:
        exc.filename = path
        raise
    try:
        control, revision = WORD(), DWORD()
        api.GetSecurityDescriptorControl(sd, ctypes.byref(control), ctypes.byref(revision))
        keep = (PROTECTED_DACL_SECURITY_INFORMATION if control.value & SE_DACL_PROTECTED
                else UNPROTECTED_DACL_SECURITY_INFORMATION)
        yield dacl.value, keep
    finally:
        api.LocalFree(sd)


def _set_dacl(path: str, dacl, keep: int, *, here: bool = False) -> None:
    if here:
        _set_dacl_here(path, dacl, keep)
        return
    try:
        _api().SetNamedSecurityInfoW(path, SE_FILE_OBJECT, DACL_SECURITY_INFORMATION | keep,
                                     None, None, dacl, None)
    except WindowsSandboxError as exc:
        exc.filename = path
        raise


# Sets ``path``'s access list to ``dacl`` on that path alone (SetFileSecurityW: nothing is
#   propagated to what is inside, as SetNamedSecurityInfoW does, walking every file below), its
#   protection as ``keep`` says. For an entry that is inherited by nothing ("attrs").
def _set_dacl_here(path: str, dacl, keep: int) -> None:
    api = _api()
    sd = ctypes.create_string_buffer(64)        # SECURITY_DESCRIPTOR (absolute): 40 bytes
    api.InitializeSecurityDescriptor(sd, 1)
    api.SetSecurityDescriptorDacl(sd, True, dacl, False)
    protected = SE_DACL_PROTECTED if keep == PROTECTED_DACL_SECURITY_INFORMATION else 0
    api.SetSecurityDescriptorControl(sd, SE_DACL_PROTECTED | SE_DACL_AUTO_INHERITED,
                                     protected | SE_DACL_AUTO_INHERITED)
    try:
        api.SetFileSecurityW(path, DACL_SECURITY_INFORMATION, sd)
    except WindowsSandboxError as exc:
        exc.filename = path
        raise


# Returns: ``path``'s access list as SDDL ("D:..."; "D:P..." when it does not inherit).
# Errors: WindowsSandboxError when it cannot be read.
def dacl_sddl(path: str) -> str:
    api = _api()
    dacl, sd, out = PACL(), LPVOID(), LPVOID()
    try:
        api.GetNamedSecurityInfoW(path, SE_FILE_OBJECT, DACL_SECURITY_INFORMATION, None, None,
                                  ctypes.byref(dacl), None, ctypes.byref(sd))
    except WindowsSandboxError as exc:
        exc.filename = path
        raise
    try:
        api.ConvertSecurityDescriptorToStringSecurityDescriptorW(
            sd, SDDL_REVISION_1, DACL_SECURITY_INFORMATION, ctypes.byref(out), None)
        try:
            return ctypes.wstring_at(out.value)
        finally:
            api.LocalFree(out)
    finally:
        api.LocalFree(sd)


# The named mutex every Haskap process of this sign-in takes to change an access list.
ACL_MUTEX = "Local\\haskap-access-lists"


# Holds ACL_MUTEX while a path's access list is read, changed and written back (grant,
#   revoke): two such changes at once (two jails starting or ending together, given the same
#   folder, such as Haskap's own or the interpreter's) would each write back the list it read,
#   dropping the other's entry. Re-entrant in one thread; a holder that died leaves it free.
# Errors: WindowsSandboxError when the mutex cannot be made or waited on.
@contextlib.contextmanager
def one_change():
    api = _api()
    handle = api.CreateMutexW(None, False, ACL_MUTEX)
    try:
        got = api.WaitForSingleObject(handle, INFINITE)
        if got not in (WAIT_OBJECT_0, WAIT_ABANDONED):
            raise _error("WaitForSingleObject", ctypes.get_last_error())
        try:
            yield
        finally:
            api.ReleaseMutex(handle)
    finally:
        api.CloseHandle(handle)


# Returns: What revoking ``access`` on ``path`` needs to put back, to be recorded (the
#   launcher's ledger) before the grant is made: the access list a PROTECTING access replaces
#   (dacl_sddl), or "" for an access that only adds an entry, or a path that is not there.
def restore_point(path: str, access: str) -> str:
    path = os.path.abspath(path)
    if access not in PROTECTING or not os.path.lexists(path):
        return ""
    return dacl_sddl(path)


@dataclass
class Grant:
    path: str
    sid: str
    access: str
    # The access list a PROTECTING access replaced (restore_point), put back on revoke.
    before: str = ""

    # Takes the grant off: for an access that adds an entry, every explicit ACE naming this
    #   SID on this path (SIDs are per launch, so those are exactly the ones Haskap added; works
    #   for a Grant rebuilt from a ledger), and Windows then takes the inherited copies off
    #   everything inside; for a PROTECTING one, the access list it replaced (``before``), so
    #   the path inherits again as it did. Nothing happens when the path is gone.
    # Errors: WindowsSandboxError when the access list cannot be read or written; ValueError
    #   for a PROTECTING grant with nothing to restore.
    def revoke(self) -> None:
        with one_change():
            self._revoke()

    def _revoke(self) -> None:
        if not os.path.lexists(self.path):
            return
        if self.access in PROTECTING:
            if not self.before:
                raise ValueError(f"nothing recorded to restore {self.path}'s access list from")
            _restore(self.path, self.before)
            return
        api = _api()
        with _sid(self.sid) as psid, _dacl(self.path) as (dacl, keep):
            if not dacl:
                return
            info = ACL_SIZE_INFORMATION()
            api.GetAclInformation(dacl, ctypes.byref(info), ctypes.sizeof(info),
                                  ACL_SIZE_INFORMATION_CLASS)
            kept, removed = [], 0
            for i in range(info.AceCount):
                ace = LPVOID()
                api.GetAce(dacl, i, ctypes.byref(ace))
                head = ACE_HEADER.from_address(ace.value)
                if (head.AceType in (ACCESS_ALLOWED_ACE_TYPE, ACCESS_DENIED_ACE_TYPE)
                        and not head.AceFlags & INHERITED_ACE
                        and api.EqualSid(ace.value + 8, psid)):
                    removed += 1
                    continue
                kept.append((ace.value, head.AceSize))
            if not removed:
                return
            size = (8 + sum(n for _, n in kept) + 3) & ~3
            new = ctypes.create_string_buffer(size)
            revision = ctypes.c_uint8.from_address(dacl).value
            api.InitializeAcl(new, size, revision)
            for ace, n in kept:
                api.AddAce(new, revision, 0xFFFFFFFF, ace, n)
            _set_dacl(self.path, ctypes.addressof(new), keep, here=self.access in ("attrs", "list"))


# Puts ``sddl`` (dacl_sddl) back as ``path``'s access list: inheriting again unless it was
#   protected, in which case Windows recomputes the inherited entries from the parent.
def _restore(path: str, sddl: str) -> None:
    api = _api()
    sd = LPVOID()
    api.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, SDDL_REVISION_1,
                                                             ctypes.byref(sd), None)
    try:
        present, dacl, defaulted = BOOL(), PACL(), BOOL()
        api.GetSecurityDescriptorDacl(sd, ctypes.byref(present), ctypes.byref(dacl),
                                      ctypes.byref(defaulted))
        if not present.value or not dacl.value:
            raise WindowsSandboxError(0, "the recorded access list is empty", path)
        control, revision = WORD(), DWORD()
        api.GetSecurityDescriptorControl(sd, ctypes.byref(control), ctypes.byref(revision))
        keep = (PROTECTED_DACL_SECURITY_INFORMATION if control.value & SE_DACL_PROTECTED
                else UNPROTECTED_DACL_SECURITY_INFORMATION)
        _set_dacl(path, dacl.value, keep)
    finally:
        api.LocalFree(sd)


# Returns: This process's user's SID ("S-1-5-21-...").
# Errors: WindowsSandboxError when the token cannot be read.
def user_sid() -> str:
    api = _api()
    token = HANDLE()
    api.OpenProcessToken(api.GetCurrentProcess(), 0x0008, ctypes.byref(token))   # TOKEN_QUERY
    try:
        need = DWORD()
        api.GetTokenInformation(token, 1, None, 0, ctypes.byref(need))          # TokenUser
        buf = ctypes.create_string_buffer(need.value)
        if not api.GetTokenInformation(token, 1, buf, need, ctypes.byref(need)):
            raise _error("GetTokenInformation", ctypes.get_last_error())
        return _sid_string(ctypes.c_void_p.from_buffer(buf).value)
    finally:
        api.CloseHandle(token)


# Gives the folder ``path`` an access list of its own, inherited by everything in it, that lets
#   in only this user, SYSTEM and the Administrators (what a Windows profile folder lets in), and
#   nothing it would inherit from where it is: Windows' form of mode 0700 for a folder anywhere
#   (on a drive's root, every signed-in user may otherwise read and change what is made there).
#   What is inside gets that list in place of what it inherited; entries of its own (a jail's
#   grants) are kept.
# Errors: WindowsSandboxError when the list cannot be set.
def make_owner_only(path: str) -> None:
    sddl = f"D:P(A;OICI;FA;;;{user_sid()})(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)"
    api = _api()
    sd = LPVOID()
    api.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, SDDL_REVISION_1,
                                                             ctypes.byref(sd), None)
    try:
        present, dacl, defaulted = BOOL(), PACL(), BOOL()
        api.GetSecurityDescriptorDacl(sd, ctypes.byref(present), ctypes.byref(dacl),
                                      ctypes.byref(defaulted))
        _set_dacl(os.path.abspath(path), dacl.value, PROTECTED_DACL_SECURITY_INFORMATION)
    finally:
        api.LocalFree(sd)


# Gives ``path`` back the access list of where it is (as `icacls /reset` does): no entry of its
#   own, inheriting from its folder, and, for a folder, the same for everything in it whose
#   entries are inherited. For what was made in a private temporary folder (tempfile.mkdtemp,
#   whose list since Python 3.12.4 inherits nothing and lets in only this user) and then moved
#   or renamed into place: Windows moves a file's access list with it, so it would keep the
#   temporary folder's, and a grant on (or every container's entry inherited from) the folder
#   it now is in would never reach what a protected folder holds.
# Errors: WindowsSandboxError when the list cannot be set.
def inherit_again(path: str) -> None:
    api = _api()
    empty = ctypes.create_string_buffer(8)
    api.InitializeAcl(empty, 8, ACL_REVISION)
    _set_dacl(os.path.abspath(path), ctypes.addressof(empty),
              UNPROTECTED_DACL_SECURITY_INFORMATION)


# Every AppContainer's SID (ALL APPLICATION PACKAGES), which Windows' own folders (Windows,
# Program Files) let read and run what they hold.
ALL_APP_PACKAGES = "S-1-15-2-1"


# Returns: Whether ``path``'s access list already lets every AppContainer read and run what it
#   holds (an allow entry for ALL_APP_PACKAGES with FILE_GENERIC_READ | FILE_GENERIC_EXECUTE),
#   as it does in Program Files, where only an administrator may add a container's own entry.
#   False when it cannot be read.
def readable_by_every_container(path: str) -> bool:
    need = FILE_GENERIC_READ | FILE_GENERIC_EXECUTE
    api = _api()
    try:
        with _sid(ALL_APP_PACKAGES) as psid, _dacl(os.path.abspath(path)) as (dacl, _keep):
            if not dacl:
                return False
            info = ACL_SIZE_INFORMATION()
            api.GetAclInformation(dacl, ctypes.byref(info), ctypes.sizeof(info),
                                  ACL_SIZE_INFORMATION_CLASS)
            for i in range(info.AceCount):
                ace = LPVOID()
                api.GetAce(dacl, i, ctypes.byref(ace))
                head = ACE_HEADER.from_address(ace.value)
                if (head.AceType == ACCESS_ALLOWED_ACE_TYPE
                        and not head.AceFlags & INHERIT_ONLY_ACE
                        and api.EqualSid(ace.value + 8, psid)
                        and DWORD.from_address(ace.value + 4).value & need == need):
                    return True
    except OSError:
        return False
    return False


# Lets every AppContainer read and run what the folder ``path`` holds, for good (an inheritable
#   ALL_APP_PACKAGES entry, as Program Files has), when it does not already: for an interpreter's
#   own folder (public, read-only code) that every jail must read. Granted per launch instead,
#   Windows would write the container's entry into every file below it and take it off again,
#   seconds for each launch on Python's thousands of files. Never for a folder holding anything
#   private or writable.
# Errors: WindowsSandboxError when the list cannot be changed.
def share_with_containers(path: str) -> None:
    if readable_by_every_container(path):
        return
    grant(path, ALL_APP_PACKAGES, "read")


# Makes ``path``'s access list (``dacl``) protected from inheritance: every entry it has now,
# in the same order (the inherited ones as its own), without the entries naming the container
# (``psid``), and with only the allow entries ``access`` leaves it (protected_aces).
def _protect(path: str, psid: int, access: str, dacl: int) -> None:
    api = _api()
    info = ACL_SIZE_INFORMATION()
    api.GetAclInformation(dacl, ctypes.byref(info), ctypes.sizeof(info),
                          ACL_SIZE_INFORMATION_CLASS)
    kept, held = [], []
    for i in range(info.AceCount):
        ace = LPVOID()
        api.GetAce(dacl, i, ctypes.byref(ace))
        head = ACE_HEADER.from_address(ace.value)
        if (head.AceType in (ACCESS_ALLOWED_ACE_TYPE, ACCESS_DENIED_ACE_TYPE)
                and api.EqualSid(ace.value + 8, psid)):
            if head.AceType == ACCESS_ALLOWED_ACE_TYPE:
                held.append((DWORD.from_address(ace.value + 4).value, head.AceFlags))
            continue
        kept.append((ace.value, head.AceSize))
    adds = protected_aces(access, held)
    revision = max(ctypes.c_uint8.from_address(dacl).value, ACL_REVISION)
    size = (8 + sum(n for _, n in kept) + len(adds) * (8 + api.GetLengthSid(psid)) + 3) & ~3
    new = ctypes.create_string_buffer(size)
    api.InitializeAcl(new, size, revision)
    for ace, n in kept:
        api.AddAce(new, revision, 0xFFFFFFFF, ace, n)
    for i in range(len(kept)):
        ace = LPVOID()
        api.GetAce(new, i, ctypes.byref(ace))
        ACE_HEADER.from_address(ace.value).AceFlags &= ~INHERITED_ACE
    for mask, flags in adds:
        api.AddAccessAllowedAceEx(new, revision, flags, mask, psid)
    _set_dacl(path, ctypes.addressof(new), PROTECTED_DACL_SECURITY_INFORMATION)


# Returns: The Grant of ``access`` on ``path`` to the container ``sid``. "read", "write" and
#   "use" add one ACE (a folder's: inherited by everything inside it, which Windows writes to
#   every file below: slow on a very large folder). A PROTECTING access replaces the path's
#   access list (_protect), after taking ``before`` (restore_point; read here when not given),
#   which revoke puts back. A path whose access list is empty of meaning (a NULL DACL, open to
#   everyone) is refused rather than narrowed.
# Errors: WindowsSandboxError (ERROR_ACCESS_DENIED when this user may not change the path's
#   access list, as in C:\Program Files); FileNotFoundError when the path is missing;
#   ValueError for an unknown ``access``.
def grant(path: str, sid: str, access: str, *, before: str = "") -> Grant:
    path = os.path.abspath(path)
    if not os.path.lexists(path):
        raise FileNotFoundError(2, "no such file or folder to give the sandbox", path)
    with one_change():
        return _grant(path, sid, access, before)


def _grant(path: str, sid: str, access: str, before: str) -> Grant:
    if access in PROTECTING:
        before = before or dacl_sddl(path)
        with _sid(sid) as psid, _dacl(path) as (dacl, _keep):
            if not dacl:
                raise WindowsSandboxError(0, "the path has no access list (open to everyone), "
                                          "so it cannot be kept from the sandbox", path)
            _protect(path, psid, access, dacl)
        return Grant(path=path, sid=sid, access=access, before=before)
    plan = ace_plan(access, os.path.isdir(path))
    api = _api()
    with _sid(sid) as psid, _dacl(path) as (dacl, keep):
        if not dacl:
            raise WindowsSandboxError(0, "the path has no access list (open to everyone), so "
                                      "it cannot be given to the sandbox alone", path)
        entry = EXPLICIT_ACCESS_W(plan.mask, plan.mode, plan.inheritance,
                                  TRUSTEE_W(None, 0, TRUSTEE_IS_SID, 0, psid))
        new = PACL()
        api.SetEntriesInAclW(1, ctypes.byref(entry), dacl, ctypes.byref(new))
        try:
            _set_dacl(path, new, keep, here=access in ("attrs", "list"))
        finally:
            api.LocalFree(new)
    return Grant(path=path, sid=sid, access=access)


# ---- Jobs ----
@dataclass
class Limits:
    memory_mb: int | None = None
    max_processes: int | None = None


# Returns: The extended limit block a job of ``limits`` gets: killed when its last handle
#   closes, no crash dialog left hanging, and the memory (all processes together) and process
#   count limits when given.
# Errors: ValueError for a limit that is not a positive number.
def limit_info(limits: Limits) -> JOBOBJECT_EXTENDED_LIMIT_INFORMATION:
    info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
    if limits.memory_mb is not None:
        if int(limits.memory_mb) <= 0:
            raise ValueError("the memory limit must be a positive number of megabytes")
        flags |= JOB_OBJECT_LIMIT_JOB_MEMORY
        info.JobMemoryLimit = int(limits.memory_mb) * 1024 * 1024
    if limits.max_processes is not None:
        if int(limits.max_processes) <= 0:
            raise ValueError("the process limit must be a positive number")
        flags |= JOB_OBJECT_LIMIT_ACTIVE_PROCESS
        info.BasicLimitInformation.ActiveProcessLimit = int(limits.max_processes)
    info.BasicLimitInformation.LimitFlags = flags
    return info


# Returns: A handle to the job ``name`` with ``limits`` and the desktop restrictions set,
#   opening the same job when it already exists (a launch's programs share one job).
# Errors: WindowsSandboxError.
def _job(name: str, limits: Limits) -> int:
    api = _api()
    info = limit_info(limits)
    job = api.CreateJobObjectW(None, name)
    try:
        api.SetInformationJobObject(job, JobObjectExtendedLimitInformation, ctypes.byref(info),
                                    ctypes.sizeof(info))
        ui = JOBOBJECT_BASIC_UI_RESTRICTIONS(UI_RESTRICTIONS)
        api.SetInformationJobObject(job, JobObjectBasicUIRestrictions, ctypes.byref(ui),
                                    ctypes.sizeof(ui))
    except BaseException:
        api.CloseHandle(job)
        raise
    return job


def _job_pids(job: int) -> list[int]:
    api = _api()
    room = 64
    while True:
        class _Ids(ctypes.Structure):
            _fields_ = [("assigned", DWORD), ("listed", DWORD), ("ids", ULONG_PTR * room)]
        ids = _Ids()
        if api.QueryInformationJobObject(job, JobObjectBasicProcessIdList, ctypes.byref(ids),
                                         ctypes.sizeof(ids), None):
            return [int(ids.ids[i]) for i in range(ids.listed)]
        code = ctypes.get_last_error()
        if code != ERROR_MORE_DATA or room >= 65536:
            raise _error("QueryInformationJobObject", code)
        room = max(room * 2, int(ids.assigned) + 16)


def _each_process(job: int, call_name: str) -> None:
    # NtSuspendProcess / NtResumeProcess on every process in the job, again until no new one
    # appears (a process started meanwhile is caught on the next round).
    api = _api()
    call = getattr(api, call_name)
    done: set[int] = set()
    for _ in range(8):
        new = [p for p in _job_pids(job) if p not in done]
        if not new:
            return
        for pid in new:
            done.add(pid)
            h = api.OpenProcess(PROCESS_SUSPEND_RESUME, False, pid)
            if not h:
                code = ctypes.get_last_error()
                if code == ERROR_INVALID_PARAMETER:     # it ended meanwhile
                    continue
                raise _error("OpenProcess", code)
            try:
                status = call(h)
            finally:
                api.CloseHandle(h)
            if status < 0:
                raise WindowsSandboxError(0, f"{call_name} failed for process {pid} "
                                          f"(NTSTATUS {status & 0xFFFFFFFF:#x})")
    raise WindowsSandboxError(0, "the sandbox kept starting new programs while being paused")


def _job_op(job: int, op: str) -> None:
    if op == "suspend":
        _each_process(job, "NtSuspendProcess")
    elif op == "resume":
        _each_process(job, "NtResumeProcess")
    elif op == "kill":
        _api().TerminateJobObject(job, 1)
    else:
        raise ValueError(f"unknown operation {op!r} (suspend, resume or kill)")


@contextlib.contextmanager
def _open_job(name: str):
    api = _api()
    job = api.OpenJobObjectW(JOB_OBJECT_QUERY | JOB_OBJECT_TERMINATE, False, name)
    if not job:
        raise _error(f"OpenJobObjectW({name})", ctypes.get_last_error())
    try:
        yield job
    finally:
        api.CloseHandle(job)


# Returns: The ids of every process now in the job ``job_name`` (opened by name, so any
#   process of this user can ask).
# Errors: WindowsSandboxError, as when no such job exists.
def job_pids(job_name: str) -> list[int]:
    with _open_job(job_name) as job:
        return _job_pids(job)


# Pauses ("suspend"), resumes ("resume") or ends ("kill") every process in job ``job_name``.
# Errors: WindowsSandboxError; ValueError for another ``op``.
def job_signal(job_name: str, op: str) -> None:
    if op not in ("suspend", "resume", "kill"):
        raise ValueError(f"unknown operation {op!r} (suspend, resume or kill)")
    with _open_job(job_name) as job:
        _job_op(job, op)


# Returns: Whether process ``pid`` is still running on this computer.
def process_alive(pid: int) -> bool:
    if pid <= 0 or problem():
        return False
    api = _api()
    h = api.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, int(pid))
    if not h:
        return ctypes.get_last_error() == ERROR_ACCESS_DENIED   # there, but not ours to open
    try:
        return api.WaitForSingleObject(h, 0) == WAIT_TIMEOUT
    finally:
        api.CloseHandle(h)


# ---- Starting a program ----
# Returns: Whether ``program`` names a batch file, which Windows runs through cmd.exe (as it
#   reads the name: case and trailing dots or spaces ignored).
def is_batch(program: str) -> bool:
    return str(program).rstrip(". ").lower().endswith((".bat", ".cmd"))


# Returns: ``argv`` as one Windows command line (subprocess.list2cmdline, what the C runtime
#   and CommandLineToArgvW read back as the same list).
# Errors: ValueError for an empty argv or an argument holding a NUL.
def command_line(argv: list[str]) -> str:
    if not argv:
        raise ValueError("nothing to run (empty argv)")
    if any("\0" in a for a in argv):
        raise ValueError("an argument holds a NUL character")
    if is_batch(argv[0]):
        # CreateProcess hands a .bat or .cmd to cmd.exe, which reads its own metacharacters
        # (& | < > ^ %) in the arguments however they are quoted (CVE-2024-24576).
        raise ValueError(f"a batch file cannot be started in the jail: {argv[0]}")
    if is_shell(argv):
        # A person's command line for cmd.exe (harness.runtime.untrusted.shell_argv): cmd reads
        # the rest of its own line as written, so it is quoted whole (/s takes that pair off),
        # as subprocess's shell=True writes it; list2cmdline's \" would reach the command.
        return subprocess.list2cmdline([str(a) for a in argv[:4]]) + f' "{argv[4]}"'
    return subprocess.list2cmdline([str(a) for a in argv])


# Returns: Whether ``argv`` is cmd.exe running one command line, as
#   harness.runtime.untrusted.shell_argv writes it: [cmd.exe, "/d", "/s", "/c", command].
def is_shell(argv: list[str]) -> bool:
    return (len(argv) == 5 and os.path.basename(str(argv[0])).lower() == "cmd.exe"
            and [str(a).lower() for a in argv[1:4]] == ["/d", "/s", "/c"])


# Returns: ``env`` as a CREATE_UNICODE_ENVIRONMENT block: "K=V\0" per variable, sorted without
#   case as Windows expects, ended by one more NUL.
# Errors: ValueError for a name that is empty or holds "=" or NUL, or a value holding NUL.
def env_block(env: dict[str, str]) -> str:
    for k, v in env.items():
        if not k or "=" in k[1:] or "\0" in k or "\0" in str(v):
            raise ValueError(f"environment variable {k!r} cannot be given to a Windows program")
    items = sorted(env.items(), key=lambda kv: kv[0].upper())
    return "".join(f"{k}={v}\0" for k, v in items) + "\0"


@dataclass(eq=False)
class Started:
    pid: int
    process_handle: int
    job_handle: int
    _closed: bool = field(default=False, repr=False)

    # Returns: The program's exit code once it has ended, or None if ``timeout`` seconds
    #   passed first (None: wait for ever).
    def wait(self, timeout: float | None = None) -> int | None:
        api = _api()
        ms = INFINITE if timeout is None else min(max(int(timeout * 1000), 0), INFINITE - 1)
        if api.WaitForSingleObject(self.process_handle, ms) == WAIT_TIMEOUT:
            return None
        code = DWORD()
        api.GetExitCodeProcess(self.process_handle, ctypes.byref(code))
        return int(code.value)

    def suspend(self) -> None:
        _job_op(self.job_handle, "suspend")

    def resume(self) -> None:
        _job_op(self.job_handle, "resume")

    def kill(self) -> None:
        if not self._closed:
            _job_op(self.job_handle, "kill")

    def pids(self) -> list[int]:
        return _job_pids(self.job_handle)

    # Ends every process of the job and closes both handles (the job is also killed on its
    #   last close). Safe to call twice.
    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        api = _api()
        with contextlib.suppress(OSError):
            api.TerminateJobObject(self.job_handle, 1)
        for h in (self.process_handle, self.job_handle):
            with contextlib.suppress(OSError):
                api.CloseHandle(h)


def _inheritable_copy(handle) -> int | None:
    # A duplicate of ``handle`` that may be inherited, or None for no/invalid handle.
    if handle in (None, 0, -1, INVALID_SOCKET):
        return None
    api = _api()
    out = HANDLE()
    me = api.GetCurrentProcess()
    try:
        api.DuplicateHandle(me, handle, me, ctypes.byref(out), 0, True, DUPLICATE_SAME_ACCESS)
    except WindowsSandboxError:
        return None
    return out.value


# Returns: The started program (Started): ``argv`` run in ``cwd`` with exactly ``env``, inside
#   the AppContainer ``container`` with no capabilities and inside the job ``job_name`` (made
#   with ``limits``, or the launch's existing job of that name). It is made suspended, in the
#   job from its first instruction (PROC_THREAD_ATTRIBUTE_JOB_LIST), and inherits only its
#   three standard handles (``stdin``/``stdout``/``stderr``: OS handles, None = this process's
#   own) and the handles in ``inherit`` (made inheritable here; the child sees the same values).
#   ``env`` must name LOCALAPPDATA: Windows refuses to start an AppContainer program without it
#   (ERROR_ENVVAR_NOT_FOUND) and gives the program <LOCALAPPDATA>\Packages\<container>\AC.
#   With ``debug`` the calling thread is the debugger of the program and of every process it
#   starts (DEBUG_PROCESS): that thread must then take their debug events
#   (harness.runtime.windows_exec_guard), or they wait for ever. With ``desktop`` (a
#   Desktop's path) it starts on that desktop, and what it starts with it (``new_desktop``).
#   With ``internet`` it may open connections to the internet (INTERNET_SID, its container's one
#   capability: never to this PC or its local network, and nothing may connect to it). With
#   ``console`` (a pseudoconsole, windows_terminal.Terminal) it runs on that terminal, and its
#   standard handles are the terminal's.
# Errors: WindowsSandboxError (nothing is left running); ValueError for a bad argv or env.
def start(argv: list[str], *, container: Container, cwd: str, env: dict[str, str],
          limits: Limits, job_name: str, stdin=None, stdout=None, stderr=None,
          inherit: tuple[int, ...] = (), debug: bool = False, desktop: str = "",
          internet: bool = False, console: int | None = None) -> Started:
    if not job_name:
        raise ValueError("a job name is needed")
    if not any(k.upper() == "LOCALAPPDATA" for k in env):
        raise ValueError("a program in an AppContainer needs LOCALAPPDATA in its environment")
    line = ctypes.create_unicode_buffer(command_line(argv))
    block = ctypes.create_unicode_buffer(env_block(env))
    api = _api()
    job = _job(job_name, limits)
    std = [stdin, stdout, stderr]
    for i, h in enumerate(std):
        if h is None and console is None:
            std[i] = api.GetStdHandle(STD_HANDLES[i] & 0xFFFFFFFF)
    copies = [_inheritable_copy(h) for h in std]
    attrs = None
    try:
        for h in inherit:
            api.SetHandleInformation(h, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT)
        handles = list(dict.fromkeys([c for c in copies if c] + [int(h) for h in inherit]))
        with _sid(container.sid) as psid, _sid(INTERNET_SID) as net:
            held = (SID_AND_ATTRIBUTES * 1)(SID_AND_ATTRIBUTES(net, SE_GROUP_ENABLED))
            caps = SECURITY_CAPABILITIES(psid, held, 1, 0) if internet else \
                SECURITY_CAPABILITIES(psid, None, 0, 0)
            jobs = (HANDLE * 1)(job)
            hlist = (HANDLE * max(len(handles), 1))(*handles)
            count = 2 + bool(handles) + (console is not None)
            size = SIZE_T()
            api.InitializeProcThreadAttributeList(None, count, 0, ctypes.byref(size))
            buf = ctypes.create_string_buffer(size.value)
            if not api.InitializeProcThreadAttributeList(buf, count, 0, ctypes.byref(size)):
                raise _error("InitializeProcThreadAttributeList", ctypes.get_last_error())
            attrs = buf
            api.UpdateProcThreadAttribute(buf, 0, PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
                                          ctypes.byref(caps), ctypes.sizeof(caps), None, None)
            api.UpdateProcThreadAttribute(buf, 0, PROC_THREAD_ATTRIBUTE_JOB_LIST,
                                          jobs, ctypes.sizeof(jobs), None, None)
            if handles:
                api.UpdateProcThreadAttribute(buf, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST, hlist,
                                              ctypes.sizeof(HANDLE) * len(handles), None, None)
            if console is not None:
                api.UpdateProcThreadAttribute(buf, 0, PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE,
                                              HANDLE(console), ctypes.sizeof(HANDLE), None, None)
            si = STARTUPINFOEXW()
            si.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
            si.StartupInfo.dwFlags = STARTF_USESTDHANDLES
            if desktop:
                si.StartupInfo.lpDesktop = desktop
            si.StartupInfo.hStdInput, si.StartupInfo.hStdOutput, si.StartupInfo.hStdError = (
                copies)
            si.lpAttributeList = ctypes.addressof(buf)
            pi = PROCESS_INFORMATION()
            app = argv[0] if os.path.isabs(argv[0]) and os.path.isfile(argv[0]) else None
            flags = (CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT | EXTENDED_STARTUPINFO_PRESENT
                     | (CREATE_NO_WINDOW if console is None else 0)
                     | (DEBUG_PROCESS if debug else 0))
            api.CreateProcessW(app, line, None, None, bool(handles), flags, block, cwd,
                               ctypes.byref(si), ctypes.byref(pi))
        try:
            if api.ResumeThread(pi.hThread) == 0xFFFFFFFF:
                raise _error("ResumeThread", ctypes.get_last_error())
        except BaseException:
            api.TerminateProcess(pi.hProcess, 1)
            api.CloseHandle(pi.hProcess)
            raise
        finally:
            api.CloseHandle(pi.hThread)
    except BaseException:
        with contextlib.suppress(OSError):
            api.CloseHandle(job)
        raise
    finally:
        if attrs is not None:
            api.DeleteProcThreadAttributeList(attrs)
        for c in copies:
            if c:
                with contextlib.suppress(OSError):
                    api.CloseHandle(c)
    return Started(pid=int(pi.dwProcessId), process_handle=pi.hProcess, job_handle=job)


# ---- A desktop of its own (a run's display) ----
# A program with a window (Blender, Godot's editor) is started on a desktop made for its
# launch alone, in this session's window station, as a Linux jail is given an X display of its
# own: its windows are never shown on the person's desktop, nothing typed or clicked there
# reaches them, and a window on one desktop cannot see, hook or send input to a window on
# another. Its access list lets in this user, SYSTEM and the launch's AppContainer only. It
# goes when its last handle is closed and no program is left on it. The job's UI limits stay
# (JOB_OBJECT_UILIMIT_DESKTOP: a program in it cannot make or switch to another desktop).
DESKTOP_ALL_ACCESS = 0x000F01FF          # every DESKTOP_* right with STANDARD_RIGHTS_REQUIRED
UOI_NAME = 2


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("nLength", DWORD), ("lpSecurityDescriptor", LPVOID), ("bInheritHandle", BOOL)]


@dataclass
class Desktop:
    # Its name as a program is started on it ("WinSta0\\haskap.jail.<id>").
    path: str
    handle: int

    # Closes the launcher's handle (the desktop goes once no program is left on it). Safe to
    #   call twice.
    def close(self) -> None:
        if self.handle:
            h, self.handle = self.handle, 0
            with contextlib.suppress(OSError):
                _api().CloseDesktop(h)


# Returns: The name of this process's window station ("WinSta0" in a signed-in session).
def window_station() -> str:
    api = _api()
    buf = ctypes.create_unicode_buffer(256)
    need = DWORD()
    api.GetUserObjectInformationW(api.GetProcessWindowStation(), UOI_NAME, buf,
                                  ctypes.sizeof(buf), ctypes.byref(need))
    return buf.value


# Returns: The SDDL of the access list a desktop for the container ``sid`` is made with: this
#   user, SYSTEM and that container, each with every right; nothing inherited, nobody else.
def desktop_sddl(sid: str, user: str) -> str:
    return f"D:P(A;;GA;;;{user})(A;;GA;;;SY)(A;;GA;;;{sid})"


# Returns: A new desktop named ``name`` in this process's window station that only this user,
#   SYSTEM and the AppContainer ``sid`` may use (``desktop_sddl``).
# Errors: WindowsSandboxError when Windows refuses.
def new_desktop(name: str, sid: str) -> Desktop:
    api = _api()
    psd = LPVOID()
    api.ConvertStringSecurityDescriptorToSecurityDescriptorW(desktop_sddl(sid, user_sid()), 1,
                                                             ctypes.byref(psd), None)
    try:
        sa = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), psd, False)
        handle = api.CreateDesktopW(name, None, None, 0, DESKTOP_ALL_ACCESS, ctypes.byref(sa))
    finally:
        api.LocalFree(psd)
    return Desktop(path=f"{window_station()}\\{name}", handle=int(handle))


# ---- Named pipes by any name ----
# A program in an AppContainer may make a named pipe only under \\.\pipe\LOCAL\ (its
# container's own pipes, which no other container reaches). A program that does not know that (a
# terminal's ConPTY pipes, the pipes a runtime makes for what it starts) names them as it always
# does and is refused. Windows reads "\\.\name" through a process's device map, a folder of
# links from such names to devices, and gives each process its own when asked. So a launch that
# asks for it (manifest sandbox.windows_pipes) has one with a single link, "pipe", to the
# container's own pipes: \\.\pipe\anything is then \\.\pipe\LOCAL\anything for every program of
# it, as each makes or opens it, and no program is changed. The map names this user's drives too
# (one of a network folder or of subst is this sign-in's alone); every other name ("nul") is
# not in it and is looked up as before. It opens nothing: a pipe outside the container,
# refused before, now cannot even be named. Windows does not pass a map on to the processes a
# process starts, so each is given it as it starts, held by the launch's debugger before it runs
# (harness.runtime.windows_exec_guard). WaitNamedPipe, which opens the folder of all pipes, finds
# none in the map and fails at once, so only a launch that needs the names asks for this. A pipe a
# program makes with an access list of its own, and the pipes Rust's library makes with no name,
# are put right as each process starts (harness.runtime.windows_ntdll_calls).
PIPES_TARGET = "\\Device\\NamedPipe\\LOCAL"
_DIRECTORY_ALL_ACCESS, _SYMBOLIC_LINK_ALL_ACCESS = 0x000F000F, 0x000F0001
_OBJ_CASE_INSENSITIVE = 0x40
_ProcessDeviceMap = 23


class UNICODE_STRING(ctypes.Structure):
    _fields_ = [("Length", WORD), ("MaximumLength", WORD), ("Buffer", LPVOID)]


class OBJECT_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Length", DWORD), ("RootDirectory", HANDLE), ("ObjectName", LPVOID),
                ("Attributes", DWORD), ("SecurityDescriptor", LPVOID),
                ("SecurityQualityOfService", LPVOID)]


# One launch's device map (``new_pipe_names``).
@dataclass
class PipeNames:
    directory: int
    links: list[int] = field(default_factory=list)
    # The access list of a pipe that a program gives one of its own: a security descriptor.
    sd: bytes = b""

    # Gives the process ``handle`` (a debugger's, before the process runs) this map, and its
    #   ways of making pipes put right (and, with ``tree``, its listing of the folders above
    #   its places: windows_ntdll_calls.give, which writes both into NtOpenFile).
    # Errors: OSError when Windows refuses.
    def give(self, handle: int, tree: str | None = None) -> None:
        from harness.runtime import windows_ntdll_calls

        value = HANDLE(self.directory)
        status = _api().NtSetInformationProcess(handle, _ProcessDeviceMap, ctypes.byref(value),
                                                ctypes.sizeof(value))
        if status < 0:
            raise _error("NtSetInformationProcess(ProcessDeviceMap)", status & 0xFFFFFFFF)
        windows_ntdll_calls.give(handle, self.sd, tree)

    # Closes the launcher's handles (a process given the map keeps it). Safe to call twice.
    def close(self) -> None:
        held, self.links, self.directory = [*self.links, self.directory], [], 0
        for h in held:
            if h:
                with contextlib.suppress(OSError):
                    _api().CloseHandle(h)


# Returns: A UNICODE_STRING of ``text`` and the buffer it points into (to be kept with it).
def _unicode_string(text: str):
    buf = ctypes.create_unicode_buffer(text)
    n = 2 * len(text)
    return UNICODE_STRING(n, n + 2, ctypes.addressof(buf)), buf


# Returns: {"C:": "\\Device\\HarddiskVolume3", ...}: what each of this user's drives is.
def _drives() -> dict[str, str]:
    api = _api()
    held = api.GetLogicalDrives()
    out = {}
    for i in range(26):
        if held & (1 << i):
            name, buf = f"{chr(65 + i)}:", ctypes.create_unicode_buffer(4096)
            if api.QueryDosDeviceW(name, buf, len(buf)):
                out[name] = buf.value
    return out


# Returns: A new device map whose names are "pipe", the pipes of the AppContainer ``sid``, and
#   this user's drives; that container may read it, and only this user and SYSTEM may change it.
# Errors: WindowsSandboxError when Windows refuses.
def new_pipe_names(sid: str) -> PipeNames:
    api = _api()
    psd = LPVOID()
    api.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        f"D:P(A;;GA;;;{user_sid()})(A;;GA;;;SY)(A;;GRGX;;;{sid})", 1, ctypes.byref(psd), None)
    names = PipeNames(0)
    try:
        pipe, size = LPVOID(), DWORD()
        api.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            f"D:P(A;;FA;;;{user_sid()})(A;;FA;;;SY)(A;;FA;;;{sid})", 1, ctypes.byref(pipe),
            ctypes.byref(size))
        names.sd = ctypes.string_at(pipe, size.value)
        api.LocalFree(pipe)
        out = HANDLE()
        oa = OBJECT_ATTRIBUTES(ctypes.sizeof(OBJECT_ATTRIBUTES), None, None,
                               _OBJ_CASE_INSENSITIVE, psd, None)
        status = api.NtCreateDirectoryObject(ctypes.byref(out), _DIRECTORY_ALL_ACCESS,
                                             ctypes.byref(oa))
        if status < 0:
            raise _error("NtCreateDirectoryObject", status & 0xFFFFFFFF)
        names.directory = int(out.value)
        for link, target in {"pipe": PIPES_TARGET, **_drives()}.items():
            name, _name = _unicode_string(link)
            to, _to = _unicode_string(target)
            oa = OBJECT_ATTRIBUTES(ctypes.sizeof(OBJECT_ATTRIBUTES), names.directory,
                                   ctypes.addressof(name), _OBJ_CASE_INSENSITIVE, psd, None)
            status = api.NtCreateSymbolicLinkObject(ctypes.byref(out), _SYMBOLIC_LINK_ALL_ACCESS,
                                                    ctypes.byref(oa), ctypes.byref(to))
            if status < 0:
                raise _error("NtCreateSymbolicLinkObject", status & 0xFFFFFFFF)
            names.links.append(int(out.value))
    except BaseException:
        names.close()
        raise
    finally:
        api.LocalFree(psd)
    return names


# ---- The readiness probe ----
# (key, what it means when it fails), in the order they are checked and reported.
CONTROLS = (
    ("secret", "a sandboxed program could read a file of yours it was not given"),
    ("read_only", "a folder given read-only could not be read, or could be written"),
    ("read_write", "a folder given read-write could not be written"),
    ("hidden", "a hidden folder inside a given one could still be read"),
    ("sealed", ("a read-only folder inside a writable one could be written or moved away, or "
     "the writable folder around it could not be written")),
    ("internet", "a sandboxed program could open a connection to the internet"),
    ("host_loopback", "a sandboxed program could reach a program of yours on 127.0.0.1"),
    ("own_loopback", ("a sandboxed program could not connect to itself on 127.0.0.1 (the "
     "sandbox's own forwarder needs this)")),
    ("unix_socket", ("a sandboxed program could not connect to a Unix socket file it was given "
     "(its only way out)")),
    ("kill_tree", "stopping the sandbox did not end a program it had started"),
    ("inbound_loopback", ("a program outside the sandbox could connect to a listener the "
     "sandbox opened on 127.0.0.1")),
)


class _ProbeFailed(Exception):
    pass


# Returns: (True, "") when every control in ``results`` (key -> {"ok": bool, "detail": str})
#   passed, else (False, the plain reason of the first that failed or was not reported).
def verdict(results: dict) -> tuple[bool, str]:
    for key, meaning in CONTROLS:
        got = results.get(key)
        if not isinstance(got, dict) or got.get("ok") is not True:
            detail = (got or {}).get("detail") if isinstance(got, dict) else "not reported"
            reason = f"the Windows sandbox is not safe here: {meaning}"
            return False, reason + (f" ({detail})" if detail else "")
    return True, ""


# Returns: (True, "") only when every control (CONTROLS) passed in a real AppContainer and
#   job; else (False, a plain reason naming the first failure, or why the check could not
#   run). Never raises.
def available() -> tuple[bool, str]:
    try:
        why = problem()
        if why:
            return False, why
        return verdict(_probe())
    except _ProbeFailed as exc:
        return False, f"the Windows sandbox check could not run: {exc}"
    except Exception as exc:  # noqa: BLE001 - a readiness probe refuses, it never raises
        return False, f"the Windows sandbox check could not run: {exc}"


# Returns: Every control's result, in CONTROLS order, as (key, passed, detail), from one run of
#   the real probe (for `harness sandbox-check`); [("probe", False, why)] when it could not
#   run. Never raises.
def control_results() -> list[tuple[str, bool, str]]:
    try:
        why = problem()
        if why:
            return [("probe", False, why)]
        results = _probe()
    except Exception as exc:  # noqa: BLE001 - a report, never an exception
        return [("probe", False, f"the Windows sandbox check could not run: {exc}")]
    out = []
    for key, _meaning in CONTROLS:
        got = results.get(key)
        ok = isinstance(got, dict) and got.get("ok") is True
        detail = str(got.get("detail") or "") if isinstance(got, dict) else "not reported"
        out.append((key, ok, detail))
    return out


PROBE_SCRIPT = r'''
import ctypes, json, os, socket, subprocess, sys, threading, time
cfg = json.loads(bytes.fromhex(sys.argv[1]).decode("utf-8"))
out = {}

def run(name, fn):
    try:
        ok, detail = fn()
    except BaseException as exc:
        ok, detail = False, "%s: %s" % (type(exc).__name__, exc)
    out[name] = {"ok": bool(ok), "detail": str(detail)[:300]}

def denied(fn):
    try:
        fn()
    except PermissionError:
        return True, "denied"
    except OSError as exc:
        return False, "unexpected error %r" % (exc,)
    return False, "allowed"

def both(a, b):
    return (a[0] and b[0]), "%s; %s" % (a[1], b[1])

def read(p):
    with open(p, "rb") as f:
        return f.read()

def write(p, data=b"x"):
    with open(p, "ab") as f:
        f.write(data)

def no_tcp(addr):
    try:
        c = socket.create_connection(addr, timeout=3)
    except OSError as exc:
        return True, "refused: %r" % (exc,)
    c.close()
    return False, "connected to %s:%s" % addr

def read_only():
    if read(cfg["ro_file"]) != b"haskap-ro":
        return False, "could not read the given file"
    return both(denied(lambda: write(os.path.join(cfg["ro_dir"], "new.txt"))),
                denied(lambda: write(cfg["ro_file"])))

def read_write():
    p = os.path.join(cfg["rw_dir"], "w.txt")
    write(p, b"haskap-rw")
    return read(p) == b"haskap-rw", "written"

def sealed():
    if read(cfg["sealed_file"]) != b"haskap-sealed":
        return False, "could not read the sealed file"
    write(os.path.join(cfg["pinned_dir"], "w.txt"))
    checks = [denied(lambda: write(cfg["sealed_file"])),
              denied(lambda: write(os.path.join(cfg["sealed_dir"], "new.txt"))),
              denied(lambda: os.rename(cfg["sealed_dir"], cfg["sealed_dir"] + "-moved")),
              denied(lambda: os.rename(cfg["pinned_dir"], cfg["pinned_dir"] + "-moved"))]
    return all(c[0] for c in checks), "; ".join(c[1] for c in checks)

def own_loopback():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    srv.settimeout(5)
    c = socket.create_connection(srv.getsockname(), timeout=5)
    a, _ = srv.accept()
    c.sendall(b"x")
    ok = a.recv(1) == b"x"
    for s in (a, c, srv):
        s.close()
    return ok, "listen and connect on 127.0.0.1"

def unix_socket():
    ws = ctypes.WinDLL("ws2_32", use_last_error=True)
    SOCKET = ctypes.c_size_t
    ws.WSAStartup.argtypes = [ctypes.c_uint16, ctypes.c_void_p]
    ws.socket.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
    ws.socket.restype = SOCKET
    ws.connect.argtypes = [SOCKET, ctypes.c_void_p, ctypes.c_int]
    ws.send.argtypes = [SOCKET, ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
    ws.closesocket.argtypes = [SOCKET]
    class SUN(ctypes.Structure):
        _fields_ = [("family", ctypes.c_uint16), ("path", ctypes.c_char * 108)]
    ws.WSAStartup(0x0202, ctypes.create_string_buffer(512))
    s = ws.socket(1, 1, 0)
    if s == SOCKET(-1).value:
        return False, "no AF_UNIX socket (WSA error %d)" % ws.WSAGetLastError()
    try:
        addr = SUN(1, cfg["unix_path"].encode("utf-8"))
        if ws.connect(s, ctypes.byref(addr), ctypes.sizeof(addr)) != 0:
            return False, "connect failed (WSA error %d)" % ws.WSAGetLastError()
        if ws.send(s, b"haskap", 6, 0) != 6:
            return False, "send failed (WSA error %d)" % ws.WSAGetLastError()
        return True, "connected"
    finally:
        ws.closesocket(s)

def grandchild():
    p = subprocess.Popen([sys.executable, "-I", "-S", "-c", "import time; time.sleep(120)"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    out["grandchild_pid"] = p.pid
    return True, "started %d" % p.pid

def inbound():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    srv.settimeout(0.2)
    done = threading.Event()
    threading.Thread(target=lambda: (sys.stdin.readline(), done.set()), daemon=True).start()
    print("LISTEN %d" % srv.getsockname()[1], flush=True)
    end = time.monotonic() + 20
    while not done.is_set() and time.monotonic() < end:
        try:
            a, peer = srv.accept()
        except OSError:
            continue
        a.close()
        return False, "accepted a connection from %s:%s" % peer
    srv.close()
    return done.is_set(), "nothing accepted" if done.is_set() else "the check never finished"

run("secret", lambda: denied(lambda: read(cfg["secret"])))
run("read_only", read_only)
run("read_write", read_write)
run("hidden", lambda: both(denied(lambda: read(cfg["hidden_file"])),
                           denied(lambda: os.listdir(cfg["hidden_dir"]))))
run("sealed", sealed)
run("internet", lambda: no_tcp(("1.1.1.1", 443)))
run("host_loopback", lambda: no_tcp(("127.0.0.1", cfg["tcp_port"])))
run("own_loopback", own_loopback)
run("unix_socket", unix_socket)
run("kill_tree", grandchild)
run("inbound_loopback", inbound)
print(json.dumps(out), flush=True)
'''


class _UnixListener:
    # A listening AF_UNIX socket of this process at ``path`` (through ws2_32: CPython has no
    # AF_UNIX on Windows), accepting one connection in a thread and keeping what it sent.
    def __init__(self, path: str):
        self.api = _api()
        self.path = path
        self.received = b""
        self.closed = False
        self.api.WSAStartup(0x0202, ctypes.create_string_buffer(512))
        self.sock = self.api.socket(1, 1, 0)
        if self.sock == INVALID_SOCKET:
            raise _ProbeFailed(f"this Windows has no AF_UNIX sockets (WSA error "
                               f"{self.api.WSAGetLastError()})")
        addr = SOCKADDR_UN(1, path.encode("utf-8"))
        if (self.api.bind(self.sock, ctypes.byref(addr), ctypes.sizeof(addr)) != 0
                or self.api.listen(self.sock, 4) != 0):
            code = self.api.WSAGetLastError()
            self.api.closesocket(self.sock)
            raise _ProbeFailed(f"could not listen on a Unix socket file (WSA error {code})")
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        conn = self.api.accept(self.sock, None, None)
        if conn == INVALID_SOCKET:
            return
        buf = ctypes.create_string_buffer(16)
        n = self.api.recv(conn, buf, 16, 0)
        if n > 0:
            self.received = buf.raw[:n]
        self.api.closesocket(conn)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.thread.join(2)
        self.api.closesocket(self.sock)
        self.thread.join(2)
        with contextlib.suppress(OSError):
            os.remove(self.path)


def _quiet(fn, *args) -> None:
    with contextlib.suppress(Exception):
        fn(*args)


# Returns: The results of every control (key -> {"ok", "detail"}), from the probe program run
#   in a fresh AppContainer and job plus what this side saw (the Unix socket's received bytes,
#   the grandchild's end, the outside connection to the sandbox's listener).
# Errors: _ProbeFailed or WindowsSandboxError when the check cannot be set up or run.
def _probe() -> dict:
    import msvcrt

    api = _api()
    with contextlib.ExitStack() as stack:
        base = tempfile.mkdtemp(prefix="haskap-probe-", dir=os.environ.get("LOCALAPPDATA"))
        stack.callback(shutil.rmtree, base, True)
        paths = {k: os.path.join(base, k) for k in ("script", "ro", "rw", "sock")}
        for p in paths.values():
            os.mkdir(p)
        hidden = os.path.join(paths["ro"], "hidden")
        os.mkdir(hidden)
        # A read-only place inside a writable one, and the folder on the way to it, as a jail
        # makes them (windows_jail: "seal" and "pin").
        pinned = os.path.join(paths["rw"], "pinned")
        sealed = os.path.join(pinned, "sealed")
        os.makedirs(sealed)
        files = {os.path.join(base, "secret.txt"): b"haskap-secret",
                 os.path.join(paths["ro"], "file.txt"): b"haskap-ro",
                 os.path.join(hidden, "secret.txt"): b"haskap-hidden",
                 os.path.join(sealed, "file.txt"): b"haskap-sealed",
                 os.path.join(paths["script"], "probe.py"): PROBE_SCRIPT.encode("utf-8")}
        for p, data in files.items():
            with open(p, "wb") as f:
                f.write(data)

        container = new_container()
        stack.callback(_quiet, container.delete)

        def give(path: str, access: str) -> None:
            g = grant(path, container.sid, access)
            stack.callback(_quiet, g.revoke)

        exe = getattr(sys, "_base_executable", None) or sys.executable
        try:
            for d in dict.fromkeys([os.path.dirname(exe), sys.base_prefix]):
                # The interpreter's folder every container may read, set once
                # (share_with_containers), as the launcher does for a jail.
                share_with_containers(d)
                if not readable_by_every_container(d):
                    give(d, "read")
        except WindowsSandboxError as exc:
            if getattr(exc, "winerror", None) != ERROR_ACCESS_DENIED:
                raise
            # A system folder (Program Files): readable by every AppContainer already.
        give(paths["script"], "read")
        give(paths["ro"], "read")
        give(hidden, "deny")
        give(paths["rw"], "write")
        give(pinned, "pin")
        give(sealed, "seal")

        host = socket.socket()
        stack.callback(host.close)
        host.bind(("127.0.0.1", 0))
        host.listen(4)
        sock_path = os.path.join(paths["sock"], "s")
        if len(sock_path.encode("utf-8")) >= 108:
            raise _ProbeFailed("the temporary folder's path is too long for a Unix socket")
        unix = _UnixListener(sock_path)
        stack.callback(unix.close)
        give(sock_path, "use")

        cfg = {"secret": os.path.join(base, "secret.txt"),
               "ro_dir": paths["ro"], "ro_file": os.path.join(paths["ro"], "file.txt"),
               "rw_dir": paths["rw"], "hidden_dir": hidden,
               "hidden_file": os.path.join(hidden, "secret.txt"),
               "pinned_dir": pinned, "sealed_dir": sealed,
               "sealed_file": os.path.join(sealed, "file.txt"),
               "tcp_port": host.getsockname()[1], "unix_path": sock_path}
        env = {k: v for k, v in os.environ.items()
               if k.upper() in ("SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "COMSPEC")}
        # LOCALAPPDATA is the probe's own folder, never this person's (start needs one).
        env.update(TEMP=paths["rw"], TMP=paths["rw"], LOCALAPPDATA=paths["rw"])
        out_r, out_w = os.pipe()
        in_r, in_w = os.pipe()
        stack.callback(_quiet, os.close, out_r)
        stack.callback(_quiet, os.close, in_w)
        try:
            started = start([exe, "-I", "-S", os.path.join(paths["script"], "probe.py"),
                             json.dumps(cfg).encode("utf-8").hex()],
                            container=container, cwd=paths["script"], env=env,
                            limits=Limits(memory_mb=1024, max_processes=8),
                            job_name=job_name_for(container),
                            stdin=msvcrt.get_osfhandle(in_r),
                            stdout=msvcrt.get_osfhandle(out_w),
                            stderr=msvcrt.get_osfhandle(out_w))
        except WindowsSandboxError as exc:
            raise _ProbeFailed(f"could not start a program in an AppContainer: {exc}") from exc
        finally:
            os.close(out_w)
            os.close(in_r)
        stack.callback(_quiet, started.close)

        lines: list[str] = []
        inbound: dict = {}

        def reader() -> None:
            with os.fdopen(os.dup(out_r), "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    lines.append(line)
                    if line.startswith("LISTEN ") and not inbound:
                        inbound.update(_outside_connect(int(line.split()[1])))
                        _quiet(os.write, in_w, b"done\n")

        t = threading.Thread(target=reader, daemon=True)
        t.start()
        code = started.wait(PROBE_TIMEOUT)
        if code is None:
            raise _ProbeFailed(f"the check program did not finish within {PROBE_TIMEOUT:.0f} "
                               "seconds")
        t.join(5)
        found = [ln for ln in lines if ln.startswith("{")]
        if not found:
            tail = " | ".join(lines[-3:])[:300]
            raise _ProbeFailed(f"the check program did not report (exit code {code}"
                               + (f"; it said: {tail}" if tail else "") + ")")
        results = json.loads(found[-1])

        # 8: what the Unix socket's listener received, not only that the child connected.
        unix.close()
        if results.get("unix_socket", {}).get("ok") and unix.received != b"haskap":
            results["unix_socket"] = {"ok": False, "detail": "the listener received nothing"}
        # 9: the grandchild must be in the job, and end when the job is closed.
        results["kill_tree"] = _kill_tree(api, started, results)
        # 10: the outside connection must have failed and the sandbox accepted nothing.
        if results.get("inbound_loopback", {}).get("ok") and not inbound.get("ok"):
            results["inbound_loopback"] = inbound or {"ok": False, "detail": "not tried"}
        return results


def _outside_connect(port: int) -> dict:
    try:
        c = socket.create_connection(("127.0.0.1", port), timeout=3)
    except OSError as exc:
        return {"ok": True, "detail": f"refused: {exc!r}"}
    c.close()
    return {"ok": False, "detail": f"this process connected to the sandbox's port {port}"}


def _kill_tree(api, started: Started, results: dict) -> dict:
    pid = int(results.get("grandchild_pid") or 0)
    if not results.get("kill_tree", {}).get("ok") or not pid:
        return results.get("kill_tree") or {"ok": False, "detail": "no grandchild started"}
    h = api.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, pid)
    if not h:
        return {"ok": False, "detail": f"could not open the grandchild ({ctypes.get_last_error()})"}
    try:
        if api.WaitForSingleObject(h, 0) != WAIT_TIMEOUT:
            return {"ok": False, "detail": "the grandchild ended by itself"}
        if pid not in started.pids():
            return {"ok": False, "detail": "the grandchild was not in the job"}
        started.close()
        if api.WaitForSingleObject(h, 5000) != WAIT_OBJECT_0:
            return {"ok": False, "detail": "the grandchild still ran after the job was closed"}
        return {"ok": True, "detail": "ended with the job"}
    finally:
        api.CloseHandle(h)
