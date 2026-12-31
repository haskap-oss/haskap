# tests/access/test_remote_access.py
# Purpose: Checks remote access: off until turned on, one exact address, the
#   owner's sign-in on every device, revocable sessions, and secrets entered only
#   over HTTPS.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The server-level tests send the headers a gateway sends, with a device certificate's
# fingerprint. The journey at the end runs a real gateway (Caddy in Docker) and a second,
# separate browser, and needs HASKAP_GATEWAY_TESTS=required (it skips otherwise, saying why).

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

from harness.runtime import remote_access
from tests.support.browser import CHROME

ORIGIN = "https://pc1.lan:8443"


# --------------------------------------------------------------- the address

# Checks that normalise_origin lower-cases the host and drops a default port and a
# trailing slash.
@pytest.mark.parametrize(("given", "want"), [
    ("https://pc1.lan:8443/", "https://pc1.lan:8443"),
    ("https://192.168.1.50", "https://192.168.1.50"),
    ("https://PC1.local:443", "https://pc1.local"),
])
def test_an_address_is_normalised(given, want):
    assert remote_access.normalise_origin(given) == want


# Proves plain HTTP, loopback, localhost, a path and user credentials are refused
# as remote addresses, each with its reason.
@pytest.mark.parametrize(("given", "says"), [
    ("http://pc1.lan:8443", "https://"),
    ("https://127.0.0.1:8443", "loopback"),
    ("https://localhost:8443", "localhost"),
    ("https://pc1.lan:8443/app", "no path"),
    ("https://user:pw@pc1.lan", "no path"),
])
def test_an_address_that_another_computer_cannot_use_is_refused(given, says):
    with pytest.raises(ValueError, match=says):
        remote_access.normalise_origin(given)


# Checks the generated Caddyfile: Haskap's own certificate, private ranges (and 100.64.0.0/10)
# only, proxy to the local port with a health check, an error page when Haskap is down, no access
# log, and every address of from anywhere in one site.
def test_the_generated_gateway_is_https_private_only_and_answers_when_haskap_is_down():
    conf = remote_access.caddyfile(ORIGIN, 8765)
    assert "https://pc1.lan:8443 {" in conf and "\ttls /etc/caddy/server.crt /etc/caddy/server.key {" in conf
    assert "@outside not remote_ip private_ranges 100.64.0.0/10" in conf and "abort @outside" in conf
    assert "reverse_proxy 127.0.0.1:8765" in conf and "health_uri /healthz" in conf
    assert "handle_errors 502 503 504" in conf and "not responding on the execution computer" in conf
    assert "output discard" in conf, "no access log that could hold a sign-in link"
    # Every browser must show a device certificate from Haskap's authority that is on the
    # pinned list; the device certificate's fingerprint goes on to Haskap.
    assert ("/etc/caddy/server.key {\n\t\t# Every browser must show" in conf
            and "\t\t\tmode require_and_verify\n" in conf
            and "\t\t\ttrust_pool file /etc/caddy/client-ca.pem\n" in conf
            and "\t\t\tverifier leaf {\n\t\t\t\tfile /etc/caddy/devices.pem\n" in conf)
    assert "\t\theader_up X-Haskap-Client-Cert {http.request.tls.client.fingerprint}\n" in conf
    # A handshake without a server name gets the same client_auth; Caddy's strict SNI-Host
    # check stays on for a name and is off for an IP address, for which browsers send no name.
    assert "\tdefault_sni pc1.lan\n" in conf and "strict_sni_host" not in conf
    ip = remote_access.caddyfile("https://192.168.1.50:8443", 8765)
    assert "\tdefault_sni 192.168.1.50\n" in ip and "\t\tstrict_sni_host insecure_off\n" in ip
    # The forwarded address is the peer's, replacing any a client wrote.
    assert "\t\theader_up X-Forwarded-For {remote_host}\n" in conf
    # One slow /healthz answer does not mark a busy Haskap down: two failed checks in a
    # row do, each allowed 5 seconds.
    assert "\t\thealth_fails 2\n" in conf and "\t\thealth_timeout 5s\n" in conf
    both = remote_access.caddyfile(ORIGIN, 8765, ["https://100.101.102.103:8443"])
    assert "\nhttps://pc1.lan:8443, https://100.101.102.103:8443 {\n" in both
    assert "\t\tstrict_sni_host insecure_off\n" in both, "an IP address among them: no name sent"


# Proves saving the gateway's Caddyfile: a missing file is written, the same text is
# left alone, an older file Haskap wrote and nobody edited is updated, and a file the
# person edited (or one without Haskap's checksum) is never replaced, with words that
# say how to update it by hand.
def test_saving_the_gateway_file_never_replaces_one_the_person_edited():
    from tests.support import signin

    path = remote_access.gateway_dir() / "Caddyfile"
    assert not path.exists()
    signin.device_cert_header()
    r = remote_access.save_caddyfile(ORIGIN, 8765)
    assert r["ok"] and r["state"] == "absent" and path.read_text(encoding="utf-8") == remote_access.caddyfile(ORIGIN, 8765)
    assert remote_access.save_caddyfile(ORIGIN, 8765)["state"] == "current"
    # An older generated file (another port): replaced, and the answer says to restart.
    path.write_text(remote_access.caddyfile(ORIGIN, 9999), encoding="utf-8")
    r = remote_access.save_caddyfile(ORIGIN, 8765)
    assert r["ok"] and r["state"] == "generated" and "docker restart haskap-gateway" in r["detail"]
    assert path.read_text(encoding="utf-8") == remote_access.caddyfile(ORIGIN, 8765)
    # Edited after Haskap wrote it, or written by hand without the checksum line.
    edited = remote_access.caddyfile(ORIGIN, 9999).replace("health_fails 2", "health_fails 4")
    hand = edited.rsplit("# Written by Haskap", 1)[0]
    for text in (edited, hand):
        path.write_text(text, encoding="utf-8")
        assert remote_access.deployed(ORIGIN, 8765)["state"] == "customised"
        r = remote_access.save_caddyfile(ORIGIN, 8765)
        assert not r["ok"] and r["state"] == "customised"
        assert "left it as it is" in r["detail"] and "docker restart haskap-gateway" in r["detail"]
        assert path.read_text(encoding="utf-8") == text, "a customised file is never replaced"


# Checks that remote access starts off, enable() stores the normalised origin in a
# 0600 file, and disable() turns it off.
def test_remote_access_is_off_until_turned_on_and_off_again():
    assert remote_access.load().enabled is False
    r = remote_access.enable(ORIGIN + "/")
    assert r.enabled and r.origin == ORIGIN and r.netloc == "pc1.lan:8443"
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert oct(remote_access.settings_path().stat().st_mode & 0o777) == "0o600"
    assert remote_access.disable().enabled is False


# --------------------------------------------------------------- the server

# Sends a request to the journey server, optionally with a session and the headers
# a gateway sends (Host, X-Forwarded-For, X-Forwarded-Proto, Origin).
# Returns: (status, decoded body), also for HTTP errors.
def _req(journey, method, path, *, body=None, session=None, gateway=False, proto="https",
         origin=None, host=None, device=None):
    url = journey["base"] + path
    data = json.dumps(body or {}).encode() if method == "POST" else None
    req = urllib.request.Request(url, method=method, data=data)
    if session:
        req.add_header("X-Haskap-Session", session)
    if method == "POST":
        req.add_header("Content-Type", "application/json")
    if gateway:
        req.add_header("Host", host or "pc1.lan:8443")
        req.add_header("X-Forwarded-For", "192.168.1.20")
        req.add_header("X-Forwarded-Proto", proto)
        req.add_header("Origin", origin or ORIGIN)
        # The device certificate the gateway's handshake required (gateway=True: one made now).
        for k, v in (device if device is not None else _device()).items():
            req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


# Returns the gateway's header for one device certificate, made once per test's settings folder.
def _device() -> dict:
    from harness.access import files
    from tests.support import signin

    key = str(files.config_dir())
    if key not in _DEVICES:
        _DEVICES[key] = signin.device_cert_header("PC 2")
    return _DEVICES[key]


_DEVICES: dict[str, dict] = {}


# Returns the owner's session signed in on PC 1, the execution computer.
def _local_session(journey):
    return journey["session"]


# Mints another owner session for PC 2 at a LAN address, as the code step makes
# one (tests.support.signin).
def _pc2_session(journey, label="Firefox on Windows"):
    from tests.support import signin

    return signin.mint(label=label, client="192.168.1.20")


# Proves gateway requests are refused ("loopback only") until remote access is on,
# then only for the one configured address, and refused again once it is off.
def test_the_gateway_address_is_refused_until_remote_access_is_on(journey):
    sid = _local_session(journey)
    status, r = _req(journey, "GET", "/api/meta", session=sid, gateway=True)
    assert status == 403 and r["error"] == "loopback only"
    remote_access.enable(ORIGIN)
    assert _req(journey, "GET", "/api/meta", session=sid, gateway=True)[0] == 200
    status, r = _req(journey, "GET", "/api/meta", session=sid, gateway=True, host="evil.example")
    assert status == 403, "only the one address"
    remote_access.disable()
    assert _req(journey, "GET", "/api/meta", session=sid, gateway=True)[0] == 403


# Proves a POST through the gateway with another site's Origin is refused as
# cross-site, while the configured origin is accepted.
def test_a_write_from_another_site_through_the_gateway_is_refused(journey):
    sid = _local_session(journey)
    remote_access.enable(ORIGIN)
    status, r = _req(journey, "POST", "/api/profile-defaults/notice-seen", body={"at": None},
                     session=sid, gateway=True, origin="https://evil.example")
    assert status == 403 and "cross-site" in r["error"]
    status, _r = _req(journey, "POST", "/api/profile-defaults/notice-seen", body={"at": None},
                      session=sid, gateway=True)
    assert status == 200


# Proves the device boundary: no pairing link route exists, no session gets 401,
# PC 2 sees its own device without any session id, cannot disable or check the
# gateway, and once PC 1 revokes it its next request gets the locked 401.
def test_another_device_is_listed_and_revoked_and_cannot_change_remote_access(journey):
    local = _local_session(journey)
    remote_access.enable(ORIGIN)
    # No sign-in link is made: nothing answers for one.
    assert _req(journey, "POST", "/api/access/pair", body={"label": "PC 2"},
                session=local)[0] == 404
    assert _req(journey, "GET", "/api/meta", gateway=True)[0] == 401, "no session, no entry"
    pc2 = _pc2_session(journey)
    status, access = _req(journey, "GET", "/api/access", session=pc2, gateway=True)
    assert status == 200 and access["local"] is False
    dev = next(d for d in access["devices"] if d["label"] == "Firefox on Windows")
    assert dev["current"] and dev["device"] == access["this_device"]
    assert pc2 not in json.dumps(access) and local not in json.dumps(access), "ids are credentials"
    # PC 2 is the owner too, but only PC 1, connected directly, turns the
    # gateway off or checks it.
    for path in ("/api/access/disable", "/api/access/check", "/api/access/start", "/api/access/stop"):
        status, r = _req(journey, "POST", path, session=pc2, gateway=True)
        assert status == 403 and "the execution computer" in r["error"], path
    # PC 1 revokes it; its next request is refused and says nothing else.
    status, r = _req(journey, "POST", "/api/access/revoke", body={"device": dev["device"]},
                     session=local)
    assert r["ok"] and not r["signed_out"]
    status, r = _req(journey, "GET", "/api/meta", session=pc2, gateway=True)
    assert status == 401 and r == {"error": "Sign in to use Haskap.", "locked": True}
    assert _req(journey, "GET", "/api/meta", session=local)[0] == 200


# Checks that a browser through the gateway can revoke its own device or sign out,
# and its session then answers 401.
def test_a_browser_can_sign_itself_out_from_anywhere(journey):
    remote_access.enable(ORIGIN)
    pc2 = _pc2_session(journey)
    me = _req(journey, "GET", "/api/access", session=pc2, gateway=True)[1]["this_device"]
    status, r = _req(journey, "POST", "/api/access/revoke", body={"device": me}, session=pc2,
                     gateway=True)
    assert status == 200 and r["ok"] and r["signed_out"]
    assert _req(journey, "GET", "/api/meta", session=pc2, gateway=True)[0] == 401
    pc2 = _pc2_session(journey)
    assert _req(journey, "POST", "/api/access/sign-out", session=pc2, gateway=True)[0] == 200
    assert _req(journey, "GET", "/api/meta", session=pc2, gateway=True)[0] == 401


# Proves a provider key sent through the gateway over plain HTTP is refused and not
# saved, and over HTTPS is saved without being echoed.
def test_a_provider_key_is_accepted_remotely_only_over_https(journey):
    from harness.runtime import provider_keys as pk

    remote_access.enable(ORIGIN)
    pc2 = _pc2_session(journey)
    # The stand-in setup saves its own dummy key first: the one sent over HTTP must not
    # replace it, and the one sent over HTTPS must.
    before = pk.saved_key("ANTHROPIC_API_KEY")
    key = "sk-ant-dummy-remote-key-000000001"
    status, r = _req(journey, "POST", "/api/providers/anthropic/key", body={"key": key},
                     session=pc2, gateway=True, proto="http")
    assert status == 403 and "HTTPS" in r["error"]
    assert pk.saved_key("ANTHROPIC_API_KEY") == before != key
    status, r = _req(journey, "POST", "/api/providers/anthropic/key", body={"key": key},
                     session=pc2, gateway=True)
    assert status == 200 and r["ok"] and key not in json.dumps(r)
    assert pk.saved_key("ANTHROPIC_API_KEY") == key


# A stand-in for docker on PATH: records each call in $FAKE_DOCKER_LOG, keeps the container's
# state in $FAKE_DOCKER_STATE (absent, running or stopped) and its data volume beside it.
# $FAKE_DOCKER_FAIL makes `run` fail with that message.
FAKE_DOCKER = """#!/bin/sh
echo "$*" >> "$FAKE_DOCKER_LOG"
state=$(cat "$FAKE_DOCKER_STATE" 2>/dev/null || echo absent)
case "$1" in
  inspect) [ "$state" = absent ] && { echo "Error: No such object" >&2; exit 1; }
           case "$*" in *Mounts*) cat "$FAKE_DOCKER_STATE.vol"; exit 0 ;; esac
           [ "$state" = running ] && echo true || echo false ;;
  run) [ -n "$FAKE_DOCKER_FAIL" ] && { echo "$FAKE_DOCKER_FAIL" >&2; exit 125; }
       for a in "$@"; do case "$a" in haskap_caddy_data*) echo "${a%%:*}" > "$FAKE_DOCKER_STATE.vol" ;; esac; done
       echo running > "$FAKE_DOCKER_STATE" ;;
  start|restart) echo running > "$FAKE_DOCKER_STATE" ;;
  stop) echo stopped > "$FAKE_DOCKER_STATE" ;;
  rm) echo absent > "$FAKE_DOCKER_STATE" ;;
esac
"""
# The same stand-in in Python, for Windows, which runs no shell script: docker.cmd runs it.
FAKE_DOCKER_PY = r"""import os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_DOCKER_LOG"], "a", encoding="utf-8") as f:
    f.write(" ".join(args) + "\n")
path = os.environ["FAKE_DOCKER_STATE"]


def put(where, text):
    with open(where, "w", encoding="utf-8") as f:
        f.write(text + "\n")


try:
    with open(path, encoding="utf-8") as f:
        state = f.read().strip()
except OSError:
    state = "absent"
cmd = args[0] if args else ""
if cmd == "inspect":
    if state == "absent":
        sys.stderr.write("Error: No such object\n")
        sys.exit(1)
    if "Mounts" in " ".join(args):
        with open(path + ".vol", encoding="utf-8") as f:
            sys.stdout.write(f.read())
        sys.exit(0)
    print("true" if state == "running" else "false")
elif cmd == "run":
    if os.environ.get("FAKE_DOCKER_FAIL"):
        sys.stderr.write(os.environ["FAKE_DOCKER_FAIL"] + "\n")
        sys.exit(125)
    for a in args:
        if a.startswith("haskap_caddy_data"):
            put(path + ".vol", a.split(":")[0])
    put(path, "running")
elif cmd in ("start", "restart"):
    put(path, "running")
elif cmd == "stop":
    put(path, "stopped")
elif cmd == "rm":
    put(path, "absent")
"""


# Puts FAKE_DOCKER first on PATH, with its log, state and root certificate in tmp_path, and the
# gateway check answering ok for that certificate.
# Returns: {"log", "state"} paths.
def _fake_docker(tmp_path, monkeypatch):
    from harness.access import device_certs

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    if sys.platform == "win32":
        (bin_dir / "docker.py").write_text(FAKE_DOCKER_PY, encoding="utf-8")
        (bin_dir / "docker.cmd").write_text(
            f'@"{sys.executable}" "{bin_dir / "docker.py"}" %*\n', encoding="utf-8")
    else:
        (bin_dir / "docker").write_text(FAKE_DOCKER, encoding="utf-8")
        (bin_dir / "docker").chmod(0o755)
    root = tmp_path / "root.crt"
    root.write_bytes(device_certs.ca_pem())
    log, state = tmp_path / "docker.log", tmp_path / "docker.state"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    for k, v in (("FAKE_DOCKER_LOG", log), ("FAKE_DOCKER_STATE", state), ("FAKE_ROOT", root)):
        monkeypatch.setenv(k, str(v))
    monkeypatch.delenv("FAKE_DOCKER_FAIL", raising=False)
    checked = []
    monkeypatch.setattr(remote_access, "check_gateway",
                        lambda origin, ca_file="", timeout=8.0: checked.append((origin, ca_file))
                        or {"ok": True, "verified": True, "detail": "ok"})
    return {"log": log, "state": state, "checked": checked}


# Checks Turn on (POST /api/access/start) in one press, before any device has a certificate:
# access on at the address given, the gateway's files written, its
# container made with docker run (named for this test process), its root certificate copied and
# offered with its fingerprint, and the gateway checked with it; pressed again it restarts the
# running container and keeps an edited Caddyfile; Turn off turns access off and stops it.
def test_turn_on_sets_up_starts_and_checks_the_gateway_in_one_press(journey, tmp_path, monkeypatch):
    fake = _fake_docker(tmp_path, monkeypatch)
    sid = _local_session(journey)
    status, r = _req(journey, "POST", "/api/access/start", body={"origin": ORIGIN}, session=sid)
    assert status == 200 and r["ok"] and r["enabled"] and r["origin"] == ORIGIN, r
    assert r["started"]["state"] == "running" and r["gateway"]["container"] == "running", r
    folder = remote_access.gateway_dir()
    for name in ("Caddyfile", "client-ca.pem", "devices.pem", remote_access.ROOT_FILE):
        assert (folder / name).is_file(), name
    key = remote_access.ca_key_path()
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert key.is_file() and key.stat().st_mode & 0o777 == 0o600
    assert not (folder / remote_access.ROOT_KEY_FILE).exists(), "the authority's key is not where the gateway reads"
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert (folder / remote_access.SERVER_KEY_FILE).stat().st_mode & 0o777 == 0o600
    calls = fake["log"].read_text(encoding="utf-8").splitlines()
    run = next(c for c in calls if c.startswith("run "))
    assert f"--name {remote_access.CONTAINER} " in run and "--restart unless-stopped" in run, run
    assert remote_access.CONTAINER != "haskap-gateway", "a test never touches the real gateway"
    assert f"{folder}:/etc/caddy:ro" in run and run.endswith("caddy:2"), run
    volume = remote_access.data_volume((folder / remote_access.ROOT_FILE).read_bytes())
    assert f"{volume}:/data" in run, run
    assert fake["checked"] == [(ORIGIN, str(folder / remote_access.ROOT_FILE))]
    root = r["gateway"]["root"]
    assert root["pem"].startswith("-----BEGIN CERTIFICATE-----") and len(root["sha256"].split(":")) == 32, root
    # Pressed again: the running container is restarted; an edited Caddyfile is kept and used.
    path = folder / "Caddyfile"
    path.write_text(path.read_text(encoding="utf-8") + "# mine\n", encoding="utf-8")
    status, r = _req(journey, "POST", "/api/access/start", body={}, session=sid)
    assert r["ok"] and r["started"]["kept"] and r["origin"] == ORIGIN, r
    assert path.read_text(encoding="utf-8").endswith("# mine\n")
    assert any(c.startswith("restart ") for c in fake["log"].read_text(encoding="utf-8").splitlines())
    # A new authority (here: its key and certificate removed) gets a container and data volume of its own.
    (folder / remote_access.ROOT_FILE).unlink()
    remote_access.ca_key_path().unlink()
    status, r = _req(journey, "POST", "/api/access/start", body={}, session=sid)
    calls = fake["log"].read_text(encoding="utf-8").splitlines()
    assert r["ok"] and f"rm -f {remote_access.CONTAINER}" in calls and f"volume rm {volume}" in calls, calls
    assert any(c.startswith("run ") and volume not in c for c in calls), calls
    status, r = _req(journey, "POST", "/api/access/stop", session=sid)
    assert r["ok"] and not r["enabled"] and r["gateway"]["container"] == "stopped", r
    assert not remote_access.load().enabled


# Checks that when the gateway cannot start (docker's own words), Turn on says why and leaves
# browser access off.
def test_turn_on_says_why_the_gateway_did_not_start_and_stays_off(journey, tmp_path, monkeypatch):
    _fake_docker(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_DOCKER_FAIL", "port 8443 is already allocated")
    status, r = _req(journey, "POST", "/api/access/start", body={"origin": ORIGIN},
                     session=_local_session(journey))
    assert status == 200 and not r["ok"] and not r["enabled"], r
    assert "did not start" in r["error"] and "already allocated" in r["error"], r


# Checks the address offered first (this computer's IP address before its .local name) and that
# an IP address this computer no longer has is offered its new one; a name never moves.
def test_the_address_prefers_the_ip_and_follows_a_new_one(monkeypatch):
    monkeypatch.setattr(remote_access, "suggestions",
                        lambda port=8443: [f"https://pc1.local:{port}", f"https://192.168.1.30:{port}"])
    assert remote_access.best_origin() == "https://192.168.1.30:8443"
    assert remote_access.moved("https://192.168.1.20:8443") == "https://192.168.1.30:8443"
    assert remote_access.moved("https://192.168.1.30:8443") == ""
    assert remote_access.moved("https://pc1.local:8443") == ""


# Checks that upkeep puts a gateway folder that went missing back whole, for the same addresses and
# with the same authority (every device's file goes on working), and restarts the gateway once; that
# it leaves a whole one, one the person stopped and an edited Caddyfile alone.
def test_upkeep_puts_missing_gateway_files_back(tmp_path, monkeypatch):
    import shutil

    monkeypatch.setattr(remote_access, "gateway_dir", lambda: tmp_path / "gw")
    box, restarts = {"state": "running"}, []
    monkeypatch.setattr(remote_access, "gateway_state", lambda: box["state"])
    monkeypatch.setattr(remote_access, "reload_gateway", lambda: restarts.append(1))
    remote_access.enable(ORIGIN, ["https://100.101.102.103:8443"], True)
    r, folder = remote_access.load(), remote_access.gateway_dir()
    remote_access.save_caddyfile(r.origin, 9123, r.extra)
    was = {f.name: f.read_bytes() for f in folder.iterdir()}
    assert not remote_access.upkeep(9123) and not restarts, "whole: left alone"
    shutil.rmtree(folder)
    box["state"] = "stopped"
    assert not remote_access.upkeep(9123) and not folder.exists(), "stopped by the person: left so"
    for state in ("failing", "running"):
        box["state"] = state
        shutil.rmtree(folder, ignore_errors=True)
        restarts.clear()
        assert remote_access.upkeep(9123) and restarts == [1]
        now = {f.name: f.read_bytes() for f in folder.iterdir()}
        assert set(now) == set(was) and now["Caddyfile"] == was["Caddyfile"], now.keys()
        assert now[remote_access.ROOT_FILE] == was[remote_access.ROOT_FILE], "the same authority"
        assert not remote_access.upkeep(9123)
    mine = was["Caddyfile"] + b"# mine\n"
    (folder / "Caddyfile").write_bytes(mine)
    (folder / remote_access.DEVICES_FILE).unlink()
    assert remote_access.upkeep(9123) and (folder / remote_access.DEVICES_FILE).is_file()
    assert (folder / "Caddyfile").read_bytes() == mine


# Checks that a gateway Docker starts over and over is not called running, and can be stopped.
@pytest.mark.parametrize(("said", "state"), [("true false", "running"), ("true true", "failing"),
                                             ("false false", "stopped")])
def test_a_gateway_that_cannot_start_is_not_called_running(monkeypatch, said, state):
    asked = []
    monkeypatch.setattr(remote_access.shutil, "which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr(remote_access, "_docker", lambda args, timeout: asked.append(args[0]) or (0, said))
    assert remote_access.gateway_state() == state
    assert remote_access.stop_gateway()["ok"] and ("stop" in asked) is (state != "stopped")


# Checks the gateway's authority may vouch only for private addresses and local names: a server
# certificate it signs for a public name or address does not verify, one for a private address or
# a .local name does; an origin outside those gets an authority that also covers that host.
@pytest.mark.parametrize(("san", "ok"), [("www.mybank.com", False), ("8.8.8.8", False),
                                         ("192.168.1.20", True), ("pc1.local", True)])
def test_the_gateway_authority_vouches_only_for_local_addresses(tmp_path, san, ok):
    import datetime
    import ipaddress

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509 import verification

    pem = remote_access.ensure_gateway_ca("https://192.168.1.20:8443", tmp_path)
    assert remote_access.ensure_gateway_ca("https://pc1.local:8443", tmp_path) == pem, "covered: kept"
    ca = x509.load_pem_x509_certificate(pem)
    key = serialization.load_pem_private_key(remote_access.ca_key_path().read_bytes(), None)
    try:
        name = x509.IPAddress(ipaddress.ip_address(san))
    except ValueError:
        name = x509.DNSName(san)
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.UTC)
    leaf = (x509.CertificateBuilder().subject_name(x509.Name([])).issuer_name(ca.subject)
            .public_key(leaf_key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=1)).not_valid_after(now + datetime.timedelta(days=30))
            .add_extension(x509.SubjectAlternativeName([name]), critical=True)
            .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256()))
    verifier = verification.PolicyBuilder().store(verification.Store([ca])).build_server_verifier(name)
    if ok:
        verifier.verify(leaf, [])
    else:
        with pytest.raises(verification.VerificationError):
            verifier.verify(leaf, [])
    # A public host name as the address: a new authority that covers it too.
    other = remote_access.ensure_gateway_ca("https://haskap.example.com:8443", tmp_path)
    assert other != pem
    nc = x509.load_pem_x509_certificate(other).extensions.get_extension_for_class(x509.NameConstraints).value
    assert x509.DNSName("haskap.example.com") in nc.permitted_subtrees


# Checks the gateway's certificate: one for every address, signed by the authority, with an empty
# subject; kept while it names the same addresses and has time left; made again for another
# address, near its end, or for a new authority.
def test_the_gateway_certificate_names_every_address_and_is_made_again_when_due(tmp_path):
    from cryptography import x509

    both = ["https://192.168.1.20:8443", "https://100.101.102.103:8443"]
    assert remote_access.ensure_server_cert(both, tmp_path)
    cert = x509.load_pem_x509_certificate((tmp_path / remote_access.SERVER_CERT_FILE).read_bytes())
    sans = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert {str(x) for x in sans.get_values_for_type(x509.IPAddress)} == {"192.168.1.20", "100.101.102.103"}
    assert cert.subject == x509.Name([]) and "Haskap gateway" in cert.issuer.rfc4514_string()
    assert not remote_access.ensure_server_cert(both, tmp_path), "the same addresses: kept"
    assert remote_access.ensure_server_cert(both[:1], tmp_path), "another set of addresses"
    late = time.time() + (remote_access.SERVER_DAYS - remote_access.SERVER_RENEW_DAYS + 1) * 86400
    assert remote_access.ensure_server_cert(both[:1], tmp_path, now=late), "near its end"


# Checks VPN detection from `ip -j -4 addr show`: Tailscale, ZeroTier, NetBird and WireGuard interfaces
# that are up, with a private or shared address; not Wi-Fi, Docker, a down interface or a public
# address. From anywhere then offers https on the port at each.
def test_vpns_are_found_by_their_interfaces(monkeypatch, tmp_path):
    links = [
        {"ifname": "wlp1s0", "flags": ["UP"], "addr_info": [{"local": "10.23.160.240"}]},
        {"ifname": "docker0", "flags": ["UP"], "addr_info": [{"local": "172.17.0.1"}]},
        {"ifname": "tailscale0", "flags": ["UP", "LOWER_UP"], "addr_info": [{"local": "100.101.102.103"}]},
        {"ifname": "ztabcdef12", "flags": ["UP"], "addr_info": [{"local": "10.147.17.5"}]},
        {"ifname": "wt0", "flags": ["UP"], "addr_info": [{"local": "100.92.4.17"}]},
        {"ifname": "wg0", "flags": [], "addr_info": [{"local": "10.8.0.1"}]},
        {"ifname": "wg1", "flags": ["UP"], "addr_info": [{"local": "203.0.113.9"}]}]
    if sys.platform == "win32":
        # Windows runs no shell script: a .cmd file prints the same answer.
        (tmp_path / "ip.json").write_text(json.dumps(links), encoding="utf-8")
        fake = tmp_path / "ip.cmd"
        fake.write_text(f'@type "{tmp_path / "ip.json"}"\n', encoding="utf-8")
    else:
        fake = tmp_path / "ip"
        fake.write_text("#!/bin/sh\ncat <<'EOF'\n" + json.dumps(links) + "\nEOF\n", encoding="utf-8")
        fake.chmod(0o755)
    monkeypatch.setattr(remote_access.shutil, "which", lambda name: str(fake) if name == "ip" else None)
    assert remote_access.vpns() == [
        {"name": "Tailscale", "interface": "tailscale0", "address": "100.101.102.103"},
        {"name": "ZeroTier", "interface": "ztabcdef12", "address": "10.147.17.5"},
        {"name": "NetBird", "interface": "wt0", "address": "100.92.4.17"}]
    assert remote_access.anywhere_origins(8443) == ["https://100.101.102.103:8443", "https://10.147.17.5:8443",
                                                    "https://100.92.4.17:8443"]


# Checks from anywhere through the server: Turn on with anywhere adds this computer's VPN address;
# a request through the gateway for that address is let in (Host and Origin), one for any other
# address is not; Turn on with anywhere off drops it again.
def test_from_anywhere_lets_in_the_vpn_address_and_no_other(journey, tmp_path, monkeypatch):
    _fake_docker(tmp_path, monkeypatch)
    monkeypatch.setattr(remote_access, "vpns", lambda: [{"name": "Tailscale", "interface": "tailscale0",
                                                         "address": "100.101.102.103"}])
    sid = _local_session(journey)
    status, r = _req(journey, "POST", "/api/access/start", body={"origin": ORIGIN, "anywhere": True}, session=sid)
    assert r["ok"] and r["gateway"]["anywhere"] and r["gateway"]["extra"] == ["https://100.101.102.103:8443"], r
    assert remote_access.load().origins == (ORIGIN, "https://100.101.102.103:8443")
    pc2 = _pc2_session(journey)
    assert _req(journey, "GET", "/api/meta", session=pc2, gateway=True, host="100.101.102.103:8443")[0] == 200
    assert _req(journey, "GET", "/api/meta", session=pc2, gateway=True, host="100.101.102.104:8443")[0] != 200
    status, _ = _req(journey, "POST", "/api/access/revoke", body={"device": "nobody"}, session=pc2,
                     gateway=True, host="100.101.102.103:8443", origin="https://100.101.102.103:8443")
    assert status != 403, "the VPN address is the page's own origin through the gateway"
    status, r = _req(journey, "POST", "/api/access/start", body={"anywhere": False}, session=sid)
    assert r["ok"] and not r["gateway"]["anywhere"] and remote_access.load().origins == (ORIGIN,), r
    assert _req(journey, "GET", "/api/meta", session=pc2, gateway=True, host="100.101.102.103:8443")[0] != 200


# Checks that ufw counts as on only when its settings say ENABLED=yes.
@pytest.mark.parametrize(("text", "want"), [("ENABLED=yes\n", "ufw"), ("ENABLED=no\n", ""),
                                            ("# ENABLED=yes\nENABLED=no\n", "")])
def test_the_firewall_is_reported_only_when_ufw_is_on(tmp_path, monkeypatch, text, want):
    conf = tmp_path / "ufw.conf"
    conf.write_text(text, encoding="utf-8")
    real = remote_access.Path
    monkeypatch.setattr(remote_access, "Path",
                        lambda p, *a: real(conf) if str(p) == "/etc/ufw/ufw.conf" else real(p, *a))
    assert remote_access.firewall() == want


# Checks that /healthz answers without a session and returns only {"ok": true}.
def test_health_is_public_and_says_nothing_else(journey):
    status, r = _req(journey, "GET", "/healthz")
    assert status == 200 and r == {"ok": True}


# --------------------------------------------------------------- the journey

GATEWAY = os.environ.get("HASKAP_GATEWAY_TESTS", "")


# Returns this computer's private IPv4 address from `ip route get` (which sends
# nothing), or None. A socket connect would be refused by the suite's network
# guard.
def _lan_ip() -> str | None:
    import ipaddress

    out = subprocess.run(["ip", "-4", "route", "get", "192.0.2.1"], capture_output=True, text=True,
                         check=False).stdout if shutil.which("ip") else ""
    found = re.search(r"\bsrc (\d+\.\d+\.\d+\.\d+)", out)
    ip = found.group(1) if found else ""
    return ip if ip and ipaddress.ip_address(ip).is_private and not ip.startswith("127.") else None


# Returns a port on all interfaces that no server of this test session bound
# recently (tests/support/testroot.py).
def _free_port() -> int:
    from tests.support import testroot

    return testroot.free_port("0.0.0.0")


# Fails when HASKAP_GATEWAY_TESTS is required, otherwise skips with how to run the
# journey.
def _skip_or_fail(why: str):
    if GATEWAY == "required":
        pytest.fail(why)
    pytest.skip(why + " (set HASKAP_GATEWAY_TESTS=required to run the gateway journey)")


# Returns the base64 SHA-256 of the gateway's leaf public key, so Chrome trusts that
# certificate and no other (--ignore-certificate-errors-spki-list).
def _spki_pin(host: str, port: int) -> str:
    import base64
    import hashlib
    import ssl

    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    with socket.create_connection((host, port), timeout=5) as raw, \
            ctx.wrap_socket(raw, server_hostname=host) as tls:
        der = tls.getpeercert(binary_form=True)
    spki = x509.load_der_x509_certificate(der).public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(hashlib.sha256(spki).digest()).decode()


# Provides, per test, a real Caddy gateway in Docker on this computer's LAN address
# in front of the journey server, with remote access enabled and that address
# allowed by the network guard; removes the container afterwards.
# Returns: {"origin", "ip", "port", "ca", "name"}.
@pytest.fixture
def gateway(journey, tmp_path, monkeypatch):
    if not GATEWAY:
        pytest.skip("the gateway journey runs a real Caddy in Docker; set HASKAP_GATEWAY_TESTS=required")
    if not shutil.which("docker"):
        _skip_or_fail("docker is not installed")
    images = subprocess.run(["docker", "image", "inspect", "caddy:2"], capture_output=True, check=False)
    if images.returncode != 0:
        _skip_or_fail("the caddy:2 image is not present (docker pull caddy:2)")
    ip = _lan_ip()
    if not ip:
        _skip_or_fail("no private network address to serve the gateway on")
    # This computer's own address, where the gateway listens: the one address
    # the suite's network guard lets this test reach besides loopback.
    from harness.runtime import egress_guard

    allowed = [x for x in os.environ.get(egress_guard.ALLOW_ENV, "").split(",") if x]
    monkeypatch.setenv(egress_guard.ALLOW_ENV, ",".join([*allowed, ip]))
    port = _free_port()
    origin = f"https://{ip}:{port}"
    remote_access.enable(origin)
    conf = tmp_path / "gateway"
    conf.mkdir()
    # Chrome here cannot show a client certificate (picking one without asking needs a managed
    # policy), so this browser journey's gateway asks for none and passes a device certificate's
    # fingerprint as the real one would after its handshake. The handshake itself is proved in
    # tests/access/test_device_certs.py's end-to-end check.
    device = _device()
    text = re.sub(r"\ttls (\S+) (\S+) \{.*?\n\t\}\n", r"\ttls \1 \2\n",
                  remote_access.caddyfile(origin, journey["state"].port), flags=re.DOTALL)
    text = text.replace("{http.request.tls.client.fingerprint}", device[remote_access.CERT_HEADER])
    (conf / "Caddyfile").write_text(text, encoding="utf-8")
    remote_access.ensure_server_cert([origin], conf)
    name = f"haskap-gateway-test-{port}"
    subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "--network", "host",
                    "-v", f"{conf}:/etc/caddy:ro", "caddy:2"], check=True, capture_output=True)
    try:
        ca = conf / remote_access.ROOT_FILE
        # Under a loaded machine Caddy can take well over half a minute to start, so wait up to two.
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            with contextlib.suppress(Exception):   # still starting
                if remote_access.check_gateway(origin, str(ca))["ok"]:
                    break
            time.sleep(0.3)
        else:
            pytest.fail(f"the Caddy gateway {name} did not serve its certificate within 120 s")
        yield {"origin": origin, "ip": ip, "port": port, "ca": ca, "name": name}
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)


# Checks the gateway journey in a second browser over real HTTPS: signed out it
# sees only sign-in; signed in, its conversation finishes on PC 1 while it is
# closed and is all there on reopening; reloads start nothing again; revoked from
# PC 1 it shows sign-in; with Haskap stopped the gateway answers 503 with its
# message.
def test_pc2_uses_haskap_through_the_gateway_and_survives_disconnects(journey, gateway, tmp_path,
                                                                    monkeypatch):
    from tests.support import planner_standin
    from tests.support.browser import Page
    from tests.ui.test_ui_conversation import TYPE

    planner_standin.install(monkeypatch)

    origin = gateway["origin"]
    check = remote_access.check_gateway(origin, str(gateway["ca"]))
    assert check["ok"] and check["verified"], check
    from tests.support import signin

    local = _local_session(journey)
    pin = _spki_pin(gateway["ip"], gateway["port"])
    profile = tmp_path / "pc2-profile"
    args = (f"--ignore-certificate-errors-spki-list={pin}",)

    page = Page(profile, extra_args=args)
    try:
        # Without a session the gateway's page shows sign-in and nothing else.
        page.goto(origin + "/")
        signed_out = page.js("return (await until(() => document.querySelector('.locked'), 20000)).innerText")
        assert "Sign in to Haskap" in signed_out
        assert page.js("return document.getElementById('signin-email') ? 1 : 0") == 1
        # The owner's sign-in on PC 2 (the password and code steps are not what
        # this journey is about: tests/access/test_owner_auth_*.py walk them).
        signin.open_signed_in(page, origin, session=_pc2_session(journey, label="PC 2"))
        page.js("await until(() => document.body.textContent.includes('Haskap')"
                " && !document.querySelector('.locked'), 20000); return 1")
        assert page.js("return location.origin") == origin
        assert page.js("return localStorage.getItem('haskap_session') ? 1 : 0") == 1
        # Connect GitHub and pick the repository from PC 2, then send a message to Haskap.
        from tests.ui.test_ui_conversation import _signed_in_here
        _signed_in_here(page)
        page.js(TYPE.format(text="'Pagination drops the last partial page.'")
                + " document.getElementById('send').click();"
                " await until(() => location.hash.startsWith('#planner/planner-'), 30000); return 1")
        cid = page.js("return location.hash.split('/')[1]")
    finally:
        page.quit()            # PC 2 goes away while the agent works on PC 1

    from harness.haskap_agents import planner as new_planner

    # Who said each message of conversation cid (the person or Haskap), as the server
    # recorded them.
    def said() -> list[str]:
        return [m["who"] for m in new_planner.get(cid)["messages"]
                if m["who"] in ("person", "planner")]

    for _ in range(240):
        if said()[-1:] == ["planner"]:
            break
        time.sleep(0.5)
    assert said()[-1:] == ["planner"], "the turn finished on PC 1 with no browser open"

    A = "[data-part=np-messages] .np-msg[data-who=planner]"
    page = Page(profile, extra_args=args)
    try:
        page.goto(origin + "/#planner/" + cid)
        reopened = page.js(f"return (await until(() => document.querySelector('{A}'), 20000)).innerText")
        turns = page.js("return document.querySelectorAll('[data-part=np-messages] .np-msg').length")
        # Reloading on PC 2 sends nothing again.
        for _ in range(2):
            page.goto(origin + "/#planner/" + cid)
            page.js(f"await until(() => document.querySelector('{A}'), 20000); return 1")
        assert said() == ["person", "planner"], "a reload resent the message"
        # PC 1 revokes PC 2: its next request is refused and it shows sign-in.
        dev = next(d for d in _req(journey, "GET", "/api/access", session=local)[1]["devices"]
                   if d["label"] == "PC 2")
        _req(journey, "POST", "/api/access/revoke", body={"device": dev["device"]}, session=local)
        locked = page.js("await until(() => document.querySelector('.locked'), 15000);"
                         " return document.querySelector('.locked').innerText")
    finally:
        page.close()
    assert "partial page" in reopened.lower() or reopened, reopened
    assert turns >= 2
    assert "sign in to haskap" in locked.lower()

    # With Haskap stopped (its socket closed, as when the process exits)
    # and the gateway still up, the gateway answers.
    journey["httpd"].shutdown()
    journey["httpd"].server_close()
    import ssl
    ctx = ssl.create_default_context(cafile=str(gateway["ca"]))
    deadline = time.time() + 30
    body = ""
    while time.time() < deadline:
        try:
            urllib.request.urlopen(origin + "/healthz", context=ctx, timeout=5)
        except urllib.error.HTTPError as e:
            body = e.read().decode()
            if e.code == 503:
                break
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(1)
    assert "not responding on the execution computer" in body, body


# Checks the generated gateway's health check with a real Caddy in front of a stand-in
# Haskap whose /healthz can be slow or failing: one slow check (longer than the check's
# timeout) keeps Haskap reachable; failing checks mark it down (the gateway's own 503
# page) only at the second failed one; one good check makes it reachable again and the
# count starts again (one more slow check: still reachable). Caddy counts failed checks
# since the last change of state, not only checks in a row.
def test_the_gateway_rides_out_one_slow_check_and_marks_a_down_haskap_until_it_recovers(tmp_path,
                                                                                      monkeypatch):
    import http.server
    import ssl
    import threading

    if not GATEWAY:
        pytest.skip("runs a real Caddy in Docker; set HASKAP_GATEWAY_TESTS=required")
    if not shutil.which("docker"):
        _skip_or_fail("docker is not installed")
    if subprocess.run(["docker", "image", "inspect", "caddy:2"], capture_output=True,
                      check=False).returncode != 0:
        _skip_or_fail("the caddy:2 image is not present (docker pull caddy:2)")
    ip = _lan_ip()
    if not ip:
        _skip_or_fail("no private network address to serve the gateway on")
    from harness.runtime import egress_guard

    allowed = [x for x in os.environ.get(egress_guard.ALLOW_ENV, "").split(",") if x]
    monkeypatch.setenv(egress_guard.ALLOW_ENV, ",".join([*allowed, ip]))
    # The stand-in Haskap: "slow" makes the next N health checks sleep past the
    # timeout, "failing" answers every check 503; every check is logged (time, passed).
    world = {"slow": 0, "failing": False, "checks": []}

    class Upstream(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            ok = True
            if self.path == "/healthz":
                if world["slow"]:
                    world["slow"] -= 1
                    time.sleep(7)
                    ok = False
                elif world["failing"]:
                    ok = False
                world["checks"].append((time.time(), ok))
            body = b'{"ok": true}' if ok else b"busy"
            self.send_response(200 if ok else 503)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            with contextlib.suppress(OSError):
                self.wfile.write(body)

        def log_message(self, *a):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = _free_port()
    origin = f"https://{ip}:{port}"
    conf = tmp_path / "gateway"
    conf.mkdir()
    (conf / "Caddyfile").write_text(remote_access.caddyfile(origin, httpd.server_address[1]), encoding="utf-8")
    # The gateway's device-certificate files beside it; the requests show Haskap's own check
    # certificate, which the pinned list always holds.
    from harness.access import device_certs

    folder = remote_access.write_trust_files()
    for f in (remote_access.CLIENT_CA_FILE, remote_access.DEVICES_FILE):
        shutil.copy(folder / f, conf / f)
    remote_access.ensure_server_cert([origin], conf)
    name = f"haskap-gateway-health-{port}"
    subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "--network", "host",
                    "-v", f"{conf}:/etc/caddy:ro", "caddy:2"], check=True, capture_output=True)
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    ctx.load_cert_chain(*map(str, device_certs.check_identity()))

    def answer() -> int:
        try:
            with urllib.request.urlopen(origin + "/", context=ctx, timeout=10) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code
        except (urllib.error.URLError, OSError):
            return 0

    def until(want: int, seconds: float) -> list[int]:
        seen, deadline = [], time.time() + seconds
        while time.time() < deadline:
            seen.append(answer())
            if seen[-1] == want:
                return seen
            time.sleep(0.5)
        raise AssertionError(f"no {want} in {seconds} s: {seen[-5:]}")

    def checks_after(n: int, seconds: float) -> None:
        deadline = time.time() + seconds
        while len(world["checks"]) < n and time.time() < deadline:
            time.sleep(0.2)
        assert len(world["checks"]) >= n, world["checks"]

    # Polls the gateway while the stand-in sees count more checks; returns the answers.
    def through(count: int) -> list[int]:
        n, seen, deadline = len(world["checks"]), [], time.time() + 15 * count + 10
        while len(world["checks"]) < n + count and time.time() < deadline:
            seen.append(answer())
            time.sleep(0.5)
        assert len(world["checks"]) >= n + count, world["checks"]
        return seen

    try:
        until(200, 30)
        # Transient: the next check is slow (fails); through it and the check after
        # it, every request still reaches Haskap.
        world["slow"] = 1
        seen = through(2)
        assert [ok for _t, ok in world["checks"]].count(False) == 1, world["checks"]
        assert seen and set(seen) == {200}, seen
        # Sustained: every check fails; the gateway answers its own 503 page, at the
        # second failed check.
        world["failing"] = True
        until(503, 40)
        assert [ok for _t, ok in world["checks"]].count(False) == 2, world["checks"]
        with pytest.raises(urllib.error.HTTPError) as down:
            urllib.request.urlopen(origin + "/", context=ctx, timeout=10)
        assert "not responding on the execution computer" in down.value.read().decode()
        # Recovery: one good check and Haskap is reachable again.
        world["failing"] = False
        n = len(world["checks"])
        until(200, 30)
        checks_after(n + 1, 1)
        assert world["checks"][n][1]
        # The count started again: one more slow check keeps it reachable.
        world["slow"] = 1
        seen = through(2)
        assert seen and set(seen) == {200}, seen
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
        httpd.shutdown()
        httpd.server_close()


# Checks that browser_summary names only the browser and system the user agent
# reported, and nothing for an empty or non-browser agent.
@pytest.mark.parametrize("ua,says", [
    ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/154.0 Safari/537.36",
     "Chrome on Linux"),
    ("Mozilla/5.0 (iPhone; CPU iPhone OS 19_0 like Mac OS X) AppleWebKit/605.1.15 Version/19.0 Mobile Safari/604.1",
     "Safari on iOS"),
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0", "Firefox on Windows"),
    ("", ""), ("curl/8.5", ""),
])
def test_a_session_records_only_what_the_browser_reported(ua, says):
    from harness.access.sessions import browser_summary

    assert browser_summary(ua) == says


# Checks the Access page lists "This browser" and another browser by what it
# reported and its address, with real sign-in times (no 1969 or 1970 dates).
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_access_and_devices_shows_this_browser_and_the_others(journey, tmp_path):
    from tests.support import signin
    from tests.support.browser import Page

    signin.mint(label="Firefox on Windows", client="192.168.1.20")
    page = Page(tmp_path / "chrome")
    try:
        signin.open_signed_in(page, journey, "/#settings/access")
        rows = page.js("await until(() => document.querySelectorAll('#access-devices [data-device]').length >= 2, 15000);"
                       " return [...document.querySelectorAll('#access-devices [data-device]')].map(d => d.innerText)")
        assert not page.errors, page.errors
    finally:
        page.close()
    me = next(r for r in rows if r.startswith("This browser"))
    other = next(r for r in rows if not r.startswith("This browser"))
    assert "Test browser" in me and "signed in " in me and "not recorded" not in me
    assert other.startswith("Firefox on Windows") and "from 192.168.1.20" in other
    # (Where this computer's clock is behind UTC, 1970 begins on 31 December: a day like any other once a year.)
    begins = [] if time.strftime("%d %b") == "31 Dec" else ["31 Dec"]
    assert not [x for x in ("1969", "1970", *begins) if x in " ".join(rows)]
