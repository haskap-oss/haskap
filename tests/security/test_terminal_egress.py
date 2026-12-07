# tests/security/test_terminal_egress.py
# Purpose: Checks registry-only egress: under confine with REGISTRIES nothing is sent past
#   connect() (TCP Fast Open and datagrams refused), the allow-list is the package registries
#   and the configured indexes, and the allow-list proxy refuses a host off the list.
# Used by: pytest (scripts/run_tests.py collects it).
# Stand-ins only: "the web" is an HTTP server on this computer's own address. Nothing leaves
# this computer.

from __future__ import annotations

import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness.runtime import confine, sandbox, terminal_net

CAN, WHY = sandbox.available()
pytestmark = pytest.mark.skipif(not CAN or confine.abi() < 6,
                                reason=f"no sandbox here: {WHY or 'Landlock ABI below 6'}")


# Returns this computer's address on its default route, or None when there is
# none or it is loopback. Nothing is sent: a UDP connect only picks the route,
# and the raw _socket avoids the suite's guard on socket.socket.
def _own_address() -> str | None:
    import _socket

    s = _socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))
        ip = s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()
    return None if ip.startswith("127.") else ip


# Starts a threaded HTTP stand-in on `host` at a kernel-chosen port
# (server_port) that answers every GET with `body`; returns the server.
def _server(host: str, body: bytes) -> ThreadingHTTPServer:
    # Request handler that answers GET with the fixed body and logs nothing.
    class H(BaseHTTPRequestHandler):
        # Turns off request logging.
        def log_message(self, *a):
            pass

        # Answers 200 with the body.
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer((host, 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


# ------------------------------------------------------------------ units

FAST_OPEN = r"""
import errno, socket, sys
s = socket.socket()
s.settimeout(5)
try:
    s.sendto(b"x", socket.MSG_FASTOPEN, (sys.argv[1], int(sys.argv[2])))
    print("sent")
except OSError as e:
    print("refused" if e.errno == errno.EACCES else "sent")
try:
    socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
    print("udp")
except OSError as e:
    print("refused" if e.errno == errno.EACCES else "udp")
"""


# Boundary: registry-only egress past connect(). Under confine with
# REGISTRIES, TCP Fast Open (data sent with the address) and a datagram socket
# are refused with EACCES; the same probe unconfined gets both. Run outside
# the run sandbox, whose bubblewrap profile refuses Fast Open by itself.
@pytest.mark.parametrize("registries", [True, False], ids=["registries", "unconfined"])
def test_registry_only_sends_nothing_past_connect(tmp_path, registries):
    import subprocess

    ip = _own_address()
    if ip is None:
        pytest.skip("this computer has no non-loopback address to stand in for the web")
    srv = _server(ip, b"WEB")
    try:
        argv = [sys.executable, "-I", "-c", FAST_OPEN, ip, str(srv.server_port)]
        if registries:
            argv = confine.command(argv, [tmp_path], net=confine.REGISTRIES,
                                   proxy="http://127.0.0.1:9")
        got = subprocess.run(argv, capture_output=True, text=True, timeout=60,
                             check=False).stdout.split()
    finally:
        srv.shutdown()
        srv.server_close()
    assert got == (["refused", "refused"] if registries else ["sent", "udp"]), got


# terminal_net.allowed lists the public package registries plus the configured
# Python index (without its credentials) and npm upstream, by host and port.
def test_the_allow_list_is_the_registries_and_the_configured_indexes(monkeypatch):
    monkeypatch.setenv("HASKAP_PYTHON_INDEX", "https://user:pw@mirror.example.org/simple/")
    monkeypatch.setenv("HASKAP_NPM_UPSTREAM", "http://npm.example.org:4873")
    got = terminal_net.allowed({})
    assert got == {("pypi.org", 443), ("files.pythonhosted.org", 443),
                   ("registry.npmjs.org", 443), ("mirror.example.org", 443),
                   ("npm.example.org", 4873)}


# The allow-list proxy forwards a listed host and refuses one off the list with
# 403 before connecting, recording both requests.
def test_the_proxy_refuses_a_host_off_the_list(monkeypatch):
    srv = _server("127.0.0.1", b"OK")
    ok = f"http://127.0.0.1:{srv.server_port}/x"
    # Off the list: refused before any connection is made, so nothing needs
    # to listen there.
    off = f"http://127.0.0.1:{srv.server_port % 1000 + 1}/x"
    p = terminal_net.AllowListProxy(frozenset({("127.0.0.1", srv.server_port)}),
                                    frozenset({("127.0.0.1", srv.server_port)}))
    try:
        import urllib.request

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": p.url}))
        assert opener.open(ok, timeout=10).read() == b"OK"
        with pytest.raises(urllib.error.HTTPError) as e:
            opener.open(off, timeout=10)
        assert e.value.code == 403
        assert [(r["target"], r["forwarded"]) for r in p.requests] == [(ok, True), (off, False)]
    finally:
        p.stop()
        srv.shutdown()
        srv.server_close()
