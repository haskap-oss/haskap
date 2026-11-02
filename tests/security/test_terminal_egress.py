# tests/security/test_terminal_egress.py
# Purpose: Checks what an agent's terminal can reach on the network, from inside
#   a real run sandbox through the terminal's real start path (confined_shell
#   with terminal_env).
# Used by: pytest (scripts/run_tests.py collects it).
#
# No other tool bypasses an explicit prohibition on external research, so the
# terminal's network modes are:
# - the Documentation role's terminal (`none`): nothing, not even loopback;
# - an agent whose web search is explicitly prohibited (`registries`): the
#   package index this instance is configured with, through Haskap's
#   allow-listing proxy; not another host, directly or through the proxy, and
#   (tests/security/test_terminal_net.py) not a loopback server of another
#   program either;
# - an agent allowed to search, or on Auto (`open`): both.
# Stand-ins only: "the web" and "the package index" are two HTTP servers on
# this computer's own non-loopback address (so they are not loopback to the
# sandbox either), and the application is a server on loopback. Nothing leaves
# this computer.

from __future__ import annotations

import json
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness import paths
from harness.runtime import confine, sandbox, terminal_net
from tests.security.test_sandbox_masking import (
    _config,
    _inside_checkout,
    _layout,
    _seed,
)
from tests.support.research_standin import PUBLIC, resolve, route_to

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


# Run in each terminal: a direct connection to each place, and an HTTP request
# the way a package manager makes it (the proxy settings in its environment).
PROBE = r"""
import json, os, socket, sys, urllib.request
args = json.loads(sys.argv[1])
out = {"proxy": os.environ.get("HTTPS_PROXY", "")}
for name, (host, port) in args["direct"].items():
    try:
        s = socket.create_connection((host, port), timeout=5)
        s.close()
        out[name] = "connected"
    except OSError as e:
        out[name] = type(e).__name__
# Past connect(): a datagram, and TCP Fast Open (data sent with the address).
try:
    socket.socket(socket.AF_INET, socket.SOCK_DGRAM).close()
    out["udp"] = "made"
except OSError as e:
    out["udp"] = type(e).__name__
try:
    s = socket.socket()
    s.settimeout(5)
    s.sendto(b"GET / HTTP/1.0\r\n\r\n", socket.MSG_FASTOPEN, tuple(args["direct"]["d_web"]))
    s.close()
    out["tfo_web"] = "sent"
except OSError as e:
    out["tfo_web"] = type(e).__name__
# From a worker thread, as most clients connect (uv's, npm's): the address
# check is the process's, whichever of its threads asks.
import threading
def from_thread():
    try:
        socket.create_connection(tuple(args["direct"]["d_app"]), timeout=5).close()
        out["t_app"] = "connected"
    except OSError as e:
        out["t_app"] = type(e).__name__
t = threading.Thread(target=from_thread)
t.start()
t.join()
for name, url in args["http"].items():
    try:
        out[name] = urllib.request.urlopen(url, timeout=10).read().decode()
    except urllib.error.HTTPError as e:
        out[name] = e.code
    except OSError as e:
        out[name] = type(e).__name__
open(args["report"], "w").write(json.dumps(out))
"""

# Inside the run's sandbox, as the orchestrator: one terminal per mode.
DRIVER = r"""
import json, os, shlex, subprocess, sys
from pathlib import Path
from harness.agents.confined_tools import CONFINED_SHELL, terminal_env
args = json.loads(sys.argv[1])
for mode, place in args["places"].items():
    a = json.dumps({**args, "report": str(Path(place["own"]) / "report.json")})
    script = shlex.join([sys.executable, "-I", "-c", args["probe"], a])
    env = {**os.environ, **terminal_env([Path(place["own"])], Path(place["scratch"]), mode)}
    subprocess.run([str(CONFINED_SHELL), "-c", script], env=env, cwd=place["own"],
                   check=False, timeout=120)
"""


# Provides each terminal mode's probe report, run once for the module: a
# seeded Haskap home, the index, web and app stand-ins, and DRIVER in a
# supervised run sandbox starting one terminal per mode. Skips without a
# non-loopback address.
@pytest.fixture(scope="module")
def reach():
    ip = _own_address()
    if ip is None:
        pytest.skip("this computer has no non-loopback address to stand in for the web")
    mp = pytest.MonkeyPatch()
    servers = []
    try:
        data = _inside_checkout("egress")
        _layout(mp, HASKAP_HOME=data)
        world = _seed(data)
        for host, body in ((ip, b"INDEX"), (ip, b"WEB"), ("127.0.0.1", b"APP")):
            servers.append(_server(host, body))
        index_port, web_port, app_port = (s.server_port for s in servers)
        mp.setenv("HASKAP_PYTHON_INDEX", f"http://{ip}:{index_port}/simple/")
        # The stand-in index is at a private address: named as one.
        mp.setenv("HASKAP_PRIVATE_INDEXES", ip)
        resolve(mp, {"web.haskap.test": [PUBLIC]})
        route_to(mp, SimpleNamespace(port=web_port), PUBLIC)
        copies = paths.resolve("copies") / "egress"
        places = {}
        for mode in (terminal_net.NONE, terminal_net.REGISTRIES, terminal_net.OPEN):
            own, scratch = copies / f"{mode}-own", copies / f"{mode}-scratch"
            own.mkdir(parents=True)
            scratch.mkdir()
            places[mode] = {"own": str(own), "scratch": str(scratch)}
        args = {"places": places, "probe": PROBE,
                "direct": {"d_index": [ip, index_port], "d_web": [ip, web_port],
                           "d_app": ["127.0.0.1", app_port]},
                "http": {"h_index": f"http://{ip}:{index_port}/simple/",
                         "h_web": f"http://web.haskap.test:{web_port}/",
                         "h_app": f"http://127.0.0.1:{app_port}/"}}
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
        yield out
    finally:
        for s in servers:
            s.shutdown()
            s.server_close()
        mp.undo()


# Boundary: the `none` terminal. Direct connections (also from a thread) are
# refused with PermissionError and no HTTP request gets an answer.
def test_the_documentation_terminal_reaches_nothing(reach):
    r = reach[terminal_net.NONE]
    for name in ("d_index", "d_web", "d_app", "t_app"):
        assert r[name] == "PermissionError", (name, r[name])
    for name in ("h_index", "h_web", "h_app"):
        assert r[name] not in ("INDEX", "WEB", "APP"), (name, r[name])


# Boundary: the `registries` terminal. Through the proxy the configured index
# answers and the web host gets 403; directly neither is reachable, nor a
# loopback server it did not start, and neither a datagram socket nor TCP Fast
# Open data gets out.
def test_a_prohibited_agent_reaches_the_index_through_the_proxy_and_not_the_web(reach):
    r = reach[terminal_net.REGISTRIES]
    assert r["proxy"].startswith("http://127.0.0.1:")
    # The configured index, through Haskap's proxy; the web host refused there.
    assert r["h_index"] == "INDEX"
    assert r["h_web"] == 403
    # Directly, neither (an address that is not loopback is refused) ...
    assert r["d_web"] == "PermissionError" and r["d_index"] == "PermissionError"
    # ... nor a loopback server it did not start itself.
    assert r["d_app"] == r["t_app"] == "PermissionError" and r["h_app"] != "APP"
    # Nor past connect(): no datagrams, no data sent with a TCP Fast Open.
    assert r["udp"] == "PermissionError" and r["tfo_web"] == "PermissionError"


# Open uses the proxy for public DNS too, never direct private HTTP or UDP. Public forwarding
# is exercised with a working stand-in in test_download_provenance.py.
def test_an_allowed_agent_uses_the_proxy_not_direct_private_http(reach):
    r = reach[terminal_net.OPEN]
    assert r["proxy"].startswith("http://127.0.0.1:")
    assert r["d_index"] == r["d_web"] == "PermissionError"
    assert r["h_index"] == 403 and r["h_web"] == 502
    # Not a loopback server it did not start (Haskap's own
    # services are there): tests/security/test_terminal_net.py.
    assert r["d_app"] == r["t_app"] == "PermissionError" and r["h_app"] != "APP"
    assert r["udp"] == "PermissionError"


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
