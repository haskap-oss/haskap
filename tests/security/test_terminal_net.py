# tests/security/test_terminal_net.py
# Purpose: Checks that Haskap's allow-list proxy (harness.runtime.terminal_net) reaches the
#   registries' public addresses and nothing else.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/security/test_terminal_net_boundaries.py imports PUBLIC_IP,
#   needs_sandbox and _route.
#
# With adversarial stand-ins only (servers this test binds on
# loopback aliases, ::1, this computer's own private and link-local addresses,
# Unix sockets it plants; names resolved by a stand-in resolver or by an
# /etc/hosts of a namespace of its own). Nothing leaves the computer and no
# real local service is connected to.
# - The proxy (terminal_net.AllowListProxy): address literals and their
#   alternate forms refused before any lookup; names matched after
#   normalization; any non-public answer refused (rebinding included: the
#   connection goes to the address checked); only the allowed port; plain-HTTP
#   redirects come back to the client, whose next request is checked.
# - A company mirror at a private address only when the operator named it
#   (HASKAP_PRIVATE_INDEXES).

from __future__ import annotations

import json
import socket
import socketserver
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

# The terminal's network filter is Linux's (seccomp and network namespaces).
confine_net = pytest.importorskip("harness.runtime.confine_net", reason="Linux only (seccomp)")

from harness.runtime import confine, sandbox, terminal_net
from tests.support.research_standin import resolve

ROOT = Path(__file__).resolve().parents[2]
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
# never allowed to resolve privately), then reached.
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
                     "169.254.169.254 files.pythonhosted.org\n127.0.0.1 mirror.haskap.test\n", encoding="utf-8")
    srv = _Server(("127.0.0.1", 0), _text(b"MIRROR"))
    INDEX = srv.server_port
    try:
        got = subprocess.run([sys.executable, "-c", HOSTS_PROXY, str(hosts),
                              str(ROOT), str(INDEX)],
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
