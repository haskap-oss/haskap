# harness/runtime/execve_guard.py
# Purpose: Kernel-level check of every program a catalog entry's process tree starts: a
#   seccomp filter hands each execve and execveat to a supervisor outside the jail, which
#   reads the program and its arguments, asks Haskap's safety check (the RiskChecker, over
#   the run's risk-service socket) and lets the call go on or fails it with EPERM. Every
#   exec is written to a JSONL audit record. The "execve-audit" delivery of the
#   risky_commands control (harness.entries.manifest.DELIVERY).
# Used by: harness.entries.broker (an ExecGuard per entry launch, started beside the
#   jailed process), harness.entries.remote_agent; this file is also the launch helper, run
#   by path with ``python -I`` (``--fd N -- COMMAND``), so its top level imports the
#   standard library only. tests/entries/test_execve_guard.py,
#   tests/entries/test_exec_guard_rust.py.
#
# Two supervisors, one behaviour. Where its binary is (staged with the desktop app at
# harness/platform/bin/, or built in a checkout at harness/platform/linux/command-check/target/release/), the supervisor
# is harness/platform/linux/command-check (Rust): a small process of its own, so checking an exec costs no
# Python and never waits on the broker's GIL (as a thread of the broker it added 0.6 ms per
# exec on an idle computer and over a second when other threads of the broker were busy).
# Elsewhere (a machine's kit, a checkout without cargo) it is the Python below, which the
# Rust port follows line for line and is tested against (HASKAP_EXEC_GUARD=python or rust
# chooses; unset, Rust when its binary is there and not older than its source).
#
# How it works:
# - ExecGuard.wrap puts the launch helper in front of the jail command (bwrap ...). The
#   helper sets no_new_privs, installs the filter (_program) with a user-notification
#   listener, hands the listener to the supervisor over an inherited socketpair, waits for
#   its answer and then execs the command. bwrap and everything in the jail inherit the
#   filter; nothing in the jail holds the listener. (bwrap's own --seccomp/--add-seccomp-fd
#   load filters with PR_SET_SECCOMP, which cannot return a listener, so they cannot be used
#   for this.) With the Rust supervisor its binary is started instead: it forks, the child is
#   the helper (behind a memory scope's systemd-run when there is one: ExecGuard.under, so
#   the scope holds the jail alone), and the parent stays the supervisor and the jail's
#   parent. It exits as its child exits (the same code, or killed by the same signal),
#   passes on to the child the signals its own parent sends it, and ends when ExecGuard's
#   process ends; the broker's pause, resume and stop of the tree leave it out, its kill does
#   not (supervisor).
# - The filter: execve and execveat of the native ABI notify the supervisor; execve and
#   execveat of the x32 and 32-bit compat ABIs fail with EPERM (they would not be seen);
#   every other syscall is allowed.
# - The supervisor (a thread in the broker, or the Rust process above the jail; outside the
#   jail and its pid namespace either way) reads
#   the path and argv from /proc/TID/mem, checks the notification is still valid (the
#   memory read was the asker's), opens the program as the jail sees it (openat2
#   RESOLVE_IN_ROOT on /proc/TID/root), and decides on the command a hook would have seen:
#   a shell's -c script, or the program's real name and its arguments.
# - Decision: commands Haskap itself launches (trust) pass; a command already allowed by
#   the deterministic step passes from the allow-cache; a command with no URL that the
#   RiskChecker's deterministic classify finds nothing risky in passes (the RiskChecker
#   would answer the same, without a model); anything else goes to the risk service (the
#   same classifier, model check and durable record as every hook). No service, no answer,
#   or any error: EPERM. A program with no file (memfd, a deleted file) is refused.
# - Audit mode (enforce False) records and refuses nothing, but for a launch asked to (marked:
#   a LaunchPlan's exec_check_marked) it enforces, as above, for each process marked for the
#   check: one with more seccomp filters than the tree has (/proc/PID/status Seccomp_filters),
#   which only a filter of its own or an ancestor's gives, and no process can take off
#   (adapters/_shared/injail/checked_server.py marks a project's MCP server so).
# - A refused exec fails with EPERM, so the program never runs; one line saying why is
#   written to the asking process's standard error. A file the jail does not have
#   (ENOENT, ENOTDIR: a shell or execvp trying each PATH folder) gets that errno back with
#   no check and no row; the same process asking the same refused command again within
#   REFUSED_MEMO seconds is refused without asking again.
#
# Time of check and time of use: "continue" lets the kernel re-read the path and argv from
# the process's memory after the check, and another thread (or anything else that can write
# that memory: a vfork parent's other threads, a shared mapping, a ptrace-capable ancestor)
# can change them in between; the kernel offers no way to exec on the asker's behalf. In a
# test with a thread swapping a -c script, about one exec in ten ran something other than
# what was read. So every allowed exec is verified (_Verify) before the new program runs:
# with a killable notification wait (SECCOMP_FILTER_FLAG_WAIT_KILLABLE_RECV, Linux 5.19),
# the asking thread is sent SIGSTOP just before "continue"; it cannot act on it while in the
# call, takes it on its way back to user space, and so stops before the first instruction
# of whatever the kernel exec'd (pending signals survive execve). The stopped image is
# then compared with what was checked: the file (/proc/PID/exe by device, inode and name;
# a script's interpreter chain and its name in the arguments) and the argument list the
# kernel copied (/proc/PID/cmdline, unchanged since the program has not run). Anything
# else is checked like any exec and killed (SIGKILL) when refused, otherwise continued
# (SIGCONT). A failed exec stops in the old image and is continued. The test that wrote
# its marker 54 times in 1000 tries with checking after the fact wrote it 0 times held.
# Limits of the hold: a parent that watches its children's stops (WUNTRACED: an
# interactive shell with job control, a debugger) sees each exec's stop and continue; a
# traced process's SIGSTOP goes to its tracer first; the run's own pause (SIGSTOP to the
# tree) can be undone for one process by the continue. Without the killable wait (older
# kernels) the check is after the fact: the image is verified as soon as it changed, and a
# swapped program can run for that moment (microseconds to milliseconds) before it is
# killed. A program that has neither stopped nor changed after VERIFY_LIMIT seconds is ended
# ("unverified" row), never let go unchecked.
# The tree must stay below the supervisor's process: Yama (ptrace_scope 1) lets it read
# only its descendants' memory (the broker is the jail's ancestor; the Rust supervisor its
# parent, never a subreaper). In the jail (its own pid namespace) orphans stay under bwrap;
# outside one, an orphan's execs are refused (EPERM). The Rust supervisor gives the checks
# still running when its child ends two seconds, then ends them (a held one is killed).
# Not covered: a filter of the entry's own that wants a listener (the kernel allows one per
# filter tree: EBUSY); a shell fed a script on standard input (each program it starts is
# still checked); a script's contents (as with hooks: a script is checked by its name and
# arguments); programs the kernel starts itself (modprobe, core-dump helpers: outside
# the jail's reach). A setuid bwrap cannot run under no_new_privs; wrap refuses it.

from __future__ import annotations

import collections
import contextlib
import ctypes
import errno
import json
import os
import select
import shlex
import shutil
import signal
import socket
import stat
import struct
import sys
import tempfile
import threading
import time

# Per architecture: the audit id, and the numbers of seccomp, execve, execveat; the x32
# execve and execveat (refused); the compat ABI's execve and execveat (refused).
_ARCH = {
    "x86_64": (0xC000003E, 317, 59, 322, (0x40000000 | 520, 0x40000000 | 545), (11, 358)),
    "aarch64": (0xC00000B7, 277, 221, 281, (), (11, 387)),
}
_SYS_PIDFD_OPEN, _SYS_PIDFD_GETFD, _SYS_OPENAT2 = 434, 438, 437
_SECCOMP_SET_MODE_FILTER, _FLAG_NEW_LISTENER, _FLAG_WAIT_KILLABLE = 1, 1 << 3, 1 << 5
# tgkill(2) per architecture.
_SYS_TGKILL = {"x86_64": 234, "aarch64": 131}
_RET_ALLOW, _RET_NOTIFY, _RET_EPERM = 0x7FFF0000, 0x7FC00000, 0x00050000 | errno.EPERM
_NOTIF_RECV, _NOTIF_SEND, _NOTIF_ID_VALID = 0xC0502100, 0xC0182101, 0x40082102
_FLAG_CONTINUE = 1
_PR_SET_NO_NEW_PRIVS = 38
_AT_FDCWD, _AT_EMPTY_PATH = -100, 0x1000
# Lookup failures answered as the kernel would answer them (nothing to run, so no check).
_MISSING = frozenset({errno.ENOENT, errno.ENOTDIR})
_RESOLVE_NO_MAGICLINKS, _RESOLVE_IN_ROOT = 0x02, 0x10
_PAGE = 4096
# What one exec may carry before it is refused as unreadable: argument count and bytes
# (the kernel's own limit is about a quarter of the stack limit, 2 MiB by default).
MAX_ARGS = 1 << 16
MAX_ARGV_BYTES = 4 << 20
# A command longer than this (the RiskChecker's MAX_COMMAND_CHARS) is not parsed here.
MAX_COMMAND_CHARS = 16_000
# How much of each argument, and how many, the audit record keeps.
RECORD_ARG_CHARS, RECORD_ARGS = 2_000, 200
# Commands the deterministic step allowed, remembered (most recent first).
CACHE_SIZE = 8_192
# How long a process's refused command is refused again without asking (a shell or execvp
# trying the same command in the next PATH folder), in seconds.
REFUSED_MEMO = 5.0
# How long an allowed exec is watched for having happened, in seconds.
VERIFY_LIMIT = 30.0
# Programs that run a -c script.
SHELLS = frozenset({"sh", "bash", "dash", "zsh", "ksh", "mksh", "ash", "yash", "posh",
                    "fish", "rbash", "lksh", "pdksh"})
# Programs whose arguments name packages to install (sent to the risk service when the
# command is too long to parse here).
_INSTALLERS = ("pip", "uv", "python", "pipx", "npm", "npx", "pnpm", "yarn", "cargo",
               "gem", "go", "conda", "mamba", "poetry")
RECORD_NAME = "execve-audit.jsonl"
HELPER = os.path.abspath(__file__)
# The Rust supervisor's binary, and where it is found: staged with the desktop app
# (desktop/electron/build.cjs) or in the Docker backend image (desktop/windows/backend/
# Dockerfile), or built in this checkout (cargo build --release).
BINARY = "haskap-exec-guard"
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HELPER)))
STAGED = os.path.join(_ROOT, "harness", "platform", "bin", BINARY)
BUILT = os.path.join(_ROOT, "harness", "platform", "linux", "command-check", "target", "release", BINARY)
# Chooses the supervisor: "python", "rust", or unset (Rust when its binary is there).
BACKEND_ENV = "HASKAP_EXEC_GUARD"

# Raised when the filter or the supervisor cannot be set up; nothing runs unchecked then.
class Unavailable(RuntimeError):
    pass


# Windows has no C library to load by name (and no seccomp): every call through it refuses,
# so this module imports there and the exec-time check is refused there, never skipped.
class _NoLibc:
    def __getattr__(self, name: str):
        raise Unavailable(f"{name} is Linux's; the exec-time command check cannot run here")


_libc = ctypes.CDLL(None, use_errno=True) if sys.platform != "win32" else _NoLibc()


# struct sock_fprog: the filter program's length and its instructions' address.
class _Fprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]


# struct seccomp_notif: one notified syscall (id, asking thread, number, arch, args).
class _Notif(ctypes.Structure):
    _fields_ = [("id", ctypes.c_uint64), ("pid", ctypes.c_uint32), ("flags", ctypes.c_uint32),
                ("nr", ctypes.c_int32), ("arch", ctypes.c_uint32), ("ip", ctypes.c_uint64),
                ("args", ctypes.c_uint64 * 6)]


# struct seccomp_notif_resp: the answer (value, negative errno, flags).
class _Resp(ctypes.Structure):
    _fields_ = [("id", ctypes.c_uint64), ("val", ctypes.c_int64), ("error", ctypes.c_int32),
                ("flags", ctypes.c_uint32)]


# struct open_how for openat2.
class _OpenHow(ctypes.Structure):
    _fields_ = [("flags", ctypes.c_uint64), ("mode", ctypes.c_uint64),
                ("resolve", ctypes.c_uint64)]


# Assembles the filter: native execve/execveat notify; x32 and compat ones return EPERM.
# Returns: (code, jt, jf, k) tuples with jumps resolved to offsets.
def _program(arch) -> list[tuple[int, int, int, int]]:
    audit, _seccomp, execve, execveat, x32, compat = arch
    ld, jeq, jge, ret = 0x20, 0x15, 0x35, 0x06
    code: list = []
    labels: dict[str, int] = {}

    # Marks the next instruction as label name's target.
    def at(name):
        labels[name] = len(code)

    # Appends one instruction; jt/jf are label names ("" is the next instruction).
    def op(c, k, jt="", jf=""):
        code.append((c, jt, jf, k))

    op(ld, 4)                                  # the architecture
    op(jeq, audit, "native", "")
    op(ld, 0)                                  # another ABI: its execs are refused
    for nr in compat:
        op(jeq, nr, "deny", "")
    op(ret, _RET_ALLOW)
    at("native")
    op(ld, 0)
    op(jeq, execve, "notify", "")
    op(jeq, execveat, "notify", "")
    if x32:
        op(jge, 0x40000000, "", "allow")
        for nr in x32:
            op(jeq, nr, "deny", "")
    at("allow")
    op(ret, _RET_ALLOW)
    at("notify")
    op(ret, _RET_NOTIFY)
    at("deny")
    op(ret, _RET_EPERM)
    return [(c, labels[jt] - i - 1 if jt else 0, labels[jf] - i - 1 if jf else 0, k)
            for i, (c, jt, jf, k) in enumerate(code)]


# Returns: This machine's _ARCH entry.
# Errors: Unavailable on an architecture with no filter.
def _arch():
    arch = _ARCH.get(os.uname().machine)
    if arch is None:
        raise Unavailable(f"no execve filter for {os.uname().machine}")
    return arch


# Installs the filter on this process (and so on everything it execs and starts).
# Returns: (the user-notification listener descriptor, whether a received notification's
#   wait is killable only: SECCOMP_FILTER_FLAG_WAIT_KILLABLE_RECV, Linux 5.19; without it
#   a new image cannot be held stopped before it runs, see _Verify).
# Errors: Unavailable when no_new_privs or the filter cannot be set.
# Side effects: Sets no_new_privs; irreversibly filters this process's execs.
def install() -> tuple[int, bool]:
    arch = _arch()
    if _libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise Unavailable(f"no_new_privs: {os.strerror(ctypes.get_errno())}")
    prog = _program(arch)
    raw = b"".join(struct.pack("=HBBI", *ins) for ins in prog)
    buf = ctypes.create_string_buffer(raw, len(raw))
    fprog = _Fprog(len(prog), ctypes.cast(buf, ctypes.c_void_p))
    killable = True
    fd = _libc.syscall(ctypes.c_long(arch[1]), _SECCOMP_SET_MODE_FILTER,
                       _FLAG_NEW_LISTENER | _FLAG_WAIT_KILLABLE, ctypes.byref(fprog))
    if fd < 0 and ctypes.get_errno() == errno.EINVAL:
        killable = False
        fd = _libc.syscall(ctypes.c_long(arch[1]), _SECCOMP_SET_MODE_FILTER,
                           _FLAG_NEW_LISTENER, ctypes.byref(fprog))
    if fd < 0:
        raise Unavailable(f"seccomp listener: {os.strerror(ctypes.get_errno())}")
    return fd, killable


# The launch helper: installs the filter, hands the listener to the supervisor on
# descriptor ``fd``, waits for its "K" and execs ``argv``.
# Returns: Never on success; 126 when the filter cannot be installed or the supervisor does
#   not take the listener (the command never runs unchecked); 127 when argv cannot be run.
def _helper(fd: int, argv: list[str]) -> int:
    try:
        chan = socket.socket(fileno=fd)
        listener, killable = install()
        socket.send_fds(chan, [b"L" if killable else b"l"], [listener])
        os.close(listener)
        chan.settimeout(30)
        if chan.recv(1) != b"K":
            raise Unavailable("the supervisor did not take the listener")
        chan.close()
    except (OSError, Unavailable) as exc:
        os.write(2, f"haskap: refusing to run without the exec check: {exc}\n".encode())
        return 126
    try:
        os.execv(argv[0], argv)
    except OSError as exc:
        os.write(2, f"haskap: could not run {argv[0]!r}: {exc}\n".encode())
    return 127


# ---------------------------------------------------------------------------------------
# The supervisor's side (runs in the broker; may import Haskap).


# Reads ``size`` bytes at ``addr`` of an open /proc/TID/mem.
# Errors: OSError (EIO for an unmapped address), OverflowError for a wild pointer.
def _peek(mem: int, addr: int, size: int) -> bytes:
    out = os.pread(mem, size, addr)
    if len(out) != size:
        raise OSError(errno.EIO, "short read")
    return out


# Reads a NUL-terminated string at ``addr``, at most ``limit`` bytes, page by page.
# Returns: The bytes before the NUL. Errors: OSError, ValueError when longer than limit.
def _cstring(mem: int, addr: int, limit: int) -> bytes:
    out = b""
    while len(out) <= limit:
        chunk = os.pread(mem, _PAGE - (addr + len(out)) % _PAGE, addr + len(out))
        if not chunk:
            raise OSError(errno.EIO, "unreadable")
        end = chunk.find(b"\0")
        if end >= 0:
            return out + chunk[:end]
        out += chunk
    raise ValueError("too long")


# Reads the argv array at ``addr`` (NULL-terminated pointers) and its strings.
# Returns: The argument list ([] for a NULL argv). Errors: OSError, ValueError past the
#   MAX_ARGS or MAX_ARGV_BYTES limits.
def _argv(mem: int, addr: int) -> list[bytes]:
    if addr == 0:
        return []
    out: list[bytes] = []
    total = 0
    while True:
        if len(out) >= MAX_ARGS:
            raise ValueError("too many arguments")
        ptr = struct.unpack("=Q", _peek(mem, addr + 8 * len(out), 8))[0]
        if ptr == 0:
            return out
        s = _cstring(mem, ptr, MAX_ARGV_BYTES - total)
        total += len(s) + 1
        out.append(s)


# How often a program's path is looked up again at most: the system gives one with ".." up (EAGAIN) when any folder of the
#   computer is renamed meanwhile, and a program in the jail can rename without end.
_TRIES = 1000


# Opens ``path`` as the process whose root is ``root`` (an O_PATH descriptor) sees it.
# Returns: An O_PATH descriptor of the file. Errors: OSError with the lookup's errno.
def _open_in_root(root: int, path: str) -> int:
    how = _OpenHow(os.O_PATH | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0), 0, _RESOLVE_IN_ROOT | _RESOLVE_NO_MAGICLINKS)
    for _ in range(_TRIES):
        fd = _libc.syscall(ctypes.c_long(_SYS_OPENAT2), root, os.fsencode(path),
                           ctypes.byref(how), ctypes.sizeof(how))
        if fd >= 0:
            return fd
        e = ctypes.get_errno()
        if e != errno.EAGAIN:
            break
    raise OSError(e, os.strerror(e), path)


# What the program of one exec is, as the jail sees it.
# State: shown is the path as asked; real is the file's own name (its path as this
#   process sees it) or "" when it could not be opened; ident is its (device, inode) or
#   None; why is the errno text when it could not be opened; anonymous marks a file with no
#   name (memfd, deleted); script is its shebang interpreters' identities (empty when not
#   a script).
class _Program:

    def __init__(self, shown: str) -> None:
        self.shown = shown
        self.real = ""
        self.ident: tuple[int, int] | None = None
        self.why = ""
        self.errno = 0
        self.anonymous = False
        self.script: list[tuple[int, int]] = []

    # Returns: The name the program is classified by: its file's name, else the path's.
    @property
    def name(self) -> str:
        return os.path.basename(self.real or self.shown)


# Resolves the program of an exec by thread ``tid``.
# Inputs: dirfd and path as given to execveat (AT_FDCWD for execve); empty with flags'
#   AT_EMPTY_PATH means the descriptor itself (fexecve).
# Returns: A _Program (never raises: an unopenable file is described by why).
# The paths by which a process names its own executable.
_SELF_EXE = frozenset({"/proc/self/exe", "/proc/thread-self/exe"})


def _resolve(tid: int, dirfd: int, path: str, flags: int) -> _Program:
    if not path and flags & _AT_EMPTY_PATH:
        prog = _Program(f"/proc/self/fd/{dirfd}")
        try:
            target = os.readlink(f"/proc/{tid}/fd/{dirfd}")
            prog.real = target
            st = os.stat(f"/proc/{tid}/fd/{dirfd}")
            prog.ident = (st.st_dev, st.st_ino)
            prog.anonymous = target.startswith(("/memfd:", "memfd:")) or target.endswith(
                " (deleted)") or not target.startswith("/")
            if stat.S_ISREG(st.st_mode):
                _shebang(prog, tid, f"/proc/{tid}/fd/{dirfd}")
        except OSError as exc:
            prog.why = exc.strerror or "unreadable"
            prog.errno = exc.errno or 0
        return prog
    if path in _SELF_EXE:
        # A program re-running itself (Chrome and Electron start their helper processes so):
        # the calling thread's own executable, read through this side's /proc/<tid>/exe. A
        # magic link cannot be opened in the jail's root (RESOLVE_NO_MAGICLINKS), and another
        # process's /proc/<n>/exe is not this, so it stays refused. The exec is still
        # checked like any other.
        prog = _Program(path)
        try:
            prog.real = os.readlink(f"/proc/{tid}/exe")
            st = os.stat(f"/proc/{tid}/exe")
            prog.ident = (st.st_dev, st.st_ino)
            prog.anonymous = prog.real.endswith(" (deleted)") or not prog.real.startswith("/")
            if stat.S_ISREG(st.st_mode):
                _shebang(prog, tid, f"/proc/{tid}/exe")
        except OSError as exc:
            prog.why = exc.strerror or "unreadable"
            prog.errno = exc.errno or 0
        return prog
    prog = _Program(path)
    try:
        if not path.startswith("/"):
            base = (os.readlink(f"/proc/{tid}/cwd") if dirfd == _AT_FDCWD
                    else os.readlink(f"/proc/{tid}/fd/{dirfd}"))
            if not base.startswith("/"):
                raise OSError(errno.ENOENT, "no directory", base)
            path = base.rstrip("/") + "/" + path
        root = os.open(f"/proc/{tid}/root", os.O_PATH | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0))
        try:
            fd = _open_in_root(root, path)
        finally:
            os.close(root)
        try:
            st = os.fstat(fd)
            prog.ident = (st.st_dev, st.st_ino)
            prog.real = os.readlink(f"/proc/self/fd/{fd}")
            if stat.S_ISREG(st.st_mode):
                _shebang(prog, tid, f"/proc/self/fd/{fd}")
        finally:
            os.close(fd)
    except OSError as exc:
        prog.why = exc.strerror or "unreadable"
        prog.errno = exc.errno or 0
    return prog


# Records a script's interpreters (up to the kernel's four levels) on prog.script.
# Inputs: where opens the file for reading in this process; the interpreter paths are
#   resolved in tid's root. A file that cannot be read ends the walk.
def _shebang(prog: _Program, tid: int, where: str) -> None:
    held = -1
    try:
        for _level in range(4):
            try:
                with open(where, "rb") as fh:
                    head = fh.read(256)
            except OSError:
                return
            words = head[2:].split(b"\n", 1)[0].split() if head.startswith(b"#!") else []
            if not words:
                return
            try:
                root = os.open(f"/proc/{tid}/root", os.O_PATH | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0))
                try:
                    fd = _open_in_root(root, os.fsdecode(words[0]))
                finally:
                    os.close(root)
            except OSError:
                return
            if held >= 0:
                os.close(held)
            held = fd
            st = os.fstat(fd)
            prog.script.append((st.st_dev, st.st_ino))
            where = f"/proc/self/fd/{fd}"
    finally:
        if held >= 0:
            os.close(held)


# Returns: For a shell's -c invocation, the script it runs; else None.
# Inputs: name is the program's name; argv its arguments (argv[0] included).
def shell_script(name: str, argv: list[str]) -> str | None:
    if name == "busybox" and argv:
        # A multi-call binary: its applet is argv[0]'s name, or argv[1] ("busybox sh").
        if os.path.basename(argv[0]) in SHELLS:
            name = os.path.basename(argv[0])
        elif len(argv) > 1 and argv[1] in SHELLS:
            name, argv = argv[1], argv[1:]
    if name not in SHELLS:
        return None
    has_c = False
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--":
            i += 1
            break
        if a in ("-o", "+o", "-O", "+O", "--rcfile", "--init-file"):
            i += 2
            continue
        if a.startswith("--"):
            i += 1
            continue
        if len(a) > 1 and a[0] in "-+":
            has_c = has_c or (a[0] == "-" and "c" in a[1:])
            i += 1
            continue
        break
    if not has_c:
        return None
    return argv[i] if i < len(argv) else ""


# Returns: The command a hook would have seen for this exec: a shell's -c script, else the
#   program's real name and its arguments, shell-quoted.
def command_of(prog_name: str, argv: list[str]) -> str:
    script = shell_script(prog_name, argv)
    if script is not None:
        return script
    if prog_name == "busybox" and argv:
        prog_name = os.path.basename(argv[0]) or prog_name
    return shlex.join([prog_name or (argv[0] if argv else ""), *argv[1:]])


# The deterministic step: whether ``command`` is allowed without asking the risk service.
# Returns: True only when the RiskChecker would allow it from its classifier alone: no URL
#   in it (a host can make a command risky depending on what was seen before) and classify
#   finds no trigger. A command too long to parse (not a shell script) passes only when it
#   has no URL and its program installs nothing.
def plain(command: str, prog_name: str, shell: bool) -> bool:
    if "://" in command:
        return False
    if len(command) > MAX_COMMAND_CHARS:
        return not shell and not prog_name.startswith(_INSTALLERS)
    from harness.runtime import risk_checker

    return not risk_checker.classify(risk_checker.ActionMetadata(
        kind="command", command=command)).risky


# Returns: A decide function asking the risk service at ``path`` (the risk_client
#   protocol): (allowed, reason); every failure is a refusal.
def service(path: str, timeout: float = 90.0):
    from adapters._shared.injail import risk_client

    # Asks the risk service about one command run in cwd.
    def decide(command: str, cwd: str) -> tuple[bool, str]:
        return risk_client.ask(command, cwd, path=path, timeout=timeout)

    # Its socket and timeout, for the Rust supervisor to ask the service itself.
    decide.socket, decide.timeout = path, timeout
    return decide


# Returns: The newest modification time of the Rust supervisor's source files (0.0 when
#   this checkout has none).
def _source_time() -> float:
    newest = 0.0
    base = os.path.join(_ROOT, "harness", "platform", "linux", "command-check")
    for folder, names in ((base, ["Cargo.toml", "Cargo.lock"]), (os.path.join(base, "src"), None)):
        try:
            listed = names if names is not None else os.listdir(folder)
        except OSError:
            continue
        for name in listed:
            with contextlib.suppress(OSError):
                newest = max(newest, os.stat(os.path.join(folder, name)).st_mtime)
    return newest


# Returns: The Rust supervisor's binary, or None when there is none to use (a checkout's
#   build older than its source is not used).
def binary() -> str | None:
    if os.path.isfile(STAGED) and os.access(STAGED, os.X_OK):
        return STAGED
    try:
        built = os.stat(BUILT).st_mtime
    except OSError:
        return None
    if os.access(BUILT, os.X_OK) and built >= _source_time():
        return BUILT
    return None


# Returns: "rust" or "python": the supervisor a new ExecGuard uses (BACKEND_ENV).
# Errors: Unavailable when Rust is asked for and its binary is not there.
def backend() -> str:
    want = os.environ.get(BACKEND_ENV, "").strip().lower()
    if want == "python":
        return "python"
    found = binary()
    if want == "rust" and found is None:
        raise Unavailable(f"{BACKEND_ENV}=rust, but no current {BINARY} is built "
                          "(cargo build --release in harness/platform/linux/command-check)")
    return "rust" if found is not None else "python"


# Returns: Whether process ``pid`` is the Rust supervisor (the root of a launch it wraps,
#   which the broker's pause, resume and stop of a tree leave out: it passes on what its
#   parent sends it, and keeps checking while the tree is paused).
def supervisor(pid: int) -> bool:
    try:
        return os.path.basename(os.readlink(f"/proc/{pid}/exe")).startswith(BINARY)
    except OSError:
        return False


# A decide function the Rust supervisor asks over a Unix socket in risk_client's protocol: one
# connection per question, answered {"allowed", "reason"} as _decide reads its result, or
# {"error": the name of the exception it raised} (the "error" row). Used for every decide but
# service(path)'s, whose socket the supervisor asks itself.
class _Bridge:

    def __init__(self, decide) -> None:
        self._decide = decide
        self._dir = tempfile.mkdtemp(prefix="haskap-guard-")
        self.path = os.path.join(self._dir, "decide.sock")
        self._srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._srv.bind(self.path)
        from harness.runtime import sock_compat

        sock_compat.no_files(self._srv)
        self._srv.listen(64)
        threading.Thread(target=self._accept, daemon=True, name="execve-guard-bridge").start()

    # Takes connections until closed, each answered in a thread of its own.
    def _accept(self) -> None:
        while True:
            try:
                conn, _addr = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    # Answers one question.
    def _serve(self, conn: socket.socket) -> None:
        with conn:
            data = b""
            while b"\n" not in data:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                data += chunk
            req = json.loads(data.split(b"\n", 1)[0])
            try:
                allowed, reason = self._decide(req["command"], req["cwd"])
                out = {"allowed": bool(allowed), "reason": str(reason or "")}
            except Exception as exc:  # noqa: BLE001 - its name is the supervisor's "error" row
                out = {"error": type(exc).__name__}
            with contextlib.suppress(OSError):
                conn.sendall(json.dumps(out).encode() + b"\n")

    # Stops answering (its accept returns) and removes the socket.
    def close(self) -> None:
        with contextlib.suppress(OSError):
            self._srv.shutdown(socket.SHUT_RDWR)
        with contextlib.suppress(OSError):
            self._srv.close()
        shutil.rmtree(self._dir, ignore_errors=True)


# The verification of one allowed exec (see the module comment). ``before`` is the
# asking process's image before it (identity and memory layout); ``filename`` the name the
# kernel gives a script's interpreter; ``held`` says a SIGSTOP was left pending on the
# asking thread before it went on, so the new image stops before its first instruction.
class _Verify:

    def __init__(self, guard: ExecGuard, tid: int, tgid: int, nr: int, prog: _Program,
                 argv: list[str], filename: str, before, held: bool,
                 enforce: bool | None = None) -> None:
        self.guard, self.tid, self.tgid, self.nr = guard, tid, tgid, nr
        self.prog, self.argv, self.filename, self.before = prog, argv, filename, before
        self.held = held
        self.enforce = guard.enforce if enforce is None else enforce
        self.done = False
        self.lock = threading.Lock()

    # Watches until the exec has happened or failed, the process is gone, or VERIFY_LIMIT.
    # Held: until the process stops (it then has not run anything since the exec). Not
    # held: until the image changed, or the thread is blocked in another syscall ("running"
    # in /proc/TID/syscall says neither, so it is watched on).
    def watch(self) -> None:
        delay, deadline = 0.0002, time.monotonic() + VERIFY_LIMIT
        while not self.done and time.monotonic() < deadline:
            now = _image(self.tgid)
            if now is None:
                return self.finish(None)
            if self.held:
                if _state(self.tgid) in (b"T", b"t"):
                    # Its image as it is now that it has stopped: the one read above may be
                    # from before the exec (it stopped in between), and would say that nothing
                    # new runs.
                    return self.finish(_image(self.tgid))
            elif now != self.before:
                return self.finish(now)
            else:
                state = _syscall(self.tid)
                if state is None:                    # the thread is gone: exec'd or ended
                    return self.finish(_image(self.tgid))
                if state not in (b"running", str(self.nr).encode()):
                    return self.finish(None)         # the exec failed; it went on
            time.sleep(delay)
            delay = min(delay * 2, 0.05)
        # Never let go unchecked: a new image is checked now, as it runs; one whose exec failed
        # goes on; one still in its exec is ended.
        now = _image(self.tgid)
        if now is None or now != self.before:
            return self.finish(now)
        if _syscall(self.tid) not in (None, b"running", str(self.nr).encode()):
            return self.finish(None)
        with self.lock:
            if self.done:
                return
            self.done = True
        self.guard._write(self.guard._row(self.tgid, "unverified", self.prog, self.argv,
                                          "", "verify", "still in its exec; ended"))
        with contextlib.suppress(OSError):
            os.kill(self.tgid, signal.SIGKILL)

    # Checks the image ``now`` once (None, or unchanged: nothing new runs), then lets a held
    # process go on, or kills it when what runs was refused.
    def finish(self, now) -> None:
        with self.lock:
            if self.done:
                return
            self.done = True
        killed = False
        try:
            if now is not None and now != self.before:
                killed = not self._check()
        finally:
            with contextlib.suppress(OSError):
                if killed:
                    os.kill(self.tgid, signal.SIGKILL)
                elif self.held:
                    os.kill(self.tgid, signal.SIGCONT)

    # Returns: Whether what runs now is what was checked, or (stopped first) passes the
    #   same check. False means it is to be killed. A process already ending passes.
    def _check(self) -> bool:
        try:
            _settled(self.tgid)
            exe = os.stat(f"/proc/{self.tgid}/exe")
            ident = (exe.st_dev, exe.st_ino)
            real = os.readlink(f"/proc/{self.tgid}/exe")
            with open(f"/proc/{self.tgid}/cmdline", "rb") as fh:
                cmdline = [os.fsdecode(a) for a in fh.read().split(b"\0")[:-1]]
        except OSError:
            return True
        if not cmdline and not _has_memory(self.tgid):
            return True                 # it has already ended (or is ending)
        if self.prog.script:
            tail = [self.filename, *self.argv[1:]]
            same = ident in self.prog.script and cmdline[len(cmdline) - len(tail):] == tail
        else:
            same = (ident == self.prog.ident and real == self.prog.real
                    and cmdline == (self.argv or [""]))
        if same:
            return True
        if not self.held:
            with contextlib.suppress(OSError):
                os.kill(self.tgid, signal.SIGSTOP)
            self.held = True
        prog = _Program(real)
        prog.real, prog.ident = real, ident
        allowed, reason, via, command = self.guard._decide(prog, cmdline,
                                                           f"/proc/{self.tgid}/cwd", self.tgid,
                                                           self.enforce)
        if not self.enforce:
            allowed = True
        self.guard._write(self.guard._row(self.tgid, "changed-allow" if allowed else
                                          "changed-kill", prog, cmdline, command, via, reason))
        return allowed


# Returns: The name the kernel gives the program of an exec (a script's interpreter sees
#   it): the path as given, or /dev/fd/N[/path] for execveat from a descriptor.
def _filename(path: str, dirfd: int, flags: int) -> str:
    if path.startswith("/") or dirfd == _AT_FDCWD:
        return path
    if not path and flags & _AT_EMPTY_PATH:
        return f"/dev/fd/{dirfd}"
    return f"/dev/fd/{dirfd}/{path}"


# Returns: Process pid's state letter (b"R", b"S", b"T", ...), or None when it is gone.
def _state(pid: int) -> bytes | None:
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            return fh.read().rpartition(b")")[2].split()[0]
    except (OSError, IndexError):
        return None


# Fields of /proc/PID/stat, counted from its third (state) as split after the name:
# startcode, endcode, startstack, arg_start, arg_end.
_STARTCODE, _ENDCODE, _STARTSTACK, _ARG_START, _ARG_END = 23, 24, 25, 45, 46


# Returns: Process tgid's image: its exe identity and code and stack addresses (they change
#   with every exec), or None when it is gone.
def _image(tgid: int):
    try:
        st = os.stat(f"/proc/{tgid}/exe")
        with open(f"/proc/{tgid}/stat", "rb") as fh:
            f = fh.read().rpartition(b")")[2].split()
        return (st.st_dev, st.st_ino, f[_STARTCODE], f[_ENDCODE], f[_STARTSTACK])
    except (OSError, IndexError):
        return None


# Waits (up to a second) until the new image's argument area is in place: the exe changes
# before the kernel has copied the arguments, and /proc/PID/cmdline is empty until then.
def _settled(tgid: int) -> None:
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        try:
            with open(f"/proc/{tgid}/stat", "rb") as fh:
                f = fh.read().rpartition(b")")[2].split()
            if f[0] in (b"Z", b"X") or int(f[_ARG_END]) > int(f[_ARG_START]) > 0:
                return
        except (OSError, IndexError, ValueError):
            return
        time.sleep(0.0005)


# Returns: Whether process pid still has its memory (an exiting process has dropped it,
#   and a zombie or a gone one has none): its argument area is still mapped.
def _has_memory(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            f = fh.read().rpartition(b")")[2].split()
        return f[0] not in (b"Z", b"X") and int(f[_ARG_END]) > 0
    except (OSError, IndexError, ValueError):
        return False


# Returns: The first field of thread tid's /proc/TID/syscall (the number of the syscall it
#   is blocked in, b"running", or b"-1"), or None when the thread is gone.
def _syscall(tid: int) -> bytes | None:
    try:
        with open(f"/proc/{tid}/syscall", "rb") as fh:
            return fh.read().split(b" ", 1)[0].strip()
    except OSError:
        return None


# Returns: Thread tid's process id (Tgid), or tid itself when it cannot be read.
def _tgid(tid: int) -> int:
    try:
        with open(f"/proc/{tid}/status", "rb") as fh:
            for line in fh:
                if line.startswith(b"Tgid:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return tid


# Returns: How many seccomp filters process (or thread) ``pid`` has ("self": this one), as the
#   kernel counts them (/proc/<pid>/status Seccomp_filters, Linux 5.9), or None when it does
#   not say.
def filters(pid="self") -> int | None:
    try:
        with open(f"/proc/{pid}/status", "rb") as fh:
            for line in fh:
                if line.startswith(b"Seccomp_filters:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


# The supervisor of one jailed launch: checks every exec of the tree and records it.
# Inputs: decide is (command, cwd) -> (allowed, reason) for what the deterministic step
#   does not allow (service(path) for the run's risk socket; None refuses all of it);
#   record is the JSONL audit file (None: not written); agent names the entry in it;
#   enforce False only records (audit mode: nothing is refused, nothing asked); marked
#   True also enforces, in audit mode, for every process of the tree marked for the check
#   (a process with more seccomp filters than the tree's own: one that put a filter of its
#   own on itself, or descends from one, as Haskap's checked server marks a project's MCP
#   server, adapters/_shared/injail/checked_server.py; no process can take a filter off).
# State: _trusted maps exact argv tuples Haskap itself launches to the identity of their
#   program; _cache is the allow-cache; _pending the verification of each process's last
#   allowed exec.

# The start command Haskap builds for a host agent that streams its output to a file
# (adapters/claude_code_adapter/runner.py): /bin/sh -c 'exec "$@" > "$HASKAP_STREAM"' sh
# PROGRAM ARGS..., whose shell execs exactly PROGRAM ARGS.
_STREAM_WRAPPER = ("/bin/sh", "-c", 'exec "$@" > "$HASKAP_STREAM"', "sh")
# Haskap's own programs that start an entry's program in its jail: `python3 -I
# <adapters/_shared/injail>/<one of these> OPTIONS -- PROGRAM ARGS...`, which start exactly
# PROGRAM ARGS (adapters/_shared/terminal.py and grant_relay.py).
_STARTERS = ("terminal_program.py", "grant_relay.py")


# Returns: ``argv`` and, when it is Haskap's stream wrapper or one of its starters (_STARTERS)
#   around a program, the exact program and arguments that starts, and so on inward: all are
#   Haskap's own launch (its prompt argument is the run's task, never a command), so none is
#   checked as one.
def launched_by(argv) -> list[tuple[str, ...]]:
    argv = tuple(str(a) for a in argv)
    out = [argv]
    if argv[:4] == _STREAM_WRAPPER and len(argv) > 4:
        out.append(argv[4:])
    elif argv[1:2] == ("-I",) and len(argv) > 3 and "--" in argv \
            and argv[2].replace(os.sep, "/").endswith(
                tuple("/adapters/_shared/injail/" + s for s in _STARTERS)):
        out += launched_by(argv[argv.index("--") + 1:])
    return out


# What decides each exec and writes its row, the same on Linux (ExecGuard) and on Windows
# (harness.platform.windows.windows_exec_guard): the allow-cache, the deterministic step, the memo of
# refusals, the risk service and the audit record. A subclass sets decide, enforce, agent,
# _cache, _cache_lock, _refused, _write_lock and _out (None: no record).
class Decisions:

    # Returns: The working directory named by ``cwd_link`` (a /proc/PID/cwd link here; ""
    #   when it cannot be read).
    def _cwd(self, cwd_link: str) -> str:
        try:
            return os.readlink(cwd_link)
        except OSError:
            return ""

    # Returns: The names the program ``prog`` run as ``argv`` is known by: its file's, its
    #   path's and argv[0]'s.
    def _names(self, prog: _Program, argv: list[str]) -> list[str]:
        return [prog.name, os.path.basename(prog.shown),
                os.path.basename(argv[0]) if argv else ""]

    # Returns: The command a hook would have seen for program ``name`` run as ``argv``
    #   (command_of).
    def _command_of(self, name: str, argv: list[str]) -> str:
        return command_of(name, argv)

    # Returns: The script program ``name`` runs as ``argv``, or None (shell_script).
    def _shell_script(self, name: str, argv: list[str]) -> str | None:
        return shell_script(name, argv)

    # Decides one exec. The program can be known by its file's name, the path's name and
    # argv[0] (a link to a multi-call binary runs as argv[0]; a renamed copy runs as
    # itself): the command of each must pass. Cache, the deterministic step, then decide.
    # Returns: (allowed, reason, how: "cache" | "classify" | "service" | "no-service" |
    #   "audit", the command decided on).
    def _decide(self, prog: _Program, argv: list[str], cwd_link: str, tgid: int = 0,
                enforce: bool | None = None):
        enforce = self.enforce if enforce is None else enforce
        pairs: dict[str, str] = {}
        for n in self._names(prog, argv):
            if n:
                pairs.setdefault(self._command_of(n, argv), n)
        if not pairs:
            pairs[self._command_of("", argv)] = ""
        commands = list(pairs)
        hit = True
        ask = ""
        for command, name in pairs.items():
            with self._cache_lock:
                if command in self._cache:
                    self._cache.move_to_end(command)
                    continue
            hit = False
            if plain(command, name, self._shell_script(name, argv) is not None):
                with self._cache_lock:
                    self._cache[command] = None
                    while len(self._cache) > CACHE_SIZE:
                        self._cache.popitem(last=False)
            elif not ask:
                ask = command
        if not ask:
            return (True, "allowed before (no risky pattern)" if hit else
                    "No risky-action pattern found.", "cache" if hit else "classify",
                    commands[0])
        if not enforce:
            return False, "would be asked of the safety check", "audit", ask
        if self.decide is None:
            return (False, "Haskap's safety check is not reachable for this entry",
                    "no-service", ask)
        now = time.monotonic()
        with self._cache_lock:
            for key in [k for k, (t, _r) in self._refused.items() if now - t > REFUSED_MEMO]:
                del self._refused[key]
            memo = self._refused.get((tgid, ask))
        if memo is not None:
            return False, memo[1], "refused-before", ask
        allowed, reason = self.decide(ask, self._cwd(cwd_link))
        if not allowed and tgid:
            with self._cache_lock:
                self._refused[(tgid, ask)] = (time.monotonic(), str(reason or ""))
        return bool(allowed), str(reason or ""), "service", ask

    # Returns: One audit row.
    def _row(self, pid: int, decision: str, prog: _Program, argv: list[str], command: str,
             via: str, reason: str, ms: float = 0.0, *, would: str = "",
             path: str = "") -> dict:
        row = {"event": "exec", "ts": round(time.time(), 6), "agent": self.agent,
               "pid": pid, "decision": decision, "via": via, "reason": reason[:1000],
               "path": path or prog.shown, "program": prog.real,
               "argc": len(argv),
               "argv": [a[:RECORD_ARG_CHARS] for a in argv[:RECORD_ARGS]],
               "command": command[:RECORD_ARG_CHARS * 4], "check_ms": ms}
        if prog.why:
            row["unresolved"] = prog.why
        if would:
            row["mode"] = "audit"
            row["would"] = would
        return row

    # Appends one row to the audit record (when there is one).
    def _write(self, row: dict) -> None:
        data = (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8", "replace")
        with self._write_lock:
            if self._out is not None:
                os.write(self._out, data)



class ExecGuard(Decisions):

    def __init__(self, *, decide=None, record=None, agent: str = "",
                 enforce: bool = True, marked: bool = False) -> None:
        self.decide = decide
        self.record = None if record is None else os.fspath(record)
        self.agent = agent
        self.enforce = enforce
        self.marked = marked
        # "rust" (harness/platform/linux/command-check supervises in a process of its own) or "python" (this
        # file's _loop, in this process).
        self.backend = backend()
        # The Rust supervisor's decide-function bridge (_Bridge) and its channel's lock.
        self._bridge: _Bridge | None = None
        self._chan_lock = threading.Lock()
        self._started = False
        # The filters a process of the tree has unmarked: this process's own and the launch
        # helper's (None: the kernel does not count them, so none is taken as marked). The
        # Rust supervisor counts its own the same way: it has this process's filters, its
        # child the helper's one more.
        own = filters() if marked else None
        self._unmarked = None if own is None else own + 1
        self._trusted: dict[tuple[str, ...], tuple[int, int] | None] = {}
        self._cache: collections.OrderedDict[str, None] = collections.OrderedDict()
        self._cache_lock = threading.Lock()
        self._pending: dict[int, _Verify] = {}
        self._refused: dict[tuple[int, str], tuple[float, str]] = {}
        self._pending_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._out: int | None = None
        self._chan: socket.socket | None = None
        self._theirs: socket.socket | None = None
        self._listener = -1
        # Handlers still using the listener; it is closed by the last of them after close()
        # (never while one may still answer on its descriptor number).
        self._active = 0
        self._active_lock = threading.Lock()
        self._closed = threading.Event()
        self._thread: threading.Thread | None = None
        self.counts = collections.Counter()
        self._nr = _arch()
        self.killable = False

    # Returns: Whether process ``tid``'s execs are refused when Haskap's check refuses them:
    #   always when enforcing; in audit mode when it is marked for the check (__init__).
    def enforcing(self, tid: int) -> bool:
        if self.enforce:
            return True
        if self._unmarked is None:
            return False
        n = filters(tid)
        return n is not None and n > self._unmarked

    # Lets exactly ``argv`` (path and arguments) pass without a check, wherever in the tree
    # it is exec'd: what Haskap itself launches (the jail, the forwarder, the entry's start
    # command and the program its start command execs, launched_by). The program's
    # identity, when it can be opened here, must match too.
    def trust(self, argv) -> ExecGuard:
        for inner in launched_by(argv)[1:]:
            self._trust_one(inner)
        return self._trust_one(argv)

    def _trust_one(self, argv) -> ExecGuard:
        argv = tuple(str(a) for a in argv)
        try:
            st = os.stat(argv[0])
            ident = (st.st_dev, st.st_ino)
        except OSError:
            ident = None
        self._trusted[argv] = ident
        if self.backend == "rust" and self._started:
            # The Rust supervisor is already checking: it takes it before this returns.
            self._tell_rust({"op": "trust", "argv": list(argv),
                             "ident": list(ident) if ident else None}, 1)
        return self

    # Returns: ``argv`` started behind the launch helper (trusted); pass_fds must then be
    #   given to the process that runs it, and start() called once it has started.
    # Errors: Unavailable for a setuid first program (no_new_privs would defeat it) or an
    #   architecture with no filter.
    def wrap(self, argv, python: str | None = None) -> list[str]:
        argv = [str(a) for a in argv]
        with contextlib.suppress(OSError):
            if os.stat(argv[0]).st_mode & stat.S_ISUID:
                raise Unavailable(f"{argv[0]} is setuid; it cannot run under no_new_privs")
        self._chan, self._theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        self._theirs.set_inheritable(True)
        self.trust(argv)
        if self.backend == "rust":
            return [binary() or BUILT, "--fd", str(self._theirs.fileno()), "--", *argv]
        return [python or sys.executable, "-I", HELPER, "--fd", str(self._theirs.fileno()),
                "--", *argv]

    # Returns: ``cmd`` (what wrap returned) run behind ``prefix``, a wrapper that runs its
    #   command in place (a memory scope's systemd-run): prefix + cmd with the Python helper;
    #   with the Rust supervisor, the supervisor starts the helper behind the prefix and stays
    #   outside it, so the scope holds the jail alone, as it does with the Python helper.
    def under(self, prefix, cmd) -> list[str]:
        prefix = [str(a) for a in prefix]
        cmd = [str(a) for a in cmd]
        if self.backend != "rust" or not prefix:
            return [*prefix, *cmd]
        return [*cmd[:3], "--via", str(len(prefix)), "--", *prefix, *cmd[4:]]

    # Sends one message to the Rust supervisor and reads ``answer`` bytes back (b"" when it
    #   is not there any more).
    def _tell_rust(self, msg: dict, answer: int) -> bytes:
        with self._chan_lock:
            if self._chan is None:
                return b""
            try:
                self._chan.sendall(json.dumps(msg).encode() + b"\n")
                out = b""
                while len(out) < answer:
                    chunk = self._chan.recv(answer - len(out))
                    if not chunk:
                        break
                    out += chunk
                return out
            except OSError:
                return b""

    # Returns: The descriptors the wrapped command must inherit.
    @property
    def pass_fds(self) -> tuple[int, ...]:
        return () if self._theirs is None else (self._theirs.fileno(),)

    # Takes the listener from the helper and starts supervising.
    # Errors: Unavailable when it does not arrive within timeout (the helper then exits 126
    #   without running anything).
    def start(self, timeout: float = 30.0) -> ExecGuard:
        if self._chan is None:
            raise Unavailable("wrap was not called")
        if self.backend == "rust":
            return self._start_rust(timeout)
        # The deterministic step's classifier, loaded before the first exec waits on it.
        from harness.runtime import risk_checker  # noqa: F401
        if self._theirs is not None:
            self._theirs.close()
            self._theirs = None
        self._open_record()
        self._chan.settimeout(timeout)
        try:
            msg, fds, _flags, _addr = socket.recv_fds(self._chan, 1, 1)
        except OSError as exc:
            raise Unavailable(f"the exec check did not start: {exc}") from exc
        if not fds:
            raise Unavailable("the exec check did not start: no listener")
        self._listener = fds[0]
        self.killable = msg == b"L"
        self._thread = threading.Thread(target=self._loop, daemon=True, name="execve-guard")
        self._thread.start()
        self._chan.sendall(b"K")
        self._chan.close()
        self._chan = None
        return self

    # Opens the record, when there is one. Errors: Unavailable.
    def _open_record(self) -> None:
        if self.record is None:
            return
        try:
            self._out = os.open(self.record, os.O_WRONLY | os.O_APPEND | os.O_CREAT
                                | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0), 0o600)
        except OSError as exc:
            raise Unavailable(f"the record of the programs it starts cannot be opened: {exc}") from exc

    # start() for the Rust supervisor: it says the listener came (and whether the wait is
    #   killable), takes its configuration (and the record, opened here as for the Python
    #   supervisor) and answers once it supervises; the helper runs the command then.
    def _start_rust(self, timeout: float) -> ExecGuard:
        if self._theirs is not None:
            self._theirs.close()
            self._theirs = None
        self._open_record()
        self._chan.settimeout(timeout)
        try:
            msg = self._chan.recv(1)
        except OSError as exc:
            raise Unavailable(f"the exec check did not start: {exc}") from exc
        if not msg:
            raise Unavailable("the exec check did not start: no listener")
        self.killable = msg == b"L"
        sock = getattr(self.decide, "socket", None)
        if self.decide is None:
            decide = None
        elif sock is not None:
            from adapters._shared.injail import risk_client

            decide = {"path": str(sock or os.environ.get(risk_client.ENV, "")),
                      "timeout": getattr(self.decide, "timeout", None), "bridge": False}
        else:
            self._bridge = _Bridge(self.decide)
            decide = {"path": self._bridge.path, "timeout": None, "bridge": True}
        config = {"agent": self.agent, "enforce": self.enforce, "marked": self.marked,
                  "decide": decide,
                  "trusted": [[list(k), list(v) if v else None] for k, v in self._trusted.items()]}
        data = json.dumps(config).encode() + b"\n"
        try:
            if self._out is not None:
                socket.send_fds(self._chan, [data], [self._out])
            else:
                self._chan.sendall(data)
            ack = self._chan.recv(1)
        except OSError as exc:
            raise Unavailable(f"the exec check did not start: {exc}") from exc
        finally:
            if self._out is not None:
                os.close(self._out)              # the supervisor writes the record now
                self._out = None
        if ack != b"K":
            raise Unavailable("the exec check did not start: no answer")
        self._chan.settimeout(5)
        self._started = True
        return self

    # Stops supervising: execs still to come in the tree fail (ENOSYS). Closes the record.
    def close(self) -> None:
        self._closed.set()
        if self.backend == "rust" and self._started:
            # The Rust supervisor stops taking execs and closes the record before this
            # returns; it ends itself when its child ends.
            got = self._tell_rust({"op": "close"}, 0)
            with self._chan_lock:
                if self._chan is not None:
                    with contextlib.suppress(OSError, ValueError):
                        self._chan.settimeout(2)
                        data = b""
                        while b"\n" not in data:
                            chunk = self._chan.recv(4096)
                            if not chunk:
                                break
                            data += chunk
                        got = data.split(b"\n", 1)[0]
                        self.counts.update(json.loads(got or b"{}").get("counts") or {})
            self._started = False
        if self._bridge is not None:
            self._bridge.close()
            self._bridge = None
        if self._thread is not None:
            self._thread.join(timeout=2)
        for s in (self._chan, self._theirs):
            if s is not None:
                with contextlib.suppress(OSError):
                    s.close()
        self._chan = self._theirs = None
        with self._active_lock:
            if self._active == 0:
                self._drop_listener()
        with self._write_lock:
            if self._out is not None:
                os.close(self._out)
                self._out = None

    # Closes the listener (the caller holds _active_lock).
    def _drop_listener(self) -> None:
        if self._listener >= 0:
            with contextlib.suppress(OSError):
                os.close(self._listener)
            self._listener = -1

    # Runs one notification's handler, counted so close() never closes the listener under it.
    def _run(self, n: _Notif) -> None:
        try:
            self._handle(n)
        finally:
            with self._active_lock:
                self._active -= 1
                if self._active == 0 and self._closed.is_set():
                    self._drop_listener()

    # Receives notifications until closed, or until no process holds the filter any more.
    def _loop(self) -> None:
        poller = select.poll()
        poller.register(self._listener, select.POLLIN)
        while not self._closed.is_set():
            for _fd, ev in poller.poll(200):
                if ev & select.POLLIN:
                    n = _Notif()
                    if _libc.ioctl(self._listener, ctypes.c_ulong(_NOTIF_RECV),
                                   ctypes.byref(n)) == 0:
                        with self._active_lock:
                            self._active += 1
                        threading.Thread(target=self._run, args=(n,), daemon=True).start()
                elif ev & (select.POLLHUP | select.POLLERR | select.POLLNVAL):
                    return

    # Answers notification nid: go on (allowed) or fail with error.
    def _answer(self, nid: int, error: int = 0) -> None:
        resp = _Resp(nid, 0, -error if error else 0, 0 if error else _FLAG_CONTINUE)
        _libc.ioctl(self._listener, ctypes.c_ulong(_NOTIF_SEND), ctypes.byref(resp))

    # Returns: Whether notification nid is still waiting (its asker is still in the call).
    def _valid(self, nid: int) -> bool:
        v = ctypes.c_uint64(nid)
        return _libc.ioctl(self._listener, ctypes.c_ulong(_NOTIF_ID_VALID), ctypes.byref(v)) == 0

    # Decides and answers one exec. Runs in its own thread; any failure refuses (EPERM).
    def _handle(self, n: _Notif) -> None:
        nid, tid, nr = n.id, n.pid, n.nr
        execveat = nr == self._nr[3]
        try:
            if tid == 0:
                return self._answer(nid, errno.EPERM)
            tgid = _tgid(tid)
            # The process's previous exec is verified first: it is waiting in this one,
            # so what runs now is what that exec started.
            with self._pending_lock:
                earlier = self._pending.pop(tgid, None)
            if earlier is not None:
                earlier.finish(_image(tgid))
            dirfd = ctypes.c_int32(n.args[0] & 0xFFFFFFFF).value if execveat else _AT_FDCWD
            pptr, aptr = (n.args[1], n.args[2]) if execveat else (n.args[0], n.args[1])
            flags = int(n.args[4]) if execveat else 0
            mem = os.open(f"/proc/{tid}/mem", os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0))
            try:
                path = os.fsdecode(_cstring(mem, pptr, 4096))
                argv = [os.fsdecode(a) for a in _argv(mem, aptr)]
            except (OSError, OverflowError) as exc:
                code = errno.EFAULT if getattr(exc, "errno", 0) in (errno.EIO, errno.EFAULT) \
                    or isinstance(exc, OverflowError) else errno.EPERM
                if self._valid(nid):
                    self._write(self._row(tid, "deny", _Program(""), [], "", "unreadable",
                                          "its path or arguments could not be read"))
                return self._answer(nid, code)
            except ValueError as exc:
                if self._valid(nid):
                    self._write(self._row(tid, "deny", _Program(""), [], "", "unreadable",
                                          f"its path or arguments are {exc}"))
                return self._answer(nid, errno.E2BIG)
            finally:
                os.close(mem)
            if not self._valid(nid):
                return None                        # gone: the read may not be its memory
            enforce = self.enforcing(tid)
            prog = _resolve(tid, dirfd, path, flags)
            if prog.errno in _MISSING and not (flags & _AT_EMPTY_PATH):
                # No such program where the jail looks (a shell's or execvp's search of
                # each PATH folder): the kernel's own answer, without a check or a row.
                self.counts["missing"] += 1
                return self._answer(nid, prog.errno)
            started = time.monotonic()
            if prog.anonymous:
                allowed, reason, via = False, "a program with no file on disk", "anonymous"
            elif self._trusted_launch(path, argv, prog):
                allowed, reason, via = True, "started by Haskap", "launch"
            else:
                allowed, reason, via, command = self._decide(prog, argv, f"/proc/{tid}/cwd",
                                                             tgid, enforce)
            if via in ("anonymous", "launch"):
                command = command_of(prog.name, argv)
            ms = round((time.monotonic() - started) * 1000, 3)
            if not enforce:
                self._write(self._row(tid, "allow", prog, argv, command, via, reason, ms,
                                      would="ask" if via == "audit" else
                                      "allow" if allowed else "deny", path=path))
                allowed = True
            else:
                self._write(self._row(tid, "allow" if allowed else "deny", prog, argv,
                                      command, via, reason, ms, path=path))
            self.counts["allow" if allowed else "deny"] += 1
            if not allowed:
                self._tell(tgid, prog, reason)
                return self._answer(nid, errno.EPERM)
            # With a killable wait (Linux 5.19) the asking thread, still in this call, is
            # not stopped by a SIGSTOP; it takes it on its way back to user space, so the
            # new image stops before its first instruction and is verified then.
            held = self.killable and enforce and _libc.syscall(
                ctypes.c_long(_SYS_TGKILL[os.uname().machine]), tgid, tid,
                signal.SIGSTOP) == 0
            check = _Verify(self, tid, tgid, nr, prog, argv, _filename(path, dirfd, flags),
                            _image(tgid), held, enforce)
            with self._pending_lock:
                self._pending[tgid] = check
            self._answer(nid)
            check.watch()
            with self._pending_lock:
                if self._pending.get(tgid) is check:
                    del self._pending[tgid]
        except Exception as exc:  # noqa: BLE001 - a refusal, never an unchecked exec
            with contextlib.suppress(Exception):
                self._write(self._row(tid, "deny", _Program(""), [], "", "error",
                                      f"the check failed ({type(exc).__name__})"))
            return self._answer(nid, errno.EPERM)

    # Whether this exec is one Haskap launches itself: its exact argv was trusted, the
    # path asked is argv[0], and the file is the one trusted (when known).
    def _trusted_launch(self, path: str, argv: list[str], prog: _Program) -> bool:
        key = tuple(argv)
        if key not in self._trusted or not argv or path != argv[0]:
            return False
        ident = self._trusted[key]
        return ident is None or ident == prog.ident or ident in prog.script

    # Writes one line on the refused process's standard error, saying why (best effort,
    # never blocking for long).
    def _tell(self, tgid: int, prog: _Program, reason: str) -> None:
        pidfd = theirs = -1
        try:
            pidfd = _libc.syscall(ctypes.c_long(_SYS_PIDFD_OPEN), tgid, 0)
            if pidfd < 0:
                return
            theirs = _libc.syscall(ctypes.c_long(_SYS_PIDFD_GETFD), pidfd, 2, 0)
            if theirs < 0:
                return
            p = select.poll()
            p.register(theirs, select.POLLOUT)
            if not p.poll(500):
                return
            line = (f"haskap: {prog.name or prog.shown} was not run (Operation not "
                    f"permitted): {reason}\n").encode("utf-8", "replace")[:select.PIPE_BUF]
            os.write(theirs, line)
        except OSError:
            return
        finally:
            for f in (theirs, pidfd):
                if f >= 0:
                    os.close(f)

# Returns: The rows of an audit record (unreadable lines skipped).
def read_record(path) -> list[dict]:
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                with contextlib.suppress(ValueError):
                    out.append(json.loads(line))
    except OSError:
        return []
    return out


# The launch helper's command line: --fd N -- COMMAND [ARGS...].
def main(argv: list[str]) -> int:
    if len(argv) < 4 or argv[0] != "--fd" or argv[2] != "--":
        os.write(2, b"usage: execve_guard.py --fd N -- COMMAND [ARGS...]\n")
        return 2
    return _helper(int(argv[1]), argv[3:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
