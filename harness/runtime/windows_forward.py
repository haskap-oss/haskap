# harness/runtime/windows_forward.py
# Purpose: The way out of a catalog entry's jail on Windows: run inside the entry's own
#   AppContainer, it listens on 127.0.0.1:PORT for the container's programs (Windows lets
#   processes of one container reach each other on loopback, and refuses every other program)
#   and relays each connection to the Unix socket the container was granted (the proxy relay's,
#   as Linux's forwarder, harness.subscription.claude_forward, does in a network namespace).
#   It prints "ready" once it listens; the launcher starts the entry's program only then.
#   With ``--intercept DIR`` (manifest ``intercept``: a tool that hard-codes a model provider's
#   address), a CONNECT to port 443 of a host DIR's routes.json names is answered here instead:
#   its TLS is ended with that host's certificate and its request sent to Haskap's proxy on the
#   run's grant, as Linux's in-jail relay does (harness.runtime.netjail_forward, loaded beside
#   this file). The container has no network of its own, so a tool that ignores its proxy
#   variables reaches nothing, and one that honours them reaches only the gate or this.
#   With ``--mail`` (manifest network.mail: lychee's mail checks), it is also the jail's mail
#   relay, on an address of the container's own loopback (MAIL_RANGE) it picks and says after
#   "ready" ("ready ADDRESS PORT DNSPORT"): a DNS server on its TCP port 53 and its UDP port
#   DNSPORT (an AppContainer may not take UDP port 53 of any address: the launch's debugger
#   sends a program's queries there instead, and gives it the answers as from port 53), which
#   answers an MX query with the mail servers the gate gives (as Linux's in-jail resolver,
#   harness.runtime.netjail_forward, which it loads, does), and a relay on PORT for the port-25
#   connections the launch's debugger sends there (harness.runtime.windows_mail_calls), each
#   made from an address of its own the debugger names, with the mail server it was made to,
#   on a line of this process's standard input ("map FROM TO"): each is asked of the gate as a
#   CONNECT to TO's port 25, which the gate allows only to a mail server's address an MX
#   look-up gave, or a domain literal's public address, and records. The same relay carries a
#   program's own public web connections (manifest sandbox.windows_web_calls: SteamCMD's), on
#   a line naming the port and the name the gate gave TO for ("map FROM TO PORT NAME", NAME "-"
#   for none): each asked of the gate as a CONNECT to TO's PORT with that name, which the gate
#   allows by its rules for the public web, and records. A ConnectEx connection, whose socket
#   its program had bound already, is told by the port it is made from instead ("port P TO PORT
#   NAME"), a line used once.
# Used by: harness.runtime.windows_launch (started inside the container, before the program);
#   harness.runtime.windows_jail grants its folder read to the container.
# Standard library only, plus winsock_unix.py beside it, loaded by path (it is run with -I).
#
#   python -I windows_forward.py PORT SOCKET [--intercept DIR] [--mail]

import importlib.util
import os
import secrets
import socket
import sys
import threading

# The addresses of the container's own loopback the mail relay picks its own from
# (127.53.x.y), and how long it waits for the line that names where a connection to it was
# made to, in seconds.
MAIL_RANGE = "127.53."
MAP_WAIT = 10.0


# Returns: The winsock_unix module beside this file (Unix sockets on Windows Python).
def _unix():
    return _beside("winsock_unix.py", "haskap_winsock_unix")


# Returns: The module of the file ``name`` beside this one, loaded by path as ``as_name``.
def _beside(name: str, as_name: str):
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), name)
    spec = importlib.util.spec_from_file_location(as_name, here)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Returns: Linux's in-jail relay (netjail_forward.py beside this file), its routes read from
# folder ``where`` (none when None) and its connections to the gate made to Unix socket paths
# through ``unix``.
def _relay(where: str | None, unix):
    mod = _beside("netjail_forward.py", "haskap_netjail_forward")
    if where:
        mod.load_intercept(where)

    def gate(path):
        up = unix.unix_connect(path, timeout=10)
        up.settimeout(None)
        return up

    mod._gate = gate
    return mod


# Returns: The start of what ``conn`` sends, up to and with its first blank line (a proxy
# request's head), and what came after it in the same reads; None when it closes first or the
# head is longer than relay.MAX_HEAD.
def _head(conn: socket.socket, limit: int):
    data = b""
    while b"\r\n\r\n" not in data:
        if len(data) > limit:
            return None
        more = conn.recv(65536)
        if not more:
            return None
        data += more
    head, _, rest = data.partition(b"\r\n\r\n")
    return head + b"\r\n\r\n", rest


# Returns: The host a CONNECT head asks for on port 443, lower-case, else "".
def _connect_host(head: bytes) -> str:
    first = head.split(b"\r\n", 1)[0].decode("latin-1", "replace").split()
    if len(first) != 3 or first[0] != "CONNECT":
        return ""
    host, _, port = first[1].rpartition(":")
    return host.lower() if port == "443" else ""


# Stands in for an intercepted host when ``conn``'s CONNECT names one (``relay``'s routes),
# else joins ``conn`` (with what it already sent) to a new connection to the Unix socket
# ``path``.
def _one(conn: socket.socket, path: str, unix, relay) -> None:
    try:
        conn.settimeout(30)
        got = _head(conn, relay.MAX_HEAD)
        conn.settimeout(None)
    except OSError:
        conn.close()
        return
    if got is None:
        conn.close()
        return
    head, rest = got
    host = _connect_host(head)
    if host and host in relay.INTERCEPT["routes"]:
        if rest:
            # (A client sends its TLS hello only once told the tunnel is made.)
            conn.close()
            return
        try:
            conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
        except OSError:
            conn.close()
            return
        relay._intercept(conn, host, path)
        return
    try:
        up = unix.unix_connect(path, timeout=10)
        up.settimeout(None)
        up.sendall(head + rest)
    except OSError:
        conn.close()
        return
    threading.Thread(target=_pipe, args=(conn, up), daemon=True).start()
    _pipe(up, conn)


# Copies ``a`` to ``b`` until ``a`` closes or errors, then shuts both down.
def _pipe(a: socket.socket, b: socket.socket) -> None:
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
    except OSError:
        pass
    finally:
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


# Returns: A socket of ``kind`` bound to ``where`` (host, port) alone: no other program of this
#   PC may take the same address and port over it. Errors: OSError when it is taken.
def _exclusive(where: tuple[str, int], kind: int = socket.SOCK_STREAM) -> socket.socket:
    s = socket.socket(socket.AF_INET, kind)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind(where)
    except OSError:
        s.close()
        raise
    return s


# The jail's mail relay (``--mail``): its DNS server and its relay of port-25 connections, on
# an address of the container's own loopback, and where each connection the launch's debugger
# sent here was made to, by the address it was made from.
class MailRelay:

    def __init__(self, path: str, netjail) -> None:
        self.path = path
        self.netjail = netjail
        # {the address a connection is made from: (where it was made to, its port, the name the
        # gate gave that address for, "" for none)}.
        self.to: dict[str, tuple[str, int, str]] = {}
        self.named = threading.Condition()
        self.address, self.port, self._socks = self._bind()
        # Its DNS server's UDP port (the launch's debugger sends there what is sent to port 53).
        self.dns_port = self._socks[0].getsockname()[1]

    # Returns: (its address, its relay's port, [its DNS server's UDP and TCP sockets, its
    #   relay's]), on a free address of MAIL_RANGE. Errors: OSError when none is free.
    @staticmethod
    def _bind():
        last = None
        for _ in range(64):
            address = f"{MAIL_RANGE}{secrets.randbelow(256)}.{1 + secrets.randbelow(254)}"
            made = []
            try:
                made.append(_exclusive((address, 0), socket.SOCK_DGRAM))
                made.append(_exclusive((address, 53)))
                made.append(_exclusive((address, 0)))
            except OSError as exc:
                last = exc
                for s in made:
                    s.close()
                continue
            for s in made[1:]:
                s.listen(64)
            return address, made[2].getsockname()[1], made
        raise last or OSError("no address of the container's loopback is free")

    # Serves its DNS server and its relay, and reads the lines of ``lines`` (a binary file),
    # each on a thread of its own (daemons: they end with the forwarder).
    def start(self, lines) -> None:
        udp, tcp, relay = self._socks
        for target, args in ((self._dns_udp, (udp,)),
                             (self._accepting, (tcp, self._dns_tcp)),
                             (self._accepting, (relay, self._relay)),
                             (self._read, (lines,))):
            threading.Thread(target=target, args=args, daemon=True).start()

    # Answers each DNS query on ``udp``, from the address it was asked at, each on a thread of
    # its own.
    def _dns_udp(self, udp: socket.socket) -> None:
        while True:
            try:
                query, peer = udp.recvfrom(4096)
            except OSError:
                continue
            threading.Thread(target=self._dns_answer, args=(udp, query, peer),
                             daemon=True).start()

    # Sends the gate's answer to DNS ``query`` (netjail_forward._answer: an MX query's mail
    # servers, an A query's public addresses) to ``peer`` on ``udp``.
    def _dns_answer(self, udp: socket.socket, query: bytes, peer) -> None:
        try:
            udp.sendto(self.netjail._answer(self.path, query), peer)
        except OSError:
            pass

    # Answers one DNS query over TCP (netjail_forward._dns_tcp_one), then closes ``conn``.
    def _dns_tcp(self, conn: socket.socket) -> None:
        self.netjail._dns_tcp_one(conn, self.path)

    # Takes each connection to ``srv`` to ``handle``, each on a thread of its own.
    @staticmethod
    def _accepting(srv: socket.socket, handle) -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                continue
            threading.Thread(target=handle, args=(conn,), daemon=True).start()

    # Reads "map FROM TO", "map FROM TO PORT NAME" and "port P TO PORT NAME" lines from
    # ``lines`` (the launch's debugger's, through this process's standard input) until it
    # closes (_mapped).
    def _read(self, lines) -> None:
        for raw in lines:
            got = _mapped(raw.decode("ascii", "replace"))
            if got is not None:
                with self.named:
                    self.to[got[0]] = got[1:]
                    self.named.notify_all()

    # Returns: (where a connection from ``source`` was made to, its port, the name the gate gave
    #   that address for), once its line is read (waiting up to MAP_WAIT seconds for it), or
    #   None. A connection from port ``port`` (a socket its program had bound already, connected
    #   by ConnectEx: its line names its port, ":PORT") is told by that line first, which is
    #   used once: the port may be another socket's later.
    def where(self, source: str, port: int = 0) -> tuple[str, int, str] | None:
        by_port = f":{port}" if port else ""
        with self.named:
            self.named.wait_for(lambda: source in self.to or by_port in self.to, MAP_WAIT)
            if by_port in self.to:
                return self.to.pop(by_port)
            return self.to.get(source)

    # Joins one connection the launch's debugger sent here to the port of where it was made to,
    # through the gate (netjail_forward._tunnel: a CONNECT the gate allows or refuses, and
    # records); closes one it has no line for.
    def _relay(self, conn: socket.socket) -> None:
        try:
            peer = conn.getpeername()
            to = self.where(peer[0], peer[1])
        except OSError:
            to = None
        if to is None:
            conn.close()
            return
        self.netjail._tunnel(conn, self.path, to[0], to[1], to[2])


# Returns: (FROM, TO, port, name) of a "map FROM TO" line (port 25, no name) or a "map FROM TO
#   PORT NAME" line (NAME "-" for none, given as ""), FROM and TO IPv4 addresses, or of a "port
#   P TO PORT NAME" line (a connection from port P of the container's loopback: FROM ":P"); None
#   for any other line.
def _mapped(line: str) -> tuple[str, str, int, str] | None:
    parts = line.split()
    if len(parts) == 5 and parts[0] == "port" and parts[1].isdigit() \
            and 0 < int(parts[1]) < 65536:
        got = _mapped(" ".join(["map", "0.0.0.0", *parts[2:]]))
        return None if got is None else (f":{int(parts[1])}", *got[1:])
    if len(parts) not in (3, 5) or parts[0] != "map" or not (_ipv4(parts[1]) and _ipv4(parts[2])):
        return None
    if len(parts) == 3:
        return parts[1], parts[2], 25, ""
    port, name = parts[3], parts[4]
    if not port.isdigit() or not 0 < int(port) < 65536 or not (
            name == "-" or (len(name) <= 253 and all(c.isalnum() or c in ".-_" for c in name))):
        return None
    return parts[1], parts[2], int(port), "" if name == "-" else name


# Returns: Whether ``text`` is an IPv4 address in its dotted form.
def _ipv4(text: str) -> bool:
    parts = text.split(".")
    return len(parts) == 4 and all(p.isdigit() and len(p) <= 3 and int(p) < 256 for p in parts)


# Listens on 127.0.0.1:``port``, says "ready", then joins each accepted connection to a new
# connection to the Unix socket ``path``, standing in for the hosts the routes in folder
# ``intercept`` name (when given). With ``mail``, serves the jail's mail relay too (MailRelay,
# told by its standard input) and says where after "ready". Never returns; ends with its job.
def serve(port: int, path: str, unix=None, intercept: str | None = None,
          mail: bool = False) -> None:
    unix = unix or _unix()
    relay = _relay(intercept, unix) if intercept else None
    mailing = None
    if mail:
        mailing = MailRelay(path, relay or _relay(None, unix))
        mailing.start(sys.stdin.buffer)
    srv = _exclusive(("127.0.0.1", port))
    srv.listen(64)
    sys.stdout.write("ready\n" if mailing is None
                     else f"ready {mailing.address} {mailing.port} {mailing.dns_port}\n")
    sys.stdout.flush()
    while True:
        conn, _ = srv.accept()
        if relay is not None:
            threading.Thread(target=_one, args=(conn, path, unix, relay), daemon=True).start()
            continue
        try:
            up = unix.unix_connect(path, timeout=10)
            up.settimeout(None)
        except OSError:
            conn.close()
            continue
        threading.Thread(target=_pipe, args=(conn, up), daemon=True).start()
        threading.Thread(target=_pipe, args=(up, conn), daemon=True).start()


# The access list it gives itself: SYSTEM and its owner, nothing else (the form of
# adapters/_shared/injail/confine.py protect_process, which this, run with -I, cannot import).
_PRIVATE_PROCESS_SDDL = "D:P(A;;GA;;;SY)(A;;GA;;;OW)"


# Gives this process an access list no other process of its AppContainer passes, so none can
# open it to read its memory: every request of the jail's programs (each holding the run's
# grant in its Authorization header) passes through its buffers, and a Windows process of a
# container may otherwise read every other's. What it relays is no one else's to read.
# Returns: whether it now is (False when Windows refuses).
def protect_self() -> bool:
    import ctypes
    from ctypes import wintypes

    try:
        advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        sd = ctypes.c_void_p()
        if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                _PRIVATE_PROCESS_SDDL, 1, ctypes.byref(sd), None):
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


# Serves (see the module header), once it is closed to the jail's other programs; when it cannot
# be, it ends without "ready", so the entry's program is never started.
def main(argv: list[str]) -> None:
    if sys.platform == "win32" and not protect_self():
        raise SystemExit("windows_forward: this relay could not be closed to the jail's other "
                         "programs, which would read the run's requests from it; not started")
    mail = "--mail" in argv[2:]
    argv = [a for i, a in enumerate(argv) if i < 2 or a != "--mail"]
    intercept = None
    if len(argv) == 4 and argv[2] == "--intercept":
        intercept = argv[3]
        argv = argv[:2]
    if len(argv) != 2:
        raise SystemExit("usage: windows_forward.py PORT SOCKET [--intercept DIR] [--mail]")
    serve(int(argv[0]), argv[1], intercept=intercept, mail=mail)


if __name__ == "__main__":
    main(sys.argv[1:])
