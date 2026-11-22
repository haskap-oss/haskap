# harness/runtime/confine_net.py
# Purpose: Seccomp supervisor that checks every connect, bind and listen of a confined process tree.
# Used by: loaded by file path by harness.runtime.confine (_net_module; not imported by name);
#   tests/security/test_terminal_net.py and test_terminal_net_boundaries.py import it directly.
# Every process confine.py starts runs under this supervisor, in one of these modes:
# registry-only (--registries: the allow-listing proxy, harness.runtime.terminal_net),
# no network (--no-network), open (--open), app-scoped (--app) and loopback-only
# (--loopback: a model server Haskap runs, which reaches only what its own tree listens on). The run sandbox shares the host's network
# and Landlock tells TCP ports apart, never addresses, so the address of every connection
# is checked here, outside the confined tree. confine.py applies Landlock to this process
# before it calls run, so the supervisor acts inside the terminal's own Landlock domain.
# The seccomp filter (_program), installed in the child before exec and inherited by
# every descendant:
# - refuses (EACCES) every syscall of a non-native ABI (x32, i386 compat) and io_uring;
# - refuses sendto, sendmsg and sendmmsg with MSG_FASTOPEN (a connect without connect);
# - registry-only and no network: allows only Unix stream and seqpacket sockets,
#   routing netlink sockets and TCP stream sockets; open: also UDP and ICMP datagram,
#   any Unix and any netlink socket; raw, SCTP and other families never;
# - hands every connect, bind and listen to this supervisor (user notification).
# The supervisor copies the socket (pidfd_getfd) and the address (/proc/PID/mem),
# decides, and makes the call itself on its copy. It never answers "continue", so the
# kernel never acts on a descriptor or memory the terminal can still change.
# connect (Policy.inet, Policy.unix):
# - cloud metadata addresses (_METADATA) are refused in every mode;
# - no network: every internet address is refused;
# - registry-only: the proxy's exact address and port, the configured loopback indexes,
#   and a loopback address where every listening socket that could take the connection
#   is held by this tree (0.0.0.0 and :: count as loopback); nothing else;
# - loopback-only: only a loopback address where every listening socket that could take
#   the connection is held by this tree (no proxy, no index, no other address);
# - open: every non-loopback address, any non-stream (UDP) connect, loopback port 53,
#   and the configured loopback indexes; other loopback ports as registry-only;
# - Unix paths only to a socket file beneath a writable place (and the systemd-resolved
#   folder when open), connected by the descriptor that was checked; abstract Unix
#   sockets only when Landlock scoping (ABI 6) confines them to the domain.
# bind and listen (Policy.bind, Policy.listening): loopback only in every mode; the
# unspecified address (or a listen without bind) is bound to loopback instead; a LAN or
# public address is refused. A datagram socket may bind port 0 on any address. A Unix
# bind is left to Landlock.
# Not covered: datagrams sent with sendto on an unconnected UDP or Unix datagram socket
# (open mode only), and processes outside the confined tree. A refused connect is
# reported once per address (at most 20) on the process's error output (Policy.tell).
# Fail closed: any error while deciding refuses the call (EACCES); a filter that cannot
# be installed means the command never runs (exit 126); the direct child is killed when
# the supervisor dies (PR_SET_PDEATHSIG), and once the listener is closed the kernel
# fails every notified call of the remaining descendants (ENOSYS). Standard library
# only: confine.py loads it by file path, so nothing importable from the environment runs.

from __future__ import annotations

import contextlib
import ctypes
import errno
import fcntl
import ipaddress
import os
import select
import signal
import socket
import stat
import struct
import termios
import threading

# Per architecture: the audit id and the numbers of seccomp, socket, connect,
# sendto, sendmsg, sendmmsg, io_uring_setup, socketpair, bind and listen.
_ARCH = {"x86_64": (0xC000003E, 317, 41, 42, 44, 46, 307, 425, 53, 49, 50),
         "aarch64": (0xC00000B7, 277, 198, 203, 206, 211, 269, 425, 199, 200, 201)}
_SYS_PIDFD_OPEN, _SYS_PIDFD_GETFD = 434, 438
_SECCOMP_SET_MODE_FILTER, _FLAG_NEW_LISTENER = 1, 1 << 3
_RET_ALLOW, _RET_NOTIFY, _RET_EACCES = 0x7FFF0000, 0x7FC00000, 0x00050000 | errno.EACCES
_NOTIF_RECV, _NOTIF_SEND, _NOTIF_ID_VALID = 0xC0502100, 0xC0182101, 0x40082102
_MSG_FASTOPEN = 0x20000000
_PR_SET_DUMPABLE, _PR_SET_CHILD_SUBREAPER, _PR_SET_PDEATHSIG = 4, 36, 1
_SO_DOMAIN, _SO_TYPE = 39, 3
_DNS_PORT = 53
# The system resolver's sockets (systemd-resolved), which an open terminal's
# name lookups use.
_RESOLVER = ("/run/systemd/resolve",)
_IPPROTO_ICMP, _IPPROTO_TCP, _IPPROTO_UDP, _IPPROTO_ICMPV6 = 1, 6, 17, 58
_IPPROTO_IPV6, _IPV6_V6ONLY = 41, 26
_NETLINK_ROUTE = 0
_TCP_LISTEN = "0A"
# Cloud instance metadata services (AWS, GCP, Azure, OpenStack; AWS's IPv6
# and ECS task ones; Alibaba's): refused in every mode, the open one too. These four
# exact addresses only.
_METADATA = frozenset(ipaddress.ip_address(a) for a in (
    "169.254.169.254", "169.254.170.2", "fd00:ec2::254", "100.100.100.200"))
# How many refused addresses a process is told about (``Policy.tell``).
_TOLD = 20

_libc = ctypes.CDLL(None, use_errno=True)


# Raised by install when the seccomp filter cannot be installed on this machine
# (unknown architecture, or the kernel refused the filter).
class Unavailable(RuntimeError):
    pass


# struct sock_fprog: the filter program's length and its instructions' address.
class _Fprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]


# Assembles the seccomp BPF program from labelled forward jumps.
# Inputs: arch is an _ARCH tuple; open_ selects the open mode's socket rules.
# Returns: The instructions as (code, jt, jf, k) tuples, jumps resolved to offsets.
# Rules: a non-native audit arch, an x32 number and io_uring_setup return EACCES;
# connect, bind and listen notify the supervisor; sendto, sendmmsg and sendmsg with
# MSG_FASTOPEN return EACCES; socket and socketpair are filtered by family, type and
# protocol (see the module comment); every other syscall is allowed.
def _program(arch, open_: bool = False, local_open: bool = False) -> list[tuple[int, int, int, int]]:
    audit, _seccomp, sock, conn, sendto, sendmsg, sendmmsg, uring, pair, bind, listen = arch
    ld, jeq, jge, jset, ret, and_ = 0x20, 0x15, 0x35, 0x45, 0x06, 0x54
    code: list = []
    labels: dict[str, int] = {}

    # Marks the next instruction's index as the target of label name.
    def at(name):
        labels[name] = len(code)

    # Appends one instruction; jt and jf are label names ("" means the next instruction).
    def op(c, k, jt="", jf=""):
        code.append((c, jt, jf, k))

    op(ld, 4)                                  # the architecture
    op(jeq, audit, "native", "deny")
    at("native")
    op(ld, 0)                                  # the system call's number
    op(jge, 0x40000000, "deny", "")            # x32's numbers
    op(jeq, uring, "deny", "")
    op(jeq, conn, "notify", "")
    op(jeq, bind, "notify", "")                # where it may listen: loopback
    op(jeq, listen, "notify", "")              # (an unbound socket's listen binds)
    if open_:
        op(jeq, sock, "osocket", "")
        op(jeq, pair, "allow", "")
    op(jeq, sock, "socket", "")
    op(jeq, pair, "pair", "")
    op(jeq, sendto, "flags3", "")
    op(jeq, sendmmsg, "flags3", "")
    op(jeq, sendmsg, "flags2", "allow")
    at("flags3")
    op(ld, 16 + 8 * 3)
    op(jset, _MSG_FASTOPEN, "deny", "allow")
    at("flags2")
    op(ld, 16 + 8 * 2)
    op(jset, _MSG_FASTOPEN, "deny", "allow")
    at("pair")
    op(ld, 16)                                 # the family
    op(jeq, socket.AF_UNIX, "local", "deny")
    at("socket")
    op(ld, 16)                                 # the family
    op(jeq, socket.AF_UNIX, "local", "")
    op(jeq, socket.AF_NETLINK, "netlink", "")
    op(jeq, socket.AF_INET, "inet", "")
    op(jeq, socket.AF_INET6, "inet", "deny")
    at("local")
    # Public mode preserves local Unix datagrams without opening internet datagrams.
    if local_open:
        op(jeq, socket.AF_UNIX, "allow")
    # Otherwise only Unix stream and seqpacket sockets, whose connect is checked.
    op(ld, 16 + 8)                             # the type, without its flags
    op(and_, 0xF)
    op(jeq, socket.SOCK_STREAM, "allow", "")
    op(jeq, socket.SOCK_SEQPACKET, "allow", "deny")
    at("netlink")
    op(ld, 16 + 8 * 2)                         # routing (interfaces) only
    op(jeq, _NETLINK_ROUTE, "allow", "deny")
    at("inet")
    op(ld, 16 + 8)                             # the type, without its flags
    op(and_, 0xF)
    op(jeq, socket.SOCK_STREAM, "proto", "deny")
    at("proto")
    op(ld, 16 + 8 * 2)                         # the protocol: TCP only
    op(jeq, 0, "allow", "")
    op(jeq, _IPPROTO_TCP, "allow", "deny")
    at("osocket")                              # open: by family
    op(ld, 16)
    op(jeq, socket.AF_UNIX, "allow", "")
    op(jeq, socket.AF_NETLINK, "allow", "")
    op(jeq, socket.AF_INET, "oinet", "")
    op(jeq, socket.AF_INET6, "oinet", "deny")
    at("oinet")
    op(ld, 16 + 8)                             # TCP, or UDP (and ICMP datagrams)
    op(and_, 0xF)
    op(jeq, socket.SOCK_STREAM, "oproto", "")
    op(jeq, socket.SOCK_DGRAM, "dproto", "deny")
    at("oproto")                               # (jumps go forward only)
    op(ld, 16 + 8 * 2)
    op(jeq, 0, "allow", "")
    op(jeq, _IPPROTO_TCP, "allow", "deny")
    at("dproto")
    op(ld, 16 + 8 * 2)
    op(jeq, 0, "allow", "")
    op(jeq, _IPPROTO_UDP, "allow", "")
    op(jeq, _IPPROTO_ICMP, "allow", "")
    op(jeq, _IPPROTO_ICMPV6, "allow", "deny")
    at("notify")
    op(ret, _RET_NOTIFY)
    at("allow")
    op(ret, _RET_ALLOW)
    at("deny")
    op(ret, _RET_EACCES)

    out = []
    for i, (c, jt, jf, k) in enumerate(code):
        out.append((c, labels[jt] - i - 1 if jt else 0, labels[jf] - i - 1 if jf else 0, k))
    return out


# Installs the filter on this process and its future children.
# Inputs: open_ selects the open mode's socket rules. The process must already have
#   no_new_privs set (confine.restrict does), or the kernel refuses the filter.
# Returns: The seccomp user-notification listener descriptor.
# Errors: Raises Unavailable for an architecture not in _ARCH or when the seccomp call
#   fails.
# Side effects: Irreversibly filters this process's syscalls.
def install(open_: bool = False, local_open: bool = False) -> int:
    arch = _ARCH.get(os.uname().machine)
    if arch is None:
        raise Unavailable(f"no registry-only filter for {os.uname().machine}")
    prog = _program(arch, open_, local_open)
    raw = b"".join(struct.pack("=HBBI", *ins) for ins in prog)
    buf = ctypes.create_string_buffer(raw, len(raw))
    fprog = _Fprog(len(prog), ctypes.cast(buf, ctypes.c_void_p))
    fd = _libc.syscall(ctypes.c_long(arch[1]), _SECCOMP_SET_MODE_FILTER,
                       _FLAG_NEW_LISTENER, ctypes.byref(fprog))
    if fd < 0:
        raise Unavailable(f"seccomp listener: {os.strerror(ctypes.get_errno())}")
    return fd


UNSPEC = "unspec"


# Reads where a copied internet socket address connects to.
# Returns: (ip, port), with an IPv4-mapped IPv6 address as its IPv4 address and the
#   unspecified address as the loopback one connect makes of it; UNSPEC for AF_UNSPEC
#   (a disconnect); None when the address is too short or of another family.
def endpoint(addr: bytes):
    if len(addr) < 2:
        return None
    family = struct.unpack_from("=H", addr)[0]
    if family == socket.AF_UNSPEC:
        return UNSPEC
    if family == socket.AF_INET and len(addr) >= 8:
        ip = ipaddress.IPv4Address(addr[4:8])
    elif family == socket.AF_INET6 and len(addr) >= 24:
        ip = ipaddress.IPv6Address(addr[8:24])
        ip = ip.ipv4_mapped or ip
    else:
        return None
    if ip.is_unspecified:
        ip = ipaddress.ip_address("127.0.0.1" if ip.version == 4 else "::1")
    return ip, struct.unpack_from("!H", addr, 2)[0]


# Whether ip is one of the cloud metadata addresses.
def _metadata(ip) -> bool:
    return ip in _METADATA


# Returns: The inodes of the TCP sockets listening where a connection to ip:port could
#   land: that address or a wildcard, and for IPv4 also the tcp6 wildcard and the
#   IPv4-mapped form. Read from sock_diag, or /proc/net when that fails.
def _listening(ip, port: int) -> set[int]:
    if ip.version == 4:
        wanted = {("tcp", ip), ("tcp", ipaddress.IPv4Address(0)),
                  ("tcp6", ipaddress.IPv6Address(0)),
                  ("tcp6", ipaddress.IPv6Address(b"\0" * 10 + b"\xff\xff" + ip.packed))}
    else:
        wanted = {("tcp6", ip), ("tcp6", ipaddress.IPv6Address(0))}
    listeners = _diag_listeners(port)
    if listeners is None:
        listeners = _proc_listeners(port)
    return {inode for table, addr, inode in listeners if (table, addr) in wanted}


_SOCK_DIAG, _SOCK_DIAG_BY_FAMILY, _NLM_DUMP_REQUEST, _NLMSG_ERROR, _NLMSG_DONE = 4, 20, 0x301, 2, 3


# Lists the TCP sockets listening on port from the kernel's socket diagnostics
# (NETLINK_SOCK_DIAG, listeners only: a busy host has thousands of other sockets).
# Returns: (table "tcp" or "tcp6", address, inode) tuples; None on any error or a
#   netlink error reply, so the caller falls back to /proc.
# Side effects: Opens a netlink socket in this (the supervisor's) process.
def _diag_listeners(port: int) -> list | None:
    out = []
    try:
        with socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM, _SOCK_DIAG) as nl:
            for family, table in ((socket.AF_INET, "tcp"), (socket.AF_INET6, "tcp6")):
                req = struct.pack("=BBBBI", family, _IPPROTO_TCP, 0, 0, 1 << 10) + b"\0" * 48
                nl.sendto(struct.pack("=IHHII", 16 + len(req), _SOCK_DIAG_BY_FAMILY,
                                      _NLM_DUMP_REQUEST, family, 0) + req, (0, 0))
                done = False
                while not done:
                    data, off = nl.recv(65536), 0
                    while off + 16 <= len(data):
                        length, kind = struct.unpack_from("=IH", data, off)
                        if kind == _NLMSG_ERROR or length < 16:
                            return None
                        if kind == _NLMSG_DONE:
                            done = True
                            break
                        body = off + 16
                        if (data[body + 1] == int(_TCP_LISTEN, 16)
                                and struct.unpack_from("!H", data, body + 4)[0] == port):
                            raw = data[body + 8:body + 8 + (4 if family == socket.AF_INET else 16)]
                            out.append((table, ipaddress.ip_address(raw),
                                        struct.unpack_from("=I", data, body + 68)[0]))
                        off += (length + 3) & ~3
    except (OSError, struct.error, ValueError, IndexError):
        return None
    return out


# Lists the TCP sockets listening on port from /proc/net/tcp and tcp6.
# Returns: The same tuples as _diag_listeners. A table that cannot be read is skipped,
#   so the result can be empty (the caller then refuses with ECONNREFUSED).
def _proc_listeners(port: int) -> list:
    out = []
    mark = f":{port:04X} "
    for table in ("tcp", "tcp6"):
        try:
            with open(f"/proc/net/{table}", encoding="ascii") as fh:
                lines = fh.readlines()[1:]
        except OSError:
            continue
        for line in lines:
            if mark not in line:
                continue
            f = line.split()
            if len(f) < 10 or f[3] != _TCP_LISTEN:
                continue
            host, _, hport = f[1].partition(":")
            if int(hport, 16) != port:
                continue
            raw = b"".join(struct.pack("=I", int(host[i:i + 8], 16))
                           for i in range(0, len(host), 8))
            out.append((table, ipaddress.ip_address(raw), int(f[9])))
    return out


# Returns: The PIDs of this supervisor's descendants. As the tree's subreaper, these are
#   every process of the terminal, orphans included. Read from each thread's
#   /proc/PID/task/TID/children, or, where the kernel has no such file, from every
#   process's parent in /proc/PID/stat.
def _descendants() -> list[int]:
    if not os.path.exists(f"/proc/self/task/{threading.get_native_id()}/children"):
        parents: dict[int, list[int]] = {}
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            try:
                with open(f"/proc/{name}/stat", "rb") as fh:
                    ppid = int(fh.read().rpartition(b")")[2].split()[1])
            except (OSError, ValueError, IndexError):
                continue
            parents.setdefault(ppid, []).append(int(name))
        kids_of = parents.get
    else:
        # Returns: The children of every thread of pid, or default when pid's task
        #   list cannot be read.
        def kids_of(pid, default):
            out = []
            try:
                tasks = os.listdir(f"/proc/{pid}/task")
            except OSError:
                return default
            for tid in tasks:
                try:
                    with open(f"/proc/{pid}/task/{tid}/children", encoding="ascii") as fh:
                        out += [int(k) for k in fh.read().split()]
                except (OSError, ValueError):
                    continue
            return out
    found: list[int] = []
    todo = list(kids_of(os.getpid(), []))
    while todo:
        pid = todo.pop()
        found.append(pid)
        todo += kids_of(pid, [])
    return found


# Sockets of the terminal's processes, by inode: where one was last seen (its
# process and descriptor), so a connection to the same listener again is
# checked by one look rather than a walk of the whole tree.
_SEEN: dict[int, tuple[int, str]] = {}


# Whether the process and descriptor where socket inode was last seen (_SEEN) still
# hold it. It does not re-check that the process is still in the tree.
def _still_held(inode: int) -> bool:
    where = _SEEN.get(inode)
    if where is None:
        return False
    try:
        return os.readlink(f"/proc/{where[0]}/fd/{where[1]}") == f"socket:[{inode}]"
    except OSError:
        return False


# Whether processes of this terminal's tree hold every socket in inodes.
# Side effects: Unless every inode is still held where last seen, walks every
#   descendant's /proc/PID/fd and replaces _SEEN with what it found.
def _tree_holds(inodes: set[int]) -> bool:
    if all(_still_held(i) for i in inodes):
        return True
    held: dict[int, tuple[int, str]] = {}
    for pid in _descendants():
        try:
            fds = os.listdir(f"/proc/{pid}/fd")
        except OSError:
            continue
        for fd in fds:
            try:
                link = os.readlink(f"/proc/{pid}/fd/{fd}")
            except OSError:
                continue
            if link.startswith("socket:["):
                held[int(link[8:-1])] = (pid, fd)
    _SEEN.clear()
    _SEEN.update(held)
    return inodes <= held.keys()


# What one confined tree may connect to, bind and listen on (see the module comment).
# State: proxy is the allow-listing proxy's (ip, port), or None for no network (and for
# open); writable is the resolved writable places, trailing slashes stripped; scoped
# says whether Landlock scopes abstract Unix sockets to the domain; open is open mode;
# indexes is the set of configured loopback indexes as (ip, port); _told is the set of
# refused addresses already reported. One instance per run(), shared by the decision
# threads; the cloud metadata addresses are refused in every mode.
class Policy:

    # Stores the policy; writable entries are normalized ("/" stays "/").
    # app, when not None, is the app-scoped allow-list: the exact (ip, port) endpoints of
    # the application Haskap started. In that mode the connect decision is this set and
    # nothing else (no proxy, no indexes, no tree-held loopback, no resolver).
    # loopback is the loopback-only mode: with no proxy, the tree's own loopback listeners
    # (and nothing else) may be reached.
    def __init__(self, proxy, writable: list[str], scoped: bool, open_: bool = False,
                 indexes=(), app=None, loopback: bool = False) -> None:
        self.proxy = proxy
        self.writable = [w.rstrip("/") or "/" for w in writable]
        self.scoped = scoped
        self.open = open_
        self.indexes = set(indexes)
        self.app = None if app is None else set(app)
        self.loopback = bool(loopback)
        self._told: set = set()
        self._tell_lock = threading.Lock()

    # Reports why a connection to target was refused, once per address and for at most
    # _TOLD addresses, on the error output the process shares with its supervisor (a
    # check's output, a terminal's screen). It only reports; nothing is allowed for it.
    # Inputs: target is an endpoint() result (None and UNSPEC are ignored); error is the
    #   errno the connect got.
    # Side effects: Writes one line to fd 2; write errors are ignored.
    def tell(self, target, error: int) -> None:
        if target is None or target == UNSPEC:
            return
        with self._tell_lock:
            if target in self._told or len(self._told) >= _TOLD:
                return
            self._told.add(target)
        ip, port = target
        where = f"[{ip}]:{port}" if ip.version == 6 else f"{ip}:{port}"
        reach = ("the network, but on this computer only what it listens on itself"
                 if self.open else
                 "only the copy of the application Haskap started on this computer"
                 if self.app is not None else
                 "only what it listens on itself on this computer" if self.loopback else
                 "the package registries through Haskap's proxy (HTTPS_PROXY), and on "
                 "this computer only what it listens on itself" if self.proxy is not None
                 else "no network")
        why = ("it is a cloud metadata address" if _metadata(ip)
               else "nothing listens there" if error == errno.ECONNREFUSED
               else "a service on this computer this process did not start" if ip.is_loopback
               else "a private or local network address" if not ip.is_global
               else "an address on the internet")
        with contextlib.suppress(OSError):
            os.write(2, (f"haskap: connection to {where} refused ({why}): this process "
                         f"reaches {reach}. See docs/security.md, \"Network by process\".\n"
                         ).encode())

    # Decides a connect to a copied internet address by a socket of kind.
    # Returns: 0 to allow; else the errno the terminal gets: EACCES for an unreadable
    #   address, a metadata address, any address in no-network mode, a non-loopback
    #   address outside open mode, or a loopback port where some listener is not held by
    #   the tree; ECONNREFUSED for a loopback port where nothing listens (or the
    #   listener tables cannot be read). AF_UNSPEC (a disconnect) is always allowed.
    # Allowed without a listener check: open mode's non-loopback addresses, non-stream
    #   connects, loopback port 53 and the configured indexes; registry-only's exact
    #   proxy address and the configured indexes.
    def inet(self, addr: bytes, kind: int = socket.SOCK_STREAM) -> int:
        target = endpoint(addr)
        if target == UNSPEC:
            return 0
        if target is None:
            return errno.EACCES
        if _metadata(target[0]):
            # A cloud's instance metadata (its credentials): in no mode.
            return errno.EACCES
        if self.app is not None:
            # App-scoped: only the exact endpoints Haskap started the application on.
            # Another loopback port, a LAN address, a public host and the resolver are
            # all refused; nothing is reached by a listener check.
            if kind == socket.SOCK_STREAM and target in self.app:
                return 0
            return errno.EACCES
        if self.open:
            ip, port = target
            # Datagrams are not checked (``sendto`` names an address without
            # ``connect``), so a UDP connect is allowed anywhere; Haskap listens on
            # none. The system resolver on loopback (its TCP side) is not Haskap's.
            if (kind != socket.SOCK_STREAM or not ip.is_loopback or port == _DNS_PORT
                    or target in self.indexes):
                return 0
        elif self.proxy is None:
            if not self.loopback:
                return errno.EACCES
            # Loopback-only: on to the tree-held listener check below, nothing else.
        elif target == self.proxy or target in self.indexes:
            # The proxy, or a package index configured on loopback (reached
            # directly: NO_PROXY names loopback).
            return 0
        ip, port = target
        if not ip.is_loopback:
            return errno.EACCES
        listening = _listening(ip, port)
        if not listening:
            return errno.ECONNREFUSED
        return 0 if _tree_holds(listening) else errno.EACCES

    # Decides a connect to a copied Unix address.
    # Inputs: tid is the asking thread, whose working folder resolves a relative path.
    # Returns: (0, the address to connect to, a descriptor the caller closes afterwards,
    #   or -1) when allowed; else (errno, b"", -1). EINVAL for another family or an
    #   empty path; the open error for a path that cannot be opened; ECONNREFUSED for a
    #   file that is not a socket; EACCES for a socket outside writable (and outside the
    #   systemd-resolved folder in open mode), or an abstract address without scoping.
    # Side effects: Opens the path with O_PATH (symlinks followed); the check uses the
    #   opened file's real path, and the returned address names /proc/self/fd/N, so a
    #   path swapped after the check reaches nothing else. An abstract address is
    #   returned unchanged: connected to in the supervisor's Landlock domain, the
    #   terminal's, which reaches only abstract sockets made in it.
    def unix(self, addr: bytes, tid: int) -> tuple[int, bytes, int]:
        family = struct.unpack_from("=H", addr)[0] if len(addr) >= 2 else -1
        path = addr[2:]
        if family != socket.AF_UNIX or not path:
            return errno.EINVAL, b"", -1
        if path[:1] == b"\0":
            # Abstract: connected to in this supervisor's Landlock domain,
            # the terminal's, which reaches only abstract sockets made in it.
            return (0, addr, -1) if self.scoped else (errno.EACCES, b"", -1)
        name = path.split(b"\0", 1)[0]
        where = name if name.startswith(b"/") else b"/proc/%d/cwd/%s" % (tid, name)
        try:
            held = os.open(where, os.O_PATH | os.O_CLOEXEC)
        except OSError as exc:
            return exc.errno or errno.EACCES, b"", -1
        try:
            if not stat.S_ISSOCK(os.fstat(held).st_mode):
                os.close(held)
                return errno.ECONNREFUSED, b"", -1
            real = os.readlink(f"/proc/self/fd/{held}")
        except OSError:
            os.close(held)
            return errno.EACCES, b"", -1
        places = [*self.writable, *(_RESOLVER if self.open else ())]
        if not any(real == w or real.startswith(w.rstrip("/") + "/") for w in places):
            os.close(held)
            return errno.EACCES, b"", -1
        # The very file checked, by its open descriptor.
        return 0, struct.pack("=H", socket.AF_UNIX) + f"/proc/self/fd/{held}".encode() + b"\0", held

    # Decides an internet socket's bind and gives the address to bind instead.
    # Inputs: domain is the socket's family (AF_INET or AF_INET6); kind its type;
    #   v6only its IPV6_V6ONLY setting.
    # Returns: (0, address) or (errno, b""). A loopback address (IPv4-mapped included) is
    #   bound as asked; a datagram socket's port 0 (a client's) is bound as asked on any
    #   address; the unspecified address is replaced by 127.0.0.1, or for IPv6 by
    #   ::ffff:127.0.0.1 (::1 for a v6-only socket), with the same port. EINVAL for a
    #   short address; EAFNOSUPPORT for a family that does not match the socket (AF_UNSPEC
    #   is accepted with the IPv4 any-address, as bind does); EACCES for any other address
    #   (this computer's LAN or public one).
    def bind(self, addr: bytes, domain: int, kind: int, v6only: bool) -> tuple[int, bytes]:
        family = struct.unpack_from("=H", addr)[0] if len(addr) >= 2 else -1
        if domain == socket.AF_INET:
            if len(addr) < 16:
                return errno.EINVAL, b""
            ip = ipaddress.IPv4Address(addr[4:8])
            # ``bind`` takes AF_UNSPEC with the any-address as AF_INET.
            if family != socket.AF_INET and not (family == socket.AF_UNSPEC
                                                 and ip.is_unspecified):
                return errno.EAFNOSUPPORT, b""
        else:
            if len(addr) < 24:
                return errno.EINVAL, b""
            if family != socket.AF_INET6:
                return errno.EAFNOSUPPORT, b""
            ip = ipaddress.IPv6Address(addr[8:24])
        port = struct.unpack_from("!H", addr, 2)[0]
        mapped = ip.ipv4_mapped if ip.version == 6 else None
        real = mapped or ip
        if real.is_loopback or (kind == socket.SOCK_DGRAM and port == 0):
            return 0, addr
        if not real.is_unspecified:
            return errno.EACCES, b""
        if domain == socket.AF_INET:
            return 0, _sockaddr(ipaddress.IPv4Address("127.0.0.1"), port)
        local = "::1" if v6only and mapped is None else "::ffff:127.0.0.1"
        return 0, _sockaddr(ipaddress.IPv6Address(local), port)

    # Decides a listen on an internet stream socket bound to local.
    # Returns: (0, b"") when it is bound to loopback (IPv4-mapped included); (0, a
    #   loopback address with port 0 to bind first) when it is unbound (port 0), since
    #   listen would bind it to every address; (EACCES, b"") for a short address or any
    #   other bound address.
    def listening(self, local: bytes, domain: int, v6only: bool) -> tuple[int, bytes]:
        if len(local) < (8 if domain == socket.AF_INET else 24):
            return errno.EACCES, b""
        ip = ipaddress.ip_address(local[4:8] if domain == socket.AF_INET else local[8:24])
        if struct.unpack_from("!H", local, 2)[0] == 0:
            if domain == socket.AF_INET:
                return 0, _sockaddr(ipaddress.IPv4Address("127.0.0.1"), 0)
            return 0, _sockaddr(ipaddress.IPv6Address("::1" if v6only else "::ffff:127.0.0.1"), 0)
        real = (ip.ipv4_mapped if ip.version == 6 else None) or ip
        return (0, b"") if real.is_loopback else (errno.EACCES, b"")

# Returns: A sockaddr_in or sockaddr_in6 (flow info and scope id zero) for ip and port.
def _sockaddr(ip, port: int) -> bytes:
    if ip.version == 4:
        return struct.pack("=H", socket.AF_INET) + struct.pack("!H", port) + ip.packed + b"\0" * 8
    return (struct.pack("=H", socket.AF_INET6) + struct.pack("!H", port) + b"\0" * 4
            + ip.packed + b"\0" * 4)


# struct seccomp_notif: one notified syscall (id, asking thread, its number and args).
class _Notif(ctypes.Structure):
    _fields_ = [("id", ctypes.c_uint64), ("pid", ctypes.c_uint32), ("flags", ctypes.c_uint32),
                ("nr", ctypes.c_int32), ("arch", ctypes.c_uint32), ("ip", ctypes.c_uint64),
                ("args", ctypes.c_uint64 * 6)]


# struct seccomp_notif_resp: the answer (return value, negative errno, flags).
class _Resp(ctypes.Structure):
    _fields_ = [("id", ctypes.c_uint64), ("val", ctypes.c_int64), ("error", ctypes.c_int32),
                ("flags", ctypes.c_uint32)]


# Answers notification nid: the syscall returns 0 when error is 0, else fails with error.
# Side effects: ioctl on the listener; its failure (the notification no longer valid)
#   is ignored.
def _answer(listener: int, nid: int, *, error: int = 0) -> None:
    # Never "continue": the kernel would then act on the terminal's own
    # descriptor and memory, which another of its threads can swap after
    # the check (a netlink socket checked, an internet one connected).
    resp = _Resp(nid, 0, -error if error else 0, 0)
    _libc.ioctl(listener, ctypes.c_ulong(_NOTIF_SEND), ctypes.byref(resp))


# This machine's syscall numbers (_ARCH order); zeros on an unknown architecture, where
# install refuses anyway.
_NR = _ARCH.get(os.uname().machine, (0,) * 11)
_CLONE_FS = 0x200


# Returns: fd's integer socket option (level, name), or None when getsockopt fails.
def _sockopt(fd: int, level: int, name: int) -> int | None:
    value = ctypes.c_int(0)
    size = ctypes.c_uint32(ctypes.sizeof(value))
    if _libc.getsockopt(fd, level, name, ctypes.byref(value), ctypes.byref(size)) != 0:
        return None
    return value.value


# Calls fn(fd, addr, len) (libc bind or connect).
# Returns: 0, or the errno it failed with.
def _call(fn, fd: int, addr: bytes) -> int:
    buf = ctypes.create_string_buffer(addr, len(addr))
    return 0 if fn(fd, buf, ctypes.c_uint32(len(addr))) == 0 else ctypes.get_errno()


# Returns: Thread tid's umask from /proc/TID/status, or None when it cannot be read.
def _umask_of(tid: int) -> int | None:
    try:
        with open(f"/proc/{tid}/status", encoding="ascii", errors="replace") as fh:
            return next((int(line.split()[1], 8) for line in fh if line.startswith("Umask:")),
                        None)
    except (OSError, ValueError):
        return None


# Binds the copied Unix socket to addr as the asking thread would have: from its working
# folder and with its umask. No path check is made here: where the socket file may be
# made is decided by Landlock, whose domain the supervisor shares with the terminal.
# Abstract addresses are bound as asked.
# Returns: 0 or an errno: EINVAL for a non-Unix address; EACCES when unshare(CLONE_FS)
#   fails or the umask cannot be read; else the bind's errno.
# Errors: OSError through os.open or os.fchdir of the thread's working folder (_decide
#   answers EACCES).
# Side effects: Gives this thread its own fs context (unshare(CLONE_FS)) and changes its
#   working folder and umask; the thread ends after the call. bind creates the socket file.
def _unix_bind(fd: int, addr: bytes, tid: int) -> int:
    if len(addr) < 2 or struct.unpack_from("=H", addr)[0] != socket.AF_UNIX:
        return errno.EINVAL
    if _libc.unshare(_CLONE_FS) != 0:
        return errno.EACCES
    cwd = os.open(f"/proc/{tid}/cwd", os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fchdir(cwd)
    finally:
        os.close(cwd)
    umask = _umask_of(tid)
    if umask is None:
        return errno.EACCES
    os.umask(umask)
    return _call(_libc.bind, fd, addr)


# Performs listen on the copied socket. An internet stream socket is checked with
# Policy.listening (loopback only; an unbound one is bound to loopback first); any other
# socket (Unix, netlink, internet datagram) listens as asked.
# Returns: 0 or an errno: EACCES when getsockname fails or the address is refused; the
#   errno of the first bind or of listen.
def _listen(fd: int, domain: int, backlog: int, policy: Policy) -> int:
    if domain in (socket.AF_INET, socket.AF_INET6) and _sockopt(
            fd, socket.SOL_SOCKET, _SO_TYPE) == socket.SOCK_STREAM:
        local = ctypes.create_string_buffer(128)
        size = ctypes.c_uint32(128)
        if _libc.getsockname(fd, local, ctypes.byref(size)) != 0:
            return errno.EACCES
        v6only = domain == socket.AF_INET6 and bool(_sockopt(fd, _IPPROTO_IPV6, _IPV6_V6ONLY))
        refused, first = policy.listening(local.raw[:size.value], domain, v6only)
        if refused:
            return refused
        if first and (e := _call(_libc.bind, fd, first)):
            return e
    return 0 if _libc.listen(fd, ctypes.c_int(backlog)) == 0 else ctypes.get_errno()


# Decides and answers one notified connect, bind or listen. Runs in its own thread.
# Inputs: n is the received notification; policy the tree's Policy.
# Returns: None. Every path answers the notification, except when the notification is
#   no longer valid (the asking process is gone), which needs no answer.
# Steps: copies the socket from the asking process (pidfd_open on its thread group,
#   pidfd_getfd; EBADF passed on, other failures EACCES); ENOTSOCK for a non-socket;
#   EACCES for a family other than INET, INET6, UNIX or NETLINK. A listen goes to
#   _listen. For connect and bind the address (1 to 128 bytes, else EINVAL) is read from
#   /proc/PID/mem (EFAULT on failure or a short read) and the notification is checked to
#   be still valid after the read, so the memory read was the asker's. Unix bind:
#   _unix_bind; Unix connect: Policy.unix; netlink: no check; internet bind: Policy.bind;
#   internet connect: Policy.inet, a refusal reported with Policy.tell. An allowed call
#   is made by the supervisor on its copy and its errno is the answer.
# Errors: None raised: any exception is answered with EACCES (fails closed).
# Side effects: Opens and closes the pidfd, the socket copy and any O_PATH descriptor;
#   the call made on the copy acts on the terminal's socket (same open file).
def _decide(listener: int, n: _Notif, policy: Policy) -> None:
    nid, pid, nr = n.id, n.pid, n.nr
    fd, ptr, length = int(n.args[0]), int(n.args[1]), int(n.args[2])
    pidfd = theirs = held = -1
    try:
        # ``pid`` is the thread that asked (a client's worker thread, often);
        # a pidfd is its process's. Both are checked to still be the asker
        # by the notification's validity below.
        with open(f"/proc/{pid}/status", encoding="ascii", errors="replace") as fh:
            tgid = next((int(line.split()[1]) for line in fh if line.startswith("Tgid:")), pid)
        pidfd = _libc.syscall(ctypes.c_long(_SYS_PIDFD_OPEN), tgid, 0)
        if pidfd < 0:
            return _answer(listener, nid, error=errno.EACCES)
        theirs = _libc.syscall(ctypes.c_long(_SYS_PIDFD_GETFD), pidfd, fd, 0)
        if theirs < 0:
            e = ctypes.get_errno()
            return _answer(listener, nid, error=errno.EBADF if e == errno.EBADF else errno.EACCES)
        domain = _sockopt(theirs, socket.SOL_SOCKET, _SO_DOMAIN)
        if domain is None:
            return _answer(listener, nid, error=errno.ENOTSOCK)
        if domain not in (socket.AF_INET, socket.AF_INET6, socket.AF_UNIX, socket.AF_NETLINK):
            return _answer(listener, nid, error=errno.EACCES)
        valid = ctypes.c_uint64(nid)
        if nr == _NR[10]:
            if _libc.ioctl(listener, ctypes.c_ulong(_NOTIF_ID_VALID), ctypes.byref(valid)) != 0:
                return None                     # the process is gone
            backlog = ctypes.c_int(ptr & 0xFFFFFFFF).value
            return _answer(listener, nid, error=_listen(theirs, domain, backlog, policy))
        if not 0 < length <= 128:
            return _answer(listener, nid, error=errno.EINVAL)
        try:
            with open(f"/proc/{pid}/mem", "rb", buffering=0) as mem:
                mem.seek(ptr)
                addr = mem.read(length)
        except (OSError, OverflowError, ValueError):
            return _answer(listener, nid, error=errno.EFAULT)
        if _libc.ioctl(listener, ctypes.c_ulong(_NOTIF_ID_VALID), ctypes.byref(valid)) != 0:
            return None                         # the process is gone
        if len(addr) != length:
            return _answer(listener, nid, error=errno.EFAULT)
        binding = nr == _NR[9]
        if domain == socket.AF_UNIX:
            if binding:
                return _answer(listener, nid, error=_unix_bind(theirs, addr, pid))
            refused, addr, held = policy.unix(addr, pid)
        elif domain == socket.AF_NETLINK:
            # Not checked: in registry-only and no-network mode the filter lets only
            # routing netlink sockets be made; in open mode any netlink protocol. The
            # bind or connect is still made on the copy.
            refused = 0
        else:
            kind = _sockopt(theirs, socket.SOL_SOCKET, _SO_TYPE)
            if kind is None:
                return _answer(listener, nid, error=errno.EACCES)
            if binding:
                v6only = domain == socket.AF_INET6 and bool(
                    _sockopt(theirs, _IPPROTO_IPV6, _IPV6_V6ONLY))
                refused, addr = policy.bind(addr, domain, kind, v6only)
            else:
                refused = policy.inet(addr, kind)
                if refused:
                    policy.tell(endpoint(addr), refused)
        if refused:
            return _answer(listener, nid, error=refused)
        return _answer(listener, nid, error=_call(
            _libc.bind if binding else _libc.connect, theirs, addr))
    except Exception:  # noqa: BLE001 - a refusal, never an open connection
        return _answer(listener, nid, error=errno.EACCES)
    finally:
        for f in (theirs, pidfd, held):
            if f >= 0:
                os.close(f)


# Supervises the confined tree: answers its notifications until child (its shell) ends.
# Inputs: listener is the filter's notification descriptor; parent is the PID that
#   started this process (0: not watched).
# Returns: The child's exit code (os.waitstatus_to_exitcode: negative for the signal
#   that ended it; confine.main re-raises it).
# Side effects: Makes this process non-dumpable (it cannot be traced, or its listener
#   taken with pidfd_getfd, by the tree) and the tree's child subreaper, so every
#   process it checks is its descendant. Ignores SIGINT, SIGQUIT, SIGTSTP, SIGTTOU and
#   SIGTTIN; forwards SIGTERM and SIGHUP to child. Starts one daemon thread per
#   notification (_decide) and reaps every child. When parent is given and is no longer
#   this process's parent, SIGKILLs child and every descendant (checked every 200 ms).
#   After child ends, SIGKILLs every remaining descendant.
def supervise(listener: int, child: int, policy: Policy, *, parent: int = 0) -> int:
    _libc.prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0)
    _libc.prctl(_PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)
    for s in (signal.SIGINT, signal.SIGQUIT, signal.SIGTSTP, signal.SIGTTOU, signal.SIGTTIN):
        signal.signal(s, signal.SIG_IGN)

    # Signal handler: passes SIGTERM or SIGHUP on to the shell. The terminal hung up
    # (the process holding it is gone) or is told to end; the rest of the tree goes once the shell
    # has gone.
    def forward(signum, _frame):
        try:
            os.kill(child, signum)
        except ProcessLookupError:
            pass

    for s in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(s, forward)
    poller = select.poll()
    poller.register(listener, select.POLLIN)
    status = None
    while status is None:
        if parent and os.getppid() != parent:
            # Orphaned: nothing it started outlives the execution that asked
            # for it (a UI or a run killed outright).
            for pid in (child, *_descendants()):
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGKILL)
            parent = 0
        for _fd, ev in poller.poll(200):
            if ev & select.POLLIN:
                n = _Notif()
                if _libc.ioctl(listener, ctypes.c_ulong(_NOTIF_RECV), ctypes.byref(n)) == 0:
                    threading.Thread(target=_decide, args=(listener, n, policy),
                                     daemon=True).start()
        while True:
            try:
                pid, st = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                pid = 0
            if pid == 0:
                break
            if pid == child:
                status = os.waitstatus_to_exitcode(st)
    # Whatever the terminal left running goes with its shell, however the
    # shell ended (an `exit` too, as the SDK closes a terminal): a `nohup` or
    # `setsid` server of a builder's does not go on writing into its tree
    # through the stages after it.
    for pid in _descendants():
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGKILL)
    return status          # negative: the signal that ended it (``confine.main``)


# Returns: "address:port" or "[v6]:port" as (ip_address, port), or None when the address
#   or port does not parse.
def _address(text: str):
    host, _, port = text.rpartition(":")
    try:
        return ipaddress.ip_address(host.strip("[]")), int(port)
    except ValueError:
        return None


# Returns: The allow-listing proxy's (ip, port) for url when its host is a loopback IP
#   literal (as Haskap gives it) and it names a port; None otherwise, a host name such
#   as localhost included.
def proxy_address(url: str):
    from urllib.parse import urlsplit

    try:
        u = urlsplit(url)
        ip, port = ipaddress.ip_address(u.hostname or ""), u.port
    except ValueError:
        return None
    return (ip, port) if ip.is_loopback and port else None


# Runs argv under the network filter, this process as its supervisor.
# Inputs: env is the command's environment; proxy is the allow-listing proxy's URL
#   (registry-only) or None (no internet address, unless open_); writable is the
#   resolved writable places for the Unix connect check; scoped says whether Landlock
#   scopes abstract Unix sockets; indexes ("address:port", unparsable ones dropped) are
#   used only with a proxy or open_; parent is the PID whose end kills the tree.
#   loopback (only with neither proxy, open_ nor app) is the loopback-only mode.
# Returns: supervise's result (the command's exit code, negative for a signal, 127 when
#   the command cannot be executed); 126 when proxy is not a loopback address literal
#   with a port, or when the filter cannot be installed or its listener does not arrive.
#   The command never runs unfiltered.
# Side effects: When stdin is a terminal and this process leads its session, takes it as
#   the controlling terminal. Forks: the child sets PR_SET_PDEATHSIG (SIGKILL), installs
#   the filter, passes the listener over a socketpair and execs argv. Writes refusals to
#   fd 2.
def run(argv: list[str], env: dict[str, str], *, proxy: str | None = None,
        writable: list[str] = (), scoped: bool = False, open_: bool = False,
        local_open: bool = False, indexes: list[str] = (), app: list[str] | None = None,
        parent: int = 0, loopback: bool = False) -> int:
    where = None
    if proxy is not None:
        where = proxy_address(proxy)
        if where is None:
            os.write(2, f"confine: {proxy!r} is not a loopback proxy address\n".encode())
            return 126
    allow = None
    if app is not None:
        # App-scoped: the started application's exact endpoints, nothing else.
        allow = [e for e in (_address(x) for x in app) if e]
    policy = Policy(where, list(writable), scoped, open_,
                    [e for e in (_address(x) for x in indexes) if e]
                    if open_ or where is not None else [],
                    app=allow, loopback=loopback and where is None and not open_ and allow is None)
    # This process stands where the shell stood: the leader of the
    # terminal's session (``confined_shell`` is started in one of its own). It
    # takes the terminal as its controlling one, as the shell would have, so
    # a hang-up (the process holding the terminal killed) reaches it and the shell's
    # foreground job, and the shell keeps job control.
    with contextlib.suppress(OSError):
        if os.isatty(0) and os.getsid(0) == os.getpid():
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    pid = os.fork()
    if pid == 0:
        try:
            # Gone with this supervisor, however it ends.
            _libc.prctl(_PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
            left.close()
            listener = install(open_, local_open)
            socket.send_fds(right, [b"L"], [listener])
            os.close(listener)
            right.close()
        except Exception as exc:  # noqa: BLE001
            os.write(2, f"confine: refusing to run without the network filter: {exc}\n"
                     .encode())
            os._exit(126)
        try:
            os.execvpe(argv[0], argv, env)
        except OSError as exc:
            os.write(2, f"confine: could not run {argv[0]!r}: {exc}\n".encode())
        os._exit(127)
    right.close()
    try:
        _msg, fds, _flags, _addr = socket.recv_fds(left, 1, 1)
    except OSError:
        fds = []
    left.close()
    if not fds:
        os.waitpid(pid, 0)
        return 126
    return supervise(fds[0], pid, policy, parent=parent)
