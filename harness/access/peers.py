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
# Anything that cannot be established (another user's process, a process that
# ended, a lookup past its time budget) gives SAME: the caller is treated as
# one in this server's pid namespace.
#
# macOS has no pid namespaces; a run is confined by Seatbelt instead
# (harness.runtime.macos_seatbelt), so the same question is answered from the
# kernel's own tables there: libproc lists every socket of every process this user
# can read (proc_pidfdinfo, PROC_PIDFDSOCKETINFO) and finds the one whose ports are
# the caller's end of the connection (a Unix-domain caller is named by the kernel
# itself, LOCAL_PEERPID); sandbox_check (libsandbox) asks the kernel whether that
# process, or the outermost ancestor of it, is under a Seatbelt policy that denies
# writes to this user's home, which no browser, gateway or other unconfined process
# of the owner is. Such a process is Caller("seatbelt:<pid>", True), the pid being
# the outermost confined ancestor (the run's own sandbox), so one run's failed
# sign-ins fill that run's bucket only and its forwarding headers are not believed.
# A process found but not shown unconfined (a failed check) counts as confined.
# Elsewhere (Windows) every caller is SAME.

from __future__ import annotations

import ctypes
import ctypes.util
import os
import socket
import struct
import sys
import time
from dataclasses import dataclass

# The most one lookup may take: the sign-in steps and gateway requests pay it,
# once per connection.
BUDGET_SECONDS = 0.5
# The longest chain of parents walked from the caller to this namespace.
MAX_DEPTH = 64


# Where a caller is, as far as the kernel shows it. The default (SAME) is a
# caller in this server's pid namespace or one that could not be established.
@dataclass(frozen=True)
class Caller:
    # "" for a caller in this server's pid namespace (or not established),
    # else "pidns:<inode>" of the outermost namespace it is in below this one.
    namespace: str = ""
    # That namespace was made by bubblewrap (a Haskap sandbox, or any other
    # bubblewrap sandbox), or it could not be shown that it was not.
    sandboxed: bool = False


SAME = Caller()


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


# Returns: An IPv4 address as /proc/net/tcp prints it (8 hex digits, host
#   byte order).
def _hex4(ip: str) -> str:
    return f"{struct.unpack('=I', socket.inet_aton(ip))[0]:08X}"


# Returns: A packed IPv6 address as /proc/net/tcp6 prints it (32 hex digits).
def _hex6(packed: bytes) -> str:
    return "".join(f"{struct.unpack('=I', packed[i:i + 4])[0]:08X}" for i in range(0, 16, 4))


# Returns: ip:port as /proc/net/tcp and tcp6 print it (an IPv4 address also in
#   its IPv6-mapped form); empty when ip is not an address.
def _forms(ip: str, port: int) -> set[str]:
    p = f"{port:04X}"
    try:
        return {f"{_hex4(ip)}:{p}", f"{_hex6(b'\0' * 10 + b'\xff\xff' + socket.inet_aton(ip))}:{p}"}
    except OSError:
        pass
    try:
        return {f"{_hex6(socket.inet_pton(socket.AF_INET6, ip.split('%')[0]))}:{p}"}
    except OSError:
        return set()


# Returns: The inode of the socket whose local end is peer and remote end is
#   server, from /proc/net/tcp and tcp6; 0 when none is found.
def socket_inode(peer: tuple, server: tuple) -> int:
    local, remote = _forms(peer[0], int(peer[1])), _forms(server[0], int(server[1]))
    if not local or not remote:
        return 0
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(table, encoding="ascii", errors="replace") as fh:
                next(fh, None)
                for line in fh:
                    f = line.split()
                    if len(f) > 9 and f[1] in local and f[2] in remote:
                        return int(f[9])
        except (OSError, ValueError):
            continue
    return 0


# Returns: A pid of a process (this one first, then every other one this user
#   can read) holding socket:[inode]; 0 when none is found before deadline
#   (time.monotonic()).
def holder(inode: int, *, deadline: float) -> int:
    target = f"socket:[{inode}]"
    me = os.getpid()
    pids = [me] + [int(n) for n in _listdir("/proc") if n.isdigit() and int(n) != me]
    for pid in pids:
        if time.monotonic() > deadline:
            return 0
        fd_dir = f"/proc/{pid}/fd"
        for fd in _listdir(fd_dir):
            try:
                if os.readlink(f"{fd_dir}/{fd}") == target:
                    return pid
            except OSError:
                continue
    return 0


# Returns: The directory's entries, or [] when it cannot be listed.
def _listdir(path: str) -> list[str]:
    try:
        return os.listdir(path)
    except OSError:
        return []


# Returns: The pid:[inode] link of pid's pid namespace, or "".
def _ns(pid: int | str) -> str:
    try:
        return os.readlink(f"/proc/{pid}/ns/pid")
    except OSError:
        return ""


# Returns: pid's parent pid from /proc/<pid>/status, or 0 when unreadable.
def _parent(pid: int) -> int:
    try:
        with open(f"/proc/{pid}/status", encoding="ascii", errors="replace") as fh:
            for line in fh:
                if line.startswith("PPid:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return 0


# Returns: pid's command name from /proc, or "".
def _comm(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/comm", encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return ""


# Returns: The inode number inside a "pid:[inode]" link (the text unchanged
#   without brackets).
def _inode(ns: str) -> str:
    return ns.rsplit("[", 1)[-1].rstrip("]") if "[" in ns else ns


# Locates pid relative to the pid namespace mine by walking its parents (at
# most MAX_DEPTH).
# Returns: SAME when it is in mine (or its namespace is unreadable); else
#   Caller("pidns:<inode>" of the outermost namespace below mine, sandboxed
#   True when the process in mine that made it, the parent of its first
#   process, is named bwrap). When the walk does not reach mine, sandboxed is
#   True.
def namespace_of(pid: int, mine: str) -> Caller:
    ns = _ns(pid)
    if not ns or ns == mine:
        return SAME
    below, cur = ns, pid
    for _ in range(MAX_DEPTH):
        parent = _parent(cur)
        if parent <= 0:
            break
        parent_ns = _ns(parent)
        if not parent_ns:
            break
        if parent_ns == mine:
            # ``cur`` started the outermost namespace below this one; its
            # parent, here, is what made it.
            return Caller(f"pidns:{_inode(below)}", _comm(parent) == "bwrap")
        below, cur = parent_ns, parent
    # Not traced back to this namespace: still not this one, and not shown
    # not to be a sandbox.
    return Caller(f"pidns:{_inode(below)}", True)


# Identifies who connected from peer (the client address of an accepted
# connection) to server (this end's address), within budget seconds.
# Returns: The Caller; SAME when it is in this server's pid namespace or cannot
#   be established.
def caller(peer: tuple, server: tuple, *, budget: float = BUDGET_SECONDS) -> Caller:
    deadline = time.monotonic() + budget
    if sys.platform == "darwin":
        try:
            pid = mac_holder(peer, server, deadline=deadline)
        except (TypeError, ValueError, IndexError, OSError, ctypes.ArgumentError):
            return SAME
        return mac_namespace_of(pid) if pid else SAME
    mine = _ns("self")
    if not mine:
        return SAME
    try:
        inode = socket_inode(peer, server)
    except (TypeError, ValueError, IndexError):
        return SAME
    if not inode:
        return SAME
    pid = holder(inode, deadline=deadline)
    return namespace_of(pid, mine) if pid else SAME


# Returns: caller() for an accepted connection's peer and local addresses, or
#   SAME when they cannot be read.
def of_connection(conn: socket.socket) -> Caller:
    if sys.platform == "darwin" and conn.family == socket.AF_UNIX:
        pid = unix_peer_pid(conn)
        return mac_namespace_of(pid) if pid else SAME
    try:
        return caller(conn.getpeername(), conn.getsockname())
    except (OSError, AttributeError):
        return SAME
