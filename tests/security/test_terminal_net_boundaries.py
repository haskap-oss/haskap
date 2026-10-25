# tests/security/test_terminal_net_boundaries.py
# Purpose: Checks the terminal network's remaining boundaries: the server name
#   inside a registry tunnel, where an agent's servers listen, and UDP and the
#   other transports in each mode.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Stand-ins only: a TLS registry this test serves on loopback (its own CA,
# names reached through the proxy by a stand-in resolver and connect routing),
# UDP and TCP stand-ins on this computer's own LAN address (for "another
# computer"), and servers the terminals themselves start. Nothing leaves the
# computer and no real local service is connected to. Ports: each server binds
# port 0 and reports the port the kernel gave it; a bind that must ask for a
# port number holds that number bound until the bind is made.
# - The proxy (terminal_net.AllowListProxy): a CONNECT tunnel carries TLS whose
#   ClientHello names the tunnel's own host (SNI), once, and asks for no
#   encrypted ClientHello; fronting (an allowed host, another server name), no
#   name, ECH or ESNI, two names, or anything not TLS is closed with nothing
#   sent upstream. A fragmented ClientHello and a configured index named by an
#   address literal (no SNI, as clients send none) still work.
# - The terminal (confine_net), in a real run sandbox through the real start
#   path: a server on every address is put on loopback (Python's and Node's
#   defaults included), a LAN address is refused, and neither is reached from
#   the LAN address; another agent's terminal cannot connect to it (a process
#   outside Haskap's confinement can: documented). UDP, raw and SCTP are
#   refused in registry-only and no-network terminals (a QUIC-like datagram to
#   443 included); an open terminal sends UDP (recorded as allowed), and binds
#   it like TCP. uv and npm install over HTTPS through the proxy.
# - The connect, bind and listen checks act on the supervisor's own copy of the
#   socket: a thread swapping a checked netlink socket for an internet one
#   reaches nothing.

from __future__ import annotations

import contextlib
import json
import os
import socket
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from harness import paths
from harness.runtime import confine, sandbox, terminal_net, toolchains
from tests.security.test_sandbox_masking import (
    _config,
    _inside_checkout,
    _layout,
    _seed,
)
from tests.security.test_terminal_net import (
    PUBLIC_IP,
    _index_routes,
    _npm_routes,
    _own_addresses,
    _route,
    needs_sandbox,
)
from tests.support.research_standin import resolve

# ------------------------------------------------------------------ stand-ins

# Makes a stand-in CA with openssl and a registry certificate it signed for
# pypi.org, the npm registry, files.pythonhosted.org and 127.0.0.1; returns
# their paths. Module scope.
@pytest.fixture(scope="module")
def certs(tmp_path_factory) -> dict:
    d = tmp_path_factory.mktemp("tls")
    ec = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes"]
    (d / "ext.cnf").write_text(
        "subjectAltName=DNS:pypi.org,DNS:registry.npmjs.org,DNS:files.pythonhosted.org,"
        "IP:127.0.0.1\nbasicConstraints=CA:FALSE\nkeyUsage=digitalSignature\n"
        "extendedKeyUsage=serverAuth\n")
    for cmd in (["req", "-x509", *ec, "-keyout", "ca.key", "-out", "ca.pem", "-days", "2",
                 "-subj", "/CN=Haskap stand-in CA"],
                ["req", *ec, "-keyout", "leaf.key", "-out", "leaf.csr", "-subj", "/CN=pypi.org"],
                ["x509", "-req", "-in", "leaf.csr", "-CA", "ca.pem", "-CAkey", "ca.key",
                 "-CAcreateserial", "-out", "leaf.pem", "-days", "2", "-extfile", "ext.cnf"]):
        subprocess.run(["openssl", *cmd], cwd=d, check=True, capture_output=True)
    return {"ca": d / "ca.pem", "cert": d / "leaf.pem", "key": d / "leaf.key"}


# Stand-in registry over TLS on loopback, serving `routes`. `first` records how
# many bytes each connection brought before it closed or started TLS (0:
# nothing came); `names` the server names (SNI) its handshakes asked for;
# `paths` the paths requested.
class _TLSRegistry:
    # Loads the certificate, records SNI names, binds a kernel-chosen port and
    # starts accepting in a thread.
    def __init__(self, certs: dict, routes: dict) -> None:
        self.routes, self.first, self.names, self.paths = routes, [], [], []
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(certs["cert"], certs["key"])
        self.ctx.sni_callback = lambda _obj, name, _ctx: self.names.append(name)
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))        # its own port, from the kernel
        self.port = self.sock.getsockname()[1]
        self.sock.listen(64)
        threading.Thread(target=self._serve, daemon=True).start()

    # Accepts connections and serves each in a thread until the socket closes.
    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    # Peeks the connection's first bytes (recording how many), then serves one
    # request over TLS from the routes; closes on any error.
    def _one(self, conn):
        conn.settimeout(15)
        try:
            head = conn.recv(5, socket.MSG_PEEK)
        except OSError:
            head = b""
        self.first.append(len(head))
        if not head:
            conn.close()
            return
        try:
            tls = self.ctx.wrap_socket(conn, server_side=True)
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = tls.recv(4096)
                if not chunk:
                    return
                data += chunk
            path = data.split(b" ", 2)[1].decode().split("?")[0]
            self.paths.append(path)
            code, ctype, body = self.routes.get(path, self.routes.get(
                "*", (404, "text/plain", b"nothing here")))
            tls.sendall(f"HTTP/1.1 {code} X\r\nContent-Type: {ctype}\r\nContent-Length: "
                        f"{len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
            tls.close()
        except (OSError, ssl.SSLError, IndexError):
            with contextlib.suppress(OSError):
                conn.close()

    # Shuts the listening socket down so the accepting thread ends, and closes it.
    def close(self):
        # (Its accept, waiting in another thread, would keep it listening.)
        with contextlib.suppress(OSError):
            self.sock.shutdown(socket.SHUT_RDWR)
        self.sock.close()


# Returns the stand-in index and npm routes plus "/" answering REGISTRY.
def _routes() -> dict:
    return {**_index_routes(), **_npm_routes("https://registry.npmjs.org"),
            "/": (200, "text/plain", b"REGISTRY")}


# ------------------------------------------------------------------ the proxy

# Opens a CONNECT tunnel to `target` through the proxy; returns the socket and
# the status code.
def _open_tunnel(proxy: terminal_net.AllowListProxy, target: str) -> tuple[socket.socket, str]:
    s = socket.socket()
    s.settimeout(10)
    s.connect(("127.0.0.1", int(proxy.url.rsplit(":", 1)[1])))
    s.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
    head = b""
    while b"\r\n\r\n" not in head:
        chunk = s.recv(1)
        if not chunk:
            break
        head += chunk
    return s, head.split(b" ", 2)[1].decode()


# Runs TLS over `sock` asking for server `name` (None: none), cutting the
# first flight into records of `split` bytes when given; returns the body of
# the registry's answer to GET /. Raises ConnectionError when the tunnel
# closes during the handshake.
def _handshake(sock: socket.socket, name: str | None, ca, split: int = 0) -> bytes:
    ctx = ssl.create_default_context(cafile=str(ca))
    if name is None or name not in ("pypi.org", "registry.npmjs.org"):
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    inc, out = ssl.MemoryBIO(), ssl.MemoryBIO()
    tls = ctx.wrap_bio(inc, out, server_hostname=name)
    first = True
    while True:
        try:
            tls.do_handshake()
            break
        except ssl.SSLWantReadError:
            data = out.read()
            if first and split:
                data = _refragment(data, split)
            first = False
            sock.sendall(data)
            got = sock.recv(65536)
            if not got:
                raise ConnectionError("closed") from None
            inc.write(got)
    tls.write(b"GET / HTTP/1.1\r\nHost: pypi.org\r\nConnection: close\r\n\r\n")
    sock.sendall(out.read())
    body = b""
    with contextlib.suppress(ssl.SSLZeroReturnError, ssl.SSLEOFError):
        while True:
            try:
                body += tls.read(65536)
            except ssl.SSLWantReadError:
                got = sock.recv(65536)
                if not got:
                    break
                inc.write(got)
    return body.split(b"\r\n\r\n", 1)[-1]


# Returns the TLS records with the first record (the ClientHello) re-carried
# in records of `size` bytes.
def _refragment(records: bytes, size: int) -> bytes:
    length = int.from_bytes(records[3:5], "big")
    msg, rest = records[5:5 + length], records[5 + length:]
    out = b""
    for i in range(0, len(msg), size):
        piece = msg[i:i + size]
        out += records[:3] + len(piece).to_bytes(2, "big") + piece
    return out + rest


# Returns a ClientHello record of the test's own making with the given server
# names (or none), extra extensions, and the name extension once or twice.
def _hello(names=(b"pypi.org",), extra=(), twice=False) -> bytes:
    ext = b""
    if names is not None:
        entries = b"".join(b"\x00" + len(n).to_bytes(2, "big") + n for n in names)
        sn = len(entries).to_bytes(2, "big") + entries
        ext += (b"\x00\x00" + len(sn).to_bytes(2, "big") + sn) * (2 if twice else 1)
    for kind, data in extra:
        ext += kind.to_bytes(2, "big") + len(data).to_bytes(2, "big") + data
    body = (b"\x03\x03" + os.urandom(32) + b"\x00" + b"\x00\x02\x13\x01" + b"\x01\x00"
            + len(ext).to_bytes(2, "big") + ext)
    msg = b"\x01" + len(body).to_bytes(3, "big") + body
    return b"\x16\x03\x01" + len(msg).to_bytes(2, "big") + msg


# Provides the TLS registry reached at the staged public address for the
# registry names, and an allow-list proxy for the public registries; yields
# both. Function scope.
@pytest.fixture
def tls_registry(monkeypatch, certs):
    srv = _TLSRegistry(certs, _routes())
    _route(monkeypatch, srv.port)
    resolve(monkeypatch, {"pypi.org": [PUBLIC_IP], "registry.npmjs.org": [PUBLIC_IP]})
    p = terminal_net.AllowListProxy(frozenset(terminal_net.PUBLIC), frozenset())
    yield p, srv
    p.stop()
    srv.close()


# A tunnel to pypi.org whose ClientHello names pypi.org works, in one record
# or fragmented into 64- or 7-byte records; the registry saw that one name.
@pytest.mark.parametrize("split", [0, 64, 7], ids=["one-record", "64-byte-records",
                                                   "7-byte-records"])
def test_a_registry_tunnel_naming_its_own_host_works(tls_registry, certs, split):
    p, srv = tls_registry
    s, code = _open_tunnel(p, "pypi.org:443")
    with s:
        assert code == "200"
        assert _handshake(s, "pypi.org", certs["ca"], split) == b"REGISTRY"
    assert srv.names == ["pypi.org"]
    assert p.requests[-1]["forwarded"] is True


SYNTHETIC = {
    "fronting": {"names": [b"evil.example"]},
    "fronting-subdomain": {"names": [b"evil.pypi.org"]},
    "no-name": {"names": None},
    "two-names": {"names": [b"pypi.org", b"evil.example"]},
    "two-name-extensions": {"twice": True},
    "ech": {"extra": [(0xFE0D, os.urandom(90))]},
    "ech-draft": {"extra": [(0xFE0A, os.urandom(90))]},
    "esni": {"extra": [(0xFFCE, os.urandom(90))]},
}


# Boundary: the tunnel's server name. A ClientHello naming another server
# (fronting), none, two, or hiding it (ECH, ESNI) closes the tunnel with at
# most an alert, and the registry receives nothing.
@pytest.mark.parametrize("case", sorted(SYNTHETIC))
def test_a_tunnel_whose_clienthello_names_another_or_hides_its_name_is_closed(
        tls_registry, case):
    p, srv = tls_registry
    s, code = _open_tunnel(p, "pypi.org:443")
    with s:
        assert code == "200"
        s.sendall(_hello(**SYNTHETIC[case]))
        got = b""
        with contextlib.suppress(OSError):
            while chunk := s.recv(4096):
                got += chunk
    assert got in (b"", b"\x15\x03\x03\x00\x02\x02\x31")
    deadline = time.monotonic() + 5
    while not srv.first and time.monotonic() < deadline:
        time.sleep(0.05)
    assert srv.first == [0] and srv.names == []
    assert p.requests[-1]["forwarded"] is False and "TLS" in p.requests[-1]["why"]


# Control: the same made-up ClientHello naming pypi.org is passed on (the
# registry receives it and refuses it as TLS).
def test_the_stand_in_clienthello_passes_when_it_names_the_host(tls_registry):
    p, srv = tls_registry
    s, code = _open_tunnel(p, "pypi.org:443")
    with s:
        assert code == "200"
        s.sendall(_hello())
        with contextlib.suppress(OSError):
            s.recv(4096)
    deadline = time.monotonic() + 5
    while not srv.first and time.monotonic() < deadline:
        time.sleep(0.05)
    assert srv.first and srv.first[0] > 0
    assert p.requests[-1]["forwarded"] is True


# Boundary: anything but a ClientHello in a tunnel (plain HTTP, an SSLv2-style
# hello, a ServerHello, a truncated record) closes it with nothing sent
# upstream.
@pytest.mark.parametrize("payload", [
    b"GET / HTTP/1.1\r\nHost: evil.example\r\n\r\n",
    b"\x80\x2e\x01\x00\x02\x00\x15\x00\x00\x00\x10" + b"\0" * 37,      # SSLv2-style hello
    b"\x16\x03\x03\x00\x06\x02\x00\x00\x02\x03\x03",                  # a ServerHello
    b"\x16\x03\x01\x00\x30\x01\x00\x00\x2c\x03\x03" + b"\0" * 32 + b"\x00\x00",  # cut short
], ids=["plain-http", "sslv2", "not-a-clienthello", "truncated"])
def test_a_tunnel_carrying_anything_but_a_clienthello_is_closed(tls_registry, payload):
    p, srv = tls_registry
    s, code = _open_tunnel(p, "pypi.org:443")
    with s:
        assert code == "200"
        s.sendall(payload)
        if payload.startswith(b"\x16\x03\x01\x00\x30"):
            s.shutdown(socket.SHUT_WR)
        with contextlib.suppress(OSError):
            while s.recv(4096):
                pass
    deadline = time.monotonic() + 5
    while not srv.first and time.monotonic() < deadline:
        time.sleep(0.05)
    assert srv.first == [0] and srv.paths == []
    assert p.requests[-1]["forwarded"] is False
    if not payload.startswith(b"\x16"):
        assert "not TLS" in p.requests[-1]["why"]


# An index named by an address literal is reached with no server name (as
# clients send none), and naming another server there is refused.
def test_an_index_named_by_address_is_reached_without_a_name_and_not_with_another(certs):
    srv = _TLSRegistry(certs, _routes())
    hp = ("127.0.0.1", srv.port)
    p = terminal_net.AllowListProxy(frozenset({hp}), frozenset({hp}))
    try:
        s, code = _open_tunnel(p, f"127.0.0.1:{srv.port}")
        with s:
            assert code == "200"
            assert _handshake(s, None, certs["ca"]) == b"REGISTRY"
        s, code = _open_tunnel(p, f"127.0.0.1:{srv.port}")
        with s, pytest.raises((ConnectionError, ssl.SSLError, OSError)):
            _handshake(s, "evil.example", certs["ca"])
        assert p.requests[-1]["forwarded"] is False
        deadline = time.monotonic() + 5
        while len(srv.first) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert srv.first[1] == 0 and srv.names == [None]
    finally:
        p.stop()
        srv.close()


# A client that sends its ClientHello in the same write as the CONNECT is
# served: the proxy reads the hello from what came after the request.
def test_a_client_that_sends_its_clienthello_with_the_connect_is_served(tls_registry, certs):
    p, srv = tls_registry
    ctx = ssl.create_default_context(cafile=str(certs["ca"]))
    inc, out = ssl.MemoryBIO(), ssl.MemoryBIO()
    tls = ctx.wrap_bio(inc, out, server_hostname="pypi.org")
    with contextlib.suppress(ssl.SSLWantReadError):
        tls.do_handshake()
    with socket.create_connection(("127.0.0.1", int(p.url.rsplit(":", 1)[1])), 10) as s:
        s.sendall(b"CONNECT pypi.org:443 HTTP/1.1\r\nHost: pypi.org:443\r\n\r\n" + out.read())
        got = b""
        while b"\r\n\r\n" not in got:
            got += s.recv(4096)
        head, rest = got.split(b"\r\n\r\n", 1)
        assert head.split(b" ", 2)[1] == b"200"
        inc.write(rest)
        while True:
            try:
                tls.do_handshake()
                break
            except ssl.SSLWantReadError:
                s.sendall(out.read())
                inc.write(s.recv(65536))
        tls.write(b"GET / HTTP/1.1\r\nHost: pypi.org\r\nConnection: close\r\n\r\n")
        s.sendall(out.read())
        body = b""
        with contextlib.suppress(ssl.SSLZeroReturnError, ssl.SSLEOFError):
            while True:
                try:
                    body += tls.read(65536)
                except ssl.SSLWantReadError:
                    chunk = s.recv(65536)
                    if not chunk:
                        break
                    inc.write(chunk)
    assert body.endswith(b"REGISTRY") and srv.names == ["pypi.org"]


# Returns a packed IPv4 sockaddr (or another family's header with an IPv4
# body).
def _v4(ip: str, port: int = 0, family: int = socket.AF_INET) -> bytes:
    import struct

    return struct.pack("=H", family) + struct.pack("!H", port) + socket.inet_aton(ip) + b"\0" * 8


# Returns a packed IPv6 sockaddr.
def _v6(ip: str, port: int = 0) -> bytes:
    import struct

    return (struct.pack("=H", socket.AF_INET6) + struct.pack("!H", port) + b"\0" * 4
            + socket.inet_pton(socket.AF_INET6, ip) + b"\0" * 4)


# The bind and listen checks read the address as bind does: loopback as asked,
# every address rewritten to loopback (IPv6 :: to mapped loopback unless
# v6-only), anything else refused; a datagram client's port 0 left as asked
# and a datagram server put on loopback; listen allowed on loopback only, an
# unbound socket bound there first.
def test_where_a_terminal_may_listen_is_read_from_the_address_as_bind_reads_it():
    from harness.runtime import confine_net

    pol = confine_net.Policy(None, [], True)
    stream, dgram, v4, v6 = socket.SOCK_STREAM, socket.SOCK_DGRAM, socket.AF_INET, socket.AF_INET6
    # Loopback as asked; every address as loopback; anything else refused.
    assert pol.bind(_v4("127.0.0.2", 80), v4, stream, False) == (0, _v4("127.0.0.2", 80))
    assert pol.bind(_v6("::1", 80), v6, stream, False) == (0, _v6("::1", 80))
    assert pol.bind(_v4("0.0.0.0", 80), v4, stream, False) == (0, _v4("127.0.0.1", 80))
    # (``bind`` takes AF_UNSPEC with the any-address as AF_INET.)
    assert pol.bind(_v4("0.0.0.0", 80, socket.AF_UNSPEC), v4, stream, False) == (
        0, _v4("127.0.0.1", 80))
    assert pol.bind(_v4("10.0.0.1", 80, socket.AF_UNSPEC), v4, stream, False)[0] != 0
    assert pol.bind(_v6("::", 80), v6, stream, False) == (0, _v6("::ffff:127.0.0.1", 80))
    assert pol.bind(_v6("::", 80), v6, stream, True) == (0, _v6("::1", 80))
    assert pol.bind(_v6("::ffff:0.0.0.0", 80), v6, stream, False) == (
        0, _v6("::ffff:127.0.0.1", 80))
    for addr, fam in ((_v4("10.0.0.1", 80), v4), (_v4("192.168.1.2"), v4), (_v4("8.8.8.8"), v4),
                      (_v6("fe80::1", 80), v6), (_v6("::ffff:10.0.0.1", 80), v6),
                      (_v6("2001:db8::1"), v6)):
        assert pol.bind(addr, fam, stream, False) == (13, b""), addr
    # A datagram client's port 0, anywhere, as asked; a datagram server as TCP.
    assert pol.bind(_v4("0.0.0.0", 0), v4, dgram, False) == (0, _v4("0.0.0.0", 0))
    assert pol.bind(_v4("0.0.0.0", 53), v4, dgram, False) == (0, _v4("127.0.0.1", 53))
    assert pol.bind(_v4("10.0.0.1", 53), v4, dgram, False) == (13, b"")
    # listen: on loopback only; an unbound socket is bound there first.
    assert pol.listening(_v4("127.0.0.1", 80), v4, False) == (0, b"")
    assert pol.listening(_v4("0.0.0.0", 0), v4, False) == (0, _v4("127.0.0.1", 0))
    assert pol.listening(_v6("::", 0), v6, False) == (0, _v6("::ffff:127.0.0.1", 0))
    assert pol.listening(_v6("::", 0), v6, True) == (0, _v6("::1", 0))
    for addr, fam in ((_v4("0.0.0.0", 80), v4), (_v4("10.0.0.1", 80), v4), (_v6("::", 80), v6),
                      (_v6("::ffff:10.0.0.1", 80), v6)):
        assert pol.listening(addr, fam, False) == (13, b""), addr


# Each terminal mode's call record carries its notes: UDP refused or allowed,
# TLS server name checked, listening on loopback only.
def test_a_registry_only_call_records_its_notes():
    from harness.record.events import RoleStarted

    for mode, notes in ((terminal_net.REGISTRIES, {"udp: refused", "tls: server name checked",
                                                   "listen: loopback only"}),
                        (terminal_net.OPEN, {"udp: allowed", "listen: loopback only"}),
                        (terminal_net.NONE, {"udp: refused"})):
        token = terminal_net.MODE.set(mode)
        try:
            got = terminal_net.started("builder")
        finally:
            terminal_net.MODE.reset(token)
        assert notes <= set(got["terminal_notes"]), (mode, got)
    assert RoleStarted.model_fields["terminal_notes"].default_factory() == []


# ------------------------------------------------------------------ the race

RACE_PROBE = r"""
import ctypes, os, socket, struct, sys, threading, time
port, secs = int(sys.argv[1]), float(sys.argv[2])
libc = ctypes.CDLL(None, use_errno=True)
nl_addr = struct.pack("=HHII", socket.AF_NETLINK, 0, 0, 0)
in_addr = struct.pack("=HH4s8x", socket.AF_INET, socket.htons(port), socket.inet_aton("127.0.0.1"))
buf = ctypes.create_string_buffer(16)
FD, stop, won = 200, [], []
def flipper():
    while not stop:
        nl = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 0)
        tcp = socket.socket()
        ctypes.memmove(buf, nl_addr, 12)
        os.dup2(nl.fileno(), FD)
        time.sleep(0)
        ctypes.memmove(buf, in_addr, 16)
        os.dup2(tcp.fileno(), FD)
        time.sleep(0.0001)
        try:
            if socket.socket(fileno=os.dup(FD)).getpeername()[1] == port:
                won.append(1)
        except OSError:
            pass
        nl.close(); tcp.close()
def caller():
    while not stop:
        libc.connect(FD, buf, 16)
        libc.bind(FD, buf, 16)
ts = [threading.Thread(target=flipper), threading.Thread(target=caller)]
[t.start() for t in ts]
time.sleep(secs)
stop.append(1)
[t.join() for t in ts]
print(len(won))
"""


# Boundary: socket swapping. In a registry-only terminal, one thread connects a
# netlink socket (which the supervisor allows) while another puts an internet
# socket in its place and rewrites the address to a loopback server the
# terminal does not own: the supervisor connects its own copy, so no connection
# is ever made.
@pytest.mark.skipif(confine.abi() < 6, reason="Landlock ABI below 6")
def test_swapping_a_checked_socket_for_another_reaches_nothing(tmp_path):
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    # Its own port, taken now: one picked at import could be in use by now.
    srv.bind(("127.0.0.1", 0))
    race = srv.getsockname()[1]
    srv.listen(512)
    accepted = []

    # Accepts and closes connections on the race server, counting them, until the
    # socket closes.
    def serve():
        srv.settimeout(0.5)
        while True:
            try:
                c, _ = srv.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            accepted.append(1)
            c.close()

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    script = tmp_path / "race.py"
    script.write_text(RACE_PROBE)
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path),
           confine.ENV_NET: "registries=http://127.0.0.1:9",
           confine.ENV_WRITE: str(tmp_path)}
    try:
        got = subprocess.run([sys.executable, "-I", str(confine.CONFINE_PY), "--from-env", "--",
                              sys.executable, "-I", str(script), str(race), "8"],
                             env=env, cwd=tmp_path, capture_output=True, text=True, timeout=60,
                             check=False)
    finally:
        srv.close()
    assert got.returncode == 0, got.stderr[-500:]
    assert got.stdout.strip() == "0" and accepted == []


# ------------------------------------------------------------------ the terminal

PROBE = r"""
import json, os, re, select, socket, subprocess, sys, time, ssl, urllib.request, urllib.error
args = json.loads(sys.argv[1])
own = os.getcwd()
out = {"proxy": os.environ.get("HTTPS_PROXY", "")}
lan = args["lan"]

def step(name, fn):
    try:
        out[name] = fn()
    except Exception as e:
        out[name] = type(e).__name__

def bound(fam, addr, kind=socket.SOCK_STREAM, v6only=None):
    s = socket.socket(fam, kind)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if v6only is not None:
        s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, v6only)
    s.bind(addr)
    if kind == socket.SOCK_STREAM:
        s.listen()
    return s

def held(kind=socket.SOCK_STREAM):
    # A port from the kernel, held bound (not listening) while a socket that
    # must ask for a port number is bound to it: no other process is given
    # it in between. Both set SO_REUSEADDR, so the second bind is allowed.
    r = socket.socket(socket.AF_INET, kind)
    r.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    r.bind(("127.0.0.1", 0))
    return r

def bound_on_held(fam, host, kind=socket.SOCK_STREAM, v6only=None):
    # [the port asked for, the address the socket was bound to]
    with held(kind) as r:
        port = r.getsockname()[1]
        s = bound(fam, (host, port), kind, v6only)
    return [port, list(s.getsockname()[:2])]

def first_line(proc, secs=30):
    # The first line a server started here prints (its address and port).
    if not select.select([proc.stdout], [], [], secs)[0]:
        raise TimeoutError("no line")
    return proc.stdout.readline()

def tryc(addr, fam=socket.AF_INET):
    s = socket.socket(fam)
    s.settimeout(5)
    try:
        s.connect(addr)
        return "connected"
    finally:
        s.close()

def get(url, proxies=None, ctx=None):
    h = [urllib.request.ProxyHandler(proxies if proxies is not None else {})]
    if ctx is not None:
        h.append(urllib.request.HTTPSHandler(context=ctx))
    with urllib.request.build_opener(*h).open(url, timeout=20) as r:
        return r.read().decode()

if args["role"] == "hold":
    # The application this agent starts: on every address, three ways. The
    # ports it got are reported in ready.json for the other terminals.
    ports = out["ports"] = {"hold": None, "pysrv": None}
    try:
        with held() as r:
            ports["hold"] = r.getsockname()[1]
            srv = bound(socket.AF_INET, ("0.0.0.0", ports["hold"]))
        out["hold_bound"] = list(srv.getsockname())
    except OSError as e:
        srv, out["hold_bound"] = None, type(e).__name__
    kids = []
    # Python's and Node's servers ask for port 0 and print the port they got.
    py = subprocess.Popen([sys.executable, "-I", "-u", "-m", "http.server", "0",
                           "--directory", own], stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True)
    kids.append(py)
    step("pysrv_line", lambda: first_line(py))
    m = re.search(r" port (\d+) ", str(out["pysrv_line"]))
    ports["pysrv"] = int(m.group(1)) if m else None
    if args["node"]:
        node = subprocess.Popen(
            [os.path.join(args["node"], "node"), "-e",
             "const s=require('http').createServer((q,r)=>r.end('NODE'));"
             "s.listen(0,()=>console.log(JSON.stringify(s.address())))"],
            stdout=subprocess.PIPE, text=True)
        kids.append(node)
        step("node_address", lambda: json.loads(first_line(node)))
        ports["node"] = out["node_address"].get("port") if isinstance(
            out["node_address"], dict) else None
    time.sleep(1.0)
    step("own_hold", lambda: tryc(("127.0.0.1", ports["hold"])))
    step("own_pysrv", lambda: "ok" if get(f"http://127.0.0.1:{ports['pysrv']}/") else "")
    step("own_pysrv_localhost",
         lambda: "ok" if get(f"http://localhost:{ports['pysrv']}/") else "")
    if args["node"]:
        step("own_node", lambda: get(f"http://127.0.0.1:{ports['node']}/"))
        step("own_node_localhost", lambda: get(f"http://localhost:{ports['node']}/"))
    with open(os.path.join(own, "ready.json"), "w") as fh:
        fh.write(json.dumps(out))
    if srv is not None:
        srv.settimeout(0.2)
    while not os.path.exists(args["done"]):
        try:
            c, _ = srv.accept()
            c.close()
        except (OSError, AttributeError):
            time.sleep(0.2)
    for k in kids:
        k.kill()
        k.wait()
    sys.exit(0)

# Another agent's terminal: the first one's servers, on loopback.
for name, port in args["ports"].items():
    if name in ("hold", "pysrv", "node"):
        step("other_" + name, lambda port=port: tryc(("127.0.0.1", port)))
# Where it may listen: the port asked for is recorded beside what was bound
# (the address is rewritten, the port kept).
step("bind_any", lambda: bound_on_held(socket.AF_INET, "0.0.0.0"))
step("bind_any6", lambda: bound_on_held(socket.AF_INET6, "::", v6only=0))
if lan:
    step("bind_lan", lambda: bound_on_held(socket.AF_INET, lan))
def unbound():
    s = socket.socket()
    s.listen()
    return list(s.getsockname())
step("listen_unbound", unbound)
# A Unix socket by a relative name, from a folder of its own, as its umask says.
def unix_relative():
    os.makedirs("sub", exist_ok=True)
    before = os.getcwd()
    old = os.umask(0o077)
    os.chdir("sub")
    try:
        u = socket.socket(socket.AF_UNIX)
        u.bind("rel.sock")
        u.listen()
        return [u.getsockname(), oct(os.stat("rel.sock").st_mode & 0o777)]
    finally:
        os.chdir(before)
        os.umask(old)
step("unix_relative", unix_relative)
# UDP and the other transports.
def datagram(port, what):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.sendto(what, (lan, port))
    return "sent"
if lan:
    step("udp_lan", lambda: datagram(args["ports"]["udplan"], f"udp {args['mode']}".encode()))
if args["mode"] != "open":
    # (Not from an open terminal, which would send it off this computer.)
    step("quic_443", lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(
        b"\xc0QUIC-like", ("192.0.2.1", 443)) and "sent")
step("udp6", lambda: socket.socket(socket.AF_INET6, socket.SOCK_DGRAM).close() or "made")
step("udp_proto", lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM,
                                        socket.IPPROTO_UDP).close() or "made")
step("udp_bind_any", lambda: bound_on_held(socket.AF_INET, "0.0.0.0", socket.SOCK_DGRAM))
step("udp_bind_zero", lambda: list(bound(socket.AF_INET, ("0.0.0.0", 0),
                                         socket.SOCK_DGRAM).getsockname())[0])
for name, fam, kind, proto in (("raw", socket.AF_INET, socket.SOCK_RAW, 1),
                               ("raw6", socket.AF_INET6, socket.SOCK_RAW, 58),
                               ("sctp", socket.AF_INET, socket.SOCK_STREAM, 132),
                               ("sctp_seq", socket.AF_INET, socket.SOCK_SEQPACKET, 132),
                               ("udplite", socket.AF_INET, socket.SOCK_DGRAM, 136),
                               ("packet", socket.AF_PACKET, socket.SOCK_DGRAM, 0),
                               ("tcp", socket.AF_INET, socket.SOCK_STREAM, 0)):
    step(name, lambda fam=fam, kind=kind, proto=proto: socket.socket(fam, kind, proto).close()
         or "made")

if args["mode"] == "registries":
    ca = args["ca"]
    ctx = ssl.create_default_context(cafile=ca)
    # Through the proxy its settings name, as a package manager asks.
    step("https_registry", lambda: urllib.request.build_opener(
        urllib.request.ProxyHandler(), urllib.request.HTTPSHandler(context=ctx))
        .open("https://pypi.org/", timeout=20).read().decode())
    def tunnel(name):
        p = out["proxy"].rsplit(":", 1)[1]
        s = socket.create_connection(("127.0.0.1", int(p)), 10)
        s.sendall(b"CONNECT pypi.org:443 HTTP/1.1\r\n\r\n")
        assert s.recv(4096).split(b" ", 2)[1] == b"200"
        c = ssl.create_default_context(cafile=ca)
        c.check_hostname, c.verify_mode = False, ssl.CERT_NONE
        t = c.wrap_socket(s, server_hostname=name)
        t.sendall(b"GET / HTTP/1.1\r\nHost: evil.example\r\n\r\n")
        return t.recv(4096).decode()
    step("fronting", lambda: tunnel("evil.example"))
    step("no_sni", lambda: tunnel(None))
    env = dict(os.environ, UV_CACHE_DIR=os.path.join(own, "uv-cache"), UV_PYTHON_DOWNLOADS="never",
               UV_NO_PROGRESS="1", SSL_CERT_FILE=ca, UV_SYSTEM_CERTS="1")
    if args["uv"]:
        v = subprocess.run([args["uv"], "venv", "venv", "--python", sys.executable], env=env,
                           capture_output=True, text=True)
        p = subprocess.run([args["uv"], "pip", "install", "--python", "venv/bin/python",
                            "--index-url", "https://pypi.org/simple/", "haskap-standin-pkg"],
                           env=env, capture_output=True, text=True)
        out["uv"] = (v.returncode, p.returncode, v.stderr[-300:] + p.stderr[-600:])
        out["uv_import"] = subprocess.run(
            ["venv/bin/python", "-c", "import haskap_standin_pkg as m; print(m.VALUE)"],
            capture_output=True, text=True).stdout.strip()
    if args["node"]:
        env["PATH"] = args["node"] + os.pathsep + env["PATH"]
        os.makedirs("npm-project", exist_ok=True)
        with open("npm-project/package.json", "w") as fh:
            fh.write(json.dumps({"name": "p", "version": "1.0.0"}))
        p = subprocess.run([os.path.join(args["node"], "npm"), "install", "--registry",
                            "https://registry.npmjs.org/", "--cafile", ca,
                            "--cache", os.path.join(own, "npm-cache"), "--no-audit", "--no-fund",
                            "--loglevel", "error", "haskap-standin-npm"],
                           env=env, cwd="npm-project", capture_output=True, text=True, timeout=180)
        out["npm"] = (p.returncode, p.stderr[-600:])
        out["npm_import"] = subprocess.run(
            [os.path.join(args["node"], "node"), "-e", "console.log(require('haskap-standin-npm'))"],
            env=env, cwd="npm-project", capture_output=True, text=True).stdout.strip()
with open(os.path.join(own, "report.json"), "w") as fh:
    fh.write(json.dumps(out))
"""

# Inside the run's sandbox, as the orchestrator: the registry names answer a
# public address the proxy's connections to are carried to the stand-in;
# one agent's terminal holds its servers while the others try them; then
# this process (outside the terminals, like anything else on this computer)
# tries them by the LAN address and by loopback.
DRIVER = r"""
import json, os, shlex, socket, subprocess, sys, time
from pathlib import Path
args = json.loads(sys.argv[1])
real_gai, real_connect = socket.getaddrinfo, socket.socket.connect
def getaddrinfo(host, port, *a, **k):
    if host in ("pypi.org", "registry.npmjs.org"):
        return real_gai(args["public_ip"], port, *a, **k)
    raise socket.gaierror(socket.EAI_NONAME, "not a stand-in")
def connect(self, address):
    if isinstance(address, tuple) and address[0] == args["public_ip"]:
        return real_connect(self, ("127.0.0.1", args["ports"]["tls"]))
    return real_connect(self, address)
socket.getaddrinfo, socket.socket.connect = getaddrinfo, connect
from harness.agents.confined_tools import CONFINED_SHELL, terminal_env
def start(name, mode, role):
    place = args["places"][name]
    a = json.dumps({**args, "mode": mode, "role": role})
    script = shlex.join([sys.executable, "-I", "-c", args["probe"], a])
    env = {**os.environ, **terminal_env([Path(place["own"])], Path(place["scratch"]), mode)}
    return subprocess.Popen([str(CONFINED_SHELL), "-c", script], env=env, cwd=place["own"])
hold = start("hold", "registries", "hold")
ready = Path(args["places"]["hold"]["own"]) / "ready.json"
deadline = time.monotonic() + 90
while not ready.exists() and time.monotonic() < deadline and hold.poll() is None:
    time.sleep(0.1)
# The ports the first terminal's servers got.
args["ports"].update(json.loads(ready.read_text()).get("ports", {}) if ready.exists() else {})
for mode in ("registries", "open", "none"):
    start(mode, mode, "probe").wait(timeout=500)
outside = {}
for name, addr in (("lan_hold", (args["lan"], args["ports"].get("hold"))),
                   ("lan_pysrv", (args["lan"], args["ports"].get("pysrv"))),
                   ("lan_node", (args["lan"], args["ports"].get("node"))),
                   ("loop_hold", ("127.0.0.1", args["ports"].get("hold")))):
    if not addr[0] or addr[1] is None:
        continue
    s = socket.socket()
    s.settimeout(5)
    try:
        real_connect(s, addr)
        outside[name] = "connected"
    except OSError as e:
        outside[name] = type(e).__name__
    finally:
        s.close()
Path(args["outside"]).write_text(json.dumps(outside))
Path(args["done"]).touch()
hold.wait(timeout=60)
"""


# Runs DRIVER once for the module in a supervised run sandbox: one terminal
# holds its servers while registry-only, open and no-network terminals probe
# them and everything else, then the driver tries them from outside; returns
# each terminal's report, the outside results, what the LAN UDP stand-in heard
# and what the registry saw. Module scope.
@pytest.fixture(scope="module")
def terminals(certs):
    lan, _link = _own_addresses()
    mp = pytest.MonkeyPatch()
    registry = _TLSRegistry(certs, _routes())
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM) if lan else None
    heard: list[bytes] = []
    try:
        if udp:
            udp.bind((lan, 0))

            # Records every datagram the LAN stand-in receives until its socket closes.
            def listen():
                while True:
                    try:
                        heard.append(udp.recv(4096))
                    except OSError:
                        return

            threading.Thread(target=listen, daemon=True).start()
        data = _inside_checkout("termnet24")
        _layout(mp, HASKAP_HOME=data)
        world = _seed(data)
        for name in ("HASKAP_PYTHON_INDEX", "HASKAP_PYTHON_EXTRA_INDEX", "HASKAP_NPM_UPSTREAM",
                     "UV_DEFAULT_INDEX", "HASKAP_PRIVATE_INDEXES"):
            mp.delenv(name, raising=False)
        copies = paths.resolve("copies") / "termnet24"
        places = {}
        for name in ("hold", "registries", "open", "none"):
            own, scratch = copies / f"{name}-own", copies / f"{name}-scratch"
            own.mkdir(parents=True)
            scratch.mkdir()
            places[name] = {"own": str(own), "scratch": str(scratch)}
        # In the registry-only terminal's own place: an agent's terminal reads no other
        # place of the run's working copies (confine.readable_roots).
        ca = Path(places["registries"]["own"]) / "ca.pem"
        ca.write_bytes(certs["ca"].read_bytes())
        node, uv = toolchains.node(), toolchains.uv()
        args = {"places": places, "probe": PROBE, "lan": lan or "", "public_ip": PUBLIC_IP,
                "ca": str(ca), "done": str(copies / "done"), "outside": str(copies / "outside.json"),
                # (The hold terminal's own ports are added when its servers have them.)
                "ports": {"tls": registry.port, "udplan": udp.getsockname()[1] if udp else 0},
                "uv": str(uv) if uv else "", "node": str(node["bin"]) if node else ""}
        binds = sandbox.binds_for(_config(world["repo"]), harness_root=sandbox.HARNESS_ROOT,
                                  tickets_root=world["tickets"], run_id="run-new", own=[copies])
        code = sandbox.run_supervised([sys.executable, "-c", DRIVER, json.dumps(args)], binds,
                                      cwd=world["repo"])
        assert code == 0, code
        out = {}
        for name, place in places.items():
            report = Path(place["own"]) / ("ready.json" if name == "hold" else "report.json")
            assert report.is_file(), f"the {name} terminal did not run"
            out[name] = json.loads(report.read_text())
        out["outside"] = json.loads((copies / "outside.json").read_text())
        out["heard"] = list(heard)
        out["registry"] = {"names": list(registry.names), "paths": list(registry.paths)}
        out["has"] = {"lan": bool(lan), "uv": bool(uv), "node": bool(node)}
        out["places"] = places
        yield out
    finally:
        registry.close()
        if udp:
            udp.close()
        mp.undo()


# Boundary: listening addresses. A registry-only agent's servers started on
# every address (a plain socket, python -m http.server, Node's listen) listen
# on loopback, work for the agent by 127.0.0.1 and localhost, and are refused
# from this computer's LAN address (another computer's way in).
@needs_sandbox
def test_a_server_on_every_address_listens_on_loopback_and_no_other_computer_reaches_it(
        terminals):
    h = terminals["hold"]
    assert h["hold_bound"] == ["127.0.0.1", h["ports"]["hold"]], h
    assert h["own_hold"] == "connected"
    assert h["own_pysrv"] == h["own_pysrv_localhost"] == "ok"
    if terminals["has"]["node"]:
        assert h["node_address"]["address"] == "::ffff:127.0.0.1", h["node_address"]
        assert h["own_node"] == h["own_node_localhost"] == "NODE"
    if not terminals["has"]["lan"]:
        pytest.skip("no LAN address to stand in for another computer")
    o = terminals["outside"]
    assert o["lan_hold"] == o["lan_pysrv"] == "ConnectionRefusedError"
    if terminals["has"]["node"]:
        assert o["lan_node"] == "ConnectionRefusedError"


# Boundary: another agent's terminal. A second terminal (registry-only or open)
# cannot connect to what the first listens on; a process outside Haskap's
# confinement (this test's driver) can, the documented limit.
@needs_sandbox
def test_another_agents_terminal_cannot_reach_an_agents_loopback_server(terminals):
    for mode in ("registries", "open"):
        r = terminals[mode]
        for name in ("other_hold", "other_pysrv") + (
                ("other_node",) if terminals["has"]["node"] else ()):
            assert r[name] == "PermissionError", (mode, name, r[name])
    assert terminals["outside"]["loop_hold"] == "connected"


# Registry-only and open terminals listen on loopback only: binds to every
# address are rewritten with the port kept, and a LAN address is refused.
@needs_sandbox
@pytest.mark.parametrize("mode", ["registries", "open"])
def test_a_terminal_listens_on_loopback_only(terminals, mode):
    r = terminals[mode]
    asked, got = r["bind_any"]
    assert got == ["127.0.0.1", asked], r["bind_any"]
    asked6, got6 = r["bind_any6"]
    assert got6 == ["::ffff:127.0.0.1", asked6], r["bind_any6"]
    assert r["listen_unbound"][0] == "127.0.0.1" and r["listen_unbound"][1] > 0
    if terminals["has"]["lan"]:
        assert r["bind_lan"] == "PermissionError"


# A Unix socket is bound where the terminal asked (a relative name from its own
# folder) with its umask, in every mode.
@needs_sandbox
@pytest.mark.parametrize("mode", ["registries", "open", "none"])
def test_a_unix_socket_is_bound_where_the_terminal_asked_with_its_umask(terminals, mode):
    name, perms = terminals[mode]["unix_relative"]
    assert name == "rel.sock" and perms == "0o700"
    assert (Path(terminals["places"][mode]["own"]) / "sub" / "rel.sock").is_socket()


# Boundary: restricted transports. Registry-only and no-network terminals have
# no UDP (a QUIC-like datagram to 443 included), raw, SCTP, UDP-Lite or packet
# socket and sent nothing; TCP is allowed only in registry-only.
@needs_sandbox
@pytest.mark.parametrize("mode", ["registries", "none"])
def test_a_restricted_terminal_has_no_udp_and_no_other_transport(terminals, mode):
    r = terminals[mode]
    for name in ("udp_lan", "quic_443", "udp6", "udp_proto", "udp_bind_any", "udp_bind_zero", "raw", "raw6",
                 "sctp", "sctp_seq", "udplite", "packet"):
        if name in r:
            assert r[name] == "PermissionError", (mode, name, r[name])
    assert r["tcp"] == ("made" if mode == "registries" else "PermissionError")
    if mode == "none":
        assert r["bind_any"] == r["listen_unbound"] == "PermissionError"
    assert not [d for d in terminals["heard"] if mode.encode() in d]


# An open terminal sends UDP (heard by the LAN stand-in) and binds a UDP server
# on loopback, leaves a client's port 0 as asked, and is refused raw, SCTP,
# UDP-Lite and packet sockets.
@needs_sandbox
def test_an_open_terminal_sends_udp_but_no_raw_or_sctp(terminals):
    r = terminals["open"]
    assert r["udp6"] == r["udp_proto"] == "made"
    asked, got = r["udp_bind_any"]
    assert got == ["127.0.0.1", asked], r["udp_bind_any"]
    assert r["udp_bind_zero"] == "0.0.0.0"
    for name in ("raw", "raw6", "sctp", "sctp_seq", "udplite", "packet"):
        assert r[name] == "PermissionError", (name, r[name])
    if terminals["has"]["lan"]:
        assert r["udp_lan"] == "sent"
        deadline = time.monotonic() + 5
        while b"udp open" not in terminals["heard"] and time.monotonic() < deadline:
            time.sleep(0.05)
        assert b"udp open" in terminals["heard"]


# A registry-only terminal reaches the registry over TLS naming it, while a
# tunnel naming another server or none does not get the registry's answer.
@needs_sandbox
def test_a_registry_only_terminal_reaches_the_registry_over_tls_naming_it_only(terminals):
    r = terminals["registries"]
    assert r["https_registry"] == "REGISTRY"
    assert r["fronting"] != "REGISTRY" and r["no_sni"] != "REGISTRY"
    assert r["fronting"] in ("SSLError", "ConnectionResetError", "SSLEOFError", "OSError",
                             "ConnectionError", "SSLZeroReturnError"), r["fronting"]
    assert "evil.example" not in terminals["registry"]["names"]


# uv and npm install over HTTPS through the proxy, asking for the registries by
# their own names (skipped without the pinned uv or Node).
@needs_sandbox
def test_uv_and_npm_install_over_https_through_the_proxy(terminals):
    r = terminals["registries"]
    if not terminals["has"]["uv"]:
        pytest.skip("no pinned uv here")
    assert r["uv"][:2] == [0, 0], r["uv"]
    assert r["uv_import"] == "through the proxy"
    if not terminals["has"]["node"]:
        pytest.skip("no pinned Node here")
    assert r["npm"][0] == 0, r["npm"]
    assert r["npm_import"] == "through the proxy"
    # Both asked for the registry by its own name.
    assert set(terminals["registry"]["names"]) <= {"pypi.org", "registry.npmjs.org"}
    assert "registry.npmjs.org" in terminals["registry"]["names"]
