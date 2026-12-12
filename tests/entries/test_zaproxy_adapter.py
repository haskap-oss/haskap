# tests/entries/test_zaproxy_adapter.py
# Purpose: Checks the OWASP ZAP entry ("Check my web app for vulnerabilities"): its manifest
#   (no model, every connection, container-engine need, the passive-scan entry point and its
#   SARIF findings output), its pinned upstream (unchanged, Apache-2.0), its runner's launch
#   plan and SARIF conversion shim, and its hash-locked lockfile.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from harness.entries import broker, registry, support
from harness.entries.contract import RunContext
from harness.entries.manifest import CONNECTIONS
from harness.runtime import winsock_unix


def _entry():
    e = registry.entries().get("zaproxy")
    assert e is not None, "zaproxy is not listed in adapters/index.yaml"
    return e


# ------------------------------------------------------------------ manifest

def test_its_manifest_is_a_no_model_container_engine_scanner():
    e = _entry()
    m = e.manifest
    assert m.kind == "own-client" and m.outcome == "Check my web app for vulnerabilities"
    assert m.models.protocol == "none"
    assert m.controls["risky_commands"] == "no-commands"
    assert m.sandbox.workspace == "ro"
    assert m.sandbox.needs == ("container-engine",)
    assert len(m.sandbox.engine_images) == 1
    img = m.sandbox.engine_images[0]
    assert img.ref == "ghcr.io/zaproxy/zaproxy"
    assert img.tag == "2.17.0"
    assert img.digest.startswith("sha256:")
    p = m.entry_points[0]
    assert p.id == "scan"
    assert [o.glob for o in p.outputs] == ["findings.sarif.json", "zap-report.json",
                                         "zap-report.*"]
    assert p.check is not None
    assert m.risk.tier == "R2"
    assert m.compute.gpu == "none"
    assert m.network.target == "app"


def test_a_no_model_entry_works_on_every_connection():
    e = _entry()
    assert {c: support.refusal(e.manifest, c) for c in CONNECTIONS} == dict.fromkeys(
        CONNECTIONS, "")


def test_its_upstream_copy_is_unchanged():
    e = _entry()
    assert e.source_refusal() == ""
    assert e.manifest.upstream.licence == "Apache-2.0"
    assert (e.source_dir / "LICENSE").is_file()


# ------------------------------------------------------------------ lockfile

def test_its_lockfile_is_hash_locked():
    text = (_entry().adapter_dir / "requirements.lock").read_text(encoding="utf-8")
    reqs = [r for r in text.replace("\\\n", " ").splitlines()
            if r.strip() and not r.lstrip().startswith("#")]
    assert reqs and all("==" in r and "--hash=sha256:" in r for r in reqs)
    assert any(r.startswith("docker==") for r in reqs)


# ------------------------------------------------------------------ runner

def test_its_runner_builds_a_plan_with_the_docker_socket(tmp_path):
    from adapters.zaproxy_adapter import runner

    e = _entry()
    task = tmp_path / "target.md"
    task.write_text("http://localhost:8080\n", encoding="utf-8")
    ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[0],
                     install_dir=tmp_path / "inst", workspace=tmp_path / "ws",
                     outputs_dir=tmp_path / "out", scratch=tmp_path / "s",
                     inputs={"target": task}, connection="api_key", model="",
                     proxy_port=1, proxy_token="")
    (tmp_path / "inst" / "venv" / "bin").mkdir(parents=True)
    (tmp_path / "inst" / "venv" / "bin" / "python").write_bytes(b"#!/usr/bin/env python3\n")
    plan = runner.RUNNER.prepare(ctx)
    assert "zaproxy_shim" in " ".join(str(a) for a in plan.argv)
    # Its plan (its target, scan and options) is a file it reads in its jail.
    assert json.loads((tmp_path / "s" / "zap-plan.json").read_text(encoding="utf-8"))["target"] == \
        "http://localhost:8080"
    assert plan.env["DOCKER_HOST"] == "unix:///run/haskap-docker.sock"
    assert not any(v.startswith("hx-") for v in plan.env.values())


# ------------------------------------------------------------------ SARIF conversion

def test_zap_to_sarif_converts_a_report():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "zaproxy_shim",
        _entry().adapter_dir / "shim" / "zaproxy_shim" / "__main__.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    report = {"site": [{"@name": "http://localhost", "alerts": [
        {"pluginid": "10038", "riskcode": "1", "name": "Content Security Policy",
         "desc": "No CSP header found.", "cweid": "693", "wascid": "15",
         "instances": [{"uri": "http://localhost/", "method": "GET"}]},
        {"pluginid": "10021", "riskcode": "2", "name": "X-Content-Type-Options",
         "desc": "Missing X-Content-Type-Options header.", "cweid": "693", "wascid": "15",
         "instances": [{"uri": "http://localhost/", "method": "GET"},
                       {"uri": "http://localhost/api", "method": "POST"}]}
    ]}]}
    sarif = mod.zap_to_sarif(report)
    assert sarif["version"] == "2.1.0"
    runs = sarif["runs"]
    assert len(runs) == 1
    assert runs[0]["tool"]["driver"]["name"] == "OWASP ZAP"
    results = runs[0]["results"]
    assert len(results) == 3
    assert results[0]["ruleId"] == "zap-10038"
    assert results[0]["level"] == "note"
    assert results[1]["ruleId"] == "zap-10021"
    assert results[1]["level"] == "warning"
    rules = {r["id"]: r for r in runs[0]["tool"]["driver"]["rules"]}
    assert "zap-10038" in rules and "zap-10021" in rules
    assert rules["zap-10021"]["properties"]["cweid"] == "693"


def test_zap_to_sarif_handles_an_empty_report():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "zaproxy_shim",
        _entry().adapter_dir / "shim" / "zaproxy_shim" / "__main__.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    sarif = mod.zap_to_sarif({"site": []})
    assert sarif["version"] == "2.1.0"
    assert sarif["runs"][0]["results"] == []


# Its other scans: full (active), API (a definition file), its Automation Framework on a plan;
# its own options from zap: lines, a file they name copied into its container.
def test_its_full_api_and_automation_scans_take_their_plans_from_the_task(tmp_path):

    from adapters.zaproxy_adapter import runner

    e = _entry()
    points = {p.id: p for p in e.manifest.entry_points}
    assert set(points) == {"scan", "full", "api", "automation", "daemon", "gui", "proxy"}
    ws, out, scratch = tmp_path / "ws", tmp_path / "out", tmp_path / "s"
    for d in (ws, out, scratch):
        d.mkdir()
    (ws / "ctx.context").write_text("<context/>", encoding="utf-8")
    (ws / "openapi.yaml").write_text("openapi: 3.0.0\n", encoding="utf-8")
    (ws / "plan.yaml").write_text("jobs: []\n", encoding="utf-8")
    target = tmp_path / "target.md"

    def plan(point: str, text: str) -> dict:
        target.write_text(text, encoding="utf-8")
        ctx = RunContext(entry=e, entry_point=points[point], install_dir=tmp_path / "i",
                         workspace=ws, outputs_dir=out, scratch=scratch,
                         inputs={"target": target}, connection="api_key", model="",
                         proxy_port=broker.PROXY_PORT, proxy_token="")
        runner.RUNNER.prepare(ctx)
        return json.loads((scratch / "zap-plan.json").read_text(encoding="utf-8"))

    p = plan("full", "Scan my app.\nurl: http://app:8080/\nzap: -m 3 -j -n ctx.context\n")
    assert p["mode"] == "full" and p["target"] == "http://app:8080/"
    assert p["options"] == ["-m", "3", "-j", "-n", "ctx.context"]
    assert p["files"] == [str(ws / "ctx.context")]
    p = plan("api", "definition: openapi.yaml\nformat: openapi\n")
    assert p["target"] == "/zap/wrk/openapi.yaml" and p["format"] == "openapi"
    p = plan("automation", "plan: plan.yaml\n")
    assert p["plan"] == str(ws / "plan.yaml")
    with pytest.raises(ValueError, match="Haskap sets"):
        plan("full", "url: http://app/\nzap: -r elsewhere.html\n")
    with pytest.raises(ValueError, match="not a file"):
        plan("full", "url: http://app/\nzap: -n /etc/passwd\n")


def _shim():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "zaproxy_shim_main", _entry().adapter_dir / "shim" / "zaproxy_shim" / "__main__.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Every ZAP is given the container's one way out as its upstream proxy (its only route to the
# person's app), -silent, and a -z the task gives after them.
def test_every_scan_reaches_the_app_through_the_containers_way_out():
    mod = _shim()
    cmd = mod.scan_command({"mode": "full", "target": "http://app/",
                            "options": ["-m", "3", "-z", "-config a=b"]})
    z = cmd[cmd.index("-z") + 1]
    assert "network.connection.httpProxy.port=18080" in z and z.startswith("-silent")
    assert z.endswith("-config a=b") and cmd.count("-z") == 1
    assert cmd[-2:] == ["-m", "3"]
    command, env = mod.server_command({"mode": "daemon", "port": 8090, "apikey": "k",
                                       "options": ["-config", "x=y"]})
    assert command[:6] == ["zap.sh", "-daemon", "-host", "127.0.0.1", "-port", "8090"]
    assert "network.connection.httpProxy.enabled=true" in command
    assert "api.key=k" in command and command[-2:] == ["-config", "x=y"] and env == {}
    command, env = mod.server_command({"mode": "gui", "port": 8080, "options": []})
    assert command == ["/zap/zap-webswing.sh"]
    assert "-port 8090" in env["ZAP_WEBSWING_OPTS"]
    assert "httpProxy.host=127.0.0.1" in env["ZAP_WEBSWING_OPTS"]


# Its daemon and GUI: preview entry points, an API key the run makes (unless the task gives
# one), the port its daemon's -port names, the files their options name copied in.
def test_its_daemon_and_gui_are_preview_servers_with_their_own_plans(tmp_path):
    from adapters.zaproxy_adapter import runner

    e = _entry()
    assert e.manifest.sandbox.preview is True
    points = {p.id: p for p in e.manifest.entry_points}
    assert points["daemon"].timeout_s == points["gui"].timeout_s == 28800
    ws, scratch = tmp_path / "ws", tmp_path / "s"
    ws.mkdir()
    (ws / "my.session").write_text("s", encoding="utf-8")
    task = tmp_path / "task.md"

    def plan(point: str, text: str | None, target: str | None = None) -> dict:
        inputs = {}
        if text is not None:
            task.write_text(text, encoding="utf-8")
            inputs["task"] = task
        if target is not None:
            (tmp_path / "target.md").write_text(target, encoding="utf-8")
            inputs["target"] = tmp_path / "target.md"
        ctx = RunContext(entry=e, entry_point=points[point], install_dir=tmp_path / "i",
                         workspace=ws, outputs_dir=tmp_path / "o", scratch=scratch,
                         inputs=inputs, connection="api_key", model="",
                         proxy_port=broker.PROXY_PORT, proxy_token="")
        runner.RUNNER.prepare(ctx)
        return json.loads((scratch / "zap-plan.json").read_text(encoding="utf-8"))

    p = plan("daemon", None)
    assert p["mode"] == "daemon" and p["port"] == 8080 and len(p["apikey"]) == 32
    p = plan("daemon", "zap: -port 8090 -session my.session -config api.key=mine\n",
             "http://localhost:3000")
    assert p["port"] == 8090 and "apikey" not in p and p["target"] == "http://localhost:3000"
    assert p["options"] == ["-session", "my.session", "-config", "api.key=mine"]
    assert p["files"] == [str(ws / "my.session")]
    p = plan("gui", "zap: -port 8091\n")
    assert p["mode"] == "gui" and p["port"] == 8080 and p["zap_port"] == 8091
    for bad in ("zap: -port 18080\n", "zap: -port 80\n", "zap: -host 0.0.0.0\n",
                "zap: -daemon\n"):
        with pytest.raises(ValueError):
            plan("daemon", bad)
    with pytest.raises(ValueError, match="Webswing"):
        plan("gui", "zap: -port 8080\n")


# Its relay: a connection's bytes reach the server through the drop folder, and what the
# server sends comes back in whole-block records the shim reads.
def test_its_relay_carries_a_connection_both_ways(tmp_path):
    import socket
    import subprocess
    import sys
    import threading

    mod = _shim()
    relay = _entry().adapter_dir / "shim" / "zaproxy_shim" / "relay.py"
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def echo():
        # (Its first connection is the relay's own check that the server answers.)
        while True:
            c, _ = srv.accept()
            data = b""
            while not data.endswith(b"\n"):
                got = c.recv(100)
                if not got:
                    break
                data += got
            if data:
                c.sendall(b"got " + data)
            c.close()

    threading.Thread(target=echo, daemon=True).start()
    code = (f"import runpy,sys,threading,time; m = runpy.run_path({str(relay)!r}); "
            f"g = m['_listen'].__globals__; g['DIR'] = {str(tmp_path)!r}; "
            f"threading.Thread(target=m['_listen'], args=({port},), daemon=True).start(); "
            f"time.sleep(0.3); sys.exit(m['conn']({port}, 'x'))")
    p = subprocess.Popen([sys.executable, "-I", "-c", code], stdout=subprocess.PIPE)
    box = tmp_path / "c" / "x"
    for _ in range(100):
        if box.is_dir():
            break
        import time
        time.sleep(0.05)
    (box / "0").write_bytes(b"hello\n")
    (box / "0.ok").write_bytes(b"")
    out, _ = p.communicate(timeout=20)
    got, rest = mod.records(out)
    assert b"".join(got) == b"got hello\n" and rest == b""
    assert len(out) % mod.RELAY_BLOCK == 0
    # (Its socket is there once the server answers, and says so: <port>.up.)
    assert (tmp_path / f"{port}.up").is_file()


# ------------------------------------------------------------------ its proxy for your browser

# Its intercepting proxy: an entry point that reads the public web (where its others reach only
# the app) and exposes ZAP's proxy port to this computer for the run: its daemon's port, or
# with "view: gui" the GUI's ZAP behind Webswing (8090, or its -port); the plan's
# LaunchPlan.exposed_port is that port.
def test_its_proxy_exposes_zaps_proxy_port_and_reads_the_public_web(tmp_path):
    from adapters.zaproxy_adapter import runner

    e = _entry()
    points = {p.id: p for p in e.manifest.entry_points}
    assert points["proxy"].web == "public" and points["proxy"].exposes
    assert e.manifest.network.web == "none"
    assert not any(points[p].web or points[p].exposes for p in points if p != "proxy")
    ws, scratch = tmp_path / "ws", tmp_path / "s"
    ws.mkdir()
    task = tmp_path / "task.md"

    def plan(text: str):
        task.write_text(text, encoding="utf-8")
        ctx = RunContext(entry=e, entry_point=points["proxy"], install_dir=tmp_path / "i",
                         workspace=ws, outputs_dir=tmp_path / "o", scratch=scratch,
                         inputs={"task": task}, connection="api_key", model="",
                         proxy_port=broker.PROXY_PORT, proxy_token="")
        lp = runner.RUNNER.prepare(ctx)
        return lp, json.loads((scratch / "zap-plan.json").read_text(encoding="utf-8"))

    lp, p = plan("")
    assert p["mode"] == "proxy" and p["serve"] == "daemon" and p["port"] == 8080
    assert p["proxy_port"] == 8080 == lp.exposed_port and len(p["apikey"]) == 32
    lp, p = plan("view: gui\n")
    assert p["serve"] == "gui" and p["port"] == 8080 and p["proxy_port"] == 8090
    assert lp.exposed_port == 8090
    lp, p = plan("view: gui\nzap: -port 8095\n")
    assert p["zap_port"] == 8095 == p["proxy_port"] == lp.exposed_port
    lp, p = plan("zap: -port 8091\n")
    assert p["serve"] == "daemon" and lp.exposed_port == 8091
    mod = _shim()
    command, env = mod.server_command({"mode": "proxy", "serve": "daemon", "port": 8091,
                                       "options": []})
    assert command[:6] == ["zap.sh", "-daemon", "-host", "127.0.0.1", "-port", "8091"]
    command, env = mod.server_command({"mode": "proxy", "serve": "gui", "port": 8080,
                                       "zap_port": 8095, "options": []})
    assert command == ["/zap/zap-webswing.sh"] and "-port 8095" in env["ZAP_WEBSWING_OPTS"]
    # (An entry point that exposes a port has its entry's preview, whose bridge carries it.)
    import yaml

    from harness.entries.manifest import EntryManifest

    doc = yaml.safe_load((e.adapter_dir / "manifest.yaml").read_text(encoding="utf-8"))
    doc["sandbox"]["preview"] = False
    with pytest.raises(ValueError, match="exposes a port"):
        EntryManifest.model_validate(doc)


# Its proxy's root certificate authority, the same across its runs: none kept yet, ZAP makes one
# and writes it out (-certfulldump) to be kept in the entry's home (bound read-write); one kept,
# ZAP loads it (-certload); one about to expire or unreadable, a new one; a task that loads its
# own (-certload) is left to it. The shim keeps only one whose certificate is the one ZAP's API
# serves, readable by its owner alone.
def test_its_proxys_root_certificate_is_made_once_and_kept(tmp_path, monkeypatch):
    import datetime as dt

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    from adapters.zaproxy_adapter import runner
    from harness.entries import homes

    monkeypatch.setattr(homes, "home", lambda entry_id: (tmp_path / "home").resolve())
    (tmp_path / "home").mkdir()
    e = _entry()
    assert e.manifest.sandbox.home
    points = {p.id: p for p in e.manifest.entry_points}
    ws, scratch = tmp_path / "ws", tmp_path / "s"
    ws.mkdir()
    (ws / "mine.pem").write_text("x", encoding="utf-8")
    task = tmp_path / "task.md"
    kept = tmp_path / "home" / runner.ROOT_CA

    def plan(text: str = ""):
        task.write_text(text, encoding="utf-8")
        ctx = RunContext(entry=e, entry_point=points["proxy"], install_dir=tmp_path / "i",
                         workspace=ws, outputs_dir=tmp_path / "o", scratch=scratch,
                         inputs={"task": task}, connection="api_key", model="",
                         proxy_port=broker.PROXY_PORT, proxy_token="")
        lp = runner.RUNNER.prepare(ctx)
        return lp, json.loads((scratch / "zap-plan.json").read_text(encoding="utf-8"))

    def ca(days: float) -> bytes:
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "OWASP Zed Attack Proxy")])
        now = dt.datetime.now(dt.UTC)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .public_key(key.public_key()).serial_number(1)
                .not_valid_before(now - dt.timedelta(days=1))
                .not_valid_after(now + dt.timedelta(days=days)).sign(key, hashes.SHA256()))
        return (cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption()))

    lp, p = plan()
    assert p["ca_keep"] == str(kept) and p["ca_new"] == "first" and "ca_load" not in p
    assert kept.parent in lp.rw
    mod = _shim()
    command, _env = mod.server_command(p)
    assert command[command.index("-certfulldump") + 1] == "/tmp/haskap-ca/zap-root-ca-key.pem"
    assert "-certload" not in command
    kept.write_bytes(ca(365))
    lp, p = plan()
    assert p["ca_load"] == str(kept) and "ca_keep" not in p and kept.parent in lp.rw
    command, env = mod.server_command(p)
    assert command[command.index("-certload") + 1] == "/tmp/haskap-ca/zap-root-ca-key.pem"
    command, env = mod.server_command({**p, "serve": "gui", "port": 8080})
    assert "-certload /tmp/haskap-ca/zap-root-ca-key.pem" in env["ZAP_WEBSWING_OPTS"]
    kept.write_bytes(ca(0.5))
    assert plan()[1]["ca_new"] == "expiring"
    kept.write_bytes(b"not a certificate")
    assert plan()[1]["ca_new"] == "unreadable"
    # The task's own root certificate: Haskap neither loads nor keeps one.
    _lp, p = plan("zap: -certload mine.pem\n")
    assert "ca_load" not in p and "ca_keep" not in p
    assert p["options"] == ["-certload", "mine.pem"]
    # (The daemon and the GUI alone have none of it.)
    task.write_text("", encoding="utf-8")
    ctx = RunContext(entry=e, entry_point=points["daemon"], install_dir=tmp_path / "i",
                     workspace=ws, outputs_dir=tmp_path / "o", scratch=scratch,
                     inputs={"task": task}, connection="api_key", model="",
                     proxy_port=broker.PROXY_PORT, proxy_token="")
    runner.RUNNER.prepare(ctx)
    assert "ca_keep" not in json.loads((scratch / "zap-plan.json").read_text(encoding="utf-8"))
    # What the shim keeps: ZAP's written-out root certificate and key, when its certificate is
    # the one ZAP serves; owner-only.
    made = ca(365)
    served = made.split(b"-----BEGIN PRIVATE KEY-----")[0]

    class Box:
        def __init__(self, data):
            self.data = data

    monkeypatch.setattr(mod, "_get", lambda c, path: c.data)
    kept.unlink()
    mod._keep_ca({"ca_keep": str(kept), "ca_new": "first"}, Box(made), served)
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert kept.read_bytes() == made and (os.stat(kept).st_mode & 0o777) == 0o600
    kept.unlink()
    mod._keep_ca({"ca_keep": str(kept)}, Box(made), ca(365).split(b"-----BEGIN PRIVATE")[0])
    assert not kept.exists()
    # (Written out without its key: not kept.)
    mod._keep_ca({"ca_keep": str(kept)}, Box(served), served)
    assert not kept.exists()


# The exposed port: listened for on this computer's loopback alone (its own number when free,
# else one the kernel gives), each connection carried to that port in the jail through its
# preview's bridge (a stand-in bridge here: the port line, then the bytes), both recorded.
def test_an_exposed_port_is_carried_through_the_preview_bridge(tmp_path):
    import socket
    import threading

    from harness.entries import inbound

    folder = tmp_path / "preview"
    folder.mkdir()
    bridge = winsock_unix.unix_listen(str(folder / inbound.BRIDGE), 4)
    asked = []

    def serve_bridge():
        while True:
            try:
                c, _ = bridge.accept()
            except OSError:
                return
            data = b""
            while data.count(b"\n") < 2:
                data += c.recv(100)
            line, _, rest = data.partition(b"\n")
            asked.append(int(line))
            c.sendall(b"inside " + rest)
            c.close()

    threading.Thread(target=serve_bridge, daemon=True).start()
    taken = socket.socket()
    taken.bind(("127.0.0.1", 0))
    busy = taken.getsockname()[1]
    events: list = []
    try:
        srv = inbound.exposed(busy)
        host, port = srv.getsockname()[:2]
        assert host == "127.0.0.1" and port != busy
        with inbound.serve_exposed(srv, 8080, folder, events.append, "OWASP ZAP's proxy"):
            c = socket.create_connection((host, port), timeout=10)
            c.sendall(b"hello\n")
            got = b""
            while chunk := c.recv(100):
                got += chunk
            c.close()
        assert got == b"inside hello\n" and asked == [8080]
        assert events[0]["control"] == "exposed_port" and events[0]["port"] == port
        assert events[0]["inside"] == 8080 and "this run alone" in events[0]["reason"]
        assert events[1]["control"] == "exposed_connection"
        free = socket.socket()
        free.bind(("127.0.0.1", 0))
        want = free.getsockname()[1]
        free.close()
        srv = inbound.exposed(want)
        assert srv.getsockname()[1] == want
        srv.close()
    finally:
        taken.close()
        bridge.close()


# ZAP itself, jailed, live (its pinned image on Haskap's container engine): its proxy port is
# exposed on this computer's loopback; a client acting as the person's browser fetches a
# stand-in site through it over HTTP and HTTPS (trusting the root certificate the run kept
# for it, zap-root-ca.pem: ZAP signs the site's certificate with it), ZAP reaching the site
# through the run's way out (the public web by its rules, the stand-in's name looked up to it
# here), and ZAP's own API (on its key, through the same proxy) lists both pages it saw.
@pytest.mark.skipif(not __import__("tests.entries.test_scanner_entries", fromlist=["x"])
                    ._ready("zaproxy"), reason="ZAP is not installed here, or no sandbox")
def test_its_proxy_serves_your_browser_live(tmp_path, monkeypatch):
    import http.client
    import socket
    import ssl
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from harness.runtime import browser_gate, container
    from tests.entries.test_codex_security_adapter import _certs
    from tests.support import preview_run

    img = _entry().manifest.sandbox.engine_images[0]
    if container.problem() or container.installed(
            container.Pin(ref=img.ref, digest=img.digest)) is None:
        pytest.skip("ZAP's pinned image or the container engine is missing")
    site = "shop.example.test"
    seen: list = []

    class Site(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.headers.get("Host"), self.path))
            body = f"<html><body>Haskap berries at {self.path}</body></html>".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    plain = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    secure = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    _ca, leaf, key = _certs((site,))
    (tmp_path / "leaf.pem").write_bytes(leaf)
    (tmp_path / "leaf.key").write_bytes(key)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(tmp_path / "leaf.pem", tmp_path / "leaf.key")
    secure.socket = ctx.wrap_socket(secure.socket, server_side=True)
    for s in (plain, secure):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    ports = {80: plain.server_address[1], 443: secure.server_address[1]}
    real_vetted = browser_gate.vetted

    def vetted(host, port, *, local):
        if host.lower() == site and port in ports:
            return ((socket.AF_INET, ("127.0.0.1", ports[port])),), ""
        return real_vetted(host, port, local=local)

    monkeypatch.setattr(browser_gate, "vetted", vetted)
    events: list = []
    out = tmp_path / "out"
    try:
        with preview_run.serving("zaproxy", "proxy", tmp_path, "", 8080,
                                 on_event=events.append) as page:
            if 8080 not in page.ports:
                raise RuntimeError("its page never listened")
            deadline = time.monotonic() + 600
            while time.monotonic() < deadline and not (out / "zap-root-ca.pem").is_file():
                time.sleep(1)
            assert (out / "zap-root-ca.pem").is_file(), "ZAP gave no root certificate"
            (exposed,) = [e for e in events if e.get("control") == "exposed_port"]
            host, port = exposed["host"], exposed["port"]
            assert host == "127.0.0.1"
            api = json.loads((out / "zap-api.json").read_text(encoding="utf-8"))
            assert api["proxy"] == f"{host}:{port}" and api["root_ca"] == "zap-root-ca.pem"
            # The person's browser, its proxy set to ZAP's address on this computer.
            c = http.client.HTTPConnection(host, port, timeout=60)
            c.request("GET", f"http://{site}/plain", headers={"Host": site})
            r = c.getresponse()
            body = r.read()
            assert r.status == 200 and b"Haskap berries at /plain" in body, (r.status, body)
            c.close()
            trust = ssl.create_default_context(cafile=str(out / "zap-root-ca.pem"))
            c = http.client.HTTPSConnection(host, port, timeout=60, context=trust)
            c.set_tunnel(site, 443)
            c.request("GET", "/secure")
            # (The site's certificate as ZAP signed it, with the root the run kept.)
            issuer = dict(x[0] for x in c.sock.getpeercert()["issuer"])
            r = c.getresponse()
            assert r.status == 200 and b"Haskap berries at /secure" in r.read()
            c.close()
            assert "ZAP" in json.dumps(issuer) or "OWASP" in json.dumps(issuer), issuer
            # ZAP's own record of what the browser asked for, from its API through the proxy.
            c = http.client.HTTPConnection(host, port, timeout=60)
            c.request("GET", f"http://zap/JSON/core/view/urls/?apikey={api['apikey']}",
                      headers={"Host": "zap"})
            urls = json.loads(c.getresponse().read())["urls"]
            c.close()
            assert f"http://{site}/plain" in urls and f"https://{site}/secure" in urls, urls
    except RuntimeError:
        pass
    finally:
        plain.shutdown()
        secure.shutdown()
    assert page.outcome is not None and 8080 in page.ports, (
        page.outcome, (out / "zap-output.txt").read_text(errors="replace", encoding="utf-8")[-2000:]
        if (out / "zap-output.txt").is_file() else "")
    assert (site, "/plain") in seen and (site, "/secure") in seen, seen
    # (Stopped as the person stops it: the run ends, its listener on this computer closed.)
    assert page.outcome is not None and page.outcome.status in ("completed", "stopped"), \
        page.outcome
    with pytest.raises(OSError):
        socket.create_connection((host, port), timeout=5).close()
    assert any(e.get("control") == "exposed_connection" for e in events)


# ZAP itself, jailed, live, run twice as the proxy for the person's browser: its first run's ZAP
# makes its root certificate and it is kept in the entry's home (its key with it, owner-only);
# its second run's ZAP loads it (-certload), so the browser that trusted the first run's
# zap-root-ca.pem reaches a stand-in HTTPS site through the second run with nothing more.
@pytest.mark.skipif(not __import__("tests.entries.test_scanner_entries", fromlist=["x"])
                    ._ready("zaproxy"), reason="ZAP is not installed here, or no sandbox")
def test_its_proxys_root_certificate_is_the_same_on_its_next_run_live(tmp_path, monkeypatch):
    import http.client
    import socket
    import ssl
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from adapters.zaproxy_adapter import runner
    from harness.entries import homes
    from harness.runtime import browser_gate, container
    from tests.entries.test_codex_security_adapter import _certs
    from tests.support import preview_run

    img = _entry().manifest.sandbox.engine_images[0]
    if container.problem() or container.installed(
            container.Pin(ref=img.ref, digest=img.digest)) is None:
        pytest.skip("ZAP's pinned image or the container engine is missing")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(homes, "home", lambda entry_id: home.resolve())
    site = "berries.example.test"

    class Site(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"Haskap berries, again"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    secure = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    _ca, leaf, key = _certs((site,))
    (tmp_path / "leaf.pem").write_bytes(leaf)
    (tmp_path / "leaf.key").write_bytes(key)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(tmp_path / "leaf.pem", tmp_path / "leaf.key")
    secure.socket = tls.wrap_socket(secure.socket, server_side=True)
    threading.Thread(target=secure.serve_forever, daemon=True).start()
    real_vetted = browser_gate.vetted

    def vetted(host, port, *, local):
        if host.lower() == site and port == 443:
            return ((socket.AF_INET, ("127.0.0.1", secure.server_address[1])),), ""
        return real_vetted(host, port, local=local)

    monkeypatch.setattr(browser_gate, "vetted", vetted)

    def one(name: str, trusted: Path | None):
        folder = tmp_path / name
        folder.mkdir()
        events: list = []
        got = {}
        with preview_run.serving("zaproxy", "proxy", folder, "", 8080,
                                 on_event=events.append) as page:
            out = folder / "out"
            deadline = time.monotonic() + 600
            # (Its root certificate given; on its first run, kept in its home too.)
            while time.monotonic() < deadline and not (
                    (out / "zap-root-ca.pem").is_file()
                    and (trusted is not None or (home / runner.ROOT_CA).is_file())):
                time.sleep(1)
            if trusted is not None:
                (exposed,) = [e for e in events if e.get("control") == "exposed_port"]
                c = http.client.HTTPSConnection(
                    exposed["host"], exposed["port"], timeout=60,
                    context=ssl.create_default_context(cafile=str(trusted)))
                c.set_tunnel(site, 443)
                c.request("GET", "/again")
                r = c.getresponse()
                got["https"] = (r.status, r.read())
                c.close()
        got["page"] = page
        got["log"] = (folder / "out" / "zap-output.txt").read_text(errors="replace", encoding="utf-8")
        return folder / "out", got

    try:
        first, said = one("one", None)
        kept = home / runner.ROOT_CA
        assert kept.is_file(), said["log"][-2000:]
        if os.name != "nt":  # Windows has no permission bits: its access lists decide
            assert (os.stat(kept).st_mode & 0o777) == 0o600
        data = kept.read_bytes()
        assert b"PRIVATE KEY-----" in data
        assert "Root CA certificate written to /tmp/haskap-ca/" in said["log"]
        pem = (first / "zap-root-ca.pem").read_bytes()
        from cryptography import x509

        assert x509.load_pem_x509_certificate(pem) == x509.load_pem_x509_certificate(data)
        second, said = one("two", first / "zap-root-ca.pem")
        assert said.get("https") == (200, b"Haskap berries, again"), said["log"][-2000:]
        assert (second / "zap-root-ca.pem").read_bytes() == pem
        # (ZAP's own -certload: the one kept, in place of the one it makes as it starts.)
        assert "Root CA certificate loaded from /tmp/haskap-ca/" in said["log"], \
            said["log"][-2000:]
        assert kept.read_bytes() == data
    finally:
        secure.shutdown()
