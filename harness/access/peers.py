# harness/access/peers.py
# Purpose: Identifies the process on the other end of a loopback connection to the UI.
# Used by: harness.ui.server.
#
# The UI server listens on 127.0.0.1, so every caller on this computer has the
# same address: the owner's browser, the HTTPS gateway, and every sandboxed run
# (harness.runtime.sandbox gives a run its own pid namespace but this
# computer's network). The sign-in rate limit is per caller, so without this a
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
# one in this server's pid namespace. Linux only; elsewhere every caller is
# SAME.

from __future__ import annotations

import os
import socket
import struct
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
    try:
        return caller(conn.getpeername(), conn.getsockname())
    except (OSError, AttributeError):
        return SAME
