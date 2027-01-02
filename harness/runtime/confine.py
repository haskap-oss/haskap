# harness/runtime/confine.py
# Purpose: Confines agent-controlled processes with Landlock and seccomp: writes only beneath given paths, a named network.
# Used by: harness.install, harness.local_llm (install, server), harness.runtime.untrusted,
#   harness.runtime.sandbox, harness.runtime.host_git, harness.runtime.confine_check and other
#   modules; run as a program (through confine_start.py) by every argv that command() builds.
# Confines what Haskap starts that an agent's work controls (the target's tests and
# Haskap's checks, project package installs, git in an agent-written tree, the archive
# reader, a local model server). bubblewrap is not used (Ubuntu's AppArmor profile denies
# user namespaces to what bwrap starts), so the process restricts itself with Landlock,
# irreversibly, and every child inherits it. Enforced by the kernel for a process started
# through main(): read and execute anywhere this user can, except as --hide says; create,
# write, rename, truncate or delete only beneath the --write paths and the devices in
# _DEVICES (checked where the path lands, so a planted symlink does not help); no_new_privs;
# with ABI 6 (MIN_ABI, required), no signal to and no abstract Unix socket of a
# process outside the domain; Landlock also refuses ptrace of such a process.
# Every start must name a network (--no-network, --registries PROXY, --open or --loopback),
# and the command always runs under the
# confine_net seccomp supervisor, which checks every connect, bind and listen.
# --loopback (a model server Haskap runs, harness.local_llm.server) reaches no address but
# the loopback ports this process tree itself listens on: it may listen on loopback and talk
# to its own helper processes there, and nothing else.
# --no-network adds this module's own seccomp filter (internet sockets and io_uring
# refused) and Landlock's TCP bind/connect refusal. Fails closed: exit 126 without
# running the command when Landlock is below MIN_ABI, a step is refused, the
# self-check fails, no network is named, or the network filter cannot be installed.
# Reads: anywhere this user can, except beneath the --hide paths (Haskap's own folders and
# the credential paths its callers name), where only the --write paths and what the --read
# paths keep readable are (readable_roots). Without --hide every file this user can read
# is readable. A --read value LIST_ONLY + path lets that directory be listed even though a
# hidden path is beneath it (readable_roots gives such a directory no rule): Landlock grants
# it beneath, so names under it can be listed, never read.
# Standard library only: it runs with -I -S before any confinement exists.

from __future__ import annotations

import ctypes
import errno
import os
import stat
import struct
import sys
from collections.abc import Sequence
from pathlib import Path

# Prefix of a --read value that grants listing a directory only (restrict's listable).
LIST_ONLY = "list:"
# Where an agent with registry-only egress is told the proxy is: what package
# managers and HTTP clients read. Loopback is reached directly.
PROXY_ENV = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
NO_PROXY = "localhost,127.0.0.1,::1"

# Landlock's system call numbers: the same on every architecture.
_SYS_CREATE_RULESET, _SYS_ADD_RULE, _SYS_RESTRICT_SELF = 444, 445, 446
_CREATE_RULESET_VERSION = 1
_RULE_PATH_BENEATH = 1
_PR_SET_NO_NEW_PRIVS = 38

_EXECUTE, _WRITE_FILE, _READ_FILE, _READ_DIR = 1 << 0, 1 << 1, 1 << 2, 1 << 3
_REMOVE_DIR, _REMOVE_FILE, _MAKE_CHAR, _MAKE_DIR = 1 << 4, 1 << 5, 1 << 6, 1 << 7
_MAKE_REG, _MAKE_SOCK, _MAKE_FIFO, _MAKE_BLOCK = 1 << 8, 1 << 9, 1 << 10, 1 << 11
_MAKE_SYM, _REFER, _TRUNCATE = 1 << 12, 1 << 13, 1 << 14
_SCOPE_ABSTRACT_UNIX_SOCKET, _SCOPE_SIGNAL = 1 << 0, 1 << 1
_NET_BIND_TCP, _NET_CONNECT_TCP = 1 << 0, 1 << 1

# Devices a shell and a test suite need to write to. Opening them is checked;
# the terminal's own pty is already open when the shell starts.
_DEVICES = ("/dev/null", "/dev/zero", "/dev/tty", "/dev/pts", "/dev/ptmx", "/dev/shm")

# Raised when the kernel refuses a step of the confinement (or the platform has
# no network filter); callers must then not run the command.
class ConfinementUnavailable(RuntimeError):
    pass


# Windows has no C library to load by name (and no Landlock or seccomp): every call through
# it refuses, so this module imports there and nothing is confined by a step that cannot run.
class _NoLibc:
    def __getattr__(self, name: str):
        raise ConfinementUnavailable(f"{name} is Linux's; this computer cannot confine with it")


_libc = ctypes.CDLL(None, use_errno=True) if sys.platform != "win32" else _NoLibc()


# Returns the kernel's Landlock ABI version, or 0 when Landlock is absent or disabled.
def abi() -> int:
    if not sys.platform.startswith('linux'):
        return 0
    v =_libc.syscall(_SYS_CREATE_RULESET, None, ctypes.c_size_t(0),
                      ctypes.c_uint32(_CREATE_RULESET_VERSION))
    return max(0, v)


# Returns every filesystem access right the given Landlock ABI can handle
# (REFER from ABI 2, TRUNCATE from ABI 3). Handled rights are denied unless a rule grants them.
def _fs_rights(version: int) -> int:
    rights = (_EXECUTE | _WRITE_FILE | _READ_FILE | _READ_DIR | _REMOVE_DIR | _REMOVE_FILE
              | _MAKE_CHAR | _MAKE_DIR | _MAKE_REG | _MAKE_SOCK | _MAKE_FIFO | _MAKE_BLOCK
              | _MAKE_SYM)
    if version >= 2:
        rights |= _REFER
    if version >= 3:
        rights |= _TRUNCATE
    return rights


# Adds a path-beneath rule to the ruleset granting access on path and everything beneath it.
# Inputs: access is masked to the file rights when path is not a directory. exact: path
#   is a resolved path that was judged (readable_roots), and the rule goes only on what
#   is there now: the descriptor must still name exactly path, or nothing is granted (a
#   link put in its place, or in place of a folder above it, since it was judged).
# Errors: ConfinementUnavailable when the kernel refuses the rule; OSError through
#   os.open when path cannot be opened; FileNotFoundError, with exact, when the
#   descriptor names another path.
# Side effects: Opens and closes an O_PATH descriptor on path.
def _add(ruleset: int, path: str, access: int, exact: bool = False) -> None:
    fd = os.open(path, os.O_PATH | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0))
    try:
        if exact and os.readlink(f"/proc/self/fd/{fd}") != path:
            raise FileNotFoundError(errno.ENOENT, "not where it was judged", path)
        if not stat.S_ISDIR(os.fstat(fd).st_mode):
            # A rule on a file may only carry file rights.
            access &= _EXECUTE | _WRITE_FILE | _READ_FILE | _TRUNCATE
        attr = struct.pack("=Qi", access, fd)
        buf = ctypes.create_string_buffer(attr, len(attr))
        if _libc.syscall(_SYS_ADD_RULE, ruleset, _RULE_PATH_BENEATH, buf, 0) != 0:
            err = ctypes.get_errno()
            raise ConfinementUnavailable(f"landlock_add_rule({path}): {os.strerror(err)}")
    finally:
        os.close(fd)


# Confines this process and its future children with Landlock. Irreversible.
# Inputs: writable are the paths that get every handled right (execute included);
#   network False also refuses the network.
# Errors: ConfinementUnavailable when there is no Landlock (ABI below 1) or the kernel
#   refuses a step (through _add and _no_sockets); OSError through _add for a path
#   that cannot be opened.
# Side effects: Sets no_new_privs and restricts the process; with network False,
#   installs the _no_sockets seccomp filter after the Landlock step.
# Grants read and execute on readable_roots(hidden, readable) (a path removed since it was
# listed is skipped: fewer rights, never more), listing only (read directory) beneath each
# listable directory, every handled right but execute on the existing _DEVICES (but one that
# hidden names itself), and every handled right beneath writable.
# Signal and abstract-socket scoping is applied only from ABI 6 and the TCP refusal
# only from ABI 4: this function does not enforce MIN_ABI (main does).
def restrict(writable: list[str], *, network: bool = True, hidden: Sequence[str] = (),
             readable: Sequence[str] = (), listable: Sequence[str] = ()) -> None:
    version = abi()
    if version < 1:
        raise ConfinementUnavailable("the kernel offers no Landlock")
    handled = _fs_rights(version)
    scoped = (_SCOPE_ABSTRACT_UNIX_SOCKET | _SCOPE_SIGNAL) if version >= 6 else 0
    # Handled and given to no path: every TCP bind and connect is refused.
    net = 0 if network or version < 4 else (_NET_BIND_TCP | _NET_CONNECT_TCP)
    attr = struct.pack("=QQQ", handled, net, scoped) if version >= 6 else struct.pack(
        "=QQ", handled, net) if version >= 4 else struct.pack("=Q", handled)
    buf = ctypes.create_string_buffer(attr, len(attr))
    ruleset = _libc.syscall(_SYS_CREATE_RULESET, buf, ctypes.c_size_t(len(attr)), 0)
    if ruleset < 0:
        raise ConfinementUnavailable(
            f"landlock_create_ruleset: {os.strerror(ctypes.get_errno())}")
    try:
        for path in readable_roots(hidden, readable):
            try:
                _add(ruleset, path, _EXECUTE | _READ_FILE | _READ_DIR, exact=True)
            except FileNotFoundError:
                continue    # gone or moved since it was judged: nothing to grant
        for path in listable:
            if os.path.isdir(path):
                _add(ruleset, path, _READ_DIR)
        for dev in _DEVICES:
            if os.path.exists(dev) and dev not in hidden:
                _add(ruleset, dev, handled & ~_EXECUTE)
        for path in writable:
            _add(ruleset, path, handled)
        if _libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            raise ConfinementUnavailable(f"no_new_privs: {os.strerror(ctypes.get_errno())}")
        if _libc.syscall(_SYS_RESTRICT_SELF, ruleset, 0) != 0:
            raise ConfinementUnavailable(
                f"landlock_restrict_self: {os.strerror(ctypes.get_errno())}")
    finally:
        os.close(ruleset)
    if not network:
        _no_sockets()


# Returns: The paths that get read and execute rules: ["/"] without hidden paths; otherwise
#   each path is readable unless the deepest hidden or kept path at or above it is a hidden
#   one (a kept path beneath a hidden one is readable again, a hidden path beneath that is
#   hidden again). Rules go on whole subtrees with one answer; a directory with a hidden or
#   kept path beneath it gets none itself (it can be passed through, not listed) and its
#   entries are judged one by one; of a hidden directory only those that lead to a hidden or
#   kept path. An entry is judged where it resolves, and that resolved
#   path is returned (restrict puts the rule there only if it is still that place: _add's
#   exact); a link to a place with such a path beneath it, and an entry that cannot be
#   listed or resolved, get no rule (fails closed). "/" itself is never hidden.
def readable_roots(hidden: Sequence[str], keep: Sequence[str] = ()) -> list[str]:
    hide = {os.path.realpath(h) for h in hidden if h and os.path.isabs(h)} - {"/"}
    if not hide:
        return ["/"]
    kept = {os.path.realpath(k) for k in keep if k and os.path.isabs(k)} - hide
    rules = hide | kept

    # The nearest rule path at or above the resolved path real ("" for none).
    def nearest(real: str) -> str:
        while real not in rules and len(real) > 1:
            real = os.path.dirname(real)
        return real if real in rules else ""

    # A place whose nearest one above has the same answer says nothing new, and would only keep the folder
    # above it from being listed (a working copy named together with its own .git).
    for one in sorted(rules, key=len, reverse=True):
        over = nearest(os.path.dirname(one))
        if (over in kept) == (one in kept) if over else one in kept:
            rules.discard(one)
    # Every folder with a rule path strictly beneath it.
    above: set[str] = set()
    for one in rules:
        while len(one) > 1 and (one := os.path.dirname(one)) not in above:
            above.add(one)

    # Whether a rule path lies strictly beneath the resolved path real.
    def below(real: str) -> bool:
        return real in above

    # Whether the deepest rule at or above the resolved path real keeps it readable.
    def readable(real: str) -> bool:
        over = nearest(real)
        return not over or over in kept

    out: list[str] = []
    seen: set[str] = set()
    todo = ["/"]
    while todo:
        d = todo.pop()
        if d != "/" and not readable(d):
            # Of a hidden folder only the ways to the places named in it matter: all else in it is hidden,
            # and what a link in it leads to is judged where it is. (Not listed: a /tmp holds thousands.)
            names = sorted({r[len(d) + 1:].split("/", 1)[0] for r in rules if r.startswith(d + "/")})
        else:
            try:
                names = sorted(os.listdir(d))
            except OSError:
                continue
        for name in names:
            p = os.path.join(d, name)
            try:
                real = os.path.realpath(p, strict=True)
            except (OSError, RuntimeError):
                continue
            if below(real):
                if real == p:
                    todo.append(p)
            elif readable(real) and real not in seen:
                seen.add(real)
                out.append(real)
    return out


# The seccomp filter ``--no-network`` installs: per architecture, its audit
# id and the numbers of socket(2) and io_uring_setup(2).
_SECCOMP_ARCH = {"x86_64": (0xC000003E, 41, 425), "aarch64": (0xC00000B7, 198, 425)}
_AF_UNIX, _AF_NETLINK = 1, 16
_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER = 22, 2
_RET_ALLOW, _RET_EACCES = 0x7FFF0000, 0x00050000 | 13


# The kernel's struct sock_fprog: the length and address of a BPF program.
class _SockFprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]


# Installs a seccomp filter on this process and its children that makes socket(2)
# fail with EACCES for every family but AF_UNIX and AF_NETLINK, and io_uring_setup(2)
# fail too (io_uring can create sockets the filter never sees).
# Errors: ConfinementUnavailable on an architecture other than x86_64 and aarch64, or
#   when the kernel refuses the filter.
# Side effects: Installs the filter (irreversible). Needs no_new_privs (restrict sets it).
# Every system call of another architecture (a 32-bit binary) or in the x32 range is
# refused whole. Only socket(2) is filtered; socketpair(2) is not.
def _no_sockets() -> None:
    arch = _SECCOMP_ARCH.get(os.uname().machine)
    if arch is None:
        raise ConfinementUnavailable(f"no network filter for {os.uname().machine}")
    audit, socket_nr, uring_nr = arch
    ld, jeq, jge, ret = 0x20, 0x15, 0x35, 0x06
    prog = [
        (ld, 0, 0, 4),                        # 0  the architecture
        (jeq, 1, 0, audit),                   # 1  native: go on at 3
        (ret, 0, 0, _RET_EACCES),             # 2  another ABI: refused
        (ld, 0, 0, 0),                        # 3  the system call's number
        (jge, 0, 1, 0x40000000),              # 4  x32's numbers
        (ret, 0, 0, _RET_EACCES),             # 5
        (jeq, 0, 1, uring_nr),                # 6
        (ret, 0, 0, _RET_EACCES),             # 7
        (jeq, 1, 0, socket_nr),               # 8  socket(): its family at 10
        (ret, 0, 0, _RET_ALLOW),              # 9  anything else
        (ld, 0, 0, 16),                       # 10 the family (args[0], low half)
        (jeq, 2, 0, _AF_UNIX),                # 11
        (jeq, 1, 0, _AF_NETLINK),             # 12
        (ret, 0, 0, _RET_EACCES),             # 13 an internet (or any other) socket
        (ret, 0, 0, _RET_ALLOW),              # 14
    ]
    raw = b"".join(struct.pack("=HBBI", *ins) for ins in prog)
    buf = ctypes.create_string_buffer(raw, len(raw))
    fprog = _SockFprog(len(prog), ctypes.cast(buf, ctypes.c_void_p))
    if _libc.prctl(_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER, ctypes.byref(fprog), 0, 0) != 0:
        raise ConfinementUnavailable(f"seccomp: {os.strerror(ctypes.get_errno())}")


# --------------------------------------------------------------------------
# For the harness: how to start something confined
# --------------------------------------------------------------------------

CONFINE_PY = Path(__file__).resolve()
START_PY = CONFINE_PY.with_name("confine_start.py")


# How this module is started: isolated (no PYTHONPATH, no user site, not the
# script's directory) and without `site` (no .pth, no sitecustomize). It runs
# before the confinement exists, with the candidate's PYTHONPATH in its
# environment, so it must import nothing a workspace could supply (a planted
# sitecustomize.py would otherwise run unconfined).
PYTHON_FLAGS = ("-I", "-S")


# What an untrusted process (an agent's shell, the editor worker, the target's
# tests, confined git) is given of the environment: what running programs
# needs, by name. Everything else is dropped at the exec, however it got into
# the harness's environment: a token exported in the operator's shell, a
# variable a tool set. An allow-list, because a deny-list removes only the
# credentials the harness knows about. Provider keys never pass here; trusted
# clients read them from the harness's own store (harness.runtime.credentials).
PASSED_ENV = frozenset({
    "PATH", "HOME", "TMPDIR", "TMP", "TEMP", "USER", "LOGNAME", "SHELL",
    "LANG", "LANGUAGE", "TZ", "TERM", "COLUMNS", "LINES", "NO_COLOR", "FORCE_COLOR",
    # Set by the agent terminal (the SDK) for its prompt and pager handling.
    "PS1", "PS2", "PAGER", "GIT_PAGER", "AI_AGENT", "LD_LIBRARY_PATH", "TMUX", "TMUX_PANE",
    "PYTHONPATH", "PYTHONIOENCODING", "PYTHONUTF8", "PYTHONDONTWRITEBYTECODE",
    "PYTHONUNBUFFERED", "PYTHONHASHSEED",
    # Bounded numerical runtimes (measurements, the confined drivers): no credentials, only
    # thread counts.
    "OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
    # A person's own package index, trusted hosts and offline settings, for what a test
    # suite or a project install installs itself (UV_DEFAULT_INDEX is also reachable through
    # the registry proxy: harness.runtime.terminal_net). An index URL carrying a user name
    # or password is dropped (``untrusted_environment``); no pip configuration file is
    # passed, since one can hold a password.
    "UV_DEFAULT_INDEX", "UV_INDEX", "UV_INSECURE_HOST", "UV_OFFLINE",
    "PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "PIP_TRUSTED_HOST", "PIP_NO_INDEX",
    # Where a person keeps the browsers their own Playwright tests use (HOME is the
    # process's scratch folder, so the default place is empty there).
    "PLAYWRIGHT_BROWSERS_PATH",
    # The token that finds what a check left running (harness.runtime.untrusted).
    "HASKAP_CHECK",
    # Set by the harness for commits and for git run against agent-written trees.
    "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL",
    "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM", "GIT_TERMINAL_PROMPT", "GIT_NO_LAZY_FETCH",
    "GIT_ALLOW_PROTOCOL",
    "GIT_SSL_CAINFO", "GIT_SSL_CAPATH", "SSL_CERT_FILE", "SSL_CERT_DIR",
    # A test's child stays under the test (harness.paths.test_mode).
    "HASKAP_TEST_MODE",
})
PASSED_PREFIXES = ("LC_",)
# On Windows, also what Windows needs for a program to start and run as it does anywhere there
# (its system folders, the program search suffixes, the processor): never a credential. The
# home, application data and temporary folders are the jail's own, set over the person's
# (harness.platform.windows.windows_jail's rewrite_env), as HOME is on Linux. Names in upper case, as
# Windows gives them (it compares them without case).
WINDOWS_PASSED_ENV = frozenset({
    "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "OS",
    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "PROCESSOR_IDENTIFIER", "PROCESSOR_LEVEL",
    "PROCESSOR_REVISION", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432",
    "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)", "COMMONPROGRAMW6432", "PROGRAMDATA",
    "ALLUSERSPROFILE", "PUBLIC", "USERNAME", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
})


# Returns a new dict with only the PASSED_ENV names and LC_* variables of env, minus
# a package index variable that carries credentials (_no_index_credentials).
def untrusted_environment(env) -> dict[str, str]:
    return {k: v for k, v in env.items() if (k in PASSED_ENV or k.startswith(PASSED_PREFIXES))
            and _no_index_credentials(k, v)}


# Returns False when name is a package index variable (UV_DEFAULT_INDEX, UV_INDEX,
# PIP_INDEX_URL, PIP_EXTRA_INDEX_URL) and one of its whitespace-separated URLs has
# "@" in its host part: after "://", or from the start for a value without "://"
# (`user:token@host/simple`); True otherwise.
# Standard library only: this module runs with -I -S before anything else is imported.
def _no_index_credentials(name: str, value: str) -> bool:
    if name not in ("UV_DEFAULT_INDEX", "UV_INDEX", "PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL"):
        return True
    return not any("@" in (u.partition("://")[2] if "://" in u else u).partition("/")[0]
                   for u in value.split())


# The networks a confined process is started with (``command``'s ``net``):
# none at all (no internet socket, loopback included); the package registries
# through the allow-listing proxy (``harness.runtime.terminal_net``); or an
# agent's open terminal's. In the last two, on loopback only what it listens
# on itself and the configured indexes (``confine_net``). LOOPBACK is a local service's
# (a model server Haskap runs): on loopback only what its own tree listens on, nowhere else.
# OPEN reaches what listens on this computer, by the address it has in its network: nothing Haskap starts is given it.
NONE, REGISTRIES, OPEN, LOOPBACK = "none", "registries", "open", "loopback"


# Has Python's own compiled copy of confine_net.py kept, once in this process: only the confined program loads that
# file, when it can no longer write one, so each start would compile it anew. (confine.py's is kept as it is imported.)
# Side effects: Writes it when there is none or the file is newer; where Haskap's folder cannot be written, nothing.
_compiled: list[bool] = []


def _keep_compiled() -> None:
    if not _compiled:
        from importlib.machinery import SourceFileLoader

        _compiled.append(True)
        SourceFileLoader("_haskap_confine_net", str(CONFINE_PY.with_name("confine_net.py"))).get_code("_haskap_confine_net")


# Builds the argv that runs argv through this module (sys.executable -I -S confine_start.py).
# For what needs no bubblewrap: a project's own tests and the installs of its packages (untrusted.run), Haskap's git
#   (host_git), documents and voice (confined_driver), archives (archive_reader), the local model server and its install, the
#   voice and the tool search workers. On Linux they get no control group of their own, as sandboxes do (jail_scope): they have
#   no process numbers of their own, so it would tell harness.access.peers nothing. What keeps them from Haskap's port is this
#   confinement: no connection to what it did not start itself, by any address or Unix socket (tests/security/test_landlock_reach.py
#   tries each from inside). Agents, builds from source and a custom entry's steps never come here instead of bubblewrap: without
#   it they do not start (tests/runtime/test_jail_scope.py).
# Inputs: writable are the only places it may change; hidden are places it may not read
#   (readable_roots), except writable and readable beneath them; net is NONE (default),
#   REGISTRIES (needs proxy, the allow-listing proxy's URL), OPEN or LOOPBACK; indexes
#   ("address:port" on loopback) are passed only with REGISTRIES or OPEN; parent is the
#   pid that will start
#   it: if that process is gone, confine.py refuses to run, and its supervisor kills the
#   command and its descendants (confine_net.supervise); chrome, for a tool that runs headless
#   Google Chrome, gives on macOS the Seatbelt policy macos_seatbelt.chrome_rules ("webgl" adds
#   its WebGL rule), and on Windows read and run of the signature-verified Chrome's folder
#   (host_view.windows_chrome; refused when there is none) with the launch's own pipe names,
#   where Chrome's crash reporter makes its pipe (windows_jail.confine_argv pipes); Linux
#   ignores it (Chrome there runs in bubblewrap's view); ways_down (Windows only) lets it list
#   and look at the folders above its places, each holding the way down alone, as Linux and
#   macOS let it (windows_jail.WinJail.lists_above), for git, which looks at every folder above
#   a repository; msys (Windows only) lets it run a program on MSYS2's runtime (a pack's pinned
#   bash: windows_msys_names), whose own named objects and pipes Windows otherwise refuses it.
# Returns: The argv list ending in "--" and argv. Nothing is started here.
# Errors: ValueError for any other net or REGISTRIES without a proxy, or a writable path that
#   is in the toolchains' root, but an entry's cache or staging folders
#   (harness.entries.shared_files.writable_refusal); on Windows, chrome with no Google Chrome
#   that passes its signature check.
def command(argv: list[str], writable: list[Path | str], *, net: str = NONE,
            proxy: str = "", indexes: Sequence[str] = (), parent: int = 0,
            hidden: Sequence[Path | str] = (), readable: Sequence[Path | str] = (),
            chrome: bool | str = False, ways_down: bool = False,
            msys: bool = False) -> list[str]:
    # Nothing under the toolchains' root is writable but an entry's cache and staging folders:
    # an installation's files may be hard links shared with others (harness.entries.shared_files).
    from harness.entries.shared_files import writable_refusal

    for p in writable:
        # (A Landlock or Seatbelt grant of a folder holding the toolchains' root makes all of
        # it writable whatever is shared, so only what is in it is refused: ancestors=False.)
        why = writable_refusal(p, ancestors=False)
        if why:
            raise ValueError(f"refused: {why}")
    if sys.platform == 'darwin':
        if net == LOOPBACK:
            raise ValueError("a loopback-only process is not confined on macOS yet")
        from harness.platform.macos import macos_seatbelt
        from harness.runtime import sandbox
        # A listing-only grant is Landlock's (Seatbelt has no such rule): not passed on.
        readable = [p for p in readable if not str(p).startswith(LIST_ONLY)]
        return macos_seatbelt.command(argv, writable, net=net, proxy=proxy,
                                      indexes=indexes, parent=parent,
                                      hidden=hidden, readable=readable,
                                      denied=sandbox.secret_paths(), chrome=chrome)
    if sys.platform == "win32":
        # A jail of its own (an AppContainer and job, windows_jail.confine_argv): reads are
        # denied but beneath ``readable``, ``writable`` and the program's folder, as on macOS.
        # Its job ends every process of it; ``parent`` is not watched there yet.
        from harness.platform.windows import windows_jail

        listable = [str(p)[len(LIST_ONLY):] for p in readable if str(p).startswith(LIST_ONLY)]
        readable = [str(p) for p in readable if not str(p).startswith(LIST_ONLY)]
        if chrome:
            # Google Chrome: its folder only once it passes its signature check now, never one
            # that does not; Chrome runs with --no-sandbox in it, the jail being its sandbox.
            from harness.runtime import host_view

            apps = host_view.windows_chrome()
            if not apps:
                raise ValueError("refused: Google Chrome is not installed on this PC, or does "
                                 "not pass its signature check (signed by Google LLC)")
            readable += [str(a) for a in apps]
        return windows_jail.confine_argv(argv, [str(p) for p in writable], net=net,
                                         hidden=[str(p) for p in hidden], readable=readable,
                                         proxy=proxy, indexes=indexes, listable=listable,
                                         ways_down=ways_down, pipes=bool(chrome), msys=msys)
    _keep_compiled()
    out = [sys.executable, *PYTHON_FLAGS, str(START_PY)]
    if parent:
        out += ["--parent", str(int(parent))]
    for p in writable:
        out += ["--write", str(p)]
    for p in hidden:
        out += ["--hide", str(p)]
    for p in readable:
        out += ["--read", str(p)]
    if net == NONE:
        out.append("--no-network")
    elif net == REGISTRIES and proxy:
        out += ["--registries", proxy]
    elif net == OPEN:
        out.append("--open")
    elif net == LOOPBACK:
        out.append("--loopback")
    else:
        raise ValueError(f"no such network for a confined process: {net!r}"
                         + (" (registry-only needs the proxy's address)" if net == REGISTRIES
                            else ""))
    if net in (REGISTRIES, OPEN):
        for x in indexes:
            out += ["--index", x]
    return [*out, "--", *argv]


# Returns a copy of base with HOME, TMPDIR, TMP and TEMP set to scratch, the confined
# process's own scratch directory. It does not make scratch writable: the caller
# must also pass it in writable.
def environment(base: dict[str, str], scratch: Path | str) -> dict[str, str]:
    s = str(scratch)
    return {**base, "HOME": s, "TMPDIR": s, "TMP": s, "TEMP": s}


# The Landlock ABI below which nothing is started: 6 adds the signal and
# abstract-socket scoping that keeps a confined process from Haskap itself
# (harness.record.events.MIN_CONFINEMENT, which this module cannot import).
MIN_ABI = 6
_PR_GET_NO_NEW_PRIVS = 39


# Checks from inside this process, after restrict, that the confinement took hold.
# Returns: A list of problems; empty when every check passes.
# The checks ask the kernel, not the earlier calls' return codes: no_new_privs is set
# (PR_GET_NO_NEW_PRIVS); signal 0 to the parent (or to pid 1 when the parent is gone)
# fails with PermissionError, which Landlock's signal scoping causes, on a process that
# ordinary permission rules would let this one signal (_signallable: same user), so the
# refusal can only be the scoping's; a process of another user proves nothing and is a
# problem; with network False, /proc/self/status reports Seccomp mode 2. Limits:
# Seccomp mode 2 also holds when whatever started this process had installed a filter.
# Write restriction is not tested directly.
def self_check(*, network: bool = True) -> list[str]:
    out: list[str] = []
    if _libc.prctl(_PR_GET_NO_NEW_PRIVS, 0, 0, 0, 0) != 1:
        out.append("no_new_privs is not set")
    for pid in (os.getppid(), 1):
        if not os.path.exists(f"/proc/{pid}"):
            continue                # the starter is gone: ask about the sandbox's first process
        if not _signallable(pid):
            out.append(f"process {pid} belongs to another user, so a refused signal to it "
                       "says nothing about the Landlock domain")
            break
        try:
            os.kill(pid, 0)
        except PermissionError:
            break
        except ProcessLookupError:
            continue                # the starter is gone: ask about the sandbox's first process
        out.append("it can still signal the process that started it (no Landlock domain)")
        break
    if not network and _status("Seccomp") != "2":
        out.append("the network filter is not installed (Seccomp is not in filter mode)")
    return out


# Whether the kernel's ordinary rules let this process signal pid: this process's real or
# effective user id is pid's real or saved one (/proc/<pid>/status). False when it cannot
# be read.
def _signallable(pid: int) -> bool:
    try:
        for line in Path(f"/proc/{pid}/status").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("Uid:"):
                ids = line.split()[1:]
                return bool({os.getuid(), os.geteuid()} & {int(ids[0]), int(ids[2])})
    except (OSError, ValueError, IndexError):
        pass
    return False


# Returns the stripped value of a /proc/self/status field, or "" when absent or unreadable.
def _status(field: str) -> str:
    try:
        for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
            name, _, value = line.partition(":")
            if name == field:
                return value.strip()
    except OSError:
        pass
    return ""


# Loads confine_net.py from this module's directory by file path and returns the module,
# so nothing on an import path the environment controls runs.
# Errors: Whatever executing confine_net.py raises (unknown here; not caught).
def _net_module():
    import importlib.util

    mod_spec = importlib.util.spec_from_file_location(
        "_haskap_confine_net", CONFINE_PY.with_name("confine_net.py"))
    net_mod = importlib.util.module_from_spec(mod_spec)
    mod_spec.loader.exec_module(net_mod)
    return net_mod


# The program: parses the flags, confines this process, checks the confinement, then
# runs the command under the confine_net supervisor.
# Inputs: argv is [flags..., "--", COMMAND, ARGS...]. Flags: --write DIR (repeatable),
#   --no-network, --registries URL, --open, --loopback, --index ADDR:PORT (repeatable),
#   --parent PID, --hide DIR and --read DIR (repeatable).
# Returns: 126 without running the command for an unknown flag, a missing
#   command, a --parent that is no longer this process's parent, Landlock below MIN_ABI,
#   a refused restrict step, a failed self_check, or no network named; through
#   confine_net.run, 126 when the proxy is not on loopback or the filter cannot be
#   installed and 127 when the command cannot be executed; otherwise the command's exit
#   code. A command ended by a signal re-raises that signal on this process (128 plus
#   the signal number is returned only if that does not end it).
# Side effects: Restricts this process irreversibly; forks and execs the command with
#   untrusted_environment(os.environ), plus the proxy variables for registry-only.
# When flags conflict, --no-network wins over --registries and --open, and --registries
# wins over --open. The index list is dropped with --no-network.
def main(argv: list[str]) -> int:
    writable: list[str] = []
    hidden: list[str] = []
    readable: list[str] = []
    network = True
    registries = ""
    open_net = False
    loopback = False
    indexes: list[str] = []
    parent = 0
    args = list(argv)
    while args and args[0] != "--":
        flag = args.pop(0)
        if flag == "--parent" and args and args[0].isdigit():
            parent = int(args.pop(0))
        elif flag == "--write" and args:
            writable.append(args.pop(0))
        elif flag == "--hide" and args:
            hidden.append(args.pop(0))
        elif flag == "--read" and args:
            readable.append(args.pop(0))
        elif flag == "--no-network":
            network = False
        elif flag == "--registries" and args:
            registries = args.pop(0)
        elif flag == "--open":
            open_net = True
        elif flag == "--loopback":
            loopback = True
        elif flag == "--index" and args:
            indexes.append(args.pop(0))
        else:
            print(f"confine: unknown argument {flag!r}", file=sys.stderr)
            return 126
    if not args or len(args) < 2:
        print("confine: no command after --", file=sys.stderr)
        return 126
    if parent and os.getppid() != parent:
        print("confine: the process that started it is gone: nothing was run", file=sys.stderr)
        return 126
    named = not network or bool(registries) or open_net or loopback
    command_argv = args[1:]
    resolved = [str(Path(p).resolve()) for p in writable]
    if sys.platform == 'darwin':
        if loopback and network and not (registries or open_net):
            print("confine: refusing to run: loopback-only is not confined on macOS yet",
                  file=sys.stderr)
            return 126
        return _macos_main(command_argv, resolved, hidden, readable, network=network,
                           registries=registries, open_net=open_net, indexes=indexes,
                           parent=parent, named=named)
    if abi() < MIN_ABI:
        print(f"confine: refusing to run unconfined: the kernel offers Landlock ABI {abi()}, "
              f"below {MIN_ABI} (signal and socket scoping)", file=sys.stderr)
        return 126
    listable = [str(Path(p[len(LIST_ONLY):]).resolve()) for p in readable
                if p.startswith(LIST_ONLY)]
    try:
        restrict(resolved, network=network, hidden=hidden,
                 readable=[str(Path(p).resolve()) for p in readable if not p.startswith(LIST_ONLY)],
                 listable=listable)
    except (ConfinementUnavailable, OSError) as exc:
        print(f"confine: refusing to run unconfined: {exc}", file=sys.stderr)
        return 126
    # Its own check that the confinement took hold, before anything runs.
    problems = self_check(network=network)
    if problems:
        print("confine: refusing to run: the confinement did not take hold: "
              + "; ".join(problems), file=sys.stderr)
        return 126
    if not named:
        # Every start names its network (``command``): none is not "the
        # shared one, unchecked".
        print("confine: refusing to run: no network was named for it (--no-network, "
              "--registries or --open)", file=sys.stderr)
        return 126
    env = untrusted_environment(os.environ)
    # Every connect checked (confine_net): registry-only reaches the proxy and
    # what the process itself listens on; no network reaches no internet
    # address; open reaches every address but loopback, where (as the others)
    # only what it listens on itself, never Haskap's own services; each, a
    # Unix socket only beneath ``writable``.
    net_mod = _net_module()
    if network and registries:
        env.update({**dict.fromkeys(PROXY_ENV, registries), "NO_PROXY": NO_PROXY,
                    "no_proxy": NO_PROXY})
    # Loopback-only when it was the only network named (any other named one wins).
    only_loopback = network and loopback and not registries and not open_net
    code = net_mod.run(command_argv, env, proxy=registries if network and registries
                       else None, writable=resolved, scoped=abi() >= 6,
                       open_=network and open_net and not registries,
                       indexes=indexes if network else [], parent=parent,
                       loopback=only_loopback)
    if code < 0:
        # Ended by a signal: so does this process, as the command would have
        # with no supervisor between (a check's runner names it).
        import signal

        if -code not in (signal.SIGKILL, signal.SIGSTOP):
            signal.signal(-code, signal.SIG_DFL)
        os.kill(os.getpid(), -code)
        return 128 - code
    return code


def _macos_main(argv, writable, hidden, readable, *, network, registries, open_net,
                indexes, parent, named):
    # Fixed sibling import under -I -S; no workspace code runs before Seatbelt.
    import importlib.util
    spec = importlib.util.spec_from_file_location('_haskap_seatbelt', CONFINE_PY.parents[1] / 'platform' / 'macos' / 'macos_seatbelt.py')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    if not named:
        print('confine: refusing to run: no network was named', file=sys.stderr)
        return 126
    net = NONE if not network else REGISTRIES if registries else OPEN
    try:
        policy = module.profile(writable, readable=[p for p in readable if not p.startswith(LIST_ONLY)],
                                hidden=hidden, net=net, proxy=registries,
                                indexes=indexes,
                                # Marked, so its supervisor ends every process of it
                                # (module.mark_rules, module.supervise).
                                mark=module.new_mark())
        if net == REGISTRIES:
            os.environ.update(dict.fromkeys(PROXY_ENV, registries))
        return module.supervise(parent, policy, argv)
    except (OSError, ValueError) as exc:
        print('confine: native confinement refused: ' + str(exc), file=sys.stderr)
        return 126


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
