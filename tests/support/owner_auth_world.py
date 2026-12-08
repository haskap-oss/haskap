# tests/support/owner_auth_world.py
# Purpose: The owner's sign-in on the real UI server, for the tests, with an SSH tunnel, the HTTPS gateway's headers and an SMTP stand-in.
# Used by: tests/access/test_owner_auth_routes.py, tests/access/test_owner_auth_signin.py,
#   tests/access/test_owner_auth_enrollment.py, tests/access/test_owner_auth_gmail.py,
#   tests/access/test_owner_auth_browser.py and 7 other test modules.
# The server runs in this test's own configuration directories, with an SSH tunnel to it on another
# port, remote access on (the fixtures start no gateway: FWD is the headers the HTTPS gateway adds,
# which a test sends itself, or a test starts tests.support.signin.Gateway), and an SMTP stand-in
# on 127.0.0.1 as the mail service, so codes really go through smtplib and are read from what the
# stand-in received. Nothing leaves this computer. A test module takes the fixtures by assigning them:
#     auth = owner_auth_world.auth
#     def test_x(auth):
#         st, body = auth.submit_setup(grant, email=..., password=...)

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from harness.access import setup as access_setup
from harness.access import web as access_web
from harness.config import load_config
from tests.support import probes, signin
from tests.support.smtp_standin import SMTPStandin

ROOT = Path(__file__).resolve().parents[2]
REMOTE = "https://haskap.example.com"
# The gateway's headers. The fixtures that turn remote access on add a device certificate's
# fingerprint (signin.device_cert_header), which the gateway passes on after its TLS handshake.
FWD = {"Host": "haskap.example.com", "X-Forwarded-For": "203.0.113.7",
       "X-Forwarded-Proto": "https", "Origin": REMOTE}
EMAIL = "owner@example.org"
PASSWORD = "correct horse battery staple 9"
# The first run's Gmail form, against the Gmail-like stand-in: fake values.
GMAIL = "haskap.owner.test@gmail.com"
APP_PASSWORD = "abcd efgh ijkl mnop"          # as Google shows it: four groups of four
APP_PASSWORD_SAVED = "abcdefghijklmnop"
GOOGLE_PASSWORD = "the-normal-google-password"
call = signin.call


# Real time, which a test moves forward: the access module's codes and sessions read it.
class Clock:
    # No offset yet.
    def __init__(self) -> None:
        self.offset = 0.0

    # The current time plus the offset.
    def __call__(self) -> float:
        return time.time() + self.offset

    # Moves the clock forward by `seconds`.
    def advance(self, seconds: float) -> None:
        self.offset += seconds


# Starts the real UI server with its runs and tickets under `tmp_path`.
# Returns: the server, serving on a daemon thread.
def serve(tmp_path: Path):
    from harness.ui import server

    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs"})
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05},
                     daemon=True).start()
    return srv


# One test's sign-in world: the server, the SMTP stand-in, the tunnel, the test folder and the clock
# the access module reads.
@dataclass
class World:
    srv: object
    smtp: SMTPStandin
    tunnel: signin.Tunnel
    tmp: Path
    clock: Clock = field(default_factory=Clock)

    # The server's port.
    @property
    def port(self) -> int:
        return self.srv.server_address[1]

    # The server's base URL.
    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    # The access module's instance, with its codes and sessions on the world's clock.
    def access(self) -> access_web.Access:
        a = access_web.default()
        a.clock = a.logins.clock = a.sessions.clock = self.clock
        return a

    # Does what a restart of Haskap does to sign-in: a new server process with nothing in memory, the
    # same files (and a new tunnel to it).
    def restart(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        probes.reset_access()
        old = self.tunnel
        self.srv = serve(self.tmp)
        self.tunnel = signin.Tunnel(self.port)
        old.close()
        self.access()

    # The setup page

    # Does what ./setup.sh (or ./setup.sh recover-owner) does in the terminal.
    # Returns: the setup grant token.
    def grant(self, *, recover: bool = False) -> str:
        return access_setup.begin(recover=recover).token

    # Calls a setup route with the grant (GET without a body, POST with one).
    # Returns: (status, body).
    def setup(self, grant: str, path: str, body=None, *, base: str = "", headers=None):
        method = "GET" if body is None else "POST"
        st, out, _ = call(base or self.base, path, method=method, body=body,
                          headers={signin.SETUP_HEADER: grant, **(headers or {})})
        return st, out

    # Mail settings for the SMTP stand-in, with `over` overriding any field.
    def mail_settings(self, **over) -> dict:
        return {"preset": "other", "sender": "haskap@example.org", "host": "127.0.0.1",
                "port": self.smtp.port, "security": "none", "username": self.smtp.username,
                "password": self.smtp.password, **over}

    # Submits the setup page's owner form (email, password and its confirmation, and the mail settings
    # unless `mail` is False).
    # Returns: (status, body).
    def submit_setup(self, grant: str, *, email: str = EMAIL, password: str = PASSWORD,
                     mail: dict | None = None, base: str = "", headers=None, **extra):
        body = {"email": email, "password": password, "confirm_password": password, **extra}
        if mail is not False:
            body["mail"] = mail if mail is not None else self.mail_settings()
        return self.setup(grant, "/api/setup/owner", body, base=base, headers=headers)

    # Submits the first run's Gmail form: the Gmail address, the Haskap password and the Gmail app
    # password (each left out when None).
    # Returns: (status, body).
    def submit_gmail(self, grant: str, *, email: str = GMAIL, password: str | None = PASSWORD,
                     app_password: str | None = APP_PASSWORD, base: str = "", headers=None):
        body = {"email": email}
        if password is not None:
            body["password"] = password
        if app_password is not None:
            body["app_password"] = app_password
        return self.setup(grant, "/api/setup/owner", body, base=base, headers=headers)

    # Runs the whole first-run setup through the routes, with the code read from the SMTP stand-in.
    # Returns: the owner's session.
    # Errors: AssertionError when a step fails.
    def enroll(self, *, email: str = EMAIL, password: str = PASSWORD) -> str:
        grant = self.grant()
        st, sent = self.submit_setup(grant, email=email, password=password)
        assert st == 200, sent
        st, done = self.setup(grant, "/api/setup/verify",
                              {"pending": sent["pending"], "code": self.smtp.code_for(email)})
        assert st == 200 and done["session"], done
        return done["session"]

    # Signing in

    # The first sign-in step: POST the email address and password.
    # Returns: (status, body).
    def password(self, *, email: str = EMAIL, password: str = PASSWORD, base: str = "",
                 headers=None):
        st, out, _ = call(base or self.base, "/api/auth/sign-in", method="POST",
                          body={"email": email, "password": password}, headers=headers)
        return st, out

    # The second sign-in step: POST the pending sign-in, its binding (or `binding`) and `code`.
    # Returns: (status, body).
    def code(self, pending: dict, code: str, *, base: str = "", headers=None,
             binding: str | None = None):
        st, out, _ = call(base or self.base, "/api/auth/verify", method="POST",
                          body={"pending": pending.get("pending"),
                                "binding": pending.get("binding") if binding is None else binding,
                                "code": code}, headers=headers)
        return st, out

    # Signs in through both steps, with the code read from the SMTP stand-in.
    # Returns: the session.
    # Errors: AssertionError when a step fails.
    def sign_in(self, *, email: str = EMAIL, password: str = PASSWORD, base: str = "",
                headers=None) -> str:
        st, pending = self.password(email=email, password=password, base=base, headers=headers)
        assert st == 200, pending
        st, done = self.code(pending, self.smtp.code_for(email), base=base, headers=headers)
        assert st == 200, done
        return done["session"]

    # GETs `path` with `session`.
    # Returns: (status, body).
    def get(self, path: str, session: str = "", *, base: str = "", headers=None):
        st, out, _ = call(base or self.base, path, session=session, headers=headers)
        return st, out


# Fixture (function scope): no owner yet; the SMTP stand-in answers as Gmail does, as the Gmail
# account GMAIL with the app password APP_PASSWORD (the account's normal password gets Gmail's 534);
# remote access on.
# Returns: yields the World; stops the server, tunnel and stand-in after.
@pytest.fixture
def gmail(tmp_path, monkeypatch):
    from harness.runtime import remote_access

    probes.reset_access()
    smtp = SMTPStandin(username=GMAIL, password=APP_PASSWORD_SAVED)
    smtp.needs_app_password.add(GOOGLE_PASSWORD)
    monkeypatch.setenv(*smtp.gmail_env())
    srv = serve(tmp_path)
    w = World(srv=srv, smtp=smtp, tunnel=signin.Tunnel(srv.server_address[1]), tmp=tmp_path)
    w.access()
    remote_access.enable(REMOTE)
    FWD.update(signin.device_cert_header())
    yield w
    w.tunnel.close()
    w.srv.shutdown()
    w.srv.server_close()
    smtp.close()
    probes.reset_access()


# Fixture (function scope): no owner yet; mail goes to the SMTP stand-in; remote access on.
# Returns: yields the World; stops the server, tunnel and stand-in after.
@pytest.fixture
def auth(tmp_path):
    from harness.runtime import remote_access

    probes.reset_access()
    smtp = SMTPStandin()
    srv = serve(tmp_path)
    w = World(srv=srv, smtp=smtp, tunnel=signin.Tunnel(srv.server_address[1]), tmp=tmp_path)
    w.access()
    remote_access.enable(REMOTE)
    FWD.update(signin.device_cert_header())
    yield w
    w.tunnel.close()
    w.srv.shutdown()
    w.srv.server_close()
    smtp.close()
    probes.reset_access()
