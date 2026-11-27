# harness/subscription/openai_signin.py
# Purpose: Sign in with ChatGPT (PKCE, loopback callback, verified ID token), token renewal, model listing and sign-out.
# Used by: harness.ui.server, harness.subscription.broker, harness.providers (accounts, connections, quota_codex),
#   scripts.plan_check, scripts.plan_probe.
# The documented flow for a locally hosted app
# (developers.openai.com/siwc/token-sharing-open-source/sign-in): a listener on
# ``127.0.0.1`` (a free port, path ``/auth/callback``) starts before the browser opens
# OpenAI's authorization page. A first sign-in registers with
# ``client_id=dynamic_agent_client`` and an ``agent_name_hint``; later ones use the
# issued ``oaiapp_...`` client id and the previous ID token as ``id_token_hint``.
# ``state``, ``nonce`` and a PKCE S256 challenge are fresh each time;
# ``ext_agent_host_id`` is this computer's, kept. The callback's state must match;
# the code is exchanged with the verifier (no client secret); the ID token is checked
# against OpenAI's published keys (signature, issuer, audience, expiry, nonce); the
# token response must grant ChatGPT plan usage (``PLAN_SCOPE``). Tokens go to
# ``store`` (0600); a refresh may rotate the refresh token, so refreshes are
# serialised (``store.locked``). Signing out revokes and clears the tokens but keeps
# the registration. Nothing here asks for a token or reads one from anywhere else.
# ``HASKAP_OPENAI_AUTH_BASE`` and ``HASKAP_OPENAI_API_BASE`` point at a stand-in only
# in a local-only process.
# In the desktop app's managed container (``HASKAP_DESKTOP_CONTAINER=1``: the Mac VM
# and the Windows Docker path) a free port in the container is not one the person's
# browser can reach: only the app's own port is forwarded. There the attempt opens no
# listener of its own; ``redirect_uri`` is the app's port with the same path, and the
# UI server hands the callback to ``callback`` (``app_callback``). The checks are the
# same either way.

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from harness.runtime import egress_guard
from harness.subscription import store

PROVIDER = "openai"
AUTH_BASE = "https://auth.openai.com"
API_BASE = "https://api.openai.com/v1"
AUTHORIZE_PATH = "/api/accounts/authorize"
TOKEN_PATH = "/api/accounts/oauth/token"
DISCOVERY_PATH = "/.well-known/openid-configuration"
RESOURCE = "https://api.openai.com/v1"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
REGISTER_CLIENT = "dynamic_agent_client"
# The app's display name: sent as ``agent_name_hint`` on a first registration
# only, shown on OpenAI's page, where the user may edit it before approving
# ("display metadata, not identity"). An existing registration keeps the name
# it was given; OpenAI documents no way to rename one. The identifiers are
# separate and opaque: ``dynamic_agent_client``, the issued ``oaiapp_…``
# client id, and the host's ``ext_agent_host_id``.
APP_NAME = "Haskap OSS"
USAGE_URL = "https://chatgpt.com/settings/usage"
ATTEMPT_SECONDS = 600
# The loopback callback, as OpenAI documents it ("http://127.0.0.1:1455/auth/callback");
# only the port may vary between sign-ins, so the path is fixed from the first.
CALLBACK_PATH = "/auth/callback"
REFRESH_MARGIN = 300          # renew an access token this many seconds early
PLAN_CLAIM = "https://api.openai.com/auth"


# A sign-in that did not complete, with what a person can do about it.
class SignInError(RuntimeError):
    pass


# OpenAI refused the stored refresh token, or nobody is signed in: sign in again.
# Never a reason to fall back to paid API usage.
class AuthExpired(RuntimeError):
    pass


# Renewing or listing failed for a reason that may pass (no answer, a server error).
# The sign-in is kept.
class AuthUnavailable(RuntimeError):
    pass


# The address in environment variable ``name`` in a local-only process (the demo,
# tests); otherwise ``default``. Trailing slashes removed.
def _standin(name: str, default: str) -> str:
    from harness.paths import local_only

    override = os.environ.get(name) or ""
    return (override if override and local_only() else default).rstrip("/")


# OpenAI's sign-in server, or a local-only process's stand-in.
def auth_base() -> str:
    return _standin("HASKAP_OPENAI_AUTH_BASE", AUTH_BASE)


# OpenAI's API base, or a local-only process's stand-in.
def api_base() -> str:
    return _standin("HASKAP_OPENAI_API_BASE", API_BASE)


# Unpadded URL-safe base64 text.
def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


# A fresh PKCE (verifier, S256 challenge).
def pkce_pair() -> tuple[str, str]:
    verifier = _b64url(secrets.token_bytes(48))
    return verifier, _b64url(hashlib.sha256(verifier.encode()).digest())


# GET, or form-POST ``data``, through the egress guard.
# Returns: (status, JSON body); an HTTP error is returned with its body ({} when not
#   JSON), not raised.
# Errors: OSError or URLError on a network failure; ValueError for a 2xx body that
#   is not JSON.
def _http_json(url: str, *, data: dict | None = None, headers: dict | None = None,
               timeout: float = 30) -> tuple[int, dict]:
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers={
        "Accept": "application/json", **({"Content-Type": "application/x-www-form-urlencoded"}
                                         if body is not None else {}), **(headers or {})})
    try:
        with egress_guard.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read() or b"{}")
        except ValueError:
            return exc.code, {}


# OpenAI's OpenID configuration.
# Errors: SignInError when it cannot be read or lacks issuer or jwks_uri; network
#   errors through ``_http_json``.
def discovery() -> dict:
    status, doc = _http_json(auth_base() + DISCOVERY_PATH)
    if status != 200 or not doc.get("issuer") or not doc.get("jwks_uri"):
        raise SignInError("OpenAI's sign-in configuration could not be read; try again")
    return doc


# The ID token's claims after checking it against OpenAI's published keys: RS256
# signature, issuer, audience ``client_id``, ``exp``, ``iat`` and ``sub`` present, and
# ``nonce`` when given.
# Errors: SignInError for any failed check; network errors through ``_http_json``.
# Side effects: Fetches the discovery document and the key set.
def validate_id_token(id_token: str, *, client_id: str, nonce: str | None) -> dict:
    import jwt

    doc = discovery()
    status, jwks = _http_json(doc["jwks_uri"])
    if status != 200:
        raise SignInError("OpenAI's signing keys could not be read; try again")
    try:
        kid = jwt.get_unverified_header(id_token).get("kid")
        keys = jwt.PyJWKSet.from_dict(jwks)
        key = next((k for k in keys.keys if k.key_id == kid), None)
        if key is None:
            raise SignInError("the ID token is signed with a key OpenAI does not publish")
        claims = jwt.decode(id_token, key.key, algorithms=["RS256"], audience=client_id,
                            issuer=doc["issuer"], options={"require": ["exp", "iat", "sub"]})
    except jwt.PyJWTError as exc:
        raise SignInError(f"the ID token did not verify ({type(exc).__name__})") from exc
    if nonce is not None and not hmac.compare_digest(str(claims.get("nonce") or ""), nonce):
        raise SignInError("the ID token's nonce does not match this sign-in")
    return claims


# The host-ID formats OpenAI accepts
# (https://developers.openai.com/siwc/token-sharing-open-source, "A client vs.
# an agent host"): a JWK thumbprint URI (RFC 9278), a UUIDv4 URI, or did:key.
# Anything else is refused at the authorization page with
# invalid_authorize_request on ext_agent_host_id.
HOST_ID_FORMATS = (
    re.compile(r"^urn:uuid:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"),
    re.compile(r"^urn:ietf:params:oauth:jwk-thumbprint:[A-Za-z0-9-]+:[A-Za-z0-9_-]{20,}$"),
    re.compile(r"^did:key:z[1-9A-HJ-NP-Za-km-z]{20,}$"),
)


# Whether ``value`` is in one of ``HOST_ID_FORMATS``.
def valid_host_id(value: str) -> bool:
    return any(f.match(value or "") for f in HOST_ID_FORMATS)


# This computer's ``ext_agent_host_id``: a UUIDv4 URI chosen once and kept (OpenAI
# asks that a host keep its ID). Opaque, not a credential. A stored value in no
# accepted format is replaced.
# Side effects: Writes the ``host-id`` file (then chmod 0600) when it makes one.
def host_id() -> str:
    p = store._dir() / "host-id"
    try:
        value = p.read_text().strip()
        if valid_host_id(value):
            return value
    except OSError:
        pass
    value = f"urn:uuid:{uuid.uuid4()}"
    p.write_text(value + "\n")
    os.chmod(p, 0o600)
    return value


# ------------------------------------------------------------------ sign-in

# Whether the callback goes through the app's own port rather than a listener of the
# attempt's own: in the desktop app's managed container, whose other ports the
# person's browser cannot reach (only the app's port is forwarded, by design).
def app_callback() -> bool:
    return os.environ.get("HASKAP_DESKTOP_CONTAINER") == "1"


# The small page the browser shows after the callback.
def callback_page(ok: bool, text: str) -> bytes:
    return (f"<!doctype html><meta charset=utf-8><title>{APP_NAME}</title>"
            f"<body style='font:16px system-ui;margin:3em'><h1>"
            f"{'Signed in' if ok else 'Sign-in did not complete'}</h1>"
            f"<p>{html.escape(text)}</p></body>").encode()


# What a callback that matches no pending attempt is told.
NO_MATCH = "This sign-in link does not match the one Haskap started."


# One sign-in: its callback (a loopback server of its own, or the app's port), expiry
# timer and outcome (``status`` pending, done or failed, with ``message``). Ends at the
# callback, at ``ATTEMPT_SECONDS``, or on ``close``.
class Attempt:
    # Starts the loopback callback server on a free port, or, with ``app_port``, opens
    # none and returns to that port (the UI server's own, which hands the callback to
    # ``callback``); builds ``authorize_url``: a returning account's client id and ID
    # token hint, or a new registration (``another_account``, or none kept).
    # Side effects: Starts the server thread (without ``app_port``) and the expiry timer;
    #   may write the host id.
    def __init__(self, *, another_account: bool = False, app_port: int | None = None) -> None:
        self.id = secrets.token_urlsafe(12)
        self.state = secrets.token_urlsafe(24)
        self.nonce = secrets.token_urlsafe(24)
        self.verifier, challenge = pkce_pair()
        self.status, self.message = "pending", ""
        self.started = time.time()
        prior = store.load(PROVIDER) or {}
        self.reauth_client = "" if another_account else prior.get("client_id") or ""
        self.prior_subject = prior.get("subject") or ""
        kept = prior.get("ext_agent_host_id") or ""
        self.host = kept if valid_host_id(kept) else host_id()
        outer = self

        # The callback request handler: only ``CALLBACK_PATH``; answers with a small page.
        class Callback(BaseHTTPRequestHandler):
            # Logs nothing: the query carries a code.
            def log_message(self, *a):  # the query carries a code: never logged
                pass

            # Completes the attempt from the callback query, answers 200 or 400 with a page, then
            # closes the attempt on another thread; any other path is 404.
            def do_GET(self):
                parts = urllib.parse.urlsplit(self.path)
                if parts.path != CALLBACK_PATH:
                    self.send_response(404)
                    self.end_headers()
                    return
                q = dict(urllib.parse.parse_qsl(parts.query))
                ok, text = outer._complete(q)
                page = callback_page(ok, text)
                self.send_response(200 if ok else 400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                self.wfile.write(page)
                threading.Thread(target=outer.close, daemon=True).start()

        self.app_port = app_port
        if app_port is None:
            self.server: ThreadingHTTPServer | None = ThreadingHTTPServer(
                ("127.0.0.1", 0), Callback)
            self.port = self.server.server_address[1]
        else:
            if not 0 < int(app_port) < 65536:
                raise ValueError("the app's port is not a port")
            self.server, self.port = None, int(app_port)
        self.redirect_uri = f"http://127.0.0.1:{self.port}{CALLBACK_PATH}"
        params = {"response_type": "code", "redirect_uri": self.redirect_uri, "scope": SCOPES,
                  "resource": RESOURCE, "state": self.state, "nonce": self.nonce,
                  "code_challenge_method": "S256", "code_challenge": challenge,
                  "ext_agent_host_id": self.host}
        if self.reauth_client:
            params["client_id"] = self.reauth_client
            if prior.get("id_token"):
                params["id_token_hint"] = prior["id_token"]
        else:
            params.update(client_id=REGISTER_CLIENT, agent_name_hint=APP_NAME)
        # Each value percent-encoded (a space as %20), as the docs ask.
        self.authorize_url = auth_base() + AUTHORIZE_PATH + "?" + urllib.parse.urlencode(
            params, quote_via=urllib.parse.quote)
        if self.server is not None:
            threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self._timer = threading.Timer(ATTEMPT_SECONDS, self._expire)
        self._timer.daemon = True
        self._timer.start()

    # Fails a still pending attempt at its time limit, then closes it.
    def _expire(self) -> None:
        if self.status == "pending":
            self.status, self.message = "failed", "The sign-in page was not completed in time."
        self.close()

    # Handles the callback query: checks ``state``, an error, the client id (a returning
    # sign-in must name its own) and the code, then ``finish``.
    # Returns: (ok, the text the callback page shows); sets ``status`` and ``message``
    #   (a state that does not match changes nothing).
    def _complete(self, q: dict) -> tuple[bool, str]:
        if self.status != "pending":
            return False, "This sign-in has already ended. Start again from Haskap."
        if not hmac.compare_digest(q.get("state", ""), self.state):
            # Not ours: another tab, an old link, or someone else's request.
            return False, NO_MATCH
        if q.get("error"):
            self.status = "failed"
            self.message = ("ChatGPT plan usage was not allowed for Haskap."
                            if q["error"] == "access_denied"
                            else f"OpenAI ended the sign-in ({q['error'][:60]}).")
            return False, self.message
        client_id = q.get("client_id") or self.reauth_client
        if self.reauth_client and q.get("client_id") and q["client_id"] != self.reauth_client:
            # A returning sign-in names its own client; another one is not
            # this account's registration, and must not replace it.
            self.status = "failed"
            self.message = ("OpenAI returned another app registration than this account's; "
                            "nothing was changed. To use another ChatGPT account, choose "
                            "Use another ChatGPT account.")
            return False, self.message
        if not q.get("code") or not client_id or client_id == REGISTER_CLIENT:
            self.status, self.message = "failed", "OpenAI's reply was missing the sign-in code."
            return False, self.message
        try:
            finish(code=q["code"], client_id=client_id, verifier=self.verifier,
                   redirect_uri=self.redirect_uri, nonce=self.nonce, host=self.host,
                   expect_subject=self.prior_subject if self.reauth_client else "")
        except (SignInError, OSError) as exc:
            self.status, self.message = "failed", str(exc)
            return False, self.message
        self.status = "done"
        self.message = "You can close this tab and return to Haskap."
        return True, self.message

    # Whether a callback's ``state`` is this attempt's, while it is pending and returns
    # to the app's port (an attempt with its own listener takes its callback there).
    def awaits(self, state: str) -> bool:
        return (self.app_port is not None and self.status == "pending"
                and hmac.compare_digest(state or "", self.state))

    # Stops the expiry timer and the callback server, if it has one.
    def close(self) -> None:
        self._timer.cancel()
        if self.server is None:
            return
        try:
            self.server.shutdown()
            self.server.server_close()
        except OSError:
            pass

    # The attempt as the page shows it: id, status, message.
    def view(self) -> dict:
        return {"attempt": self.id, "status": self.status, "message": self.message}


# Completes the attempt among ``attempts`` whose ``state`` the callback query ``q``
# carries (only one returning to the app's port, still pending), as its own listener
# would; then closes it.
# Returns: (HTTP status, the page to show): 200 when signed in; 400 otherwise, and
#   NO_MATCH (nothing changed) when no attempt awaits that state.
def callback(attempts, q: dict) -> tuple[int, bytes]:
    found = next((a for a in attempts if a.awaits(str(q.get("state") or ""))), None)
    if found is None:
        return 400, callback_page(False, NO_MATCH)
    ok, text = found._complete(q)
    threading.Thread(target=found.close, daemon=True).start()
    return (200 if ok else 400), callback_page(ok, text)


PLAN_SCOPE = "chatgpt.tokens.use.direct"


# Exchanges the callback's code and keeps the result, only when the ID token
# verifies, a returning sign-in is the same account (``expect_subject``), and ChatGPT
# plan usage was granted.
# Returns: ``store.public`` for the sign-in.
# Errors: SignInError for each refused case; network errors through ``_http_json``.
# Side effects: Writes the sign-in to ``store`` under its lock; clears the route's
#   disconnection marker; lists the account's models (failures ignored).
def finish(*, code: str, client_id: str, verifier: str, redirect_uri: str, nonce: str,
           host: str, expect_subject: str = "") -> dict:
    status, tok = _http_json(auth_base() + TOKEN_PATH, data={
        "grant_type": "authorization_code", "client_id": client_id, "code": code,
        "code_verifier": verifier, "redirect_uri": redirect_uri, "resource": RESOURCE})
    if status != 200 or not tok.get("access_token") or not tok.get("refresh_token"):
        raise SignInError("OpenAI did not issue tokens for this sign-in"
                          + (f" ({tok.get('error')})" if tok.get("error") else ""))
    claims = validate_id_token(tok.get("id_token") or "", client_id=client_id, nonce=nonce)
    if expect_subject and claims.get("sub") != expect_subject:
        raise SignInError("OpenAI signed in another account than this registration's; "
                          "nothing was changed. To use another ChatGPT account, choose "
                          "Use another ChatGPT account.")
    if PLAN_SCOPE not in (tok.get("scope") or "").split():
        raise SignInError("ChatGPT plan usage was not granted to Haskap, so it cannot use "
                          "the plan; nothing was stored")
    auth = claims.get(PLAN_CLAIM) if isinstance(claims.get(PLAN_CLAIM), dict) else {}
    now = time.time()
    with store.locked(PROVIDER):
        prior = store.load(PROVIDER) or {}
        rec = {"provider": PROVIDER, "kind": "chatgpt_plan", "client_id": client_id,
               "ext_agent_host_id": host, "subject": claims.get("sub", ""),
               "email": claims.get("email", ""), "plan": auth.get("chatgpt_plan_type") or "",
               "id_token": tok.get("id_token", ""), "access_token": tok["access_token"],
               "refresh_token": tok["refresh_token"],
               "expires_at": now + float(tok.get("expires_in") or 3600),
               "scope": tok.get("scope", ""), "stored_at": now,
               "connected_at": prior.get("connected_at") if prior.get("subject") == claims.get("sub")
               else now,
               "state": "connected"}
        store.save(PROVIDER, rec)
    # Signing in again is connecting the route again: a disconnection marker
    # (harness.providers.accounts) ends here.
    from harness.providers import accounts

    try:
        accounts.clear_disconnected("chatgpt")
    except OSError:
        pass
    try:
        refresh_models()
    except (AuthExpired, AuthUnavailable, OSError):
        pass
    return store.public(PROVIDER)


# ------------------------------------------------------------------ renew, list, revoke

# A usable access token, renewed first when it expires within ``margin`` seconds.
# Errors: AuthExpired (no sign-in, signed out, or expired); through ``_refresh_locked``.
def access_token(*, margin: float = REFRESH_MARGIN) -> str:
    with store.locked(PROVIDER):
        rec = store.load(PROVIDER)
        if not rec or rec.get("state") == "signed_out":
            raise AuthExpired("no ChatGPT account is connected")
        if rec.get("state") == "expired":
            raise AuthExpired("the ChatGPT sign-in has expired; sign in again")
        if float(rec.get("expires_at") or 0) - margin > time.time():
            return rec["access_token"]
        return _refresh_locked(rec)["access_token"]


# Renews now (after the runtime reported the access token refused).
# Errors: AuthExpired when nobody is signed in; through ``_refresh_locked``.
def force_refresh() -> None:
    with store.locked(PROVIDER):
        rec = store.load(PROVIDER)
        if not rec or rec.get("state") == "signed_out":
            raise AuthExpired("no ChatGPT account is connected")
        _refresh_locked(rec)


# The ChatGPT account (workspace) id of the connected sign-in: the ``chatgpt_account_id`` its
# stored ID token names (``PLAN_CLAIM``), read only; the ID token was verified when it was
# kept (``finish``, ``_refresh_locked``). Used where a ChatGPT service asks for the account
# beside the access token (its ChatGPT-Account-ID header: harness.runtime.proxy, Codex
# Security's Cloud route).
# Returns: The id, or "" when no account is connected, the sign-in has expired or been signed
#   out, or its ID token names none.
def account_id() -> str:
    rec = store.load(PROVIDER) or {}
    if rec.get("state") != "connected" or not rec.get("access_token"):
        return ""
    parts = str(rec.get("id_token") or "").split(".")
    if len(parts) < 2:
        return ""
    try:
        claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except ValueError:
        return ""
    auth = claims.get(PLAN_CLAIM) if isinstance(claims, dict) else None
    value = auth.get("chatgpt_account_id") if isinstance(auth, dict) else None
    return value.strip() if isinstance(value, str) else ""


# Renews ``rec`` with its refresh token (the caller holds the store lock) and saves it.
# A renewed ID token that verifies updates the stored token and the plan type.
# Returns: The updated record.
# Errors: AuthExpired after marking the sign-in ``expired`` on 400, 401, 403 or a 200
#   without a token; AuthUnavailable on no answer or another status. A renewed ID token
#   that cannot be verified (including a network error while verifying it) is not kept;
#   the renewed access token is.
def _refresh_locked(rec: dict) -> dict:
    try:
        status, tok = _http_json(auth_base() + TOKEN_PATH, data={
            "grant_type": "refresh_token", "client_id": rec["client_id"],
            "refresh_token": rec["refresh_token"], "resource": RESOURCE})
    except (OSError, urllib.error.URLError) as exc:
        raise AuthUnavailable(f"OpenAI could not be reached to renew the sign-in ({exc})") from exc
    if status in (400, 401, 403) or (status == 200 and not tok.get("access_token")):
        rec["state"] = "expired"
        store.save(PROVIDER, rec)
        raise AuthExpired("OpenAI did not renew the ChatGPT sign-in; sign in again")
    if status != 200:
        raise AuthUnavailable(f"OpenAI answered {status} when renewing the sign-in")
    if tok.get("id_token"):
        try:
            claims = validate_id_token(tok["id_token"], client_id=rec["client_id"], nonce=None)
            rec["id_token"] = tok["id_token"]
            # The plan as the renewed ID token names it: an upgrade (or a
            # downgrade) since the sign-in shows here (harness.providers.quota).
            auth = claims.get(PLAN_CLAIM) if isinstance(claims.get(PLAN_CLAIM), dict) else {}
            if auth.get("chatgpt_plan_type") and claims.get("sub") == rec.get("subject"):
                rec["plan"] = str(auth["chatgpt_plan_type"])[:40]
        except (SignInError, OSError, urllib.error.URLError):
            pass
    rec.update(access_token=tok["access_token"],
               refresh_token=tok.get("refresh_token") or rec["refresh_token"],
               expires_at=time.time() + float(tok.get("expires_in") or 3600),
               stored_at=time.time(), state="connected")
    store.save(PROVIDER, rec)
    return rec


# The models OpenAI lists for this account (visible ones, from the runtime's
# ``models`` catalogue shape or the API's ``data``), kept with the sign-in. A listing,
# not an entitlement check. A 401 renews the token and lists again, once.
# Inputs: retried is set on that second listing.
# Errors: AuthUnavailable for another status, a 401 again after the renewal, or an
#   unknown shape; through ``access_token`` and ``force_refresh``.
def refresh_models(*, retried: bool = False) -> list[str]:
    token = access_token()
    status, body = _http_json(api_base() + "/models",
                              headers={"Authorization": f"Bearer {token}"})
    if status == 401 and not retried:
        force_refresh()
        return refresh_models(retried=True)
    if status != 200:
        raise AuthUnavailable(f"OpenAI answered {status} when listing models")
    # For a ChatGPT plan token OpenAI answers with the runtime's catalogue,
    # {"models": [{"slug", "visibility", "input_modalities", …}]}, not the
    # API's {"data": [{"id", …}]}. Both are read; anything else is said, not
    # taken for an empty list.
    entries = next((body[k] for k in ("models", "data") if isinstance(body.get(k), list)), None)
    if entries is None:
        raise AuthUnavailable("OpenAI's model list was not in a form Haskap reads")
    models = sorted({m.get("slug") or m.get("id") for m in entries
                     if isinstance(m, dict) and (m.get("slug") or m.get("id"))
                     and m.get("visibility", "list") == "list"})
    store.update(PROVIDER, models=models)
    return models


# Signs out as OpenAI describes it: revokes the refresh token at the published
# revocation endpoint (retried after 1 s and 3 s on a network failure or a 5xx), then
# clears the tokens. The client id, host id, subject and email are kept, so signing in
# again reuses the registration.
# Returns: {"removed", "revoked" (OpenAI answered 200), "detail"}.
def disconnect() -> dict:
    with store.locked(PROVIDER):
        rec = store.load(PROVIDER)
        if not rec or not rec.get("refresh_token"):
            return {"removed": False, "revoked": False, "detail": "no account was signed in"}
        revoked, detail = False, ""
        for wait in (0, 1, 3):
            time.sleep(wait)
            try:
                endpoint = discovery().get("revocation_endpoint")
                if not endpoint:
                    detail = "OpenAI publishes no revocation endpoint"
                    break
                status, _ = _http_json(endpoint, data={
                    "token": rec.get("refresh_token", ""), "token_type_hint": "refresh_token",
                    "client_id": rec.get("client_id", "")})
            except (SignInError, OSError, urllib.error.URLError) as exc:
                detail = f"OpenAI could not be reached ({type(exc).__name__})"
                continue
            revoked = status == 200
            detail = "" if revoked else f"OpenAI answered {status}"
            if revoked or status < 500:
                break
        kept = {k: rec[k] for k in ("provider", "kind", "client_id", "ext_agent_host_id",
                                    "subject", "email") if rec.get(k)}
        store.save(PROVIDER, {**kept, "state": "signed_out", "signed_out_at": time.time()})
    return {"removed": True, "revoked": revoked, "detail": detail}
