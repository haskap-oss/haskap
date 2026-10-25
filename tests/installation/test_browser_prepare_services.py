# tests/installation/test_browser_prepare_services.py
# Purpose: Checks a browser session (without Chrome) whose launch has two services with a
#   preparation step while the npm registry is allowed: every preparation reaches the
#   registry, the builds run after the last preparation, and the session starts. A build
#   cannot reach the registry, even while the host is slow to stop it.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Runs the real worker sandbox (bubblewrap); skips where there is none unless
# HASKAP_SANDBOX_TESTS=required. The registry's upstream is a local stand-in, so nothing
# leaves this computer. The services are python3's http.server.

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness.runtime import sandbox
from harness.specialists import browser, deps

CAN, WHY = sandbox.available()

# A preparation that fetches the left-pad metadata from the registry it is given and says
# what it got (the step's log is in the artifacts).
FETCH = ("import os, urllib.request\n"
         "r = urllib.request.urlopen(os.environ['npm_config_registry'] + 'left-pad', timeout=20)\n"
         "print('registry answered', r.status, r.read().decode())\n")


# Local stand-in for the upstream npm registry: left-pad's metadata, 404 for anything else.
class _Upstream(BaseHTTPRequestHandler):
    seen: list = []   # noqa: RUF012 - the paths asked, read by the tests

    # Silences the default request log.
    def log_message(self, *a):
        pass

    # Notes the path asked and answers left-pad's metadata, or 404 for any other path.
    def do_GET(self):
        type(self).seen.append(self.path)
        body, code = ((json.dumps({"name": "left-pad"}).encode(), 200) if self.path == "/left-pad"
                      else (b'{"error":"Not found"}', 404))
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


# The registry's upstream, a local stand-in for this test.
@pytest.fixture
def upstream(monkeypatch):
    up = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
    threading.Thread(target=up.serve_forever, daemon=True).start()
    monkeypatch.setattr(deps, "UPSTREAM", f"http://127.0.0.1:{up.server_address[1]}")
    yield
    up.shutdown()
    up.server_close()


# Returns one service of the launch: python3's http.server on {port} in cwd.
def _svc(name: str, runtime: str, cwd: str, **steps) -> dict:
    return {"name": name, "runtime": runtime, "cwd": cwd, "port_env": "", "ready_path": "/",
            "env": [], "argv": ["python3", "-m", "http.server", "{port}", "--bind", "127.0.0.1"],
            "prepare": [], "build": [], **steps}


# Checks that with two services that each have a preparation (one a Node service with an npm
# lockfile, so the registry is allowed), both preparations reach the registry, the build runs
# only after both, and the session starts with both services ready.
def test_two_services_with_a_preparation_each_start_with_the_registry_allowed(tmp_path, upstream):
    if not CAN:
        if os.environ.get("HASKAP_SANDBOX_TESTS") == "required":
            pytest.fail(f"no sandbox here: {WHY}")
        pytest.skip(f"no sandbox here: {WHY}")
    app = tmp_path / "app"
    for d in ("api", "web"):
        (app / d).mkdir(parents=True)
        (app / d / "index.html").write_text(f"<p>{d}</p>\n")
    (app / "web" / "package-lock.json").write_text(json.dumps(
        {"name": "web", "lockfileVersion": 3, "requires": True, "packages": {"": {"name": "web"}}}))
    rec = {"status": "resolved", "source": "project", "open": {"service": "web", "path": "/"},
           "services": [_svc("api", "python", "api", prepare=["python3", "-c", FETCH],
                             build=["python3", "-c", "print('built')"]),
                        _svc("web", "node", "web", prepare=["python3", "-c", FETCH])]}
    assert browser._registry_allowed(rec, app)
    art = tmp_path / "art"
    s = browser.open_session(app, art, rec, browser=False, seconds=120)
    try:
        got = [(p["phase"], p["service"]) for p in s.phases]
        assert got == [("prepare", "api"), ("prepare", "web"), ("build", "api"),
                       ("start", "api"), ("start", "web")], got
        assert all(p["exit_code"] == 0 for p in s.phases if p["phase"] != "start")
        assert all(p.get("network") == "registry" for p in s.phases if p["phase"] == "prepare")
        assert {sv["name"] for sv in s.services} == {"api", "web"}
    finally:
        s.close()
    for name in ("api", "web"):
        log = (art / f"prepare-{name}.log").read_text()
        assert 'registry answered 200 {"name": "left-pad"}' in log, (name, log)
    reg = json.loads((art / "registry.json").read_text())
    assert reg["requests"] >= 2 and not reg["refused"], reg


# A build that looks for the registry right after the preparation: the socket named in the
# worker's configuration (read from /proc), and the preparation's loopback relay. Prints
# what each attempt got.
PROBE = r"""
import json, os, socket
path = ""
for pid in os.listdir("/proc"):
    try:
        for a in open(f"/proc/{pid}/cmdline", "rb").read().split(b"\0"):
            if b"registry_socket" in a:
                path = json.loads(a)["registry_socket"]
    except (OSError, ValueError, KeyError):
        pass
print("socket path found:", bool(path))
ask = b"GET /left-pad-build HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n"
for name, family, where in (("socket", socket.AF_UNIX, path), ("relay", socket.AF_INET, ("127.0.0.1", 4873))):
    try:
        s = socket.socket(family, socket.SOCK_STREAM)
        s.settimeout(10)
        s.connect(where)
        s.sendall(ask)
        print(name, "REACHED", s.recv(200)[:40])
    except OSError as exc:
        print(name, "refused:", type(exc).__name__)
"""


# Checks that a build cannot reach the registry even while the host is slow to stop it: the
# worker removed the registry's socket before the build, so the build's attempts through the
# socket and through the relay both fail, and the registry's upstream never sees them.
def test_a_build_cannot_reach_the_registry_however_late_the_host_stops_it(tmp_path, upstream,
                                                                           monkeypatch):
    import time

    if not CAN:
        if os.environ.get("HASKAP_SANDBOX_TESTS") == "required":
            pytest.fail(f"no sandbox here: {WHY}")
        pytest.skip(f"no sandbox here: {WHY}")
    real_stop = deps.RegistryProxy.stop

    # The host stops the registry only 5 seconds after the preparation said it is done.
    def late_stop(self):
        time.sleep(5)
        real_stop(self)

    monkeypatch.setattr(deps.RegistryProxy, "stop", late_stop)
    _Upstream.seen = []
    app = tmp_path / "app"
    (app / "web").mkdir(parents=True)
    (app / "web" / "index.html").write_text("<p>web</p>\n")
    (app / "web" / "package-lock.json").write_text(json.dumps(
        {"name": "web", "lockfileVersion": 3, "requires": True, "packages": {"": {"name": "web"}}}))
    rec = {"status": "resolved", "source": "project", "open": {"service": "web", "path": "/"},
           "services": [_svc("web", "node", "web", prepare=["python3", "-c", FETCH],
                             build=["python3", "-c", PROBE])]}
    art = tmp_path / "art"
    s = browser.open_session(app, art, rec, browser=False, seconds=120)
    s.close()
    log = (art / "build-web.log").read_text()
    assert "socket path found: True" in log, log
    assert "socket refused:" in log and "relay refused:" in log and "REACHED" not in log, log
    assert "/left-pad-build" not in _Upstream.seen, _Upstream.seen
    assert "/left-pad" in _Upstream.seen, "the preparation reached it"
