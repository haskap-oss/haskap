# tests/support/standin_openai_auth.py
# Purpose: A local stand-in for OpenAI's Sign in with ChatGPT server.
# Used by: scripts/plan_check.py, scripts/plan_probe.py, tests/support/plan_standin.py,
#   tests/support/planner_world.py, tests/support/standin_responses.py and 18 other test modules.
# It serves, on 127.0.0.1, what harness.subscription.openai_signin uses: the OpenID configuration,
# a JWKS with a freshly generated RSA key, the authorization page (which "signs in" at once by
# redirecting to the callback, or refuses when `deny` is set), the token endpoint (code exchange
# with the PKCE verifier checked, and refresh with rotation) and the revocation endpoint.
# `/v1/models` lists models for the issued access tokens.
# Switches, set on the instance: `deny`, `refresh_fails` (refresh answers invalid_grant),
# `revoke_status`, `expires_in`, `plan` (the chatgpt_plan_type claim, or "" for none), `models`,
# `grant_plan` (False: the token's scopes leave out ChatGPT plan usage), `omit_client` (a returning
# sign-in's callback leaves out client_id, as OpenAI may), `model_shape` ("plan": the model list as
# OpenAI answered a ChatGPT plan token, `{"models": [{"slug", ...}]}`; "api": the API's
# `{"data": [{"id"}]}`).
# What the real authorization page enforces, this enforces too: an ext_agent_host_id in one of the
# documented formats (otherwise the same invalid_authorize_request answer, with `param` naming it),
# a loopback redirect_uri whose path stays the one a registration began with, an issued client for
# a returning sign-in, and no agent_name_hint on one. `subject` and `email` are the account that
# signs in. Every request is kept in `requests` (method, path and form field names; the stand-in's
# own tokens are fake).

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from harness.subscription.openai_signin import valid_host_id


# A model list with one hidden entry, in the shape OpenAI answered a ChatGPT plan token with
# ("plan") or the API's shape ("api").
def model_list(models, shape: str = "plan") -> dict:
    if shape == "api":
        return {"object": "list", "data": [
            {"id": m, "object": "model", "visibility": "list"} for m in models]
            + [{"id": "internal-hidden", "object": "model", "visibility": "hide"}]}
    return {"models": [
        {"slug": m, "display_name": m, "visibility": "list", "input_modalities": ["text", "image"],
         "supported_in_api": True} for m in models]
        + [{"slug": "internal-hidden", "display_name": "Hidden", "visibility": "hide",
            "input_modalities": ["text"], "supported_in_api": True}]}


# An integer as unpadded base64url, for the JWKS.
def _b64(n: int) -> str:
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


# The sign-in stand-in server (see the module comment for its switches and what it enforces).
# State: the signing key, registered clients and their callback paths, pending codes, live
# refresh and access tokens, revoked tokens and every request. Serves on a daemon thread from
# construction until close().
class OpenAIAuth:
    # Generates the signing key, sets the default account and switches and starts the server.
    def __init__(self, *, email: str = "owner@example.test", plan: str = "plus",
                 models=("gpt-5.6-terra", "gpt-5.6-mini")):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = "standin-" + secrets.token_hex(4)
        self.email, self.plan, self.models = email, plan, list(models)
        self.subject = "user-standin-1"
        self.deny = self.refresh_fails = self.omit_client = False
        self.grant_plan = True
        self.model_shape = "plan"
        self.registered: dict[str, str] = {}      # issued client -> callback path
        self.revoke_status = 200
        self.expires_in = 3600
        self.requests: list[dict] = []
        self.codes: dict[str, dict] = {}
        self.refresh_tokens: dict[str, str] = {}     # live refresh token -> client id
        self.access_tokens: set[str] = set()
        self.revoked: list[str] = []
        self.client_id = "oaiapp_" + secrets.token_hex(6)
        outer = self

        # The request handler; the endpoints' logic is on the outer OpenAIAuth.
        class H(BaseHTTPRequestHandler):
            # Silences the default request log.
            def log_message(self, *a):
                pass

            # Sends `obj` as a JSON response with `code` and extra headers.
            def _json(self, code, obj, headers=None):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            # Records the request and serves the OpenID configuration, the JWKS, the authorization page and
            # /v1/models (401 for a token it did not issue); 404 otherwise.
            def do_GET(self):
                parts = urllib.parse.urlsplit(self.path)
                q = dict(urllib.parse.parse_qsl(parts.query))
                outer.requests.append({"method": "GET", "path": parts.path, "fields": sorted(q)})
                if parts.path == "/.well-known/openid-configuration":
                    self._json(200, {"issuer": outer.issuer, "jwks_uri": outer.base + "/jwks",
                                     "authorization_endpoint": outer.base + "/api/accounts/authorize",
                                     "token_endpoint": outer.base + "/api/accounts/oauth/token",
                                     "revocation_endpoint": outer.base + "/oauth/revoke"})
                elif parts.path == "/jwks":
                    pub = outer.key.public_key().public_numbers()
                    self._json(200, {"keys": [{"kty": "RSA", "kid": outer.kid, "use": "sig",
                                               "alg": "RS256", "n": _b64(pub.n), "e": _b64(pub.e)}]})
                elif parts.path == "/api/accounts/authorize":
                    outer.authorize(self, q)
                elif parts.path == "/v1/models":
                    auth = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
                    if auth not in outer.access_tokens:
                        self._json(401, {"error": {"code": "invalid_token"}})
                    else:
                        self._json(200, model_list(outer.models, outer.model_shape))
                else:
                    self._json(404, {})

            # Records the request (form field names and grant type) and serves the token and revocation
            # endpoints; 404 otherwise.
            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                form = dict(urllib.parse.parse_qsl(self.rfile.read(n).decode()))
                path = urllib.parse.urlsplit(self.path).path
                outer.requests.append({"method": "POST", "path": path, "fields": sorted(form),
                                       "grant_type": form.get("grant_type", "")})
                if path == "/api/accounts/oauth/token":
                    code, body = outer.token(form)
                    self._json(code, body)
                elif path == "/oauth/revoke":
                    outer.revoked.append(form.get("token", ""))
                    outer.refresh_tokens.pop(form.get("token", ""), None)
                    self.send_response(outer.revoke_status)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    self._json(404, {})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.issuer = self.base
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    # Endpoints

    # The authorization page: refuses an invalid ext_agent_host_id, an unknown client, or a returning
    # client with agent_name_hint or a changed callback path (400 invalid_authorize_request), then any
    # missing or wrong field (400 invalid_request with the fields). Otherwise redirects (302) to the
    # callback with access_denied when `deny` is set, else with a new code, registering a new client
    # ("dynamic_agent_client") under its callback path.
    def authorize(self, h, q: dict) -> None:
        redirect = q.get("redirect_uri", "")
        refused = None
        if not valid_host_id(q.get("ext_agent_host_id", "")):
            refused = "ext_agent_host_id"
        elif q.get("client_id") not in ("dynamic_agent_client", *self.registered):
            refused = "client_id"
        elif q.get("client_id") != "dynamic_agent_client" and (
                q.get("agent_name_hint")
                or urllib.parse.urlsplit(redirect).path != self.registered[q["client_id"]]):
            refused = "agent_name_hint" if q.get("agent_name_hint") else "redirect_uri"
        if refused:
            h._json(400, {"error": {"message": "Invalid authorize request",
                                    "type": "invalid_request_error", "param": refused,
                                    "code": "invalid_authorize_request"}})
            return
        problems = [k for k in ("response_type", "redirect_uri", "scope", "resource", "state", "nonce",
                                "code_challenge", "code_challenge_method", "ext_agent_host_id",
                                "client_id") if not q.get(k)]
        if not redirect.startswith("http://127.0.0.1:"):
            problems.append("redirect_uri")
        if q.get("code_challenge_method") != "S256":
            problems.append("code_challenge_method")
        if "chatgpt.tokens.use.direct" not in q.get("scope", ""):
            problems.append("scope")
        if problems:
            h._json(400, {"error": "invalid_request", "fields": problems})
            return
        if self.deny:
            target = redirect + "?" + urllib.parse.urlencode({"error": "access_denied",
                                                               "state": q["state"]})
        else:
            code = secrets.token_urlsafe(16)
            new = q["client_id"] == "dynamic_agent_client"
            client = self.client_id if new else q["client_id"]
            if new:
                self.registered[client] = urllib.parse.urlsplit(redirect).path
            self.codes[code] = {"challenge": q["code_challenge"], "redirect": redirect,
                                "nonce": q["nonce"], "client": client}
            back = {"code": code, "state": q["state"]}
            if new or not self.omit_client:
                back["client_id"] = client
            target = redirect + "?" + urllib.parse.urlencode(back)
        h.send_response(302)
        h.send_header("Location", target)
        h.send_header("Content-Length", "0")
        h.end_headers()

    # A signed RS256 ID token for the account, with the nonce and the ChatGPT plan claim when set.
    def _id_token(self, client: str, nonce: str | None) -> str:
        now = int(time.time())
        claims = {"iss": self.issuer, "aud": client, "sub": self.subject, "email": self.email,
                  "iat": now, "exp": now + 3600}
        if nonce:
            claims["nonce"] = nonce
        if self.plan:
            claims["https://api.openai.com/auth"] = {"chatgpt_plan_type": self.plan}
        return jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": self.kid})

    # Issues new access and refresh tokens (and an ID token) for `client` and remembers them.
    # Returns: the token response body; its scope includes ChatGPT plan usage only when grant_plan.
    def _issue(self, client: str, nonce: str | None) -> dict:
        access, refresh = "standin-access-" + secrets.token_hex(8), "standin-refresh-" + secrets.token_hex(8)
        self.access_tokens.add(access)
        self.refresh_tokens[refresh] = client
        return {"access_token": access, "refresh_token": refresh,
                "id_token": self._id_token(client, nonce), "token_type": "Bearer",
                "expires_in": self.expires_in, "scope": "openid profile email offline_access "
                + ("resource.invoke chatgpt.tokens.use.direct" if self.grant_plan else "")}

    # The token endpoint: an authorization code exchange (code, client, callback and PKCE verifier
    # checked; the code is single-use) or a refresh (the old refresh token is consumed, so tokens
    # rotate).
    # Returns: (status, body): 400 invalid_target without the OpenAI API resource, invalid_grant on
    #   any mismatch or when refresh_fails, unsupported_grant_type otherwise.
    def token(self, form: dict) -> tuple[int, dict]:
        if form.get("resource") != "https://api.openai.com/v1":
            return 400, {"error": "invalid_target"}
        if form.get("grant_type") == "authorization_code":
            c = self.codes.pop(form.get("code", ""), None)
            if c is None or c["client"] != form.get("client_id") or c["redirect"] != form.get("redirect_uri"):
                return 400, {"error": "invalid_grant"}
            digest = base64.urlsafe_b64encode(hashlib.sha256(form.get("code_verifier", "").encode())
                                              .digest()).rstrip(b"=").decode()
            if digest != c["challenge"]:
                return 400, {"error": "invalid_grant", "error_description": "PKCE"}
            return 200, self._issue(c["client"], c["nonce"])
        if form.get("grant_type") == "refresh_token":
            client = self.refresh_tokens.pop(form.get("refresh_token", ""), None)
            if self.refresh_fails or client is None or client != form.get("client_id"):
                return 400, {"error": "invalid_grant"}
            return 200, self._issue(client, None)
        return 400, {"error": "unsupported_grant_type"}

    # The environment that points Haskap's sign-in and API base URLs at this stand-in.
    def env(self) -> dict:
        return {"HASKAP_OPENAI_AUTH_BASE": self.base, "HASKAP_OPENAI_API_BASE": self.base + "/v1"}

    # Stops the server and closes its socket.
    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
