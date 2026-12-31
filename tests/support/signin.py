# tests/support/signin.py
# Purpose: Signing in, for the tests and the demo: the owner's session, made the way the product makes one.
# Used by: scripts/dev_ui.py, tests/support/standin.py, tests/support/github_world.py,
#   tests/support/journey_world.py, tests/support/owner_auth_world.py and 172 other test modules.
# Every request to the UI needs the owner's session (harness.access), and nothing turns that off.
# A test or the demo gets one in one of two ways, both through the access module and neither
# through anything a production server answers differently:
# * the real path: `sign_in` drives the routes a page uses (the email address and password, then
#   the code read from where it was emailed: the outbox a local-only process writes,
#   harness.access.mailer, or an SMTP stand-in, tests.support.smtp_standin). The access tests, the
#   sign-in browser journey and the demo do this.
# * minted: `owner_session(base)` enrolls the stand-in owner with the owner module's own step
#   (enroll) and issues a session from the access module's own session store (mint). For tests
#   that are about something else.
# Nothing here is reachable from the product: harness never imports tests, and the only product
# code that issues a session is behind /api/auth/verify and /api/setup/verify.
#     sid = signin.owner_session(base)                 # base = "http://127.0.0.1:<port>"
#     urllib.request.Request(url, headers=signin.headers(sid))
#     signin.open_signed_in(page, base, "/#settings/access", session=sid)
#     signin.open_signed_in(page, ui)                  # a standin.start_ui result
#     signin.signed_in_profile(profile_dir, ui)        # before starting Chrome yourself

from __future__ import annotations

import json
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from harness.access import config, owner, passwords, web
from tests.support import probes

OWNER_EMAIL = "owner@example.org"
# The stand-in owner's password: a test value, never a real one.
OWNER_PASSWORD = "standin owner passphrase 42"
HEADER = "X-Haskap-Session"
SETUP_HEADER = "X-Haskap-Setup"
STORAGE_KEY = "haskap_session"
_HASH: dict[str, str] = {}


# Saves mail settings for sign-in codes when none are saved. In a local-only process (the suite,
# the demo) the code then goes to the outbox, never to a mail server (harness.access.mailer).
# Inputs: origins are accepted and ignored.
def configure(*origins: str) -> None:
    del origins
    if not config.mail_ready():
        config.configure_mail(sender="haskap@example.org", host="smtp.example.org", port=587,
                              security="starttls", preset="other")


# The stored form of `password`, made once per process (scrypt is slow on purpose).
def password_hash(password: str = OWNER_PASSWORD) -> str:
    if password not in _HASH:
        _HASH[password] = passwords.hash_password(password)
    return _HASH[password]


# Enrolls the owner through the owner module's own step, with mail settings for codes.
# Returns: the owner; the one already enrolled, if there is one (`email` and `password` unused then).
def enroll(*, email: str = OWNER_EMAIL, password: str = OWNER_PASSWORD) -> owner.Owner:
    configure()
    current = owner.load()
    if current is not None:
        return current
    return owner.enroll(email, password_hash(password))


# Issues a new session for the enrolled owner from the access module's own session store: what
# /api/auth/verify issues once every step passed.
# Returns: the session id.
# Errors: AssertionError when no owner is enrolled.
def mint(*, label: str = "Test browser", client: str = "127.0.0.1") -> str:
    current = owner.load()
    assert current is not None, "enroll the owner first"
    sid, _ = web.default().sessions.issue(label=label, client=client,
                                          subject=owner.subject(current))
    return sid


# Enrolls the owner and issues a new session: the one call a test that is not about signing in needs.
# Returns: the session id.
def owner_session(base: str = "", *, label: str = "Test browser") -> str:
    configure(*([base] if base else []))
    enroll()
    return mint(label=label)


# The request header that carries `session`.
def headers(session: str) -> dict:
    return {HEADER: session}


# ------------------------------------------------------------------ the real path

# A redirect handler that follows no redirect.
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # Refuses every redirect, so the response is returned as it is.
    def redirect_request(self, *a, **k):
        return None


# Sends one request to the UI (no proxy, no redirect followed), with the session and setup headers
# when given.
# Returns: (status, JSON body or {"_text": ...}, response headers).
def call(base: str, path: str, *, method: str = "GET", body=None, headers=None,
         session: str = "", setup: str = "") -> tuple[int, dict, dict]:
    h = {"Content-Type": "application/json", **(headers or {})}
    if session:
        h[HEADER] = session
    if setup:
        h[SETUP_HEADER] = setup
    req = urllib.request.Request(base + path, method=method, headers=h,
                                 data=json.dumps(body).encode() if body is not None else None)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    try:
        with opener.open(req, timeout=60) as r:
            raw, status, out = r.read(), r.status, dict(r.headers)
    except urllib.error.HTTPError as exc:
        raw, status, out = exc.read(), exc.code, dict(exc.headers)
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {"_text": raw.decode("utf-8", "replace")}
    return status, data, out


# The six-digit code in the newest outbox message to `address`, among the messages after the first
# `after`.
# Errors: AssertionError when there is no such message or it holds no code.
def outbox_code(address: str = OWNER_EMAIL, *, after: int = 0) -> str:
    found = [m for m in probes.outbox_messages()[after:] if m.get("to") == address]
    assert found, f"no code was emailed to {address}"
    m = re.search(r"Your Haskap OSS [a-z -]+ is (\d{6})\.", found[-1]["body"])
    assert m, found[-1]["body"]
    return m.group(1)


# The number of messages in the outbox.
def outbox_count() -> int:
    return len(probes.outbox_messages())


# The first sign-in step: POST the email address and password to /api/auth/sign-in.
# Returns: (status, body); a 200 body holds the pending sign-in.
def password_step(base: str, *, email: str = OWNER_EMAIL, password: str = OWNER_PASSWORD,
                  headers=None) -> tuple[int, dict]:
    st, body, _ = call(base, "/api/auth/sign-in", method="POST", headers=headers,
                       body={"email": email, "password": password})
    return st, body


# The second sign-in step: POST the pending sign-in, its binding and `code` to /api/auth/verify.
# Returns: (status, body).
def code_step(base: str, pending: dict, code: str, *, headers=None) -> tuple[int, dict]:
    st, body, _ = call(base, "/api/auth/verify", method="POST", headers=headers,
                       body={"pending": pending["pending"], "binding": pending["binding"],
                             "code": code})
    return st, body


# The whole sign-in a page does, at `base` (with `headers`, for example the gateway's): the
# password, then the code from where it was emailed (`read_code(address)`; the outbox by default),
# the address being the account's own (owner.load().email), to which Haskap sends the code
# whatever case `email` was typed in.
# Returns: the final step's (status, body), or the password step's when it fails.
def sign_in(base: str, *, email: str = OWNER_EMAIL, password: str = OWNER_PASSWORD,
            headers=None, read_code=None) -> tuple[int, dict]:
    before = outbox_count()
    st, pending = password_step(base, email=email, password=password, headers=headers)
    if st != 200:
        return st, pending
    to = owner.load().email
    code = read_code(to) if read_code else outbox_code(to, after=before)
    return code_step(base, pending, code, headers=headers)


# The base address and session of `ui` (an address or a start_ui result), or `session` when given.
# Errors: AssertionError when there is no session.
def _base_and_session(ui, session: str | None) -> tuple[str, str]:
    base = ui["base"] if isinstance(ui, dict) else str(ui)
    sid = session or (ui.get("session") if isinstance(ui, dict) else None)
    assert sid, "no session: use owner_session() first"
    return base, sid


# Puts the session in the local storage of `ui`'s address in this browser page, where the page
# keeps it after signing in. Leaves the page on /healthz.
# Errors: RuntimeError when the page does not reach /healthz within 10 s.
def keep_session(page, ui, *, session: str | None = None) -> None:
    base, sid = _base_and_session(ui, session)
    page.goto(base + "/healthz")
    deadline, at = time.monotonic() + 10, None
    while at != base:
        try:
            at = page.js("return location.origin")
        except AssertionError:
            pass                    # between documents
        if at != base:
            if time.monotonic() > deadline:
                raise RuntimeError(f"the page never reached {base}/healthz (it is at {at})")
            time.sleep(0.025)
    page.js(f"localStorage.setItem({json.dumps(STORAGE_KEY)}, {json.dumps(sid)}); return 1")


# Opens the app at `path` in a browser page as a browser that has signed in. `ui` is a base address
# or a standin.start_ui result (its `session` is used).
def open_signed_in(page, ui, path: str = "/", *, session: str | None = None) -> None:
    base, _ = _base_and_session(ui, session)
    keep_session(page, ui, session=session)
    page.goto(base + (path if path.startswith("/") else "/" + path))


# Makes a Chrome profile directory whose browser has signed in to `ui`: for a test that starts
# Chrome itself (--dump-dom, its own DevTools).
# Side effects: starts and quits Chrome on `profile` (quitting writes the profile, local storage
#   included).
def signed_in_profile(profile, ui, *, session: str | None = None) -> None:
    from tests.support.browser import Page

    page = Page(profile)
    try:
        keep_session(page, ui, session=session)
    finally:
        page.quit()               # writes the profile, local storage included


# What `ssh -L 127.0.0.1:<port>:127.0.0.1:<ui port>` does: each connection to the tunnel's port
# (another port than the UI's) is carried, byte for byte, to the UI's, from 127.0.0.1.
# State: `carried` counts the connections.
class Tunnel:
    # Listens on a free loopback port and starts accepting.
    def __init__(self, target_port: int) -> None:
        self.target = target_port
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.carried = 0
        threading.Thread(target=self._accept, daemon=True).start()

    # Accepts connections until closed and pumps each both ways to the target port.
    def _accept(self) -> None:
        while True:
            try:
                client, _ = self.sock.accept()
            except OSError:
                return
            self.carried += 1
            upstream = socket.create_connection(("127.0.0.1", self.target))
            for a, b in ((client, upstream), (upstream, client)):
                threading.Thread(target=self._pump, args=(a, b), daemon=True).start()

    # Copies bytes from `src` to `dst` until either side closes, then shuts both down.
    @staticmethod
    def _pump(src, dst) -> None:
        try:
            while data := src.recv(65536):
                dst.sendall(data)
        except OSError:
            pass
        finally:
            for s in (src, dst):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    # Stops accepting (connections already carried run on). Shut down first: a closed listener
    # does not wake the thread blocked in accept() (harness.runtime.served.close).
    def close(self) -> None:
        from harness.runtime import served

        served.close(self.sock)


# Makes a device certificate (harness.access.device_certs) in this test's settings folder, for
# requests that stand in for the HTTPS gateway: after the TLS handshake required that
# certificate, the gateway passes its SHA-256 on in remote_access.CERT_HEADER.
# Returns: {CERT_HEADER: the certificate's fingerprint}.
def device_cert_header(name: str = "Test device") -> dict:
    import secrets

    from cryptography.hazmat.primitives.serialization import pkcs12

    from harness.access import device_certs
    from harness.runtime import remote_access

    made = device_certs.make(f"{name} {secrets.token_hex(3)}")
    cert = pkcs12.load_pkcs12(made.p12, made.password.encode()).cert.certificate
    return {remote_access.CERT_HEADER: device_certs.fingerprint(cert)}


# What the HTTPS gateway does for a browser on another device, for a browser test on this one: each
# request to the gateway's port goes to the UI with the remote-access address as its Host (and
# Origin, when the browser sent one) and the gateway's forwarding headers (X-Forwarded-For
# `client`, X-Forwarded-Proto https, and a device certificate's fingerprint, device_cert_header),
# and the answer comes back as it is, but that a policy which names the address the browser asked
# names this relay's (the real gateway's is the remote-access address itself). TLS is the real gateway's business, not this stand-in's.
# State: `forwarded` counts the requests relayed.
class Gateway:
    # Starts the relay on a free loopback port for UI port `target_port` and remote address `origin`.
    def __init__(self, target_port: int, origin: str, *, client: str = "203.0.113.7") -> None:
        import http.client
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from urllib.parse import urlsplit

        host = urlsplit(origin).netloc
        outer = self
        self.forwarded = 0
        device = device_cert_header("Gateway stand-in")

        # The relay's request handler: GET, POST, PUT and DELETE go to `_relay`.
        class H(BaseHTTPRequestHandler):
            # Silences the default request log.
            def log_message(self, *a):
                pass

            # Relays one request to the UI with the gateway's headers and returns the UI's answer.
            def _relay(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else None
                headers = {k: v for k, v in self.headers.items()
                           if k.lower() not in ("host", "origin", "connection", "content-length")}
                headers.update({"Host": host, "X-Forwarded-For": client,
                                "X-Forwarded-Proto": "https", **device})
                if self.headers.get("Origin"):
                    headers["Origin"] = origin
                conn = http.client.HTTPConnection("127.0.0.1", target_port, timeout=60)
                conn.request(self.command, self.path, body=body, headers=headers)
                resp = conn.getresponse()
                data = resp.read()
                outer.forwarded += 1
                self.send_response(resp.status)
                for k, v in resp.getheaders():
                    if k.lower() == "content-security-policy":
                        v = v.replace(host, f"127.0.0.1:{outer.port}")
                    if k.lower() not in ("content-length", "connection", "transfer-encoding"):
                        self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                conn.close()

            do_GET = do_POST = do_PUT = do_DELETE = _relay

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()

    # Stops the relay.
    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
