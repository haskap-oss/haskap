# tests/access/test_desktop_urls.py
# Purpose: Checks the addresses the backend names when it runs behind a desktop app
#   (harness.runtime.desktop_host): the setup page and code emails name the window's own
#   http://127.0.0.1:<published port>, remote access is not offered with a container's id or
#   bridge address, and none of it loosens the Host or Origin checks.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from harness.access import mailer
from harness.access import setup as access_setup
from harness.runtime import desktop_host, remote_access

DESKTOP_ENVS = (desktop_host.CONTAINER_ENV, desktop_host.PORT_ENV, desktop_host.NATIVE_ENV,
                desktop_host.LINUX_ENV)


# Clears every desktop variable, so a test sets exactly the ones it means.
@pytest.fixture(autouse=True)
def _no_desktop(monkeypatch):
    for name in DESKTOP_ENVS:
        monkeypatch.delenv(name, raising=False)


# Sets up the desktop container's environment for a server on port.
def _container(monkeypatch, port: int) -> None:
    monkeypatch.setenv(desktop_host.CONTAINER_ENV, "1")
    monkeypatch.setenv(desktop_host.PORT_ENV, str(port))


def _port(journey) -> int:
    return journey["httpd"].server_address[1]


# Sends one request to the journey server with the given headers.
# Returns: (status, decoded JSON body), also for HTTP errors.
def _req(journey, method, path, *, body=None, headers=None):
    data = json.dumps(body or {}).encode() if method == "POST" else None
    req = urllib.request.Request(journey["base"] + path, method=method, data=data)
    if method == "POST":
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


# --------------------------------------------------------------- the module

# Proves which desktop host is detected from the variables the desktop runtimes set, and
# that nothing else (an unset, empty or "true" flag) counts (on a Mac, where "native" is the
# Mac app's process).
@pytest.mark.parametrize(("env", "want"), [
    ({}, ""),
    ({desktop_host.CONTAINER_ENV: "1"}, "container"),
    ({desktop_host.CONTAINER_ENV: "true"}, ""),
    ({desktop_host.NATIVE_ENV: "1"}, "native"),
    ({desktop_host.NATIVE_ENV: "0"}, ""),
    ({desktop_host.NATIVE_ENV: "1", desktop_host.CONTAINER_ENV: "1"}, "native"),
])
def test_the_desktop_host_is_told_only_by_the_runtimes_variables(monkeypatch, env, want):
    monkeypatch.setattr(desktop_host.sys, "platform", "darwin")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert desktop_host.kind() == want


# Proves the Windows app's process, which sets the same variable as the Mac app's, is told
# apart from it, so nothing it says names a Mac, and its window still has its own origin.
def test_the_windows_app_is_not_taken_for_the_mac_app(monkeypatch):
    monkeypatch.setattr(desktop_host.sys, "platform", "win32")
    monkeypatch.setenv(desktop_host.NATIVE_ENV, "1")
    assert desktop_host.kind() == "native-windows"
    assert desktop_host.client_origin(51234) == "http://127.0.0.1:51234"
    reason = desktop_host.remote_access_unavailable()
    assert "this PC" in reason and "Mac" not in reason


# Proves the window's origin is 127.0.0.1 on the published port, and that a container whose
# published port is missing, malformed, out of range or not the server's own gives none
# (the page then keeps naming its Host header) rather than a guessed address.
@pytest.mark.parametrize(("published", "server", "want"), [
    ("8765", 8765, "http://127.0.0.1:8765"),
    ("9123", 9123, "http://127.0.0.1:9123"),
    ("9123", 8765, ""),
    ("", 8765, ""),
    ("87x5", 8765, ""),
    ("80", 80, ""),
    ("-1", 8765, ""),
])
def test_the_container_window_origin_is_its_published_loopback_port(monkeypatch, published, server, want):
    monkeypatch.setenv(desktop_host.CONTAINER_ENV, "1")
    monkeypatch.setenv(desktop_host.PORT_ENV, published)
    assert desktop_host.client_origin(server) == want


# Proves the native Mac process names its own server port, and an ordinary install names
# no desktop origin at all.
def test_the_native_window_origin_is_the_servers_own_port(monkeypatch):
    assert desktop_host.client_origin(8765) == ""
    monkeypatch.setenv(desktop_host.NATIVE_ENV, "1")
    assert desktop_host.client_origin(51234) == "http://127.0.0.1:51234"
    assert desktop_host.client_origin(0) == ""


# Proves remote access is reported unavailable behind either desktop host, and available
# (an empty reason) on an ordinary install.
def test_remote_access_is_unavailable_behind_a_desktop_app(monkeypatch):
    assert desktop_host.remote_access_unavailable() == ""
    monkeypatch.setenv(desktop_host.CONTAINER_ENV, "1")
    assert "container" in desktop_host.remote_access_unavailable()
    monkeypatch.delenv(desktop_host.CONTAINER_ENV)
    monkeypatch.setenv(desktop_host.NATIVE_ENV, "1")
    assert "not available" in desktop_host.remote_access_unavailable()


# --------------------------------------------------------------- the code email

# Proves a code asked for from the desktop container's window names the app, not a
# browser address, on any loopback spelling, and that the Mac native wording is kept.
def test_container_code_email_names_the_app(monkeypatch):
    monkeypatch.setenv(desktop_host.CONTAINER_ENV, "1")
    for origin in ("http://127.0.0.1:8765", "http://localhost:8765", "http://[::1]:8765", ""):
        text = mailer.body("123456", origin=origin, purpose="enroll")
        assert "Enter it only in the Haskap OSS app on the computer where you asked for it." in text
        assert "http://" not in text and "Haskap OSS app on the Mac" not in text
    monkeypatch.delenv(desktop_host.CONTAINER_ENV)
    monkeypatch.setenv(mailer.NATIVE_DESKTOP_ENV, "1")
    monkeypatch.setattr(desktop_host.sys, "platform", "darwin")
    assert "Haskap OSS app on the Mac" in mailer.body("123456", origin="http://127.0.0.1:8765")


# Proves a code asked for from the Windows app's window names the app on the computer, never
# a Mac, and no browser address.
def test_windows_app_code_email_does_not_name_a_mac(monkeypatch):
    monkeypatch.setenv(desktop_host.NATIVE_ENV, "1")
    monkeypatch.setattr(desktop_host.sys, "platform", "win32")
    for purpose in ("enroll", "sign_in"):
        text = mailer.body("123456", origin="http://127.0.0.1:8765", purpose=purpose)
        assert "Enter it only in the Haskap OSS app on the computer where you asked for it." in text
        assert "Mac" not in text and "http://" not in text


# Proves a non-loopback or disguised origin stays visible in the email even in the
# container, and an ordinary install names its page's address as before.
def test_container_code_email_keeps_other_origins_visible(monkeypatch):
    assert "in your browser at http://127.0.0.1:8765." in mailer.body("1", origin="http://127.0.0.1:8765")
    monkeypatch.setenv(desktop_host.CONTAINER_ENV, "1")
    for origin in ("https://haskap.example.invalid", "http://127.0.0.1.evil.invalid:8765",
                   "http://user@127.0.0.1:8765"):
        assert origin in mailer.body("1", origin=origin)


# --------------------------------------------------------------- the server

# Proves the setup page's address is the desktop window's own 127.0.0.1 origin even when
# the request named the backend another way (localhost), and is the Host header as before
# without a desktop host.
def test_setup_address_is_the_desktop_windows_origin(journey, monkeypatch):
    port = _port(journey)
    grant = access_setup.begin(recover=True).token
    headers = {"X-Haskap-Setup": grant, "Host": f"localhost:{port}"}
    status, page = _req(journey, "GET", "/api/setup/status", headers=headers)
    assert status == 200 and page["address"] == f"http://localhost:{port}"
    _container(monkeypatch, port)
    status, page = _req(journey, "GET", "/api/setup/status", headers=headers)
    assert status == 200 and page["address"] == f"http://127.0.0.1:{port}"


# Proves the desktop host does not loosen the Host or Origin checks: another host name is
# still refused, a write from another loopback port is still cross-site, and the window's
# own origin still writes.
def test_desktop_host_keeps_host_and_origin_checks(journey, monkeypatch):
    port = _port(journey)
    _container(monkeypatch, port)
    sid = journey["session"]
    status, _r = _req(journey, "GET", "/api/meta",
                      headers={"X-Haskap-Session": sid, "Host": f"haskap.lima.internal:{port}"})
    assert status == 403
    status, r = _req(journey, "POST", "/api/access/disable",
                     headers={"X-Haskap-Session": sid, "Origin": f"http://127.0.0.1:{port + 1}"})
    assert status == 403 and "cross-site" in r["error"]
    status, r = _req(journey, "POST", "/api/access/disable",
                     headers={"X-Haskap-Session": sid, "Origin": f"http://127.0.0.1:{port}"})
    assert status == 200 and r["ok"]


# Proves /api/meta says which desktop host serves the page, and hides the container's
# random host name so the page says "the execution computer" instead.
def test_meta_names_the_desktop_host_and_hides_a_container_id(journey, monkeypatch):
    sid = journey["session"]
    status, meta = _req(journey, "GET", "/api/meta", headers={"X-Haskap-Session": sid})
    assert status == 200 and meta["desktop_host"] == "" and meta["host_name"]
    _container(monkeypatch, _port(journey))
    status, meta = _req(journey, "GET", "/api/meta", headers={"X-Haskap-Session": sid})
    assert status == 200 and meta["desktop_host"] == "container" and meta["host_name"] == ""


def test_linux_desktop_meta_exposes_native_actions_without_relaxing_access(journey, monkeypatch):
    monkeypatch.setattr(desktop_host.sys, "platform", "linux")
    monkeypatch.setenv(desktop_host.LINUX_ENV, "1")
    port, sid = _port(journey), journey["session"]
    status, meta = _req(journey, "GET", "/api/meta", headers={"X-Haskap-Session": sid})
    assert status == 200 and meta["desktop_host"] == "native-linux" and meta["host_name"]
    status, locked = _req(journey, "GET", "/api/meta")
    assert status == 401 and locked["locked"]
    status, _ = _req(journey, "GET", "/api/meta",
                     headers={"X-Haskap-Session": sid, "Host": f"other.invalid:{port}"})
    assert status == 403
    status, denied = _req(journey, "POST", "/api/access/disable",
                          headers={"X-Haskap-Session": sid, "Origin": f"http://127.0.0.1:{port + 1}"})
    assert status == 403 and "cross-site" in denied["error"]


# Proves Access & devices behind the desktop container offers no remote address (no
# container id or Docker bridge address) and says why, and that turning remote access on
# is refused without writing anything.
def test_remote_access_is_not_offered_in_the_desktop_container(journey, monkeypatch):
    sid = journey["session"]
    _container(monkeypatch, _port(journey))
    monkeypatch.setattr(remote_access, "suggestions",
                        lambda port=8443: ["https://0123456789ab.local:8443", "https://172.17.0.2:8443"])
    status, d = _req(journey, "GET", "/api/access", headers={"X-Haskap-Session": sid})
    assert status == 200 and d["suggestions"] == [] and "container" in d["unavailable"]
    status, r = _req(journey, "POST", "/api/access/enable", body={"origin": "https://pc1.lan:8443"},
                     headers={"X-Haskap-Session": sid})
    assert status == 200 and r["ok"] is False and "container" in r["error"]
    assert remote_access.load().enabled is False


# Proves an ordinary install still offers its suggestions and can turn remote access on (once a
# device has a certificate: the gateway lets in no other).
def test_remote_access_is_still_offered_without_a_desktop_host(journey, monkeypatch):
    from harness.access import device_certs

    sid = journey["session"]
    monkeypatch.setattr(remote_access, "suggestions", lambda port=8443: ["https://pc1.lan:8443"])
    status, d = _req(journey, "GET", "/api/access", headers={"X-Haskap-Session": sid})
    assert status == 200 and d["suggestions"] == ["https://pc1.lan:8443"] and d["unavailable"] == ""
    device_certs.make("Phone")
    status, r = _req(journey, "POST", "/api/access/enable", body={"origin": "https://pc1.lan:8443"},
                     headers={"X-Haskap-Session": sid})
    assert status == 200 and r["ok"] is True
    remote_access.disable()
