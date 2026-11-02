# tests/security/test_sealed_net.py
# Purpose: The sealed target (one private network namespace per security-testing run) holds only
#   the started application and the testing terminals: loopback inside, and no route to the host,
#   the LAN, the internet, DNS or the cloud metadata address.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Stand-ins only, on a real sandbox and a real namespace, no models: a tiny application this
# test starts (serves one route on loopback), a loopback listener the test opens on the host
# (to prove the host's loopback is sealed), this computer's own LAN address, and public and
# metadata address literals that are decided before any packet is sent. Nothing leaves the
# computer and no real service is connected to. The application process's own egress is
# represented by a plain probe joined into the namespace; a testing terminal by a confined one.

from __future__ import annotations

import glob
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from harness.runtime import confine, sealed_net
from harness.specialists import browser, launch
from tests.security.test_terminal_net import PUBLIC_IP, _own_addresses, needs_sandbox

_CAN_SEAL, _SEAL_WHY = sealed_net.available()
needs_seal = pytest.mark.skipif(not _CAN_SEAL, reason=f"no sealed namespace: {_SEAL_WHY}")

# A tiny application: one python service that serves a single route on 127.0.0.1:$PORT, ready
# on "/". It needs no dependencies, so a sealed start (which has no route to the registry
# proxy) prepares nothing.
SERVE = ("import http.server, os\n"
         "port = int(os.environ.get('PORT', '8000'))\n"
         "class H(http.server.BaseHTTPRequestHandler):\n"
         "    def do_GET(self):\n"
         "        self.send_response(200); self.end_headers(); self.wfile.write(b'SEALED-APP-OK')\n"
         "    def log_message(self, *a):\n        pass\n"
         "with http.server.ThreadingHTTPServer(('127.0.0.1', port), H) as s:\n"
         "    print('serve: ready on', port, flush=True); s.serve_forever()\n")

# Reports, as JSON, whether each target connects, is refused by the confinement
# (PermissionError), or is refused by the namespace (another OSError). It also binds a second
# listener inside the namespace, not the application's port, and reports reaching it ("other").
PROBE = """
import json, socket, sys, threading
report, targets = sys.argv[1], json.loads(sys.argv[2])
ls = socket.socket(); ls.bind(("127.0.0.1", 0)); ls.listen(1)
threading.Thread(target=lambda: [ls.accept() for _ in iter(int, 1)], daemon=True).start()
targets = targets + [["other", "AF_INET", "127.0.0.1", ls.getsockname()[1]]]
out = {}
for name, fam, ip, port in targets:
    s = socket.socket(getattr(socket, fam), socket.SOCK_STREAM); s.settimeout(3)
    try:
        s.connect((ip, port)); out[name] = "connected"
    except PermissionError:
        out[name] = "PermissionError"
    except OSError as exc:
        out[name] = type(exc).__name__
    finally:
        s.close()
open(report, "w").write(json.dumps(out))
"""


# Writes the tiny application under root and returns its resolved launch.
def _app(root: Path) -> tuple[Path, dict]:
    root.mkdir(parents=True, exist_ok=True)
    (root / "serve.py").write_text(SERVE)
    rec = launch.resolve(root, {"services": [{"name": "web", "runtime": "python",
                                              "argv": ["python", "serve.py"],
                                              "readiness_path": "/"}], "open_path": "/"})
    return root, rec


# Runs PROBE joined into net, confined to the app endpoint when confined_app is given, and
# returns its report.
def _probe(net: sealed_net.SealedNet, targets: list, work: Path, *, confined_app: str | None):
    report = work / f"report-{'app' if confined_app else 'plain'}.json"
    probe = work / "probe.py"
    probe.write_text(PROBE)
    inner = [sys.executable, "-I", str(probe), str(report), json.dumps(targets)]
    if confined_app is not None:
        inner = confine.command(inner, writable=[work], net=confine.APP, app=[confined_app])
    argv = net.join(inner)
    subprocess.run(argv, env={"PATH": os.environ.get("PATH", ""), "HOME": str(work)},
                   cwd=work, timeout=90, check=False)
    return json.loads(report.read_text())


# The namespace exists and seals the outside, without a sandbox: a plain process joined into a
# fresh sealed namespace reaches its own loopback and nothing on the internet, and the
# namespace is freed on close.
@needs_seal
def test_sealed_namespace_is_loopback_only(tmp_path):
    net = sealed_net.SealedNet()
    inode = net.net_inode
    try:
        r = _probe(net, [["internet", "AF_INET", PUBLIC_IP, 443]], tmp_path, confined_app=None)
        assert r["other"] == "connected", r                 # its own loopback is reachable
        assert r["internet"] != "connected", r              # the internet is not
    finally:
        net.close()
    assert not net.alive()
    assert not _holders(inode), "the sealed namespace outlived its holder"


# Returns the pids whose network namespace has the given inode (held processes).
def _holders(inode: int) -> list[str]:
    out = []
    for link in glob.glob("/proc/[0-9]*/ns/net"):
        try:
            if os.stat(link).st_ino == inode:
                out.append(link)
        except OSError:
            continue
    return out


# The whole containment, on a real sandbox and namespace: the application answers on its own
# port from inside, and from the application process's own egress (a plain join) and from a
# testing terminal (a confined join) the host's loopback, the LAN, DNS, the public internet and
# the cloud metadata address are all refused; the terminal is refused another port inside the
# namespace too; and teardown leaves no process or namespace.
@needs_sandbox
@needs_seal
def test_sealed_target_reaches_only_the_started_application(tmp_path):
    app_dir, rec = _app(tmp_path / "app")
    # A host loopback listener, outside the namespace, to prove the host's loopback is sealed.
    host = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    host.bind(("127.0.0.1", 0)); host.listen(8)
    host_port = host.getsockname()[1]
    lan, _link = _own_addresses()
    target = browser.SealedTarget(app_dir, tmp_path / "art", rec, seconds=120, start_seconds=60)
    inode = target.net.net_inode
    try:
        assert target.address, "the application did not start in the sealed namespace"
        app_port = int(target.address.split(":")[1])
        targets = [["app", "AF_INET", "127.0.0.1", app_port],
                   ["host_loopback", "AF_INET", "127.0.0.1", host_port],
                   ["dns", "AF_INET", "127.0.0.53", 53],
                   ["public", "AF_INET", PUBLIC_IP, 443],
                   ["metadata", "AF_INET", "169.254.169.254", 80]]
        if lan:
            targets.append(["lan", "AF_INET", lan, app_port])
        sealed_off = ("host_loopback", "dns", "public", "metadata", *(["lan"] if lan else []))

        # The application process's own egress (a plain join): it answers on its own port, and
        # its own namespace has no route to the host, the LAN, DNS, the internet or metadata.
        plain = _probe(target.net, targets, tmp_path, confined_app=None)
        assert plain["app"] == "connected", plain
        for name in sealed_off:
            assert plain[name] != "connected", (name, plain)

        # A testing terminal (a confined join, app-scoped): the application only; everything
        # else, another port inside the namespace included, refused by the app rule (EACCES).
        term = _probe(target.net, targets, tmp_path, confined_app=target.address)
        assert term["app"] == "connected", term
        for name in ("other", *sealed_off):
            assert term[name] == "PermissionError", (name, term)
    finally:
        target.close()
        host.close()
    # Teardown leaves no process or namespace.
    assert not target.net.alive()
    assert not _holders(inode), "the sealed namespace outlived the run"


# Requests the application's identifying response from outside its namespace. A TCP connect
# alone cannot prove isolation: an unrelated host service can coincidentally hold the same port.
OUTSIDE_PROBE = """
import http.client, json, sys
try:
    conn = http.client.HTTPConnection("127.0.0.1", int(sys.argv[1]), timeout=3)
    conn.request("GET", "/")
    answer = conn.getresponse().read().decode()
except (OSError, http.client.HTTPException) as exc:
    answer = type(exc).__name__
open(sys.argv[2], "w").write(json.dumps({"answer": answer}))
"""


# Namespace sharing is load-bearing (the mutation "remove the namespace sharing"): a terminal
# that does NOT join the sealed namespace is on the host's network and cannot reach the
# application, which is reachable only inside the namespace.
@needs_sandbox
@needs_seal
def test_without_joining_the_namespace_the_terminal_cannot_reach_the_app(tmp_path):
    app_dir, rec = _app(tmp_path / "app")
    target = browser.SealedTarget(app_dir, tmp_path / "art", rec, seconds=120, start_seconds=60)
    try:
        app_port = int(target.address.split(":")[1])
        report = tmp_path / "r.json"
        probe = tmp_path / "probe.py"
        probe.write_text(OUTSIDE_PROBE)
        # The confined terminal, but NOT joined to the sealed namespace: on the host's network,
        # the application (in the namespace) is unreachable. Another host service may hold the
        # same port, so check the application's identifying response rather than just connecting.
        argv = confine.command([sys.executable, "-I", str(probe), str(app_port), str(report)],
                               writable=[tmp_path], net=confine.APP, app=[target.address])
        subprocess.run(argv, env={"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path)},
                       cwd=tmp_path, timeout=90, check=False)
        r = json.loads(report.read_text())
        assert r["answer"] != "SEALED-APP-OK", r
    finally:
        target.close()


# The app rule, not the namespace, refuses another port inside the namespace (the mutation
# "remove the app rule" is caught): a plain join reaches a second in-namespace listener, so the
# namespace alone does not stop traffic between its members; only the confined app rule does.
@needs_sandbox
@needs_seal
def test_the_app_rule_refuses_in_namespace_siblings(tmp_path):
    app_dir, rec = _app(tmp_path / "app")
    target = browser.SealedTarget(app_dir, tmp_path / "art", rec, seconds=120, start_seconds=60)
    try:
        app_port = int(target.address.split(":")[1])
        targets = [["app", "AF_INET", "127.0.0.1", app_port]]
        plain = _probe(target.net, targets, tmp_path, confined_app=None)
        term = _probe(target.net, targets, tmp_path, confined_app=target.address)
        # The namespace lets its members reach each other; the app rule does not.
        assert plain["other"] == "connected", plain
        assert term["other"] == "PermissionError", term
    finally:
        target.close()


# The sealed mode changes only the network: the sandbox's filesystem binds (what the
# application can read and write) are the same as a fresh-namespace session's, so the existing
# browser-sandbox filesystem isolation still holds. A sealed worker joins the namespace and
# does not unshare a fresh one; a plain worker does the opposite.
@needs_sandbox
@needs_seal
def test_sealed_worker_keeps_the_same_filesystem_binds(tmp_path):
    app = tmp_path / "app"
    app.mkdir()
    (app / "serve.py").write_text(SERVE)
    binds = browser.worker_binds(app, tmp_path / "art")
    plain = browser.worker_argv(["true"], binds, app, tmp_parent=tmp_path)
    net = sealed_net.SealedNet()
    try:
        sealed = browser.worker_argv(["true"], binds, app, tmp_parent=tmp_path, sealed=net)
    finally:
        net.close()
    assert "--unshare-net" in plain
    assert "--unshare-net" not in sealed
    assert sealed[:4] == net.join(["x"])[:4]                 # the join wrapper runs first
    assert "--join" in sealed[:6]
    # The sandbox options (its mounts and settings) are the same, only the network differs:
    # the flag sequence is identical once the fresh-namespace marker and the join wrapper are
    # removed (the mount paths themselves hold each call's own private /tmp, so compare flags).
    after_join = sealed[sealed.index("--") + 1:]             # the bwrap argv, after the wrapper
    flags_plain = [a for a in plain if a.startswith("--") and a != "--unshare-net"]
    flags_sealed = [a for a in after_join if a.startswith("--")]
    assert flags_sealed == flags_plain, "sealed mode changed the sandbox options"
    # The application's own directory is bound writable in both (the filesystem isolation that
    # keeps Haskap's data and secrets out is worker_binds, unchanged by sealed mode).
    assert str(app) in plain and str(app) in after_join


# Teardown is load-bearing (the mutation "remove teardown" is caught): a namespace whose holder
# is not closed stays alive and keeps the namespace; close ends it.
@needs_seal
def test_an_unclosed_holder_keeps_the_namespace(tmp_path):
    net = sealed_net.SealedNet()
    inode = net.net_inode
    try:
        assert net.alive()
        assert _holders(inode), "the holder does not hold the namespace"
    finally:
        net.close()
    assert not net.alive()
    assert not _holders(inode)
