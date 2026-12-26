# tests/entries/test_web_way_out.py
# Purpose: Checks the public-web way out of an entry that reads web pages itself (manifest
#   network.web: public; harness.entries.way_out.HostsGate with ``web``): only public
#   addresses on ports 80 and 443 (private, loopback, link-local and metadata addresses
#   refused, by the browser relay's gate's rules), each connection counted against the run's
#   web limit (the one past it refused, the limit reported once), every connection recorded
#   in the run's hosts record; a plain http:// request sent on with its request line made
#   relative; and, through Haskap's real run path, lychee checking a page's web links in its
#   jail, stopped at the run's web limit.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where lychee
#   is not installed or bubblewrap cannot start a sandbox.

from __future__ import annotations

import http.server
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
from pathlib import Path
from typing import ClassVar

import pytest

from adapters._shared.injail import unix_client
from harness.entries import broker, registry, way_out


# Sends ``request`` (bytes) to the gate's socket and returns the start of its answer.
def _ask(gate: way_out.HostsGate, request: bytes, wait: float = 5.0) -> bytes:
    with unix_client.connect(str(gate.path), wait) as s:
        s.sendall(request)
        got = b""
        try:
            while b"\r\n\r\n" not in got:
                chunk = s.recv(4096)
                if not chunk:
                    break
                got += chunk
            if got.startswith(b"HTTP/1.1 200 Connection"):
                return got
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                got += chunk
        except TimeoutError:
            pass
        return got


@pytest.mark.parametrize("target,why", [
    ("10.0.0.1:443", "private"), ("192.168.1.1:80", "private"),
    ("169.254.169.254:80", "link-local"), ("127.0.0.1:443", "loopback"),
    ("[::1]:443", "loopback"), ("93.184.215.14:22", "port 22")])
def test_a_private_address_or_another_port_is_refused_and_recorded(tmp_path, target, why):
    record = tmp_path / way_out.RECORD
    gate = way_out.HostsGate((), web=True, web_limit=10, local=False, parent=tmp_path,
                             record=record, entry_id="lychee")
    try:
        got = _ask(gate, f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
    finally:
        gate.close()
    assert got.startswith(b"HTTP/1.1 403"), got
    [row] = way_out.rows(tmp_path)
    assert row["allowed"] is False and row["web"] is True and row["entry_id"] == "lychee"
    assert why in row["why"] or "public" in row["why"], row
    assert gate.web_used == 0 and gate.web_seen[0]["allowed"] is False


def test_without_web_a_page_is_not_on_the_allow_list(tmp_path):
    gate = way_out.HostsGate(("api.osv.dev",), parent=tmp_path)
    try:
        got = _ask(gate, b"CONNECT example.com:443 HTTP/1.1\r\n\r\n")
        plain = _ask(gate, b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n")
    finally:
        gate.close()
    assert got.startswith(b"HTTP/1.1 403") and plain.startswith(b"HTTP/1.1 403")
    assert [s["why"] for s in gate.seen] == ["not on the allow-list", "not a CONNECT"]


class _Pages(http.server.BaseHTTPRequestHandler):
    paths: ClassVar[list[str]] = []

    def do_GET(self):
        _Pages.paths.append(self.path)
        body = (b"<html><body>ok</body></html>" if self.path != "/bad.html" else
                b"<!doctype html><html><head><title>Shop</title></head><body>"
                b"<img src='/a.png'></body></html>")
        if self.path == "/gone":
            body = b"gone"
        if self.path == "/logo.svg":
            body = (b"<svg xmlns='http://www.w3.org/2000/svg' width='40' height='40'>"
                    b"<rect width='40' height='40' fill='green'/></svg>")
        self.send_response(404 if self.path == "/gone" else 200)
        self.send_header("Content-Type", "image/svg+xml" if self.path.endswith(".svg")
                         else "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_HEAD = do_GET

    def log_message(self, *_a):
        pass


@pytest.fixture
def pages():
    # A stand-in web server on a loopback address the jail's proxy settings do not exempt
    # (127.0.0.2: the test suite's local-only rule lets only loopback through).
    try:
        server = http.server.ThreadingHTTPServer(("127.0.0.2", 0), _Pages)
    except OSError:
        pytest.skip("127.0.0.2 cannot be bound here")
    _Pages.paths = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"127.0.0.2:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_pages_are_read_counted_and_the_one_past_the_limit_is_refused(tmp_path, pages):
    stopped = []
    gate = way_out.HostsGate((), web=True, web_limit=2, local=True, parent=tmp_path,
                             record=tmp_path / way_out.RECORD, entry_id="lychee",
                             on_limit=stopped.append)
    try:
        first = _ask(gate, f"GET http://{pages}/a?x=1 HTTP/1.1\r\nHost: {pages}\r\n"
                     "Proxy-Connection: keep-alive\r\n\r\n".encode())
        tunnel = _ask(gate, f"CONNECT {pages} HTTP/1.1\r\n\r\n".encode())
        third = _ask(gate, f"GET http://{pages}/b HTTP/1.1\r\nHost: {pages}\r\n\r\n".encode())
        fourth = _ask(gate, f"GET http://{pages}/c HTTP/1.1\r\nHost: {pages}\r\n\r\n".encode())
    finally:
        gate.close()
    assert first.startswith(b"HTTP/1.0 200") and b"ok" in first, first
    assert tunnel.startswith(b"HTTP/1.1 200 Connection established")
    assert third.startswith(b"HTTP/1.1 403") and fourth.startswith(b"HTTP/1.1 403")
    # The request was sent on relative, without its proxy headers.
    assert _Pages.paths == ["/a?x=1"]
    assert gate.web_used == 2 and "web limit is reached (2 connections)" in gate.stopped_why
    assert len(stopped) == 1
    rows = way_out.rows(tmp_path)
    assert [r["allowed"] for r in rows] == [True, True, False, False]
    assert all(r["web"] for r in rows) and rows[0]["target"] == pages


# ------------------------------------------------------------------ the jail's own network
# A jail with the transparent way out (harness.platform.linux.netjail): its tools reach pages with no
# proxy setting, every connection to ports 80 and 443 and every DNS query goes to the gate,
# and nothing else leaves. The test suite's gate admits only loopback, so a public-looking
# documentation address (203.0.113.10) and name (site.haskap-stand-in.org) stand for a site here: the gate's
# address check is pointed at the stand-in server for them alone.
SITE, NAME = "203.0.113.10", "site.haskap-stand-in.org"


@pytest.fixture
def site(monkeypatch):
    from harness.runtime import browser_gate

    _Pages.paths = []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Pages)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    real = browser_gate.vetted

    def vetted(host, port, *, local):
        if host in (SITE, NAME):
            if port not in browser_gate.PORTS:
                return (), f"port {port} is not one a page is read on (80 or 443)"
            if host == NAME:
                return ((socket.AF_INET, (SITE, port)),), ""
            return ((socket.AF_INET, ("127.0.0.1", server.server_address[1])),), ""
        return real(host, port, local=False)

    monkeypatch.setattr(browser_gate, "vetted", vetted)
    yield server
    server.shutdown()
    server.server_close()


def _netjail_ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return (_bwrap_works() and Path("/usr/sbin/ip").is_file()
            and Path("/usr/sbin/nft").is_file())


PROBE = """
import socket, subprocess, sys
def get(host, port, path):
    try:
        s = socket.create_connection((host, port), timeout=5)
        s.sendall(f"GET {path} HTTP/1.0\\r\\nHost: {host}\\r\\n\\r\\n".encode())
        return s.recv(64).decode("latin-1").split("\\r\\n")[0]
    except OSError as e:
        return type(e).__name__
print("name", socket.gethostbyname("site.haskap-stand-in.org"))
print("site", get("site.haskap-stand-in.org", 80, "/one"))
print("private", get("10.0.0.1", 443, "/"))
print("loopback", get("127.0.0.1", 9, "/"))
print("port", get("203.0.113.10", 8080, "/"))
for argv in (["/usr/sbin/ip", "route", "del", "default"], ["/usr/sbin/nft", "flush", "ruleset"]):
    print("change", subprocess.run(argv, capture_output=True).returncode)
"""


# Each form of the relay: the Python script, and the native one where it is built
# (adapters/_shared/injail/helper_bin.py; tests/platform/linux/test_native_netjail_forward.py).
def _relays() -> list:
    from adapters._shared.injail import helper_bin
    from harness.platform.linux import netjail_forward

    native = helper_bin.binary(netjail_forward.__file__) if sys.platform == "linux" else None
    return [pytest.param(None, id="python"),
            pytest.param(native, id="native", marks=pytest.mark.skipif(
                native is None, reason="no current haskap-helper is built"))]


@pytest.mark.skipif(not _netjail_ready(), reason="no sandbox, or ip and nft are missing")
@pytest.mark.parametrize("helper", _relays())
def test_the_jails_own_network_has_one_way_out_it_cannot_change(tmp_path, site, helper):
    import subprocess

    from harness.runtime import jail

    gate = way_out.HostsGate((), web=True, web_limit=10, local=False, parent=tmp_path,
                             record=tmp_path / way_out.RECORD, entry_id="probe")
    probe = tmp_path / "probe.py"
    probe.write_text(PROBE, encoding="utf-8")
    from harness.platform.linux import netjail_forward

    fwd = jail.Forward(socket=gate.path, forwarder=Path(netjail_forward.__file__), port=18080,
                       python="/usr/bin/python3", transparent=True, helper=helper)
    spec = jail.JailSpec(chdir=tmp_path, mounts=(jail.ro(probe),), forward=fwd)
    argv = jail.argv(spec, ["/usr/bin/python3", "-I", str(probe)], missing=RuntimeError())
    try:
        got = subprocess.run(argv, capture_output=True, text=True, timeout=120, check=False)
    finally:
        gate.close()
    said = dict(line.split(" ", 1) for line in got.stdout.splitlines() if " " in line)
    assert said.get("name") == SITE, got.stdout + got.stderr[-2000:]
    assert said["site"].startswith("HTTP/1.0 200") and _Pages.paths == ["/one"]
    # A private address: refused by the gate; another port, or loopback: never leaves.
    assert said["private"] in ("ConnectionResetError", "BrokenPipeError")
    assert said["port"] == "ConnectionRefusedError" and said["loopback"] == "ConnectionRefusedError"
    # The jail cannot change its routes or its redirections.
    assert [ln for ln in got.stdout.splitlines() if ln.startswith("change")] == [
        "change 2", "change 1"]
    rows = way_out.rows(tmp_path)
    assert [(r["target"], r["allowed"]) for r in rows] == [
        (f"{NAME} ({SITE}):80", True), ("10.0.0.1:443", False)]


# The probe's Windows form: no routes or redirections to try to change (an AppContainer has no
# network of its own), and no proxy setting, as claude-seo's scripts set none.
WINDOWS_PROBE = PROBE.split("for argv in", 1)[0]


# Returns: Whether a Windows jail can be made on this PC.
def _windows_jail_ready() -> bool:
    if sys.platform != "win32":
        return False
    from harness.platform.windows import windows_jail

    return not windows_jail.problem()


# On Windows, whose jail has no network of its own and no transparent way out, a Python program
# of a run that reads the public web reaches it through the way out all the same, with no proxy
# setting (harness/platform/windows/windows_python: HASKAP_TUNNEL_WEB, as the broker sets it for such a
# run): its names looked up by the gate, its connections to ports 80 and 443 CONNECTed through
# it naming the name, and nothing else leaves; the gate records each as on Linux.
@pytest.mark.skipif(not _windows_jail_ready(), reason="Windows' sandbox")
def test_on_windows_a_python_program_reaches_the_web_through_the_way_out_without_a_proxy(
        tmp_path, site):
    import subprocess

    from harness.runtime import jail

    gate = way_out.HostsGate((), web=True, web_limit=10, local=False, parent=tmp_path,
                             record=tmp_path / way_out.RECORD, entry_id="probe")
    probe = tmp_path / "probe.py"
    probe.write_text(WINDOWS_PROBE, encoding="utf-8")
    fwd = jail.Forward(socket=gate.path, forwarder=broker.FORWARDER, port=broker.PROXY_PORT,
                       python="/usr/bin/python3")
    way = f"127.0.0.1:{broker.PROXY_PORT}"
    spec = jail.JailSpec(chdir=tmp_path, mounts=(
        jail.ro(tmp_path), ("--setenv", "HASKAP_TUNNEL_WEB", "80,443"),
        ("--setenv", "HASKAP_TUNNEL_WAY_OUT", way)), forward=fwd)
    argv = jail.argv(spec, ["/usr/bin/python3", str(probe)], missing=RuntimeError())
    env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ}
    try:
        got = subprocess.run(argv, capture_output=True, text=True, timeout=180, env=env,
                             check=False)
    finally:
        gate.close()
    said = dict(line.split(" ", 1) for line in got.stdout.splitlines() if " " in line)
    assert said.get("name") == SITE, got.stdout + got.stderr[-2000:]
    assert said["site"].startswith("HTTP/1.0 200") and _Pages.paths == ["/one"]
    # A private address: refused by the gate; another port, or loopback: never leaves.
    assert said["private"] == "ConnectionRefusedError", said
    assert not said["port"].startswith("HTTP") and not said["loopback"].startswith("HTTP")
    rows = way_out.rows(tmp_path)
    assert [(r["target"], r["allowed"]) for r in rows] == [
        (f"{NAME} ({SITE}):80", True), ("10.0.0.1:443", False)]


def test_a_name_is_resolved_only_to_public_addresses(tmp_path, site):
    gate = way_out.HostsGate((), web=True, web_limit=10, local=False, parent=tmp_path,
                             record=tmp_path / way_out.RECORD)
    try:
        ok = _ask(gate, b"RESOLVE site.haskap-stand-in.org HTTP/1.1\r\n\r\n")
        bad = _ask(gate, b"RESOLVE localhost HTTP/1.1\r\n\r\n")
    finally:
        gate.close()
    assert ok.startswith(b"HTTP/1.1 200") and ok.endswith(b'["203.0.113.10"]')
    assert bad.startswith(b"HTTP/1.1 403")
    assert way_out.rows(tmp_path)[0]["target"] == "localhost:dns"


# ------------------------------------------------------------------ lychee, jailed

def _lychee_ready() -> bool:
    from harness.entries import install

    e = registry.get("lychee")
    return e is not None and install.installed(e) is not None and _netjail_ready()


class _Checker:
    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir

    async def check(self, action, **kw):
        raise AssertionError("lychee runs no command to check")


def _run_lychee(tmp_path: Path, limit: int, readme: str = "", task: str = ""):
    from harness.entries import broker
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text(readme or (
        f"# Links\n\n[one](http://{SITE}/one)\n[two](http://{NAME}/two)\n"
        f"[gone](http://{SITE}/gone)\n[private](http://10.0.0.1/x)\n"
        f"[other port](http://{SITE}:8080/y)\n"), encoding="utf-8")
    inputs = {}
    if task:
        (tmp_path / "task.md").write_text(task, encoding="utf-8")
        inputs["task"] = tmp_path / "task.md"
    state = proxy.ProxyState({}, generations={})
    state.web_limit = limit
    events: list[dict] = []
    ptmp = Path(tempfile.mkdtemp(prefix="hxw-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "lychee", "check-web", proxy_state=state, proxy_port=0, provider="",
            workspace=ws, outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs=inputs, connection="api_key", model="", checker=_Checker(tmp_path),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, on_event=events.append)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, events


@pytest.mark.skipif(not _lychee_ready(), reason="lychee is not installed here, or no sandbox")
def test_lychee_checks_web_links_through_the_way_out(tmp_path, site):
    outcome, events = _run_lychee(tmp_path, limit=20)
    assert outcome.status == "completed", outcome
    data = json.loads((tmp_path / "out" / "links.json").read_text(encoding="utf-8"))
    broken = sorted(e["url"] for errs in data["error_map"].values() for e in errs)
    # The missing page, the private address the gate refused, and the other port.
    assert broken == sorted([f"http://{SITE}/gone", f"http://{SITE}:8080/y",
                             "http://10.0.0.1/x"]), (broken, _Pages.paths)
    assert {"/one", "/two", "/gone"} <= set(_Pages.paths)
    rows = way_out.rows(tmp_path)
    assert any(r["allowed"] and r["target"].startswith(SITE) for r in rows)
    assert any(not r["allowed"] and r["target"].startswith("10.0.0.1") for r in rows)
    controls = {e.get("control") for e in events if e.get("event") == "adapter_control"}
    assert "web_reached" in controls and "web_limit" not in controls


# A run's web limit: the person's own number, else what its manifest says its runs need, else the
# usual one; never past the most there is.
def test_a_run_gets_the_web_connections_its_entry_needs_unless_the_person_chose():
    from harness.entries import registry
    from harness.entries import run as entry_run

    study = registry.load_one("ai-scientist-v3").manifest.network
    links = registry.load_one("lychee").manifest.network
    assert links.web_connections is None and study.web_connections > entry_run.WEB_LIMIT
    assert entry_run.web_limit_for(0, [links]) == entry_run.WEB_LIMIT
    assert entry_run.web_limit_for(0, [links, study]) == study.web_connections
    assert entry_run.web_limit_for(5, [study]) == 5
    assert entry_run.web_limit_for(0, [links], point_web=True) == entry_run.MAX_WEB_LIMIT
    assert entry_run.web_limit_for(10**6, [study]) == entry_run.MAX_WEB_LIMIT


# A page on the web the task names (url:) is checked instead of the working copy, with the
# task's own options for lychee.
@pytest.mark.skipif(not _lychee_ready(), reason="lychee is not installed here, or no sandbox")
def test_lychee_checks_a_page_the_task_names(tmp_path, site):
    outcome, _events = _run_lychee(tmp_path, limit=20,
                                   task=f"url: http://{SITE}/one\nlychee: --max-redirects 3\n")
    assert outcome.status == "completed", outcome
    # The page itself was read (its links are what it checks), and not the working copy's.
    assert "/one" in _Pages.paths and "/gone" not in _Pages.paths, _Pages.paths


@pytest.mark.skipif(not _lychee_ready(), reason="lychee is not installed here, or no sandbox")
def test_the_web_limit_stops_the_run(tmp_path, site):
    outcome, events = _run_lychee(tmp_path, limit=1)
    assert outcome.status != "completed" and "web limit" in outcome.detail, outcome
    limits = [e for e in events if e.get("control") == "web_limit"]
    stops = [e for e in events if e.get("control") == "stop"]
    assert limits and "web limit is reached (1 connections)" in limits[0]["reason"]
    assert stops and "web limit" in stops[0]["reason"], events
    rows = way_out.rows(tmp_path)
    assert sum(1 for r in rows if r["allowed"]) == 1


@pytest.mark.skipif(__import__("os").environ.get("HASKAP_LIVE_PROVIDER_TESTS") != "1",
                    reason="reaches the real web (HASKAP_LIVE_PROVIDER_TESTS=1)")
@pytest.mark.skipif(not _lychee_ready(), reason="lychee is not installed here, or no sandbox")
def test_lychee_live_checks_real_web_links(tmp_path, monkeypatch):
    from harness import paths

    # The public web, as a run outside the test suite reaches it.
    monkeypatch.setattr(paths, "local_only", lambda: False)
    readme = ("# Links\n\n[IANA](https://www.iana.org/)\n"
              "[missing](https://www.iana.org/haskap-no-such-page)\n")
    outcome, _events = _run_lychee(tmp_path, limit=10, readme=readme)
    assert outcome.status == "completed", outcome
    data = json.loads((tmp_path / "out" / "links.json").read_text(encoding="utf-8"))
    broken = sorted(e["url"] for errs in data["error_map"].values() for e in errs)
    assert broken == ["https://www.iana.org/haskap-no-such-page"], data
    rows = way_out.rows(tmp_path)
    assert rows and all(r["allowed"] and r["target"].startswith("www.iana.org (")
                        for r in rows), rows


@pytest.mark.skipif(not _lychee_ready(), reason="lychee is not installed here, or no sandbox")
def test_on_a_saved_machine_its_network_is_made_there_the_same_way(tmp_path, site,
                                                                   monkeypatch):
    from harness.entries import remote
    from tests.entries.test_remote_entries import on_machine

    # This computer as the machine, its folder on disk.
    root = Path(tempfile.mkdtemp(prefix="hxr-", dir="/var/tmp"))
    spool = Path(tempfile.mkdtemp(prefix="hxr-spool-", dir="/var/tmp"))
    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
    monkeypatch.setattr(remote, "spool_dir", lambda: str(spool))
    run_dir = tmp_path / "run"
    ws = run_dir / "ws"
    ws.mkdir(parents=True)
    (ws / "README.md").write_text(f"[one](http://{SITE}/one)\n[private](http://10.0.0.1/x)\n", encoding="utf-8")
    try:
        outcome, out, events = on_machine(root, "lychee", run_dir, workspace=ws,
                                          point="check-web")
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(spool, ignore_errors=True)
    assert outcome.status == "completed", outcome
    broken = sorted(e["url"] for errs in json.loads((out / "links.json").read_text(encoding="utf-8"))[
        "error_map"].values() for e in errs)
    assert broken == ["http://10.0.0.1/x"] and "/one" in _Pages.paths
    assert any(e.get("machine") == "m1" for e in events if e.get("event") == "adapter_started")



def _axe_ready() -> bool:
    from harness.entries import install

    e = registry.get("axe-core")
    return e is not None and install.installed(e) is not None and _netjail_ready()


@pytest.mark.skipif(not _axe_ready(), reason="axe-core is not installed here, or no sandbox")
def test_axe_core_checks_a_public_page_the_task_names(tmp_path, site):
    from harness.checks import findings
    from harness.entries import broker
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "index.html").write_text("<html lang='en'><head><title>x</title></head></html>", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text(f"url: http://{NAME}/bad.html\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxw-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "axe-core", "check", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=0, provider="", workspace=ws, outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="", checker=_Checker(tmp_path), broker_path=str(ptmp / broker.SOCKET_NAME),
            tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    found, _total = findings.read(tmp_path / "out" / "findings.sarif.json")
    rules = {f["rule"]: f for f in found}
    assert "image-alt" in rules and rules["image-alt"]["where"].endswith("/bad.html"), rules
    # The page and the picture it loads, both through the gate.
    assert {"/bad.html", "/a.png"} <= set(_Pages.paths)
    assert all(r["target"].startswith(NAME) or r["target"].startswith(SITE)
               for r in way_out.rows(tmp_path) if r["allowed"])


@pytest.mark.skipif(not _axe_ready(), reason="axe-core is not installed here, or no sandbox")
def test_axe_core_reads_nothing_off_this_computer_for_the_working_copys_pages(tmp_path, site):
    from harness.checks import findings
    from harness.entries import broker
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    # The working copy's own page asks for a picture from the web; no task names a page.
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "index.html").write_text(
        f"<!doctype html><html><head><title>Shop</title></head><body>"
        f"<img src='http://{NAME}/a.png'></body></html>", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxw-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "axe-core", "check", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=0, provider="", workspace=ws, outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs={}, connection="api_key",
            model="", checker=_Checker(tmp_path), broker_path=str(ptmp / broker.SOCKET_NAME),
            tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    found, _total = findings.read(tmp_path / "out" / "findings.sarif.json")
    assert any(f["rule"] == "image-alt" and f["where"] == "index.html" for f in found), found
    # The browser refused the request itself: nothing reached the gate or the site.
    assert _Pages.paths == [] and not any(r["allowed"] for r in way_out.rows(tmp_path))



def _mermaid_ready() -> bool:
    from harness.entries import install

    e = registry.get("mermaid-cli")
    return e is not None and install.installed(e) is not None and _netjail_ready()


@pytest.mark.skipif(not _mermaid_ready(), reason="Mermaid is not installed here, or no sandbox")
def test_mermaid_draws_a_picture_from_the_public_web(tmp_path, site):
    from harness.entries import broker
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "logo.mmd").write_text(
        f'flowchart TD\n  A@{{ img: "http://{NAME}/logo.svg", label: "Logo", pos: "t", '
        'w: 40, h: 40 }\n  A --> B\n', encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxw-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "mermaid-cli", "render", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=0, provider="", workspace=ws, outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs={}, connection="api_key", model="",
            checker=_Checker(tmp_path), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    svg = next((tmp_path / "out").rglob("logo.svg")).read_text(encoding="utf-8")
    assert "/logo.svg" in _Pages.paths and f"{NAME}/logo.svg" in svg



def _lhci_ready() -> bool:
    from harness.entries import install

    e = registry.get("lighthouse-ci")
    return e is not None and install.installed(e) is not None and _netjail_ready()


@pytest.mark.skipif(not _lhci_ready(), reason="Lighthouse CI is not installed, or no sandbox")
def test_lighthouse_scores_a_public_page_the_task_names(tmp_path, site):
    from harness.entries import broker
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "index.html").write_text("<html lang='en'><head><title>x</title></head></html>", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text(f"url: http://{NAME}/bad.html\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxw-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "lighthouse-ci", "check", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=0, provider="", workspace=ws, outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="", checker=_Checker(tmp_path), broker_path=str(ptmp / broker.SOCKET_NAME),
            tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    got = json.loads((tmp_path / "out" / "lighthouse.json").read_text(encoding="utf-8"))
    assert [p["page"] for p in got["pages"]] == ["bad.html"], got
    assert "/bad.html" in _Pages.paths



@pytest.mark.skipif(__import__("os").environ.get("HASKAP_LIVE_PROVIDER_TESTS") != "1",
                    reason="reaches the real web (HASKAP_LIVE_PROVIDER_TESTS=1)")
@pytest.mark.skipif(not _axe_ready(), reason="axe-core is not installed here, or no sandbox")
def test_axe_core_live_checks_a_real_public_page(tmp_path, monkeypatch):
    from harness import paths
    from harness.entries import broker
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    monkeypatch.setattr(paths, "local_only", lambda: False)
    ws = tmp_path / "ws"
    ws.mkdir()
    task = tmp_path / "task.md"
    task.write_text("url: https://www.iana.org/\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxw-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "axe-core", "check", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=0, provider="", workspace=ws, outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="", checker=_Checker(tmp_path), broker_path=str(ptmp / broker.SOCKET_NAME),
            tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    got = json.loads((tmp_path / "out" / "axe-results.json").read_text(encoding="utf-8"))
    assert got["pages"][0]["url"].startswith("https://www.iana.org"), got["pages"][0]
    rows = way_out.rows(tmp_path)
    assert rows and all(r["allowed"] for r in rows), rows
