# adapters/_shared/injail/confine.py
# Purpose: Keeps the run's grant token from the commands an agent runs, inside its jail, where
#   every process is the same user and could otherwise read another's start environment or
#   memory (/proc/<pid>/environ, /proc/<pid>/mem):
#   * restrict(): puts the calling process, and so the command it then becomes or starts, in a
#     Landlock domain of its own nested below the agent's (every file access still allowed:
#     one rule grants all on /). A process in a nested domain cannot ptrace, nor read the
#     /proc environ, memory or open files of, a process outside it (the kernel's Landlock
#     ptrace restriction), so the command cannot read the agent's, pid 1's or the forwarder's.
#     It needs Landlock ABI 2 or later (Linux 5.19; with ABI 1 every rename or link across
#     folders would fail); on an older kernel, or with Landlock off, it does nothing and says
#     so (the entry's Risk line says what that leaves open);
#   * not_dumpable(): marks the calling process non-dumpable, so no other process of the same
#     user can read its /proc environ or memory: for Haskap's own code running inside the
#     agent's process (a Python shim, the extracted agents' executor);
#   * protect_process(): its Windows form, an access list no other process of the AppContainer
#     may open the process by;
#   * without_client_only(): an environment without the variables HASKAP_CLIENT_ONLY names
#     (the variable the agent's model client reads the grant token from);
#   * private_folder(): a new folder of the caller's own (tempfile.mkdtemp's), which on Windows
#     takes the access list it inherits: Python (3.12.4 and later) gives a folder made with mode
#     0o700 an access list of SYSTEM, Administrators and its owner alone, which names no
#     AppContainer, so a program in Haskap's Windows jail could not use the folder it made (a
#     nested client's home: PermissionError on its first file). The jail's folders already keep
#     what they hold to this user and its container.
#   Run as a program, ``confine.py --probe`` prints the Landlock ABI the kernel offers.
# Used by: adapters/_shared/injail/tool_shell.py, confined_shell.py, checked_shell.py and
#   grant_guard.py; harness.host.extracted_injail and harness.extract.responses_agent (the
#   extracted agents' commands); harness.entries.broker (the ABI, for the run's record); on
#   Windows project_session.py, haskap_ask_mcp.py and the programs running a hosted agent's
#   wrapper (harness.runtime.windows_launcher.write_command, which carries a copy).
#   Standard library only (ctypes); safe to import from any Python in a jail.
#   haskap-helper, the native form of tool_shell.py and checked_shell.py, does what restrict(),
#   without_client_only() and the loader variables do (native/helpers/src/confine.rs): a change
#   here is a change there too (tests/entries/test_native_helpers.py).

from __future__ import annotations

import ctypes
import os
import struct
import sys

# The Landlock system calls (the same numbers on every architecture Linux gives them).
_CREATE, _ADD, _RESTRICT = 444, 445, 446
_CREATE_RULESET_VERSION = 1
_RULE_PATH_BENEATH = 1
_PR_SET_DUMPABLE = 4
_PR_SET_NO_NEW_PRIVS = 38
# The least ABI confinement is applied with (see the header).
MIN_ABI = 2
# Every file access right an ABI knows (ABI 1: execute .. make symlink; 2: refer;
# 3: truncate; 5: ioctl on devices).
_ABI1_FS = (1 << 13) - 1
_FS_BY_ABI = {1: _ABI1_FS, 2: _ABI1_FS | 1 << 13, 3: _ABI1_FS | 1 << 13 | 1 << 14,
              4: _ABI1_FS | 1 << 13 | 1 << 14}
_FS_LATEST = _ABI1_FS | 1 << 13 | 1 << 14 | 1 << 15
# Set in a process once restrict() has confined it.
CONFINED_ENV = "HASKAP_CONFINED"
CLIENT_ONLY_ENV = "HASKAP_CLIENT_ONLY"


class _RulesetAttr(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64)]


# Returns: struct landlock_path_beneath_attr (packed: a u64 then an s32) for ``rights`` under
#   the folder open as ``fd``.
def _path_beneath(rights: int, fd: int):
    return ctypes.create_string_buffer(struct.pack("=Qi", rights, fd), 12)


def _libc():
    return ctypes.CDLL(None, use_errno=True)


# Returns: The Landlock ABI the kernel offers (0 when it offers none, or Landlock is off).
def abi() -> int:
    if not sys.platform.startswith("linux"):
        return 0
    try:
        v = _libc().syscall(ctypes.c_long(_CREATE), None, ctypes.c_size_t(0),
                            ctypes.c_uint32(_CREATE_RULESET_VERSION))
    except (OSError, AttributeError):
        return 0
    return int(v) if v > 0 else 0


# Puts the calling process in a nested Landlock domain that allows every file access (see the
# header). Returns: the ABI used, or 0 when confinement is not available here (nothing done).
# Errors: OSError when the kernel offers it but refuses the ruleset (nothing is half-done:
#   the process is confined only by the last call).
def restrict() -> int:
    version = abi()
    if version < MIN_ABI:
        return 0
    libc = _libc()
    rights = _FS_BY_ABI.get(version, _FS_LATEST)
    attr = _RulesetAttr(rights)
    rfd = libc.syscall(ctypes.c_long(_CREATE), ctypes.byref(attr),
                       ctypes.c_size_t(ctypes.sizeof(attr)), ctypes.c_uint32(0))
    if rfd < 0:
        raise OSError(ctypes.get_errno(), "landlock_create_ruleset")
    try:
        root = os.open("/", os.O_PATH | os.O_CLOEXEC)
        try:
            rule = _path_beneath(rights, root)
            if libc.syscall(ctypes.c_long(_ADD), ctypes.c_int(rfd),
                            ctypes.c_int(_RULE_PATH_BENEATH), rule,
                            ctypes.c_uint32(0)) < 0:
                raise OSError(ctypes.get_errno(), "landlock_add_rule")
        finally:
            os.close(root)
        if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) < 0:
            raise OSError(ctypes.get_errno(), "prctl(PR_SET_NO_NEW_PRIVS)")
        if libc.syscall(ctypes.c_long(_RESTRICT), ctypes.c_int(rfd), ctypes.c_uint32(0)) < 0:
            raise OSError(ctypes.get_errno(), "landlock_restrict_self")
    finally:
        os.close(rfd)
    os.environ[CONFINED_ENV] = str(version)
    return version


_PREPARED = {}


# Returns: A function that confines the process calling it as restrict() does, for a child
#   between fork and exec (a preexec_fn): the ruleset is made here, once per process, so the
#   child only makes a few system calls (no library is loaded after a fork), then makes itself
#   dumpable again for the program it becomes; where the kernel cannot confine, a function
#   that only does the latter (its ``unconfined`` attribute set).
def prepared():
    if "fn" in _PREPARED:
        return _PREPARED["fn"]
    fn = None
    version = abi()
    if version >= MIN_ABI:
        libc = _libc()
        rights = _FS_BY_ABI.get(version, _FS_LATEST)
        attr = _RulesetAttr(rights)
        rfd = libc.syscall(ctypes.c_long(_CREATE), ctypes.byref(attr),
                           ctypes.c_size_t(ctypes.sizeof(attr)), ctypes.c_uint32(0))
        if rfd >= 0:
            root = os.open("/", os.O_PATH | os.O_CLOEXEC)
            ok = libc.syscall(ctypes.c_long(_ADD), ctypes.c_int(rfd),
                              ctypes.c_int(_RULE_PATH_BENEATH), _path_beneath(rights, root),
                              ctypes.c_uint32(0)) >= 0
            os.close(root)
            os.set_inheritable(rfd, False)
            if ok:
                syscall, prctl = libc.syscall, libc.prctl
                n_restrict, fd = ctypes.c_long(_RESTRICT), ctypes.c_int(rfd)
                zero = ctypes.c_uint32(0)

                def fn() -> None:
                    if prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) < 0 \
                            or syscall(n_restrict, fd, zero) < 0:
                        raise OSError(ctypes.get_errno(), "landlock_restrict_self")
                    # Dumpable again for the program it becomes (a non-dumpable parent's child
                    # is not, and the exec check, harness.runtime.execve_guard, must read the
                    # program's arguments from it); confined, no command can read it.
                    prctl(_PR_SET_DUMPABLE, 1, 0, 0, 0)
            else:
                os.close(rfd)
    if fn is None:
        prctl_ = _libc().prctl if sys.platform.startswith("linux") else None

        def fn() -> None:
            # Not confined (this kernel cannot): still dumpable again for the exec check.
            if prctl_ is not None:
                prctl_(_PR_SET_DUMPABLE, 1, 0, 0, 0)

        fn.unconfined = True
    _PREPARED["fn"] = fn
    return fn


# Marks the calling process non-dumpable (see the header); on Windows, closes it to the other
# processes of its AppContainer (protect_process), what that does on Linux.
# Returns: whether it now is.
def not_dumpable() -> bool:
    if sys.platform == "win32":
        return protect_process()
    if not sys.platform.startswith("linux"):
        return False
    try:
        return _libc().prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0) == 0
    except (OSError, AttributeError):
        return False


# The access list protect_process() gives: SYSTEM and the process's owner, nothing else.
_PRIVATE_PROCESS_SDDL = "D:P(A;;GA;;;SY)(A;;GA;;;OW)"
# What an ``observable`` one also gives its own AppContainer: PROCESS_TERMINATE,
# PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_QUERY_INFORMATION and SYNCHRONIZE (whether it runs,
# its exit status, asking about it, ending it), never PROCESS_VM_READ: what the host's guard
# leaves a jail of the other programs it closes (harness/runtime/windows_private.py).
_OBSERVE_RIGHTS = 0x0001 | 0x1000 | 0x0400 | 0x100000


# Windows: gives the calling process an access list that names only SYSTEM and its owner, so no
# other process of its AppContainer (each of which has the same user, and the container's SID that
# a process's default access list grants everything) can open it to read its memory or its
# environment (PROCESS_VM_READ), the form not_dumpable() has there. Programs it starts get their
# own default access list, so each still reads (and the exec check still holds) its own children.
# With ``observable``, the other processes of its own AppContainer may still see whether it runs,
# ask about it, wait for it and end it (_OBSERVE_RIGHTS), as an orchestrator watching its workers
# by their ids must (Bernstein's: its shim's sitecustomize.py), and BusyBox's sh its parent
# before it waits at an exec (a private command program's: harness/runtime/windows_launcher.py);
# none may read it.
# Returns: whether it now is (False off Windows, or when Windows refuses).
def protect_process(observable: bool = False) -> bool:
    if sys.platform != "win32":
        return False
    try:
        from ctypes import wintypes

        advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        sddl = _PRIVATE_PROCESS_SDDL
        if observable:
            container = _container_sid(advapi, kernel)
            if container is None:
                return False
            if container:
                sddl += f"(A;;{_OBSERVE_RIGHTS:#x};;;{container})"
        sd = ctypes.c_void_p()
        if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                sddl, 1, ctypes.byref(sd), None):
            return False
        try:
            dacl, present, defaulted = ctypes.c_void_p(), wintypes.BOOL(), wintypes.BOOL()
            if not advapi.GetSecurityDescriptorDacl(sd, ctypes.byref(present), ctypes.byref(dacl),
                                                    ctypes.byref(defaulted)):
                return False
            advapi.SetSecurityInfo.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.DWORD,
                                               ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                               ctypes.c_void_p]
            kernel.GetCurrentProcess.restype = wintypes.HANDLE
            # SE_KERNEL_OBJECT, DACL_SECURITY_INFORMATION | PROTECTED_DACL_SECURITY_INFORMATION.
            return advapi.SetSecurityInfo(kernel.GetCurrentProcess(), 6, 0x4 | 0x80000000,
                                          None, None, dacl, None) == 0
        finally:
            kernel.LocalFree(sd)
    except (OSError, AttributeError):
        return False


# Returns: The calling process's AppContainer SID as a string ("S-1-15-2-..."), "" when it runs
#   in none, None when Windows does not say.
def _container_sid(advapi, kernel) -> str | None:
    from ctypes import wintypes

    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                        ctypes.POINTER(wintypes.HANDLE)]
    advapi.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                           wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    token = wintypes.HANDLE()
    # TOKEN_QUERY.
    if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), 0x8, ctypes.byref(token)):
        return None
    try:
        size = wintypes.DWORD()
        # TokenAppContainerSid: a TOKEN_APPCONTAINER_INFORMATION, its one field the SID or NULL.
        advapi.GetTokenInformation(token, 31, None, 0, ctypes.byref(size))
        if not size.value:
            return None
        buf = ctypes.create_string_buffer(size.value)
        if not advapi.GetTokenInformation(token, 31, buf, size, ctypes.byref(size)):
            return None
        sid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
        if not sid:
            return ""
        text = wintypes.LPWSTR()
        if not advapi.ConvertSidToStringSidW(sid, ctypes.byref(text)):
            return None
        try:
            return text.value
        finally:
            kernel.LocalFree(text)
    finally:
        kernel.CloseHandle(token)


# Returns: The path of a new, empty folder under ``parent`` (the temporary folder when None) named
#   ``prefix`` and a random part, for the caller alone: tempfile.mkdtemp's, made on Windows with
#   the access list it inherits (above).
# Errors: OSError when it cannot be made (FileExistsError when every name tried is taken).
def private_folder(prefix: str, parent: str | None = None) -> str:
    import tempfile

    if sys.platform != "win32":
        return tempfile.mkdtemp(prefix=prefix, dir=parent)
    import secrets

    parent = parent or tempfile.gettempdir()
    for _ in range(100):
        path = os.path.abspath(os.path.join(parent, prefix + secrets.token_hex(6)))
        try:
            os.mkdir(path)
        except FileExistsError:
            continue
        return path
    raise FileExistsError(f"no free name for a folder {prefix}* in {parent}")


# Makes the calling process dumpable again (a forked child of a non-dumpable process, before
# it runs a program of its own).
def dumpable_again() -> None:
    if sys.platform.startswith("linux"):
        try:
            _libc().prctl(_PR_SET_DUMPABLE, 1, 0, 0, 0)
        except (OSError, AttributeError):
            pass


# Returns: The variables ``env`` names in HASKAP_CLIENT_ONLY (comma-separated).
def client_only(env=None) -> tuple[str, ...]:
    raw = str((os.environ if env is None else env).get(CLIENT_ONLY_ENV) or "")
    return tuple(n.strip() for n in raw.split(",") if n.strip())


# Returns: ``env`` without the variables it names in HASKAP_CLIENT_ONLY (that list kept, so a
#   command's own children are kept from them too).
def without_client_only(env) -> dict:
    hidden = set(client_only(env))
    return {k: v for k, v in dict(env).items() if k not in hidden}


# Variables that change what a program starts or loads before the checked line itself does
# (a library, a module path, startup code, shell options and functions), and the prefixes of
# those: a checked line runs without them.
LOADER_ENV = frozenset({
    "BASH_ENV", "ENV", "NODE_OPTIONS", "NODE_PATH", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONHOME",
    "PYTHONINSPECT", "PYTHONUSERBASE", "PERL5OPT", "PERL5LIB", "PERLLIB", "RUBYOPT", "RUBYLIB",
    "SHELLOPTS", "BASHOPTS", "PS4", "IFS", "GLOBIGNORE", "PROMPT_COMMAND", "CDPATH", "GCONV_PATH",
    "LOCPATH", "NLSPATH", "HOSTALIASES"})
LOADER_ENV_PREFIXES = ("LD_", "DYLD_", "BASH_FUNC_")


# Returns: Whether ``name`` is one of those variables (LOADER_ENV).
def is_loader_env(name: str) -> bool:
    return name in LOADER_ENV or name.startswith(LOADER_ENV_PREFIXES)


# Returns: ``env`` without the variables that change what a checked line runs (LOADER_ENV).
def without_loader_env(env) -> dict:
    return {k: v for k, v in dict(env).items() if not is_loader_env(k)}


if __name__ == "__main__":
    if sys.argv[1:] == ["--probe"]:
        print(abi())
        raise SystemExit(0)
    raise SystemExit("usage: confine.py --probe")
