# harness/access/peers.py
# Purpose: Identifies the process on the other end of a loopback connection to the UI.
# Used by: harness.ui.server.
#
# The UI server listens on 127.0.0.1, so every caller on this computer has the
# same address: the owner's browser, the HTTPS gateway, and every sandboxed
# process that shares this computer's network (a plan client's bubblewrap
# sandbox has its own pid namespace but this computer's network). The sign-in rate limit is per caller, so without this a
# run that fails sign-ins on purpose could lock the owner out, and a run that
# writes the gateway's forwarding headers could be taken for a remote browser.
#
# caller() tells them apart without trusting anything the caller sends: the
# kernel's socket table (/proc/net/tcp and tcp6; this process shares the
# network namespace with every caller that can reach it) gives the inode of the
# caller's end of the connection, /proc/<pid>/fd the process holding it, and
# /proc/<pid>/ns/pid whether that process is in this server's pid namespace.
# One that is not is named by the outermost pid namespace it is in below this
# server's, with whether bubblewrap made it.
#
# A program in a sandbox has many ways to hide that it holds the connection: it
# closes it or ends, forbids to be looked into, leaves it in a message nobody
# took, waits on a socket another of its threads closed, or takes up the time. So
# in doubt the caller is a sandboxed one: always when the connection is closed (nobody
# is there to read the answer), and, when no process can be shown to hold it, as
# long as a sandbox of this user's is running. What is the person's own and cannot
# be looked into either (the end of an SSH tunnel, a program with rights of its
# own) is therefore taken for a sandboxed one while a run works; a browser can be
# looked into. Such a one has a name of its own ("pidns:?"),
# never that of a sandbox, so that what the sandbox does is not counted against the person.
# The sandboxes are listed before the holder is looked for, and the kernel is asked once more
# at the end: a sandbox that ends meanwhile is not missed. All of it is held to a time, and an
# answer for which that was not enough is not to be kept (Caller.hurried).
# Before any of that the kernel is asked in which control group the caller's socket was made,
# which it tells of every program. Where all in that group are in this server's pid namespace
# and one of them cannot be looked into, it is that one, and SAME (what this server started itself, as
# what watches over a run is, does not count). Where none is, whoever hides made the connection in a
# sandbox that ended, and handed it on (in a message that nobody has read yet): in doubt again,
# also with no sandbox running. And a program outside that is seen to hold the connection is the
# caller only when it is in the group the connection was made in: to another, such as a display
# server, which takes open files, one in a sandbox may have lent it, hiding its own.
# So that none of the person's other programs is in the group of a run, Haskap leaves the one it was started in, such
# as a terminal's, for one of its own (harness.runtime.own_group); and where it stays in the group of a login, each
# sandbox leaves that (harness.runtime.jail_scope). What this leaves open: where neither can be (no systemd of the
# person's, or one that does not answer, a limit on the group), what takes open files in the same group passes for
# the caller, and when something of the person's that cannot be looked into is there (an ssh-agent), so does a
# connection handed on by a sandbox that is gone.
# Haskap's own sockets take no open file, from Linux 6.16 on (harness.runtime.sock_compat.no_files).
# A program of the person's that cannot be looked into and shares its group with a sandbox that
# runs is in doubt, as above. Where the group is not told (before Linux 5.9, more than one tree
# of groups), whoever outside holds the connection is the caller, and when none is seen to and no
# sandbox runs, it is SAME.
# What another user's process connected cannot be looked into at all, and is SAME when that
# user has processes outside sandboxes, as root always has (a gateway that runs as root).
# A container on this computer's own network counts as elsewhere when it can be seen that it holds
# the connection, and as the person's when that is hidden.
#
# macOS has no pid namespaces; a run is confined by Seatbelt instead
# (harness.platform.macos.macos_seatbelt), so the same question is answered from the
# kernel's own tables there: libproc lists every socket of every process this user
# can read (proc_pidfdinfo, PROC_PIDFDSOCKETINFO) and finds the one whose ports are
# the caller's end of the connection (a Unix-domain caller is named by the kernel
# itself, LOCAL_PEERPID); sandbox_check (libsandbox) asks the kernel whether that
# process, or the outermost ancestor of it, is under a Seatbelt policy that denies
# writes to this user's home, which no browser, gateway or other unconfined process
# of the owner is. Such a process is Caller("seatbelt:<pid>", True), the pid being
# the outermost confined ancestor (the run's own sandbox), so one run's failed
# sign-ins fill that run's bucket only and its forwarding headers are not believed.
# A process found but not shown unconfined (a failed check) counts as confined. What macOS
# cannot tell: one that is not found (another user's, as a gateway may be, or one that hides
# what it holds) is SAME there; only a connection that is closed already is a sandboxed one's.
# Elsewhere (Windows) every caller is SAME.

from __future__ import annotations

import ctypes
import ctypes.util
import os
import socket
import struct
import sys
import time
from dataclasses import dataclass, field

from harness.platform import native

# The longest one lookup looks through the open files of the person's programs: the sign-in
# steps and gateway requests pay it, once per connection (a few milliseconds).
BUDGET_SECONDS = 2.0
# The longest chain of parents walked from the caller to this server (macOS).
MAX_DEPTH = 64


# Where a caller is, as far as the kernel shows it. The default (SAME) is a
# caller in this server's pid namespace.
@dataclass(frozen=True)
class Caller:
    # "" for a caller in this server's pid namespace, else "pidns:<inode>" of
    # the outermost namespace it is in below this one ("pidns:?": one that
    # cannot be told).
    namespace: str = ""
    # That namespace was made by bubblewrap (a Haskap sandbox, or any other
    # bubblewrap sandbox), or it could not be shown that it was not, or the
    # caller may be in one.
    sandboxed: bool = False
    # The time was not enough to look at all there is: asked again, the answer may be another.
    hurried: bool = field(default=False, compare=False)


SAME = Caller()
# One whose connection is closed, which a program in a sandbox can do to hide who it was.
GONE = Caller("pidns:?", True)


# Offsets into libproc's struct socket_fdinfo (macOS, 64-bit; sys/proc_info.h):
# proc_fileinfo (24 bytes) then socket_info, whose in_sockinfo starts at 264:
# insi_fport and insi_lport (network byte order, int32), insi_vflag at 288.
_SOCKET_FDINFO = 792
_SI_TYPE, _SI_FAMILY, _SI_KIND = 176, 184, 256
_SI_FPORT, _SI_LPORT, _SI_VFLAG = 264, 268, 288
_PROC_ALL_PIDS, _PROC_PIDTBSDINFO, _PROC_PIDLISTFDS, _PROC_PIDFDSOCKETINFO = 1, 3, 1, 3
_PROX_FDTYPE_SOCKET = 2
_SOCKINFO_TCP = 2
_BSDINFO_SIZE = 136
_SOL_LOCAL, _LOCAL_PEERPID = 0, 2

_libc = None


# Returns: libproc (via libSystem) with its argument types set, or None off macOS.
def _proc():
    global _libc
    if sys.platform != "darwin":
        return None
    if _libc is None:
        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        lib.proc_listpids.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int]
        lib.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
        lib.proc_pidfdinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
        _libc = lib
    return _libc


# Returns: every pid libproc lists (this one first).
def _mac_pids() -> list[int]:
    lib = _proc()
    size = lib.proc_listpids(_PROC_ALL_PIDS, 0, None, 0)
    if size <= 0:
        return []
    buf = (ctypes.c_int * (size // 4 + 64))()
    got = lib.proc_listpids(_PROC_ALL_PIDS, 0, buf, ctypes.sizeof(buf))
    me = os.getpid()
    return [me] + [p for p in buf[:max(got, 0) // 4] if p > 0 and p != me]


# Returns: pid's socket descriptors, or [] (another user's process, one that ended).
def _mac_fds(pid: int) -> list[int]:
    lib = _proc()
    size = lib.proc_pidinfo(pid, _PROC_PIDLISTFDS, 0, None, 0)
    if size <= 0:
        return []
    buf = (ctypes.c_int32 * (size // 4 + 16))()
    got = lib.proc_pidinfo(pid, _PROC_PIDLISTFDS, 0, buf, ctypes.sizeof(buf))
    return [buf[i] for i in range(0, max(got, 0) // 4 - 1, 2) if buf[i + 1] == _PROX_FDTYPE_SOCKET]


# Returns: (local port, foreign port) of pid's TCP socket fd, or None.
def _mac_ports(pid: int, fd: int) -> tuple[int, int] | None:
    buf = ctypes.create_string_buffer(_SOCKET_FDINFO + 64)
    if _proc().proc_pidfdinfo(pid, fd, _PROC_PIDFDSOCKETINFO, buf, len(buf)) < _SOCKET_FDINFO:
        return None
    raw = buf.raw
    if struct.unpack_from("=i", raw, _SI_KIND)[0] != _SOCKINFO_TCP:
        return None
    fport, lport = struct.unpack_from("=ii", raw, _SI_FPORT)
    return socket.ntohs(lport & 0xFFFF), socket.ntohs(fport & 0xFFFF)


# Returns: A pid (this process first, then every other one this user can read)
#   holding the TCP socket whose local port is peer's and remote port server's,
#   found before deadline (time.monotonic()); 0 when none is.
def mac_holder(peer: tuple, server: tuple, *, deadline: float) -> int:
    want = (int(peer[1]), int(server[1]))
    for pid in _mac_pids():
        if time.monotonic() > deadline:
            return 0
        for fd in _mac_fds(pid):
            if _mac_ports(pid, fd) == want:
                return pid
    return 0


# Returns: pid's parent pid (macOS), or 0 when pid is gone or unreadable.
def _mac_parent(pid: int) -> int:
    buf = ctypes.create_string_buffer(_BSDINFO_SIZE)
    if _proc().proc_pidinfo(pid, _PROC_PIDTBSDINFO, 0, buf, _BSDINFO_SIZE) < _BSDINFO_SIZE:
        return 0
    return struct.unpack_from("=I", buf.raw, 16)[0]


_sandbox_check = None


# Returns: sandbox_check(pid, operation[, path]) from libsandbox: 0 when the kernel
#   allows it, non-zero when it denies it (or pid does not exist).
def _check(pid: int, operation: bytes, path: bytes | None) -> int:
    global _sandbox_check
    if _sandbox_check is None:
        fn = ctypes.CDLL("/usr/lib/libsandbox.dylib", use_errno=True).sandbox_check
        # Variadic: the fixed arguments are declared, the path rides in the vararg slot.
        fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
        fn.restype = ctypes.c_int
        _sandbox_check = fn
    if path is None:
        return _sandbox_check(pid, operation, 0)
    return _sandbox_check(pid, operation, 1, ctypes.c_char_p(path))  # SANDBOX_FILTER_PATH = 1


# What a confined run is denied that this server is allowed: creating files in the
# owner's home or in /tmp, and unfiltered outbound or bound network (a run's policy
# allows only named endpoints). Probing the server too keeps this true when the
# server is itself under some other sandbox.
def _probes() -> list[tuple[bytes, bytes | None]]:
    home = os.path.join(os.path.expanduser("~"), ".haskap-peer-probe")
    return [(b"file-write-create", os.fsencode(home)),
            (b"file-write-create", b"/private/tmp/.haskap-peer-probe"),
            (b"network-outbound", None), (b"network-bind", None)]


# Returns: Whether the kernel says pid (which exists) is under a Seatbelt policy
#   that denies something this server may do (_probes); True also when the check
#   itself fails (not shown unconfined). A pid that does not exist is False.
def mac_confined(pid: int) -> bool:
    if _mac_parent(pid) <= 0 and pid != 1:
        return False
    try:
        me = os.getpid()
        return any(_check(me, op, path) == 0 and _check(pid, op, path) != 0
                   for op, path in _probes())
    except (OSError, AttributeError, ctypes.ArgumentError):
        return True


# Locates pid on macOS: the outermost ancestor of pid (pid itself included) that
# is still confined. Returns: SAME for an unconfined process; else
#   Caller("seatbelt:<that pid>", True).
def mac_namespace_of(pid: int) -> Caller:
    if not mac_confined(pid):
        return SAME
    outer, cur = pid, pid
    for _ in range(MAX_DEPTH):
        parent = _mac_parent(cur)
        if parent <= 1 or not mac_confined(parent):
            break
        outer, cur = parent, parent
    return Caller(f"seatbelt:{outer}", True)


# Returns: The pid at the other end of a Unix-domain connection (LOCAL_PEERPID), or 0.
def unix_peer_pid(conn: socket.socket) -> int:
    if sys.platform != "darwin":
        return 0
    try:
        raw = conn.getsockopt(_SOL_LOCAL, _LOCAL_PEERPID, 4)
        return struct.unpack("=i", raw)[0]
    except (OSError, struct.error):
        return 0


# Identifies who connected from peer (the client address of an accepted
# connection) to server (this end's address), within budget seconds.
# Returns: The Caller; SAME when it is in this server's pid namespace, or, on macOS,
#   cannot be established.
def caller(peer: tuple, server: tuple, *, budget: float = BUDGET_SECONDS) -> Caller:
    deadline = time.monotonic() + budget
    if sys.platform == "darwin":
        try:
            pid = mac_holder(peer, server, deadline=deadline)
        except (TypeError, ValueError, IndexError, OSError, ctypes.ArgumentError):
            return SAME
        return mac_namespace_of(pid) if pid else SAME
    try:
        found, whole = native.part("peers").caller((peer[0], int(peer[1])), (server[0], int(server[1])), budget)
    except (TypeError, ValueError, IndexError, OverflowError):
        return SAME
    return Caller(*(found or ("", False)), hurried=not whole)


# Returns: Whether the other end closed the TCP connection ``conn``, as macOS tells it (the state that TCP_CONNECTION_INFO
#   begins with: 4 while it stands); False where it does not.
def _mac_closed(conn: socket.socket) -> bool:
    try:
        return conn.getsockopt(socket.IPPROTO_TCP, 0x106, 256)[0] > 4
    except (OSError, IndexError):
        return False


# Returns: caller() for an accepted connection's peer and local addresses; when they
#   cannot be read, since the other end closed it at once, GONE (Linux and macOS) or SAME.
def of_connection(conn: socket.socket) -> Caller:
    if sys.platform == "darwin" and conn.family == socket.AF_UNIX:
        pid = unix_peer_pid(conn)
        return mac_namespace_of(pid) if pid else SAME
    try:
        who = caller(conn.getpeername(), conn.getsockname())
        return GONE if sys.platform == "darwin" and who == SAME and _mac_closed(conn) else who
    except AttributeError:
        return SAME
    except OSError:
        return GONE if sys.platform in ("linux", "darwin") else SAME
