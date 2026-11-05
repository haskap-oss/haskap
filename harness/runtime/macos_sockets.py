# harness/runtime/macos_sockets.py
# Purpose: macOS TCP socket tables from libproc (the /proc/net/tcp and /proc/<pid>/fd answers Linux code reads).
# Used by: harness.subscription.kimi_server (``listening_ports``, ``_owned_by`` on macOS).
#
# Linux finds which process holds a loopback socket by matching /proc/net/tcp's
# inode against /proc/<pid>/fd. macOS has neither; libproc lists each process's
# descriptors (proc_pidinfo PROC_PIDLISTFDS) and describes each socket
# (proc_pidfdinfo PROC_PIDFDSOCKETINFO), as harness.access.peers does for the UI's
# callers. Only processes this user may inspect are seen; anything unreadable is
# skipped, so a lookup can only fail to find a holder, never name a wrong one.
#
# Offsets into struct socket_fdinfo (sys/proc_info.h, 64-bit), measured on macOS 27
# against real IPv4 and IPv6 listening, accepted and client sockets: soi_kind at 256,
# then in_sockinfo at 264: insi_fport, insi_lport (network order) at 264 and 268,
# insi_vflag at 288 (1 IPv4, 2 IPv6), insi_faddr at 296, insi_laddr at 312 (an IPv4
# address in its last 4 bytes), and tcp_sockinfo's tcpsi_state at 344 (1 LISTEN).

from __future__ import annotations

import ipaddress
import socket
import struct
import sys
import time

_SOCKET_FDINFO = 792
_SI_KIND, _SI_FPORT, _SI_LPORT, _SI_VFLAG = 256, 264, 268, 288
_SI_FADDR, _SI_LADDR, _TCP_STATE = 296, 312, 344
_SOCKINFO_TCP = 2
_INI_IPV4, _INI_IPV6 = 1, 2
TCPS_LISTEN = 1


def _addr(raw: bytes, at: int, vflag: int):
    if vflag & _INI_IPV4:
        return ipaddress.IPv4Address(raw[at + 12:at + 16])
    v6 = ipaddress.IPv6Address(raw[at:at + 16])
    return v6.ipv4_mapped or v6


# Returns: [{"local": (ip, port), "remote": (ip, port), "state": int}] for pid's TCP
#   sockets; [] off macOS or for a process that ended or cannot be inspected.
def tcp_sockets(pid: int) -> list[dict]:
    if sys.platform != "darwin":
        return []
    import ctypes

    from harness.access import peers

    lib = peers._proc()
    out = []
    for fd in peers._mac_fds(int(pid)):
        buf = ctypes.create_string_buffer(_SOCKET_FDINFO + 64)
        if lib.proc_pidfdinfo(int(pid), fd, 3, buf, len(buf)) < _SOCKET_FDINFO:
            continue
        raw = buf.raw
        if struct.unpack_from("=i", raw, _SI_KIND)[0] != _SOCKINFO_TCP:
            continue
        vflag = raw[_SI_VFLAG]
        if not vflag & (_INI_IPV4 | _INI_IPV6):
            continue
        fport, lport = struct.unpack_from("=ii", raw, _SI_FPORT)
        out.append({"local": (_addr(raw, _SI_LADDR, vflag), socket.ntohs(lport & 0xFFFF)),
                    "remote": (_addr(raw, _SI_FADDR, vflag), socket.ntohs(fport & 0xFFFF)),
                    "state": struct.unpack_from("=i", raw, _TCP_STATE)[0]})
    return out


# Returns: the loopback ports a process of ``pids`` listens on, sorted.
def listening_ports(pids) -> list[int]:
    ports = {s["local"][1] for pid in pids for s in tcp_sockets(pid)
             if s["state"] == TCPS_LISTEN and s["local"][0].is_loopback}
    return sorted(ports)


# Returns: the pid among ``pids`` holding the server side of a loopback connection
#   (local port ``server_port``, remote port ``client_port``, both loopback), or 0.
def holder(server_port: int, client_port: int, pids) -> int:
    for pid in pids:
        for s in tcp_sockets(pid):
            if s["state"] != TCPS_LISTEN and s["local"][1] == server_port \
                    and s["remote"][1] == client_port and s["local"][0].is_loopback \
                    and s["remote"][0].is_loopback:
                return int(pid)
    return 0


# Returns: "" when the server side of our loopback connection ``sock`` is held by a
#   process of ``pids()`` (read again on each try), waiting up to ``wait`` seconds for
#   it to be accepted; else "other" (another process this user can see holds it) or
#   "not_found" (no holder found).
def owner_problem(sock, pids, *, wait: float = 2.0) -> str:
    from harness.runtime import macos_process

    port, mine = sock.getpeername()[1], sock.getsockname()[1]
    deadline = time.monotonic() + wait
    while True:
        if holder(port, mine, pids()):
            return ""
        if time.monotonic() >= deadline:
            break
        time.sleep(0.01)
    # Not ours: was it anyone this user can see?
    return "other" if holder(port, mine, macos_process.pids()) else "not_found"
