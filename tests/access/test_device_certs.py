# tests/access/test_device_certs.py
# Purpose: Checks the HTTPS gateway's device certificates (harness.access.device_certs and their
#   use in harness.runtime.remote_access, harness.ui.server and `harness access certs`): the
#   authority made once with a private key, certificates that chain to it and open as .p12 files
#   only with their password, revocation that takes a certificate off the gateway's list and
#   restarts the gateway, the local-only and owner-only routes, and a gateway that is not set up
#   without a certificate.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The end-to-end check at the end runs the generated configuration in a real Caddy (the caddy:2
# image, in Docker, on 127.0.0.1 only) and curl with and without a device certificate. Like the
# other gateway journeys it needs HASKAP_GATEWAY_TESTS=required and skips otherwise.

from __future__ import annotations

import base64
import http.server
import json
import os
import shutil
import socket
import ssl
import stat
import subprocess
import threading
import time
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import ExtendedKeyUsageOID

from harness.access import device_certs
from harness.runtime import remote_access

ORIGIN = "https://pc1.lan:8443"


# Returns: (certificate, key) from a made certificate's .p12 file, opened with its password.
def _open(made):
    got = pkcs12.load_pkcs12(made.p12, made.password.encode())
    return got.cert.certificate, got.key


# --------------------------------------------------------------- the authority

# Checks that the authority is made on first use, once, with its key 0600 in a 0700 settings
# folder, as a CA that signs device certificates only; and that its key is in none of the files
# the gateway reads (whose only key is the gateway's own HTTPS key).
def test_the_authority_is_made_once_with_a_private_key():
    assert not device_certs.ca_exists()
    cert, _key = device_certs.ensure_ca()
    key_path = device_certs.ca_key_path()
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(key_path.stat().st_mode) == 0o600
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(key_path.parent.stat().st_mode) == 0o700
    again, _ = device_certs.ensure_ca()
    assert again == cert, "made once"
    bc = cert.extensions.get_extension_for_class(x509.BasicConstraints).value
    assert bc.ca and bc.path_length == 0
    assert cert.extensions.get_extension_for_class(x509.KeyUsage).value.key_cert_sign
    assert isinstance(cert.public_key(), ec.EllipticCurvePublicKey)
    device_certs.make("Phone")
    folder = remote_access.write_trust_files()
    secret = key_path.read_text(encoding="utf-8")
    assert "PRIVATE KEY" in secret
    for f in (f for f in folder.iterdir() if f.is_file()):
        text = f.read_text(encoding="utf-8")
        assert secret not in text, f
        # (Only the gateway's own HTTPS key is there; the authority's key never is.)
        assert "PRIVATE KEY" not in text or f.name == remote_access.SERVER_KEY_FILE, f
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE((folder / remote_access.CLIENT_CA_FILE).stat().st_mode) == 0o644
    assert x509.load_pem_x509_certificate((folder / "client-ca.pem").read_bytes()) == cert


# --------------------------------------------------------------- making one

# Checks a made certificate: it chains to the authority, is for client authentication only, lasts
# VALID_DAYS, carries the device's name; the .p12 file opens with its one-time password and not
# without it or with another, holds the device's key and not the authority, and the password is
# not kept anywhere.
@pytest.mark.parametrize("legacy", [False, True])
def test_a_device_certificate_chains_to_the_authority_and_opens_only_with_its_password(legacy):
    made = device_certs.make("  Alex’s   phone ", legacy=legacy)
    assert made.record["name"] == "Alex’s phone" and made.record["state"] == "active"
    assert made.filename.endswith(".p12") and "/" not in made.filename
    assert len(made.password) == 20 and made.password.isalnum() and made.password.islower(), made.password
    ca, _ = device_certs.ensure_ca()
    cert, key = _open(made)
    cert.verify_directly_issued_by(ca)
    assert cert.issuer == ca.subject
    assert cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca is False
    assert list(cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value) == [
        ExtendedKeyUsageOID.CLIENT_AUTH]
    days = (cert.not_valid_after_utc - cert.not_valid_before_utc).days
    assert days == device_certs.VALID_DAYS
    assert key.public_key().public_numbers() == cert.public_key().public_numbers()
    assert pkcs12.load_pkcs12(made.p12, made.password.encode()).additional_certs == [], \
        "the authority is not handed to devices"
    for wrong in (None, b"", b"not-the-password"):
        with pytest.raises(ValueError):
            pkcs12.load_pkcs12(made.p12, wrong)
    stored = device_certs.list_path().read_text(encoding="utf-8")
    assert made.password not in stored and "PRIVATE KEY" not in stored
    assert json.loads(stored)["devices"][0]["legacy"] is legacy
    # The same file opens with OpenSSL, which current devices' importers follow.
    if shutil.which("openssl"):
        p12 = device_certs.files.config_dir() / "check.p12"
        p12.write_bytes(made.p12)
        args = ["openssl", "pkcs12", "-in", str(p12), "-noout", "-passin", "pass:" + made.password]
        if legacy:
            args.insert(2, "-legacy")
        done = subprocess.run(args, capture_output=True, text=True, check=False)
        if legacy and "legacy" in done.stderr.lower() and done.returncode:
            pytest.skip("this OpenSSL has no legacy provider")
        assert done.returncode == 0, done.stderr
        wrong = subprocess.run(args[:-1] + ["pass:wrong"], capture_output=True, check=False)
        assert wrong.returncode != 0


# Checks that a name is required, kept short and free of control characters, and that an
# active certificate's name is not given twice.
@pytest.mark.parametrize("name", ["", "   ", "x" * 61, "bad\x00name"])
def test_a_bad_name_is_refused(name):
    with pytest.raises(device_certs.DeviceCertError) as e:
        device_certs.make(name)
    assert e.value.reason == "name"


def test_an_active_name_is_not_given_twice():
    device_certs.make("Tablet")
    with pytest.raises(device_certs.DeviceCertError) as e:
        device_certs.make("Tablet")
    assert e.value.reason == "duplicate"
    device_certs.revoke(device_certs.listing()[0]["id"])
    assert device_certs.make("Tablet").record["state"] == "active", "once revoked, the name is free"


# --------------------------------------------------------------- revoking

# Returns: The full fingerprint of a made certificate.
def _fp(made) -> str:
    return device_certs.fingerprint(_open(made)[0])


# Checks that revoking takes a certificate off the gateway's pinned list and out of what Haskap
# accepts, is recorded with its time, cannot be done twice, and that the gateway is restarted
# (docker restart of its container) when it runs.
def test_revoking_removes_trust_and_restarts_the_gateway(monkeypatch):
    phone, laptop = device_certs.make("Phone"), device_certs.make("Laptop")
    remote_access.enable(ORIGIN)
    folder = remote_access.write_trust_files()
    pins = (folder / remote_access.DEVICES_FILE).read_text(encoding="utf-8")
    assert phone.record and _open(phone)[0].public_bytes(serialization.Encoding.PEM).decode() in pins
    assert device_certs.device_allowed(_fp(phone)) and device_certs.device_allowed(_fp(laptop))
    calls = []

    def run(argv, **kw):
        calls.append(argv[1:])
        out = "true\n" if argv[1] == "inspect" else ""
        return subprocess.CompletedProcess(argv, 0, out, "")

    monkeypatch.setattr(remote_access.shutil, "which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr(remote_access.subprocess, "run", run)
    before = time.time()
    gone = device_certs.revoke(phone.record["id"])
    assert gone["state"] == "revoked" and gone["revoked_at"] >= before
    assert not device_certs.device_allowed(_fp(phone)), "refused at once, before any restart"
    assert device_certs.device_allowed(_fp(laptop))
    got = remote_access.apply_device_change()
    assert got == {"reloaded": True, "state": "restarted", "detail": got["detail"]}
    assert ["restart", "-t", "5", remote_access.CONTAINER] in calls
    pins = (folder / remote_access.DEVICES_FILE).read_text(encoding="utf-8")
    assert _open(phone)[0].public_bytes(serialization.Encoding.PEM).decode() not in pins
    assert _open(laptop)[0].public_bytes(serialization.Encoding.PEM).decode() in pins
    with pytest.raises(device_certs.DeviceCertError) as e:
        device_certs.revoke(phone.record["id"])
    assert e.value.reason == "revoked"
    with pytest.raises(device_certs.DeviceCertError) as e:
        device_certs.revoke("nope")
    assert e.value.reason == "unknown"
    rec = next(r for r in device_certs.listing() if r["id"] == phone.record["id"])
    assert rec["state"] == "revoked" and rec["revoked_at"] == gone["revoked_at"]


# Checks that with every device revoked the pinned list still holds a certificate (Caddy's file
# loader refuses an empty file) that no device has: Haskap's own check certificate.
def test_the_pinned_list_is_never_empty_and_admits_no_revoked_device():
    made = device_certs.make("Phone")
    device_certs.revoke(made.record["id"])
    pins = device_certs.pinned_pems()
    check = x509.load_pem_x509_certificate(device_certs.check_paths()[0].read_bytes())
    assert len(pins) == 1 and x509.load_pem_x509_certificate(pins[0].encode()) == check
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(device_certs.check_paths()[1].stat().st_mode) == 0o600


# Checks reload_gateway's answers: no Docker, no running container (nothing restarted), and a
# failed restart with docker's words.
def test_the_gateway_reload_says_what_happened(monkeypatch):
    monkeypatch.setattr(remote_access.shutil, "which", lambda name: None)
    assert remote_access.reload_gateway()["state"] == "no_docker"
    monkeypatch.setattr(remote_access.shutil, "which", lambda name: "/usr/bin/docker")
    calls = []

    def stopped(argv, **kw):
        calls.append(argv[1])
        return subprocess.CompletedProcess(argv, 1, "", "No such object: haskap-gateway")

    monkeypatch.setattr(remote_access.subprocess, "run", stopped)
    assert remote_access.reload_gateway()["state"] == "not_running" and calls == ["inspect"]

    def failing(argv, **kw):
        if argv[1] == "inspect":
            return subprocess.CompletedProcess(argv, 0, "true\n", "")
        return subprocess.CompletedProcess(argv, 1, "", "permission denied")

    monkeypatch.setattr(remote_access.subprocess, "run", failing)
    got = remote_access.reload_gateway()
    assert got["state"] == "failed" and "permission denied" in got["detail"]


# Checks that "last seen" is recorded when a device's certificate comes through the gateway.
def test_last_seen_is_recorded():
    made = device_certs.make("Phone")
    assert device_certs.listing()[0]["last_seen"] == 0
    now = time.time()
    assert device_certs.device_allowed(_fp(made).upper(), now=now)
    assert device_certs.listing()[0]["last_seen"] == pytest.approx(now)
    stored = json.loads(device_certs.list_path().read_text(encoding="utf-8"))["devices"][0]
    assert stored["last_seen"] == pytest.approx(now)
    assert not device_certs.device_allowed("")
    assert not device_certs.device_allowed("zz" * 32)


# --------------------------------------------------------------- the gateway

# Checks that the gateway can be set up before any device has a certificate, yet lets no browser
# in: its pinned list then holds only Haskap's own check certificate, and the generated file
# names those trust files.
def test_the_gateway_lets_no_browser_in_before_a_device_certificate(tmp_path, monkeypatch):
    monkeypatch.setattr(remote_access, "gateway_dir", lambda: tmp_path / "haskap-gateway")
    assert remote_access.save_caddyfile(ORIGIN, 8765)["ok"]
    conf = remote_access.caddyfile(ORIGIN, 8765)
    assert "trust_pool file /etc/caddy/client-ca.pem" in conf
    assert "file /etc/caddy/devices.pem" in conf
    pins = (remote_access.gateway_dir() / "devices.pem").read_text(encoding="utf-8")
    check = x509.load_pem_x509_certificate(device_certs.check_identity()[0].read_bytes())
    assert pins.count("BEGIN CERTIFICATE") == 1
    assert check.public_bytes(serialization.Encoding.PEM).decode() in pins
    for f in ("Caddyfile", "client-ca.pem", "devices.pem"):
        assert (remote_access.gateway_dir() / f).is_file()


# Checks the one file a device gets: with the gateway's root certificate, the .p12 file holds the
# device's key and certificate and that root; for an iPhone or iPad, a configuration profile holds
# both as a root payload and a PKCS#12 payload (the password is not in it), in the older
# encryption every iOS version opens.
def test_a_device_gets_one_file_with_the_gateway_certificate(tmp_path):
    import plistlib

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME, "Caddy Local Authority")])
    now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
    root = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now.replace(year=now.year + 1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, __import__("cryptography.hazmat.primitives.hashes", fromlist=["SHA256"]).SHA256()))
    pem = root.public_bytes(serialization.Encoding.PEM)
    made = device_certs.make("Phone", trust=pem, legacy=True)
    got = pkcs12.load_pkcs12(made.p12, made.password.encode())
    assert got.key is not None and got.cert.certificate.subject != root.subject
    assert [c.certificate for c in got.additional_certs] == [root]
    profile = plistlib.loads(device_certs.apple_profile(made, pem))
    kinds = {p["PayloadType"]: p for p in profile["PayloadContent"]}
    assert profile["PayloadType"] == "Configuration" and set(kinds) == {
        "com.apple.security.root", "com.apple.security.pkcs12"}
    assert kinds["com.apple.security.root"]["PayloadContent"] == root.public_bytes(serialization.Encoding.DER)
    assert kinds["com.apple.security.pkcs12"]["PayloadContent"] == made.p12
    assert "Password" not in kinds["com.apple.security.pkcs12"]
    assert made.password.encode() not in device_certs.apple_profile(made, pem)


# --------------------------------------------------------------- the routes

# Sends one request to the journey server. headers: extra headers (the gateway's).
# Returns: (status, body).
def _req(journey, method, path, *, body=None, session=None, headers=None):
    import urllib.error
    import urllib.request

    req = urllib.request.Request(journey["base"] + path, method=method,
                                 data=json.dumps(body or {}).encode() if method == "POST" else None)
    if session:
        req.add_header("X-Haskap-Session", session)
    if method == "POST":
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


# The headers the gateway sends for a browser on PC 2, with device header dev.
def _gw(dev: dict) -> dict:
    return {"Host": "pc1.lan:8443", "X-Forwarded-For": "192.168.1.20",
            "X-Forwarded-Proto": "https", "Origin": ORIGIN, **dev}


# Proves the routes: a browser on this computer, signed in, makes a certificate (the .p12 file
# and its password come back once and open together) and revokes it; turning access on without a
# certificate says so; a browser through the gateway (also the owner) cannot make or revoke one;
# no session gets 401; a revoked certificate's requests through the gateway are refused at once.
def test_making_and_revoking_is_local_and_for_the_signed_in_owner(journey, monkeypatch):
    from tests.support import signin

    monkeypatch.setattr(remote_access.shutil, "which", lambda name: None)
    sid = journey["session"]
    st, r = _req(journey, "POST", "/api/access/enable", body={"origin": ORIGIN}, session=sid)
    assert st == 200 and not r["ok"] and r["reason"] == "no_device_cert", r
    assert not remote_access.load().enabled
    # No session: nothing.
    st, _ = _req(journey, "POST", "/api/access/device-cert", body={"name": "Phone"})
    assert st == 401
    st, r = _req(journey, "POST", "/api/access/device-cert", body={"name": "Phone"}, session=sid)
    assert st == 200 and r["ok"] and r["cert"]["name"] == "Phone", r
    assert r["gateway"]["state"] == "unused"
    got = pkcs12.load_pkcs12(base64.b64decode(r["p12"]), r["password"].encode())
    assert got.key is not None and r["filename"] == "haskap-Phone.p12"
    with pytest.raises(ValueError):
        pkcs12.load_pkcs12(base64.b64decode(r["p12"]), b"wrong")
    phone_fp = device_certs.fingerprint(got.cert.certificate)
    st, r = _req(journey, "POST", "/api/access/enable", body={"origin": ORIGIN}, session=sid)
    assert r["ok"] and r["device_certs"][0]["name"] == "Phone"
    assert "PRIVATE KEY" not in json.dumps(r) and "p12" not in r
    # Through the gateway with the phone's certificate: the owner, but not on this computer.
    pc2 = signin.mint(label="Safari on iOS", client="192.168.1.20")
    st, access = _req(journey, "GET", "/api/access", session=pc2,
                      headers=_gw({remote_access.CERT_HEADER: phone_fp}))
    assert st == 200 and access["local"] is False and access["device_certs"][0]["last_seen"] > 0
    for path, body in (("/api/access/device-cert", {"name": "Other"}),
                       ("/api/access/device-cert/revoke", {"id": access["device_certs"][0]["id"]})):
        st, r = _req(journey, "POST", path, body=body, session=pc2,
                     headers=_gw({remote_access.CERT_HEADER: phone_fp}))
        assert st == 403 and "the execution computer" in r["error"], path
    # Without a certificate, or with an unknown one, the gateway's requests are refused.
    for dev in ({}, {remote_access.CERT_HEADER: "ab" * 32}):
        assert _req(journey, "GET", "/api/meta", session=pc2, headers=_gw(dev))[0] == 403
    # A Mac's file has the older encryption macOS before 15 opens; Windows and Linux the newer.
    for kind, legacy in (("mac", True), ("windows", False), ("linux", False)):
        st, r = _req(journey, "POST", "/api/access/device-cert", body={"name": kind, "kind": kind}, session=sid)
        assert st == 200 and r["ok"] and r["cert"]["legacy"] is legacy and r["filename"].endswith(".p12"), (kind, r)
    # A refused name says why.
    st, r = _req(journey, "POST", "/api/access/device-cert", body={"name": ""}, session=sid)
    assert st == 200 and not r["ok"] and r["reason"] == "name"
    # Revoked on this computer: the phone's next request through the gateway is refused.
    cid = next(c["id"] for c in device_certs.listing() if c["name"] == "Phone")
    st, r = _req(journey, "POST", "/api/access/device-cert/revoke", body={"id": cid}, session=sid)
    assert st == 200 and r["ok"] and r["cert"]["state"] == "revoked"
    assert r["gateway"]["state"] == "no_docker"
    st, _ = _req(journey, "GET", "/api/meta", session=pc2,
                 headers=_gw({remote_access.CERT_HEADER: phone_fp}))
    assert st == 403
    st, r = _req(journey, "POST", "/api/access/device-cert/revoke", body={"id": cid}, session=sid)
    assert not r["ok"] and r["reason"] == "revoked"


# --------------------------------------------------------------- the CLI

# Checks `harness access certs make/list/revoke`: make writes the .p12 file 0600 (never over an
# existing file) and prints its password once, list shows it, revoke revokes it.
def test_the_cli_makes_lists_and_revokes(tmp_path, capsys, monkeypatch):
    import argparse

    from harness.access import commands

    monkeypatch.setattr(remote_access.shutil, "which", lambda name: None)
    out = tmp_path / "phone.p12"
    ns = argparse.Namespace(name="Phone", out=str(out), legacy=False)
    assert commands.cmd_certs_make(ns) == 0
    printed = capsys.readouterr().out
    password = printed.split("shown only now: ")[1].split()[0]
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert pkcs12.load_pkcs12(out.read_bytes(), password.encode()).key is not None
    assert commands.cmd_certs_make(ns) == 2, "never over an existing file"
    capsys.readouterr()
    assert commands.cmd_certs_list(argparse.Namespace()) == 0
    line = capsys.readouterr().out
    assert "Phone" in line and "active" in line and password not in line
    cid = line.split()[0]
    assert commands.cmd_certs_revoke(argparse.Namespace(id=cid)) == 0
    assert device_certs.listing()[0]["state"] == "revoked"
    assert commands.cmd_certs_revoke(argparse.Namespace(id=cid)) == 2


# --------------------------------------------------------------- the handshake

HOST = "gw.example.test"


# An HTTPS stand-in that requires a client certificate signed by the authority in trust (a PEM
# file) and answers /healthz like Haskap.
class _MutualTLS:
    def __init__(self, server_ctx):
        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                body = b'{"ok": true}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.socket = server_ctx.wrap_socket(self.srv.socket, server_side=True)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


# Checks that "Check the gateway" shows Haskap's check certificate to a gateway that requires one
# from Haskap's device authority, and says so clearly when a gateway trusts another authority.
@pytest.mark.parametrize("trusts_haskap", [True, False])
def test_the_gateway_check_shows_haskaps_check_certificate(tmp_path, monkeypatch, trusts_haskap):
    from tests.support.claude_standin import _Authority

    for name in ("https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    real = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo",
                        lambda host, *a, **k: real("127.0.0.1" if host == HOST else host, *a, **k))
    (tmp_path / "ca").mkdir()
    server = _Authority(tmp_path / "ca")
    ctx = server.context(HOST)
    ctx.verify_mode = ssl.CERT_REQUIRED
    if trusts_haskap:
        ctx.load_verify_locations(cadata=device_certs.ca_pem().decode())
    else:
        (tmp_path / "other").mkdir()
        ctx.load_verify_locations(cafile=str(_Authority(tmp_path / "other").pem))
    gw = _MutualTLS(ctx)
    try:
        got = remote_access.check_gateway(f"https://{HOST}:{gw.port}", str(server.pem))
    finally:
        gw.close()
    if trusts_haskap:
        assert got["ok"] and got["verified"], got
    else:
        assert not got["ok"] and got["detail"].startswith("The gateway refused Haskap's check "
                                                          "certificate"), got


# --------------------------------------------------------------- end to end, with Caddy

GATEWAY = os.environ.get("HASKAP_GATEWAY_TESTS", "")


# Returns: a free TCP port on 127.0.0.1.
def _port() -> int:
    from tests.support import testroot

    return testroot.free_port("127.0.0.1")


# Runs curl against the test gateway on 127.0.0.1:port for origin's host: a name is resolved to
# 127.0.0.1 (the browser sends it as the server name); an IP address is given in Host only, as a
# browser sends no server name for an IP address.
# Returns: (curl's exit status, the answer's body).
def _curl(origin: str, path: str, *cert: str) -> tuple[int, str]:
    from urllib.parse import urlsplit

    u = urlsplit(origin)
    args = ["curl", "-sk", "--max-time", "10"]
    if u.hostname.startswith("10."):
        args += ["-H", f"Host: {u.netloc}", f"https://127.0.0.1:{u.port}{path}"]
    else:
        args += ["--resolve", f"{u.hostname}:{u.port}:127.0.0.1", f"{origin}{path}"]
    if cert:
        args += ["--cert", cert[0], "--key", cert[1]]
    done = subprocess.run(args, capture_output=True, text=True, check=False)
    return done.returncode, done.stdout


# Writes a made certificate's certificate and key as PEM files in folder.
# Returns: (certificate path, key path).
def _pem_files(made, folder: Path, name: str) -> tuple[str, str]:
    cert, key = _open(made)
    crt, k = folder / f"{name}.crt", folder / f"{name}.key"
    crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    k.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption()))
    os.chmod(k, 0o600)
    return str(crt), str(k)


# Checks the generated gateway in a real Caddy (caddy:2 in Docker, bound to 127.0.0.1 only) in
# front of a stand-in Haskap: without a certificate, or with one from another authority, the TLS
# handshake fails and nothing answers; with a device certificate it answers, and Haskap is told
# which certificate it was; once revoked (and the gateway restarted by apply_device_change) that
# certificate fails while another still works; and Caddy refuses a configuration whose trust
# files are missing. For a name and for an IP address (10.255.255.1, given only in Host, so no
# server name is sent: the gateway's default_sni and strict_sni_host settings).
@pytest.mark.parametrize("host", ["e2e.haskap.test", "10.255.255.1"])
def test_end_to_end_a_real_caddy_requires_a_device_certificate(tmp_path, monkeypatch, host):
    if not GATEWAY:
        pytest.skip("runs a real Caddy in Docker; set HASKAP_GATEWAY_TESTS=required")
    for tool in ("docker", "curl"):
        if not shutil.which(tool):
            if GATEWAY == "required":
                pytest.fail(f"{tool} is not installed")
            pytest.skip(f"{tool} is not installed")
    if subprocess.run(["docker", "image", "inspect", "caddy:2"], capture_output=True,
                      check=False).returncode != 0:
        if GATEWAY == "required":
            pytest.fail("the caddy:2 image is not present (docker pull caddy:2)")
        pytest.skip("the caddy:2 image is not present (docker pull caddy:2)")
    seen = []

    class Upstream(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            seen.append(self.headers.get(remote_access.CERT_HEADER))
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = _port()
    origin = f"https://{host}:{port}"
    monkeypatch.setattr(remote_access, "gateway_dir", lambda: tmp_path / "haskap-gateway")
    phone, laptop = device_certs.make("Phone"), device_certs.make("Laptop")
    remote_access.enable(origin)
    assert remote_access.save_caddyfile(origin, httpd.server_address[1])["ok"]
    conf = remote_access.gateway_dir()
    # On 127.0.0.1 only: never a gateway on another interface from a test.
    text = (conf / "Caddyfile").read_text(encoding="utf-8").replace(f"{origin} {{\n", f"{origin} {{\n\tbind 127.0.0.1\n", 1)
    (conf / "Caddyfile").write_text(text, encoding="utf-8")
    name = f"haskap-gateway-e2e-{port}"
    monkeypatch.setattr(remote_access, "CONTAINER", name)
    keys = tmp_path / "keys"
    keys.mkdir()
    phone_files, laptop_files = _pem_files(phone, keys, "phone"), _pem_files(laptop, keys, "laptop")
    stranger = tmp_path / "stranger"
    stranger.mkdir()
    from tests.support.claude_standin import _Authority

    # Another authority's own certificate and key, shown as a client certificate.
    other = _Authority(stranger)
    (stranger / "ca.key").write_bytes(other.key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    stranger_files = (str(other.pem), str(stranger / "ca.key"))
    subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "--network", "host",
                    "-v", f"{conf}:/etc/caddy:ro", "caddy:2"], check=True, capture_output=True)
    try:
        # Caddy makes its local server authority on first start: wait for an answer.
        deadline = time.monotonic() + 120
        while _curl(origin, "/healthz", *phone_files) != (0, '{"ok": true}'):
            assert time.monotonic() < deadline, "the gateway did not answer within 120 s"
            time.sleep(0.5)
        assert seen[-1] == _fp(phone), "Haskap is told which certificate the browser showed"
        status, body = _curl(origin, "/healthz")
        assert status != 0 and body == "", "no certificate: the handshake fails, nothing answers"
        status, body = _curl(origin, "/healthz", *stranger_files)
        assert status != 0 and body == "", "another authority's certificate fails"
        assert _curl(origin, "/healthz", *laptop_files) == (0, '{"ok": true}')
        device_certs.revoke(phone.record["id"])
        got = remote_access.apply_device_change()
        assert got["state"] == "restarted", got
        deadline = time.monotonic() + 60
        while _curl(origin, "/healthz", *laptop_files) != (0, '{"ok": true}'):
            assert time.monotonic() < deadline, "the gateway did not come back after its restart"
            time.sleep(0.5)
        status, body = _curl(origin, "/healthz", *phone_files)
        assert status != 0 and body == "", "a revoked certificate fails the handshake"
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
        httpd.shutdown()
        httpd.server_close()
    # Without the trust files Caddy refuses the configuration: the gateway does not start.
    bare = tmp_path / "bare"
    bare.mkdir()
    shutil.copy(conf / "Caddyfile", bare / "Caddyfile")
    done = subprocess.run(["docker", "run", "--rm", "-v", f"{bare}:/etc/caddy:ro", "caddy:2",
                           "caddy", "validate", "--config", "/etc/caddy/Caddyfile",
                           "--adapter", "caddyfile"], capture_output=True, text=True, check=False)
    said = done.stderr + done.stdout
    assert done.returncode != 0 and (remote_access.ROOT_FILE in said or "client-ca.pem" in said), said
