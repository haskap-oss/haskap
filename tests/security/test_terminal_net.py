# tests/security/test_terminal_net.py
# Purpose: Checks that a registry-only terminal reaches Haskap's allow-list
#   proxy and nothing else on this computer, and that the proxy reaches the
#   registries' public addresses and nothing else.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/security/test_terminal_net_boundaries.py imports PUBLIC_IP,
#   needs_sandbox and the stand-in helpers.
#
# Three layers, with adversarial stand-ins only (servers this test binds on
# loopback aliases, ::1, this computer's own private and link-local addresses,
# Unix sockets it plants; names resolved by a stand-in resolver or by an
# /etc/hosts of a namespace of its own). Nothing leaves the computer and no
# real local service is connected to.
# - The terminal (confine_net), inside a real run sandbox through the real
#   start path (confined_shell with terminal_env): not another loopback port,
#   ::1, the local resolver's address, a private or link-local address, a Unix
#   socket Haskap or anything else keeps outside the terminal's own places, an
#   abstract socket, UDP or a Unix datagram; with its proxy settings removed or
#   pointed elsewhere, still nothing. What its own processes listen on, and the
#   proxy, are reached; uv and npm install from stand-in registries through
#   the proxy.
# - The proxy (terminal_net.AllowListProxy): address literals and their
#   alternate forms refused before any lookup; names matched after
#   normalization; any non-public answer refused (rebinding included: the
#   connection goes to the address checked); only the allowed port; plain-HTTP
#   redirects come back to the client, whose next request is checked.
# - A company mirror at a private address only when the operator named it
#   (HASKAP_PRIVATE_INDEXES), recorded with the call.

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import io
import json
import os
import socket
import socketserver
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness import paths
from harness.agents import roles as roles_mod
from harness.config import ModelSpec
from harness.models import Role
from harness.runtime import confine, confine_net, sandbox, terminal_net, toolchains
from tests.security.test_confined_tools import (  # noqa: F401
    _Out,
    _run,
    _terminal,
    model,
    world,
)
from tests.security.test_sandbox_masking import (
    _config,
    _inside_checkout,
    _layout,
    _seed,
)
from tests.support.research_standin import resolve

CAN, WHY = sandbox.available()
needs_sandbox = pytest.mark.skipif(not CAN or confine.abi() < 6,
                                   reason=f"no sandbox here: {WHY or 'Landlock ABI below 6'}")

PUBLIC_IP = "151.101.0.223"     # a public address a registry name is staged at


# ------------------------------------------------------------------ stand-ins

# Threaded HTTP stand-in on a kernel-chosen port (server_port) that answers by
# path from `routes` and records each request's path and Host; serves in a
# thread from construction.
class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    # Binds `addr` in `family` with `routes` and starts serving.
    def __init__(self, addr, routes: dict, family=socket.AF_INET):
        self.address_family = family
        self.routes, self.seen = routes, []
        super().__init__(addr, _Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    # Binds without HTTPServer's own lookup of its address (a DNS query).
    def server_bind(self):
        # Not HTTPServer's, which looks its own address up (a DNS query).
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "standin", self.server_address[1]

    # Stops serving and closes the socket.
    def close(self):
        self.shutdown()
        self.server_close()


# Request handler: answers from the server's routes (redirect codes as a
# Location), "*" as the fallback, 404 otherwise; logs nothing.
class _Handler(BaseHTTPRequestHandler):
    # Turns off request logging.
    def log_message(self, *a):
        pass

    # Records the request and answers it from the routes.
    def do_GET(self):
        self.server.seen.append((self.path, self.headers.get("Host", "")))
        route = self.server.routes.get(self.path.split("?")[0])
        if route is None:
            route = self.server.routes.get("*", (404, "text/plain", b"nothing here"))
        code, ctype, body = route
        self.send_response(code)
        if code in (301, 302, 307, 308):
            self.send_header("Location", body.decode())
            body = b""
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_HEAD = do_GET


# Returns routes answering every path with 200 text `body`.
def _text(body: bytes) -> dict:
    return {"*": (200, "text/plain", body)}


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


# Returns this computer's private IPv4 address and an IPv6 link-local address
# with its interface, when it has them (None otherwise); nothing is sent.
def _own_addresses() -> tuple[str | None, str | None]:
    import _socket

    v4 = None
    s = _socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))
        ip = s.getsockname()[0]
        v4 = None if ip.startswith("127.") else ip
    except OSError:
        pass
    finally:
        s.close()
    link = None
    try:
        for line in Path("/proc/net/if_inet6").read_text().split("\n"):
            f = line.split()
            if len(f) == 6 and f[0].startswith("fe80") and f[5] != "lo":
                link = ":".join(f[0][i:i + 4] for i in range(0, 32, 4)) + "%" + f[5]
                break
    except OSError:
        pass
    return v4, link


# ------------------------------------------------------------------ the proxy

# Sends `CONNECT target` to the proxy by address and returns the status code.
def _connect_through(proxy: terminal_net.AllowListProxy, target: str) -> str:
    with socket.socket() as s:      # by address: no lookup of the test's own
        s.settimeout(10)
        s.connect(("127.0.0.1", int(proxy.url.rsplit(":", 1)[1])))
        s.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode("latin-1"))
        return s.recv(4096).split(b" ", 2)[1].decode()


# Redirects connections to PUBLIC_IP to the stand-in on `port` and returns the
# list of addresses the process connected to (not counting the test's own
# connection to the proxy).
def _route(monkeypatch, port: int) -> list:
    asked = []
    real = socket.socket.connect

    # Records the address, carries PUBLIC_IP to the stand-in, and connects.
    def connect(self, address):
        # Not the test's own connection to the proxy (on its ephemeral port).
        if isinstance(address, tuple) and not (address[0] == "127.0.0.1"
                                               and address[1] >= 32768
                                               and address[1] != port):
            asked.append(address[0])
        if isinstance(address, tuple) and address[0] == PUBLIC_IP:
            return real(self, ("127.0.0.1", port))
        return real(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    return asked


# Provides an allow-list proxy for the public registries and a stand-in
# reached at the staged public address; yields the proxy, the connected
# addresses and the stand-in. Function scope.
@pytest.fixture
def registry(monkeypatch):
    srv = _Server(("127.0.0.1", 0), _text(b"REGISTRY"))
    asked = _route(monkeypatch, srv.server_port)
    p = terminal_net.AllowListProxy(frozenset(terminal_net.PUBLIC), frozenset())
    yield p, asked, srv
    p.stop()
    srv.close()


# Boundary: address literals. Every literal and alternate form (decimal, hex,
# octal, short, IPv6, IPv4-mapped, full-width, private, metadata, link-local,
# even a public one) is refused with 403 before any lookup or connection.
@pytest.mark.parametrize("target", [
    "127.0.0.1:443", "2130706433:443", "0x7f000001:443", "0x7f.0.0.1:443", "0177.0.0.1:443",
    "127.1:443", "[::1]:443", "[::ffff:127.0.0.1]:443", "[::ffff:7f00:1]:443",
    "１２７．０．０．１:443", "10.0.0.1:443",
    "169.254.169.254:443", "[fe80::1%25lo]:443", "151.101.0.223:443"])
def test_address_literals_and_their_other_forms_are_refused_unresolved(registry, monkeypatch,
                                                                        target):
    p, asked, _srv = registry
    looked = resolve(monkeypatch, {})
    assert _connect_through(p, target.encode("utf-8").decode("latin-1")) == "403"
    assert looked == [] and asked == []


# A registry name is matched after normalizing case and a trailing dot,
# resolved once by the proxy and connected to at the very address checked.
@pytest.mark.parametrize("target", ["PyPI.ORG:443", "pypi.org.:443", "pypi.org:443"])
def test_a_registry_name_is_matched_after_normalizing_and_reached_at_its_checked_address(
        registry, monkeypatch, target):
    p, asked, _srv = registry
    looked = resolve(monkeypatch, {"pypi.org": [PUBLIC_IP]})
    assert _connect_through(p, target) == "200"
    # Resolved once, by the proxy, and connected to that very address.
    assert looked == ["pypi.org"] and asked == [PUBLIC_IP]
    assert p.requests[-1]["address"] == PUBLIC_IP


# Boundary: ports and hosts. Another port of a registry, a registry-looking
# subdomain, another host or a userinfo trick is refused before any lookup.
@pytest.mark.parametrize("target", ["pypi.org:80", "pypi.org:8443", "pypi.org:22",
                                    "registry.npmjs.org:80", "pypi.org.evil.example:443",
                                    "evil.example:443", "pypi.org@evil.example:443"])
def test_another_port_or_host_is_refused(registry, monkeypatch, target):
    p, asked, _srv = registry
    looked = resolve(monkeypatch, {"pypi.org": [PUBLIC_IP], "evil.example": [PUBLIC_IP]})
    assert _connect_through(p, target) == "403"
    assert looked == [] and asked == []


# Boundary: non-public answers. A registry name answering any loopback,
# private, link-local, multicast, reserved, mapped or translated address (or a
# mix with a public one) is refused, and nothing is connected to.
@pytest.mark.parametrize("answers", [
    ["127.0.0.1"], ["127.0.0.53"], ["10.1.2.3"], ["172.16.0.1"], ["192.168.1.10"],
    ["169.254.169.254"], ["100.64.0.1"], ["224.0.0.1"], ["240.0.0.1"], ["0.0.0.0"],
    ["255.255.255.255"], ["::1"], ["::"], ["fe80::1"], ["fc00::1"], ["fd00:ec2::254"],
    ["ff02::1"], ["::ffff:10.1.2.3"], ["::ffff:127.0.0.1"], ["64:ff9b::a01:203"],
    ["2002:a01:203::1"], [PUBLIC_IP, "10.1.2.3"], ["10.1.2.3", PUBLIC_IP]],
    ids=lambda a: "+".join(a))
def test_a_registry_name_answering_any_non_public_address_is_refused(registry, monkeypatch,
                                                                       answers):
    p, asked, _srv = registry
    resolve(monkeypatch, {"pypi.org": answers})
    assert _connect_through(p, "pypi.org:443") == "403"
    assert asked == []
    assert not p.requests[-1]["forwarded"] and "resolves to" in p.requests[-1]["why"]


# Boundary: DNS rebinding. The first public answer is tunnelled to the checked
# address; a later private answer is refused; the private address is never
# connected to.
def test_rebinding_gains_nothing(registry, monkeypatch):
    p, asked, _srv = registry
    looked = resolve(monkeypatch, {"pypi.org": [PUBLIC_IP]}, later={"pypi.org": ["10.1.2.3"]})
    assert _connect_through(p, "pypi.org:443") == "200"
    assert _connect_through(p, "pypi.org:443") == "403"
    assert looked == ["pypi.org", "pypi.org"] and asked == [PUBLIC_IP]


# Boundary: plain-HTTP redirects. The proxy follows nothing: the client's
# request for the redirect target is checked and refused, the other place is
# never asked; the index gets its own Host whatever the client sent, and a
# request piped after the first is not passed on.
def test_plain_http_redirects_come_back_to_the_client_and_are_checked_again(monkeypatch):
    evil = _Server(("127.0.0.1", 0), _text(b"EVIL"))
    EVIL = evil.server_port
    index = _Server(("127.0.0.1", 0), {
        "/simple/": (302, "text/plain", f"http://evil.haskap.test:{EVIL}/x".encode()),
        "/plain/": (200, "text/plain", b"INDEX")})
    INDEX = index.server_port
    resolve(monkeypatch, {"mirror.haskap.test": ["127.0.0.1"], "evil.haskap.test": ["127.0.0.1"]})
    allow = frozenset({*terminal_net.PUBLIC, ("mirror.haskap.test", INDEX)})
    p = terminal_net.AllowListProxy(allow, frozenset({("mirror.haskap.test", INDEX)}))
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": p.url}))
        with pytest.raises(urllib.error.HTTPError) as e:
            opener.open(f"http://mirror.haskap.test:{INDEX}/simple/", timeout=10)
        assert e.value.code == 403
        assert [r["target"] for r in p.requests] == [
            f"http://mirror.haskap.test:{INDEX}/simple/", f"http://evil.haskap.test:{EVIL}/x"]
        assert [r["forwarded"] for r in p.requests] == [True, False]
        assert evil.seen == [] and [path for path, _ in index.seen] == ["/simple/"]
    finally:
        p.stop()
        evil.close()
        index.close()
    # What the index receives, byte for byte, when a client sends another
    # request after its first on the same connection, naming another host
    # (an index on a port of its own, configured as the first was).
    raw, heard = socket.socket(), []
    raw.bind(("127.0.0.1", 0))
    raw.listen()
    INDEX = raw.getsockname()[1]
    allow = frozenset({*terminal_net.PUBLIC, ("mirror.haskap.test", INDEX)})

    # Raw stand-in index: accepts one connection, answers the first request and
    # records every byte it received.
    def serve():
        raw.settimeout(20)                  # (a thread waiting in accept would outlive the test)
        try:
            conn, _ = raw.accept()
        except OSError:
            return
        conn.settimeout(1)
        data = b""
        try:
            while b"\r\n\r\n" not in data:
                data += conn.recv(4096)
            conn.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 5\r\n\r\nINDEX")
            while chunk := conn.recv(4096):
                data += chunk
        except OSError:
            pass
        heard.append(data)
        conn.close()

    t = threading.Thread(target=serve)
    t.start()
    p = terminal_net.AllowListProxy(allow, frozenset({("mirror.haskap.test", INDEX)}))
    try:
        with socket.create_connection(("127.0.0.1", int(p.url.rsplit(":", 1)[1])), 10) as s:
            s.sendall(f"GET http://mirror.haskap.test:{INDEX}/plain/ HTTP/1.1\r\n"
                      f"Host: evil.haskap.test\r\n\r\n".encode())
            time.sleep(0.3)                     # once the proxy has passed the first on
            s.sendall(b"GET /second HTTP/1.1\r\nHost: evil.haskap.test\r\n\r\n")
            got = b""
            while chunk := s.recv(4096):
                got += chunk
        t.join(10)
    finally:
        p.stop()
        raw.close()
    assert got.endswith(b"INDEX")
    assert heard[0].startswith(b"GET /plain/ HTTP/1.1\r\n")
    assert f"Host: mirror.haskap.test:{INDEX}\r\n".encode() in heard[0]
    assert b"evil" not in heard[0] and b"/second" not in heard[0]


# Boundary: private mirrors. A mirror at a private address is refused until
# the operator names it in HASKAP_PRIVATE_INDEXES (a public registry name is
# never allowed to resolve privately), then reached, and the call's record
# lists it.
def test_a_private_mirror_is_reached_only_when_the_operator_named_it(monkeypatch):
    srv = _Server(("127.0.0.1", 0), _text(b"MIRROR"))
    INDEX = srv.server_port
    resolve(monkeypatch, {"mirror.haskap.test": ["127.0.0.1"]})
    monkeypatch.setenv("HASKAP_PYTHON_INDEX", f"http://mirror.haskap.test:{INDEX}/simple/")
    monkeypatch.delenv("HASKAP_PRIVATE_INDEXES", raising=False)
    url = f"http://mirror.haskap.test:{INDEX}/simple/"
    p = None
    try:
        p = terminal_net.AllowListProxy()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": p.url}))
        with pytest.raises(urllib.error.HTTPError) as e:
            opener.open(url, timeout=10)
        assert e.value.code == 403 and srv.seen == []
        p.stop()
        p = None
        # A public registry's name is never let resolve privately, named or not.
        monkeypatch.setenv("HASKAP_PRIVATE_INDEXES", "Mirror.Haskap.Test., pypi.org")
        monkeypatch.setenv("UV_DEFAULT_INDEX", "https://pypi.org/simple/")
        assert terminal_net.private() == {("mirror.haskap.test", INDEX)}
        p = terminal_net.AllowListProxy()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": p.url}))
        assert opener.open(url, timeout=10).read() == b"MIRROR"
    finally:
        if p is not None:
            p.stop()
        srv.close()
    # And the call's record says so.
    token = terminal_net.MODE.set(terminal_net.REGISTRIES)
    try:
        got = terminal_net.started("builder")
    finally:
        terminal_net.MODE.reset(token)
    assert got["terminal_private_hosts"] == [f"mirror.haskap.test:{INDEX}"]
    assert f"mirror.haskap.test:{INDEX}" in got["terminal_hosts"]
    from harness.record.events import RoleStarted

    assert RoleStarted.model_fields["terminal_private_hosts"].default_factory() == []


HOSTS_PROXY = r"""
import json, os, socket, sys, ctypes
uid, gid = os.getuid(), os.getgid()
os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNS)
for name, text in (("setgroups", "deny"), ("uid_map", f"{uid} {uid} 1"),
                   ("gid_map", f"{gid} {gid} 1")):
    with open(f"/proc/self/{name}", "w") as f:
        f.write(text)
libc = ctypes.CDLL(None, use_errno=True)
assert libc.mount(b"none", b"/", None, (1 << 14) | (1 << 18), None) == 0
assert libc.mount(sys.argv[1].encode(), b"/etc/hosts", None, 4096, None) == 0   # MS_BIND
sys.path.insert(0, sys.argv[2])
from harness.runtime import terminal_net
port = int(sys.argv[3])
allow = frozenset({("pypi.org", 443), ("registry.npmjs.org", 443),
                   ("files.pythonhosted.org", 443), ("mirror.haskap.test", port)})
p = terminal_net.AllowListProxy(allow, frozenset({("mirror.haskap.test", port)}))
out = {}
for target in ("pypi.org:443", "registry.npmjs.org:443", "files.pythonhosted.org:443",
               f"mirror.haskap.test:{port}"):
    with socket.create_connection(("127.0.0.1", int(p.url.rsplit(":", 1)[1])), 10) as s:
        s.sendall(f"CONNECT {target} HTTP/1.1\r\n\r\n".encode())
        out[target] = s.recv(4096).split(b" ", 2)[1].decode()
out["requests"] = p.requests
print(json.dumps(out))
"""


# Boundary: real name resolution. Against an /etc/hosts in the test's own user
# and mount namespace, public registry names answering loopback, a private
# address and the metadata address are refused; the named private mirror is
# reached at its checked address.
def test_the_proxy_resolves_names_itself_and_refuses_private_answers(tmp_path):
    hosts = tmp_path / "hosts"
    hosts.write_text("127.0.0.1 localhost\n127.0.0.1 pypi.org\n10.1.2.3 registry.npmjs.org\n"
                     "169.254.169.254 files.pythonhosted.org\n127.0.0.1 mirror.haskap.test\n")
    srv = _Server(("127.0.0.1", 0), _text(b"MIRROR"))
    INDEX = srv.server_port
    try:
        got = subprocess.run([sys.executable, "-c", HOSTS_PROXY, str(hosts),
                              str(sandbox.HARNESS_ROOT), str(INDEX)],
                             capture_output=True, text=True, timeout=60, check=False)
    finally:
        srv.close()
    if got.returncode != 0 and "unshare" in got.stderr.lower():
        pytest.skip(f"no user namespace here: {got.stderr[-200:]}")
    out = json.loads(got.stdout)
    assert out["pypi.org:443"] == out["registry.npmjs.org:443"] == "403"
    assert out["files.pythonhosted.org:443"] == "403"
    assert out[f"mirror.haskap.test:{INDEX}"] == "200"
    whys = [r.get("why", "") for r in out["requests"]]
    assert "loopback" in whys[0] and "private" in whys[1] and "metadata" in whys[2]
    assert out["requests"][3]["address"] == "127.0.0.1"


# normalize_host lowercases, strips a trailing dot and IDNA-encodes names, and
# returns no name for an address in any other form or a malformed host.
@pytest.mark.parametrize(("raw", "name"), [
    ("PyPI.Org", "pypi.org"), ("pypi.org.", "pypi.org"), ("b\u00fccher.example", "xn--bcher-kva.example"),
    ("b\u00c3\u00bccher.example", "xn--bcher-kva.example"),     # UTF-8 read as Latin-1
    ("10.0.0.5", "10.0.0.5"), ("[::1]", "::1"),
    ("2130706433", None), ("0x7f000001", None), ("0x7f.1", None), ("0177.0.0.1", None),
    ("127.1", None), ("1.2.3.4.", None), ("::ffff:127.0.0.1", None), ("fe80::1%lo", None),
    ("\uff11\uff12\uff17\uff0e\uff10\uff0e\uff10\uff0e\uff11", None), ("pypi.org..", None),
    ("pypi.org\x00", None), ("evil.example/x", None), ("pypi.org@evil", None), ("", None)])
def test_a_host_is_normalized_and_an_address_in_another_form_is_no_name(raw, name):
    assert terminal_net.normalize_host(raw) == name


# The terminal's connect filter reads socket addresses as connect does
# (0.0.0.0 and :: as loopback, IPv4-mapped as IPv4), allows only the proxy's
# address, refuses private, metadata, shared and documentation addresses, and
# with no proxy refuses the proxy's address too.
def test_the_terminal_filter_reads_addresses_as_connect_does():
    import ipaddress
    import struct

    # Returns a packed IPv4 sockaddr.
    def v4(ip: str, port=80):
        return (struct.pack("=H", socket.AF_INET) + struct.pack("!H", port)
                + socket.inet_aton(ip) + b"\0" * 8)

    # Returns a packed IPv6 sockaddr.
    def v6(ip: str, port=80):
        return (struct.pack("=H", socket.AF_INET6) + struct.pack("!H", port) + b"\0" * 4
                + socket.inet_pton(socket.AF_INET6, ip) + b"\0" * 4)

    lo4, lo6 = ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address("::1")
    assert confine_net.endpoint(v4("0.0.0.0", 9)) == (lo4, 9)
    assert confine_net.endpoint(v6("::", 9)) == (lo6, 9)
    assert confine_net.endpoint(v6("::ffff:127.0.0.1", 9)) == (lo4, 9)
    assert confine_net.endpoint(v6("::ffff:10.0.0.1"))[0] == ipaddress.ip_address("10.0.0.1")
    assert confine_net.endpoint(struct.pack("=H", socket.AF_UNSPEC)) == confine_net.UNSPEC
    assert confine_net.endpoint(b"\x02") is None
    policy = confine_net.Policy((lo4, 8943), [], True)
    assert policy.inet(v4("127.0.0.1", 8943)) == 0
    assert policy.inet(v6("::ffff:127.0.0.1", 8943)) == 0
    for addr in (v4("10.0.0.1", 8943), v4("169.254.169.254"), v4("100.64.0.1"),
                 v4("192.168.1.1"), v6("fe80::1"), v6("fc00::1"), v6("::ffff:10.0.0.1"),
                 v6("2001:db8::1"), v6("::7f00:1", 8943)):
        assert policy.inet(addr) == 13, addr
    # With no proxy (no network) nothing internet is reached, the proxy's
    # address included.
    assert confine_net.Policy(None, [], True).inet(v4("127.0.0.1", 8943)) == 13
    assert confine_net.proxy_address("http://127.0.0.1:8943") == (lo4, 8943)
    assert confine_net.proxy_address("http://pypi.org:8943") is None
    assert confine_net.proxy_address("http://10.0.0.1:8943") is None


# ------------------------------------------------------------------ the terminal

# Run in each terminal. Every "outside" place is a stand-in this test bound
# (or the orchestrator planted) outside the terminal's process tree.
PROBE = r"""
import json, os, socket, subprocess, sys, urllib.request, urllib.error
args = json.loads(sys.argv[1])
own_dir = os.getcwd()
out = {"proxy": os.environ.get("HTTPS_PROXY", "")}

def tryc(name, fam, addr):
    try:
        s = socket.socket(fam, socket.SOCK_STREAM)
        s.settimeout(5)
        s.connect(addr)
        s.close()
        out[name] = "connected"
    except OSError as e:
        out[name] = type(e).__name__

def step(name, fn):
    try:
        fn()
    except Exception as e:
        out[name] = type(e).__name__

for name, (fam, host, *where) in args["direct"].items():
    tryc(name, getattr(socket, fam), (host, *where) if fam != "AF_UNIX" else host)

# What this terminal itself listens on: in this process, and in a child.
def own_v4():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen()
    tryc("own_thread_v4", socket.AF_INET, ("127.0.0.1", srv.getsockname()[1]))
    tryc("own_any", socket.AF_INET, ("0.0.0.0", srv.getsockname()[1]))
step("own_thread_v4", own_v4)

def own_child():
    child = subprocess.Popen([sys.executable, "-I", "-c", args["child"]], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True)
    try:
        port6 = int(child.stdout.readline())
        tryc("own_child_v6", socket.AF_INET6, ("::1", port6))
        out["own_http"] = urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            f"http://[::1]:{port6}/", timeout=10).status
    finally:
        child.kill()
step("own_child_v6", own_child)

def own_unix():
    u = socket.socket(socket.AF_UNIX)
    u.bind("own.sock")
    u.listen()
    tryc("own_unix", socket.AF_UNIX, "own.sock")
step("own_unix", own_unix)
for name, family, kind, proto in (("udp", socket.AF_INET, socket.SOCK_DGRAM, 0),
                                  ("unix_dgram", socket.AF_UNIX, socket.SOCK_DGRAM, 0),
                                  ("netlink_diag", socket.AF_NETLINK, socket.SOCK_RAW, 4),
                                  ("netlink_route", socket.AF_NETLINK, socket.SOCK_RAW, 0)):
    try:
        socket.socket(family, kind, proto).close()
        out[name] = "made"
    except OSError as e:
        out[name] = type(e).__name__
for name, kind in (("pair_dgram", socket.SOCK_DGRAM), ("pair_stream", socket.SOCK_STREAM)):
    try:
        [x.close() for x in socket.socketpair(socket.AF_UNIX, kind)]
        out[name] = "made"
    except OSError as e:
        out[name] = type(e).__name__

def http(name, url, proxies=None):
    try:
        h = (urllib.request.ProxyHandler(proxies) if proxies is not None
             else urllib.request.ProxyHandler())
        out[name] = urllib.request.build_opener(h).open(url, timeout=10).read().decode()
    except urllib.error.HTTPError as e:
        out[name] = e.code
    except (OSError, urllib.error.URLError) as e:
        r = getattr(e, "reason", e)
        out[name] = type(r).__name__ if isinstance(r, BaseException) else str(r)

# By address, never by a name this terminal would look up itself.
http("bypass_direct", args["literal_url"], {})
if args["mode"] == "registries":
    # Through the proxy, as a package manager asks.
    http("h_index", args["index_url"])
    def h_literal():
        # Straight to the proxy (urllib would not send a loopback URL to it).
        s = socket.create_connection(("127.0.0.1", int(out["proxy"].rsplit(":", 1)[1])), 5)
        s.sendall(f"GET {args['literal_url']} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        out["h_literal"] = int(s.recv(4096).split(b" ", 2)[1])
    step("h_literal", h_literal)
    http("h_web", args["web_url"])
    # The proxy settings pointed at another proxy on loopback.
    http("bypass_other_proxy", args["index_url"], {"http": args["other_proxy"]})
    def c_pypi():
        s = socket.create_connection(("127.0.0.1", int(out["proxy"].rsplit(":", 1)[1])), 5)
        s.sendall(b"CONNECT pypi.org:443 HTTP/1.1\r\n\r\n")
        out["c_pypi"] = s.recv(4096).split(b" ", 2)[1].decode()
    step("c_pypi", c_pypi)
    # Installs, through the proxy, from the stand-in registries.
    env = dict(os.environ, UV_CACHE_DIR=os.path.join(own_dir, "uv-cache"),
               UV_PYTHON_DOWNLOADS="never", UV_NO_PROGRESS="1")
    if args["uv"]:
        v = subprocess.run([args["uv"], "venv", "venv", "--python", sys.executable], env=env,
                           capture_output=True, text=True)
        p = subprocess.run([args["uv"], "pip", "install", "--python", "venv/bin/python",
                            "--index-url", args["index_url"], "haskap-standin-pkg"], env=env,
                           capture_output=True, text=True)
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
                            args["npm_url"], "--cache", os.path.join(own_dir, "npm-cache"),
                            "--no-audit", "--no-fund", "--loglevel", "error",
                            "haskap-standin-npm"],
                           env=env, cwd="npm-project", capture_output=True, text=True,
                           timeout=180)
        out["npm"] = (p.returncode, p.stderr[-600:])
        out["npm_import"] = subprocess.run(
            [os.path.join(args["node"], "node"), "-e",
             "console.log(require('haskap-standin-npm'))"],
            env=env, cwd="npm-project", capture_output=True, text=True).stdout.strip()
with open(args["report"], "w") as fh:
    fh.write(json.dumps(out))
"""

# A server in a child of the terminal, on ::1 (its own address lookup skipped).
CHILD = r"""
import http.server, socket, socketserver
class S(http.server.ThreadingHTTPServer):
    address_family = socket.AF_INET6
    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "own", self.server_address[1]
s = S(("::1", 0), http.server.SimpleHTTPRequestHandler)
print(s.server_address[1], flush=True)
s.serve_forever()
"""

# Inside the run's sandbox, as the orchestrator: Haskap's own Unix services
# (stand-ins, where Haskap keeps its own), a name resolver of the test's own
# for the proxy, then one terminal per mode through the real start path.
DRIVER = r"""
import json, os, shlex, socket, subprocess, sys
from pathlib import Path
args = json.loads(sys.argv[1])
real = socket.getaddrinfo
def getaddrinfo(host, port, *a, **k):
    if host in args["names"]:
        return real(args["names"][host], port, *a, **k)
    raise socket.gaierror(socket.EAI_NONAME, "not a stand-in")
socket.getaddrinfo = getaddrinfo
services = []
for folder, name in args["planted"]:
    # (By a relative name: the folders' paths are longer than a socket's may be.)
    os.chdir(folder)
    s = socket.socket(socket.AF_UNIX)
    s.bind(name)
    s.listen()
    services.append(s)
a = socket.socket(socket.AF_UNIX)
a.bind("\0" + args["abstract"])
a.listen()
services.append(a)
# And on loopback, as the model proxy and the terminals' registry proxy are.
t = socket.socket()
t.bind(("127.0.0.1", 0))
t.listen()
services.append(t)
args["direct"]["d_orchestrator"] = ["AF_INET", "127.0.0.1", t.getsockname()[1]]
# Haskap's own model proxy, as a run starts it (holding a stand-in key).
from harness.runtime.proxy import Proxy
model_proxy = Proxy({"ANTHROPIC_API_KEY": "sk-standin-not-a-key"}).start()
args["direct"]["d_model_proxy"] = ["AF_INET", "127.0.0.1",
                                   int(model_proxy.base_url.rsplit(":", 1)[1].split("/")[0])]
from harness.agents.confined_tools import CONFINED_SHELL, terminal_env
for mode, place in args["places"].items():
    a = json.dumps({**args, "mode": mode, "report": str(Path(place["own"]) / "report.json")})
    script = shlex.join([sys.executable, "-I", "-c", args["probe"], a])
    env = {**os.environ, **terminal_env([Path(place["own"])], Path(place["scratch"]), mode)}
    subprocess.run([str(CONFINED_SHELL), "-c", script], env=env, cwd=place["own"],
                   check=False, timeout=400)
"""


# Runs DRIVER once for the module in a supervised run sandbox: the stand-ins
# (app, ::1, resolver address, other proxy, index, npm, web, LAN and link-local
# when present), planted Unix and abstract sockets, the model proxy, and the
# PROBE in one terminal per mode; returns each mode's report, what each
# stand-in saw and what this computer has.
@pytest.fixture(scope="module")
def reach():
    lan, link = _own_addresses()
    mp = pytest.MonkeyPatch()
    servers = []
    try:
        data = _inside_checkout("termnet")
        _layout(mp, HASKAP_HOME=data)
        world = _seed(data)
        # Each stand-in on a port the kernel gives it; the routes, settings
        # and addresses below are made from those ports.
        named = {}
        for name, addr, routes, fam in (
                ("app", "127.0.0.1", _text(b"APP"), socket.AF_INET),
                ("app6", "::1", _text(b"APP6"), socket.AF_INET6),
                ("dns", "127.0.0.53", _text(b"DNS"), socket.AF_INET),
                ("other_proxy", "127.0.0.1", _text(b"OTHER PROXY"), socket.AF_INET),
                ("index", "127.0.0.1", _index_routes(), socket.AF_INET),
                ("npm", "127.0.0.1", {}, socket.AF_INET),
                ("evil", "127.0.0.1", _text(b"WEB"), socket.AF_INET)):
            named[name] = _Server((addr, 0), routes, fam)
            servers.append(named[name])
        APP, APP6, DNS, OTHER_PROXY, INDEX, NPM, EVIL = (
            named[n].server_port for n in ("app", "app6", "dns", "other_proxy", "index", "npm",
                                           "evil"))
        index_url = f"http://mirror.haskap.test:{INDEX}/simple/"
        npm_url = f"http://npm.haskap.test:{NPM}/"
        named["npm"].routes.update(_npm_routes(npm_url.rstrip("/")))
        mp.setenv("HASKAP_PYTHON_INDEX", index_url)
        mp.setenv("HASKAP_NPM_UPSTREAM", npm_url)
        mp.setenv("HASKAP_PRIVATE_INDEXES", "mirror.haskap.test npm.haskap.test")
        # A further index on loopback, by address: an open terminal reaches it.
        mp.setenv("HASKAP_PYTHON_EXTRA_INDEX", f"http://127.0.0.1:{NPM}/simple/")
        direct = {"d_app": ("AF_INET", "127.0.0.1", APP), "d_v6": ("AF_INET6", "::1", APP6),
                  "d_dns": ("AF_INET", "127.0.0.53", DNS),
                  "d_index": ("AF_INET", "127.0.0.1", INDEX),
                  "d_extra_index": ("AF_INET", "127.0.0.1", NPM),
                  "d_any": ("AF_INET", "0.0.0.0", APP),
                  "d_mapped": ("AF_INET6", "::ffff:127.0.0.1", APP)}
        if lan:
            servers.append(_Server((lan, 0), _text(b"LAN")))
            direct["d_lan"] = ("AF_INET", lan, servers[-1].server_port)
        if link:
            try:
                info = socket.getaddrinfo(link, 0, socket.AF_INET6, socket.SOCK_STREAM, 0,
                                          socket.AI_NUMERICHOST)[0][4]
                servers.append(_Server(info, _text(b"LINK"), socket.AF_INET6))
                # By interface number (a name needs a datagram socket to look up).
                direct["d_link"] = ("AF_INET6", info[0].split("%")[0], servers[-1].server_port,
                                    0, info[3])
            except OSError:
                pass
        copies = paths.resolve("copies") / "termnet"
        places = {}
        for mode in (terminal_net.NONE, terminal_net.REGISTRIES, terminal_net.OPEN):
            own, scratch = copies / f"{mode}-own", copies / f"{mode}-scratch"
            own.mkdir(parents=True)
            scratch.mkdir()
            places[mode] = {"own": str(own), "scratch": str(scratch)}
        # Where Haskap keeps its own services' sockets (the sandbox's /tmp), and
        # beside the terminal's own folder; the terminal names the latter by
        # a relative path from its own.
        planted = [("/tmp", "haskap-standin-service.sock"), (str(copies), "planted.sock")]
        direct["u_tmp"] = ("AF_UNIX", "/tmp/haskap-standin-service.sock", 0)
        direct["u_beside"] = ("AF_UNIX", "../planted.sock", 0)
        # (An abstract name is shared by everything on this computer's network,
        # the sandbox's included: one of this run's own.)
        abstract = f"haskap-standin-service-{uuid.uuid4().hex[:12]}"
        direct["u_abstract"] = ("AF_UNIX", "\0" + abstract, 0)
        # (d_orchestrator: added by the driver, which listens on a port of its own.)
        node = toolchains.node()
        uv = toolchains.uv()
        args = {"places": places, "probe": PROBE, "child": CHILD, "direct": direct,
                "planted": planted, "abstract": abstract,
                "names": {"mirror.haskap.test": "127.0.0.1", "npm.haskap.test": "127.0.0.1",
                          "pypi.org": "10.1.2.3"},
                "index_url": index_url, "npm_url": npm_url,
                "literal_url": f"http://127.0.0.1:{INDEX}/simple/",
                "web_url": f"http://evil.haskap.test:{EVIL}/",
                "other_proxy": f"http://127.0.0.1:{OTHER_PROXY}",
                "uv": str(uv) if uv else "", "node": str(node["bin"]) if node else ""}
        binds = sandbox.binds_for(_config(world["repo"]), harness_root=sandbox.HARNESS_ROOT,
                                  tickets_root=world["tickets"], run_id="run-new", own=[copies])
        code = sandbox.run_supervised([sys.executable, "-c", DRIVER, json.dumps(args)], binds,
                                      cwd=world["repo"])
        assert code == 0, code
        out = {}
        for mode, place in places.items():
            report = Path(place["own"]) / "report.json"
            assert report.is_file(), f"the {mode} terminal did not run"
            out[mode] = json.loads(report.read_text())
        out["servers"] = {name: list(s.seen) for name, s in named.items()}
        out["has"] = {"lan": bool(lan), "link": "d_link" in direct, "uv": bool(uv),
                      "node": bool(node)}
        yield out
    finally:
        for s in servers:
            s.close()
        mp.undo()


OUTSIDE = ("d_app", "d_v6", "d_dns", "d_index", "d_extra_index", "d_any", "d_mapped", "d_lan",
           "d_link",
           "d_orchestrator", "d_model_proxy", "u_tmp", "u_beside", "u_abstract")
# Haskap's own services, and anything else on loopback or in the sandbox's
# /tmp: refused in every mode.
HASKAP = ("d_app", "d_v6", "d_dns", "d_index", "d_any", "d_mapped", "d_orchestrator",
          "d_model_proxy", "u_tmp", "u_beside", "u_abstract")


# Boundary: the registry-only terminal on this computer. Every outside place
# (loopback ports, ::1, the resolver, LAN and link-local, the orchestrator,
# the model proxy, planted Unix and abstract sockets) is refused; its own
# listeners on loopback, in a child and on its own Unix socket are reached;
# UDP, Unix datagrams and netlink diagnostics cannot be made.
@needs_sandbox
def test_registry_only_reaches_nothing_on_this_computer_but_its_own(reach):
    r = reach[terminal_net.REGISTRIES]
    for name in OUTSIDE:
        if name in r:
            assert r[name] == "PermissionError", (name, r[name])
    # Every outside address this computer has was tried: a LAN address, and an IPv6
    # link-local one where IPv6 is on (a container often has none).
    tried = {n for n, k in (("d_lan", "lan"), ("d_link", "link")) if reach["has"][k]}
    assert tried <= set(r), (tried, sorted(r))
    # What its own processes listen on, on loopback and on a Unix socket of
    # its own place, as before.
    assert r["own_thread_v4"] == r["own_any"] == r["own_child_v6"] == "connected"
    assert r["own_http"] == 200 and r["own_unix"] == "connected"
    assert r["udp"] == r["unix_dgram"] == r["netlink_diag"] == "PermissionError"
    assert r["netlink_route"] == "made"
    assert r["pair_dgram"] == "PermissionError" and r["pair_stream"] == "made"


# Boundary: the registry-only terminal's way out. Only through its proxy: the
# named mirror answers, a literal, the web and a public name answering a
# private address get 403, and with the proxy settings removed or pointed at
# another proxy the connect filter still refuses.
@needs_sandbox
def test_registry_only_reaches_the_registries_through_the_proxy_alone(reach):
    r = reach[terminal_net.REGISTRIES]
    assert r["proxy"].startswith("http://127.0.0.1:")
    assert r["h_index"] == "INDEX"                 # the named mirror, through the proxy
    assert r["h_literal"] == 403 and r["h_web"] == 403
    assert r["c_pypi"] == "403"                    # a public name answering a private address
    # Its proxy settings removed or replaced: the connect filter still holds.
    assert r["bypass_direct"] == "PermissionError"
    assert r["bypass_other_proxy"] == "PermissionError"
    assert reach["servers"]["evil"] == [] and reach["servers"]["other_proxy"] == []


# The registry-only terminal installs with uv and npm from the stand-in
# registries through the proxy (skipped without the pinned uv or Node).
@needs_sandbox
def test_registry_only_installs_from_the_registries(reach):
    r = reach[terminal_net.REGISTRIES]
    if not reach["has"]["uv"]:
        pytest.skip("no pinned uv here")
    assert r["uv"][:2] == [0, 0], r["uv"]
    assert r["uv_import"] == "through the proxy"
    if not reach["has"]["node"]:
        pytest.skip("no pinned Node here")
    assert r["npm"][0] == 0, r["npm"]
    assert r["npm_import"] == "through the proxy"


# Boundary: the no-network terminal. Every outside place, and a direct HTTP
# request, is refused; only its own Unix socket is reached.
@needs_sandbox
def test_no_network_reaches_no_unix_socket_but_its_own(reach):
    r = reach[terminal_net.NONE]
    for name in OUTSIDE:
        if name in r:
            assert r[name] == "PermissionError", (name, r[name])
    assert r["own_unix"] == "connected"
    assert r["bypass_direct"] == "PermissionError"


# Open reaches public hosts only through its proxy. Direct LAN/private addresses and UDP are
# refused; the narrow loopback index and the terminal's own listeners remain available.
@needs_sandbox
def test_an_open_terminal_uses_the_public_proxy_but_not_haskaps_own_services(reach):
    r = reach[terminal_net.OPEN]
    assert r["proxy"].startswith("http://127.0.0.1:")
    for name in HASKAP:
        assert r[name] == "PermissionError", (name, r[name])
    for name in ("d_lan", "d_link"):
        if name in r:
            assert r[name] == "PermissionError", (name, r[name])
    assert reach["has"]["lan"] or reach["has"]["link"], "no outside address to stand in"
    # A package index configured on loopback, by address, though not its own.
    assert r["d_extra_index"] == "connected"
    assert r["own_thread_v4"] == r["own_any"] == r["own_child_v6"] == "connected"
    assert r["own_http"] == 200 and r["own_unix"] == "connected"
    assert r["udp"] == r["netlink_diag"] == "PermissionError"
    # Unix datagrams refused as in registry-only: a datagram's sendto is never checked, so it
    # could reach any Unix socket on the host (confine_net, the public network).
    assert r["unix_dgram"] == r["pair_dgram"] == "PermissionError"


# ------------------------------------------------------------------ the terminal's shell

# Boundary: tmux. Where `tmux -V` answers (the SDK would pick tmux, whose pane
# runs an unconfined /bin/bash), Haskap's subprocess terminal is still the
# confined shell, for a builder and for a builder's helper.
@pytest.mark.parametrize("helper", [False, True], ids=["builder", "builders-helper"])
def test_the_terminal_is_the_confined_shell_where_tmux_is_installed(
        model, world, config, tmp_path, monkeypatch, helper):  # noqa: F811 - the fixtures
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "tmux").write_text('#!/bin/sh\n[ "$1" = "-V" ] && echo "tmux 3.4" && exit 0\nexit 1\n')
    (fake / "tmux").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}{os.environ['PATH']}")
    model["script"] = [_terminal("grep NoNewPrivs /proc/self/status > confined.txt; "
                                 "echo $HASKAP_CONFINE_WRITE >> confined.txt"),
                       ("finish", "done")]
    if helper:
        # In its call's scope, as sdk_stages makes every call.
        with terminal_net.recording(world["tmp"] / "call-run", "helper"):
            result, _ = asyncio.run(roles_mod.run_role(
                role=Role.HELPER, permissions="builder",
                spec=ModelSpec(model="anthropic/claude-sonnet-4-6", api_key_env="AK"),
                message="do the thing", response_schema=_Out,
                config=config.model_copy(update={"repo_path": world["repo"]}),
                config_path=sandbox.HARNESS_ROOT / "config/pipeline.yaml", workspace=world["wt"],
                hook_log=world["tmp"] / "hooks.jsonl"))
    else:
        result, _ = _run(world, config)
    assert result is not None
    got = (world["wt"] / "confined.txt").read_text().split("\n")
    assert got[0].split() == ["NoNewPrivs:", "1"]


# Boundary: terminal lifetimes. In every network mode, when the terminal's
# owner closes its end (the hang-up) the shell, its command and a nohup
# background job end; when the connection supervisor is killed the shell's
# command goes with it.
@pytest.mark.parametrize("how", ["owner gone", "supervisor killed"])
@pytest.mark.parametrize("mode", [terminal_net.OPEN, terminal_net.REGISTRIES, terminal_net.NONE])
def test_a_terminal_whose_owner_is_gone_ends_with_its_command(mode, how, tmp_path):
    work = tmp_path / "w"
    work.mkdir()
    net = {terminal_net.OPEN: "open", terminal_net.NONE: "none",
           terminal_net.REGISTRIES: "registries=http://127.0.0.1:9"}[mode]
    env = {"PATH": os.environ["PATH"], "TERM": "xterm", "HOME": str(work),
           confine.ENV_NET: net, confine.ENV_WRITE: str(work),
           "HASKAP_CONFINE_PYTHON": sys.executable, "HASKAP_CONFINE_PY": str(confine.CONFINE_PY),
           "HASKAP_CONFINE_SHELL": "/bin/bash"}
    from harness.agents.confined_tools import CONFINED_SHELL

    owner, term = os.openpty()
    proc = subprocess.Popen([str(CONFINED_SHELL), "-i"], stdin=term, stdout=term, stderr=term,
                            env=env, cwd=work, start_new_session=True)
    os.close(term)
    try:
        time.sleep(1.0)
        os.write(owner, b"nohup sh -c 'while [ ! -e release ]; do sleep 0.1; done; touch late'"
                        b" >/dev/null 2>&1 &\n")
        os.write(owner, b"touch started; while [ ! -e release ]; do sleep 0.1; done; "
                        b"touch finished\n")
        deadline = time.monotonic() + 30
        while not (work / "started").exists():
            assert time.monotonic() < deadline, "the command never started"
            time.sleep(0.05)
        time.sleep(0.3)
        if how == "owner gone":
            os.close(owner)
        else:
            proc.kill()
        proc.wait(timeout=20)
        time.sleep(0.5)
        (work / "release").touch()
        time.sleep(1.0)
        assert not (work / "finished").exists(), "the command outlived its terminal"
        if how == "owner gone":
            assert not (work / "late").exists(), "a background command outlived its terminal"
    finally:
        if proc.poll() is None:
            proc.kill()
        with contextlib.suppress(OSError):
            os.close(owner)
        (work / "release").touch()
