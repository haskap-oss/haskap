# tests/access/test_owner_auth_boundary.py
# Purpose: Checks the sign-in boundary around the rest of the UI: what a signed-out
#   caller can learn, what a gateway or forged header gains, and how sessions,
#   `harness ui` and the demo's sign-in behave.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Runs the real UI server with an SMTP stand-in (tests/support/owner_auth_world.py).

from __future__ import annotations

import json
import re
import urllib.request

import pytest

from harness.access import login
from harness.access import web as access_web
from tests.support import owner_auth_world, signin
from tests.support.owner_auth_world import EMAIL, FWD, ROOT, call

LOCKED = {"error": "Sign in to use Haskap.", "locked": True}

auth = owner_auth_world.auth


# Returns the three ways in: direct, through the SSH tunnel and through the HTTPS
# gateway's headers, as (base URL, headers) pairs.
def _ways(w):
    return {"direct": ("", None), "tunnel": (w.tunnel.base, None), "gateway": ("", FWD)}


# Proves that loopback is no credential: forwarding, Real-IP and Host headers on a
# loopback request without a session still get the locked 401.
def test_a_gateway_on_loopback_gains_nothing_from_loopback(auth):
    w = auth
    w.enroll()
    for headers in ({"X-Forwarded-For": "203.0.113.9"}, {"Forwarded": "for=203.0.113.9"},
                    {"X-Real-IP": "203.0.113.9"}, {"Host": "localhost"},
                    {"Host": f"127.0.0.1:{w.port}"}, {"X-Forwarded-For": "127.0.0.1"}):
        st, body, _ = call(w.base, "/api/conversations", headers=headers)
        assert (st, body) == (401, LOCKED), headers


# Proves the per-address failure count cannot be dodged: on a direct request a
# rotated X-Forwarded-For still reaches 429, while through the gateway its own
# account of the address counts as a new caller.
def test_a_forwarding_header_names_nobody_unless_the_gateway_sent_it(auth):
    w = auth
    w.enroll()
    for i in range(login.FAILS_PER_CLIENT + 1):
        st, _ = w.password(password=f"wrong guess {i}", email=f"x{i}@example.org",
                           headers={"X-Forwarded-For": f"198.51.100.{i}"})
    assert st == 429
    for i in range(3):
        st, body = w.password(password="wrong again", email="y@example.org",
                              headers={**FWD, "X-Forwarded-For": f"198.51.100.{i}"})
        assert st == 401, body


# Proves that signed-out answers (page, health, status, static files, OAuth
# callback, sign-in steps) on every way in leak no owner email, session, mail
# settings or cookie, and auth status has only its four fields.
def test_signed_out_answers_say_nothing_about_this_haskap(auth):
    w = auth
    sid = w.enroll()
    answers = []
    for base, headers in _ways(w).values():
        for path in ("/", "/healthz", "/api/auth/status", "/favicon.ico", "/assets/nope.svg",
                     "/auth/google/callback?state=forged&code=x"):
            answers.append(call(base or w.base, path, headers=headers))
        for path, body in (("/api/auth/verify", {"pending": "x", "binding": "y", "code": "1"}),
                           ("/api/auth/resend", {"pending": "x", "binding": "y"}),
                           ("/api/auth/sign-in", {"email": "a@b.c", "password": "x"})):
            answers.append(call(base or w.base, path, method="POST", headers=headers, body=body))
    status = call(w.base, "/api/auth/status")[1]
    assert set(status) == {"owner", "ready", "password_set", "local", "signed_in"}
    for st, body, headers in answers:
        text = json.dumps(body) + json.dumps(headers)
        for value in (EMAIL, "o***r@example.org", sid, w.smtp.password, "haskap@example.org",
                      str(w.smtp.port)):
            assert value not in text, (value, st)
        assert "Set-Cookie" not in headers


# Checks that a session made on any way in works on every way in, and the device
# list records the client addresses.
def test_any_session_works_on_every_way_in(auth):
    w = auth
    w.enroll()
    sessions = {}
    for way, (base, headers) in _ways(w).items():
        sessions[way] = w.sign_in(base=base, headers=headers)
    for sid in sessions.values():
        for base, headers in _ways(w).values():
            assert w.get("/api/meta", sid, base=base, headers=headers)[0] == 200
    clients = {d["client"] for d in w.access().owner_devices(sessions["direct"])}
    assert "203.0.113.7" in clients and "127.0.0.1" in clients


# Proves the startup output boundary: `harness ui` in a terminal prints a setup link
# that is a first-run grant and not a session while no owner exists, and once one
# exists it prints how to sign in, no link and no session, and the old link stops
# working. (Its output elsewhere holds no link: tests/access/test_setup_link_private.py.)
def test_harness_ui_prints_a_setup_link_until_an_owner_exists(tmp_path, monkeypatch, capsys):
    import sys
    from http.server import ThreadingHTTPServer

    from harness import cli
    from harness.access import setup as access_setup
    from tests.support import testroot

    # Replaces serve_forever so `harness ui` returns at once.
    def stop(self, *a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(ThreadingHTTPServer, "serve_forever", stop)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)    # run in a terminal

    # Runs `harness ui` on `port` and returns its exit code.
    def ui(port):
        return cli.main(["--config", str(ROOT / "config/pipeline.yaml"), "--tickets-root",
                         str(tmp_path / "tickets"), "ui", "--port", str(port)])

    port = testroot.free_port("127.0.0.1")
    assert ui(port) == 0
    out = capsys.readouterr().out
    assert "?key=" not in out and "Google" not in out
    [token] = re.findall(rf"http://127\.0\.0\.1:{port}/#setup=([A-Za-z0-9_-]+)", out)
    assert access_setup.check(token) == access_setup.FIRST_RUN
    assert access_web.authorize(token) is None, "a setup link is no session"
    sid = signin.owner_session()
    port = testroot.free_port("127.0.0.1")
    assert ui(port) == 0
    out = capsys.readouterr().out
    assert "email address and password" in out and "code emailed" in out
    assert sid not in out and "#setup=" not in out and access_setup.check(token) == ""


# Provides the demo UI as `make demo` starts it (isolated data, provider stand-in,
# simulated mailbox), per test; shuts it down afterwards.
@pytest.fixture
def demo(tmp_path, monkeypatch):
    import os

    from harness.github import client as gh_client
    from tests.support import standin

    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME",
                 "ANTHROPIC_API_KEY", "OPENAI_API_KEY",
                 "HASKAP_ARCHIVE_ROOT", "HASKAP_PROVIDER_ENDPOINTS"):
        monkeypatch.setenv(name, os.environ.get(name, ""))
    monkeypatch.setattr(gh_client, "urllib_transport", gh_client.urllib_transport)
    switches = standin.switches_dir("demo-signin", tmp_path.name)
    ui = standin.start_ui(tmp_path / "data", switches, mailbox=True)
    yield ui
    ui["httpd"].shutdown()
    ui["httpd"].server_close()
    standin.stop_signin(ui)
    ui["isolation"]["provider_standin"].shutdown()
    import shutil

    shutil.rmtree(switches, ignore_errors=True)


# Proves the demo's data is behind the same sign-in: signed out is locked, and the
# code reaches the person only on the simulated mailbox page (no email is sent).
def test_the_demo_signs_a_person_in_through_its_mailbox_page_only(demo):
    base = demo["base"]
    assert call(base, "/api/conversations")[:2] == (401, LOCKED)
    assert call(base, "/api/auth/status")[1]["ready"] is True
    st, pending, _ = call(base, "/api/auth/sign-in", method="POST",
                          body={"email": demo["owner_email"],
                                "password": demo["owner_password"]})
    assert st == 200
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(demo["mailbox_url"], timeout=10) as r:
        page = r.read().decode()
    assert "Simulated mailbox" in page and demo["owner_email"] in page
    code = re.search(r"Your Haskap OSS [a-z -]+ is (\d{6})\.", page).group(1)
    st, done, _ = call(base, "/api/auth/verify", method="POST",
                       body={"pending": pending["pending"], "binding": pending["binding"],
                             "code": code})
    assert st == 200
    assert call(base, "/api/conversations", session=done["session"])[0] == 200


# Proves the gateway's own entry (the last of X-Forwarded-For) is the client: a caller
# that writes a different first entry each time still reaches 429.
def test_a_forged_first_forwarded_address_does_not_dodge_the_failure_limit(auth):
    w = auth
    w.enroll()
    for i in range(login.FAILS_PER_ACCOUNT):
        st, _ = w.password(password=f"wrong guess {i}",
                           headers={**FWD, "X-Forwarded-For": f"198.51.100.{i}, 203.0.113.7"})
        assert st == 401
    st, _ = w.password(headers={**FWD, "X-Forwarded-For": "198.51.100.99, 203.0.113.7"})
    assert st == 429
