# tests/security/test_terminal_net_boundaries.py
# Purpose: Checks the terminal network's remaining boundaries: the server name
#   inside a registry tunnel, where a terminal may listen, and the supervisor's own
#   copy of a checked socket.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Stand-ins only: a TLS registry this test serves on loopback (its own CA,
# names reached through the proxy by a stand-in resolver and connect routing),
# UDP and TCP stand-ins on this computer's own LAN address (for "another
# computer"). Nothing leaves the
# computer and no real local service is connected to. Ports: each server binds
# port 0 and reports the port the kernel gave it; a bind that must ask for a
# port number holds that number bound until the bind is made.
# - The proxy (terminal_net.AllowListProxy): a CONNECT tunnel carries TLS whose
#   ClientHello names the tunnel's own host (SNI), once, and asks for no
#   encrypted ClientHello; fronting (an allowed host, another server name), no
#   name, ECH or ESNI, two names, or anything not TLS is closed with nothing
#   sent upstream. A fragmented ClientHello and a configured index named by an
#   address literal (no SNI, as clients send none) still work.
# - The connect, bind and listen checks act on the supervisor's own copy of the
#   socket: a thread swapping a checked netlink socket for an internet one
#   reaches nothing.

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import os
import socket
import ssl
import subprocess
import sys
import tarfile
import threading
import time
import zipfile

import pytest

from harness.runtime import confine, terminal_net
from tests.security.test_terminal_net import (
    PUBLIC_IP,
    _route,
)
from tests.support.research_standin import resolve

# ------------------------------------------------------------------ stand-ins

# Returns the file name and bytes of a minimal pure-Python wheel
# (haskap_standin_pkg) with a valid RECORD.
def _wheel() -> tuple[str, bytes]:
    name, ver = "haskap_standin_pkg", "1.0"
    files = {f"{name}/__init__.py": b"VALUE = 'through the proxy'\n",
             f"{name}-{ver}.dist-info/METADATA":
                 b"Metadata-Version: 2.1\nName: haskap-standin-pkg\nVersion: 1.0\n",
             f"{name}-{ver}.dist-info/WHEEL":
                 b"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n"}
    record = "".join(
        f"{p},sha256={base64.urlsafe_b64encode(hashlib.sha256(b).digest()).rstrip(b'=').decode()},"
        f"{len(b)}\n" for p, b in files.items()) + f"{name}-{ver}.dist-info/RECORD,,\n"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for p, b in {**files, f"{name}-{ver}.dist-info/RECORD": record.encode()}.items():
            z.writestr(p, b)
    return f"{name}-{ver}-py3-none-any.whl", buf.getvalue()


# Returns PEP 503 index routes serving the stand-in wheel with its sha256.
def _index_routes() -> dict:
    fname, data = _wheel()
    digest = hashlib.sha256(data).hexdigest()
    page = (f'<!doctype html><html><body><a href="/files/{fname}#sha256={digest}">{fname}</a>'
            "</body></html>").encode()
    return {"/simple/": (200, "text/plain", b"INDEX"),
            "/simple/haskap-standin-pkg/": (200, "text/html", page),
            f"/files/{fname}": (200, "application/octet-stream", data)}


# Returns npm registry routes for a stand-in package and its tarball (sha1 and
# sha512 integrity), with the tarball URL under `base`.
def _npm_routes(base: str) -> dict:
    pkg = json.dumps({"name": "haskap-standin-npm", "version": "1.0.0",
                      "main": "index.js"}).encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for name, data in (("package/package.json", pkg),
                           ("package/index.js", b"module.exports = 'through the proxy';\n")):
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o644
            t.addfile(info, io.BytesIO(data))
    tgz = buf.getvalue()
    tar_path = "/haskap-standin-npm/-/haskap-standin-npm-1.0.0.tgz"
    doc = {"name": "haskap-standin-npm", "dist-tags": {"latest": "1.0.0"},
           "versions": {"1.0.0": {
               "name": "haskap-standin-npm", "version": "1.0.0", "main": "index.js",
               "dist": {"tarball": base + tar_path, "shasum": hashlib.sha1(tgz).hexdigest(),
                        "integrity": "sha512-" + base64.b64encode(
                            hashlib.sha512(tgz).digest()).decode()}}}}
    return {"/haskap-standin-npm": (200, "application/json", json.dumps(doc).encode()),
            tar_path: (200, "application/octet-stream", tgz)}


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
        "extendedKeyUsage=serverAuth\n", encoding="utf-8")
    for cmd in (["req", "-x509", *ec, "-keyout", "ca.key", "-out", "ca.pem", "-days", "2",
                 "-subj", "/CN=Haskap stand-in CA",
                 "-addext", "basicConstraints=critical,CA:TRUE",
                 "-addext", "keyUsage=critical,keyCertSign,cRLSign",
                 "-addext", "subjectKeyIdentifier=hash"],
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
    script.write_text(RACE_PROBE, encoding="utf-8")
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path)}
    try:
        got = subprocess.run([sys.executable, "-I", str(confine.CONFINE_PY),
                              "--registries", "http://127.0.0.1:9", "--write", str(tmp_path),
                              "--", sys.executable, "-I", str(script), str(race), "8"],
                             env=env, cwd=tmp_path, capture_output=True, text=True, timeout=60,
                             check=False)
    finally:
        srv.close()
    assert got.returncode == 0, got.stderr[-500:]
    assert got.stdout.strip() == "0" and accepted == []
