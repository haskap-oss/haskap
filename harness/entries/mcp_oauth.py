# harness/entries/mcp_oauth.py
# Purpose: Signing in to a remote MCP server with OAuth, for the accounts catalog entries use
#   (harness.entries.accounts, an account with ``oauth``): the services whose MCP servers take
#   no pasted token (Atlassian, Amplitude, Hex, BigQuery). The person presses Sign in on the
#   entry's Setup; Haskap follows the MCP authorization spec (2025-06-18):
#   * discovery: the server's protected resource metadata (RFC 9728: from its 401's
#     WWW-Authenticate resource_metadata, else /.well-known/oauth-protected-resource), then its
#     authorization server's metadata (RFC 8414, else OpenID Connect discovery);
#   * the client: registered for this Haskap on the spot (RFC 7591 dynamic client registration,
#     a public client), or the person's own OAuth client where the service registers none
#     (Google's: its client id and secret are fields of the account they fill in first);
#   * the person's own sign-in in their browser: the authorization code flow with PKCE (S256),
#     a one-time state, and the server as the resource (RFC 8707), back to Haskap's own page
#     (/api/entry-accounts/oauth/callback), where the code is exchanged for tokens.
#   An account whose service is no MCP server (jcode's Google account) names its authorization
#   server itself (OAuth.server) and signs in the same way, with no resource.
#   The access token is kept as the account's token field (what the run's host sends, read from
#   its environment: manifest pack.remote_mcp); the refresh token and the client beside it, in
#   the same private store, never shown and never given to a run. The access token is refreshed when
#   it is near its end (fresh): before each run, and during one by the run's gate
#   (harness.entries.intercept.KeyGate), which puts the token of the moment in each request.
# Used by: harness.entries.accounts (env_for, status), harness.ui.entry_accounts_routes (Sign in
#   and its callback), tests/entries/test_mcp_oauth.py.

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import secrets
import threading
import time
import urllib.parse
from dataclasses import dataclass

from harness.runtime import file_lock

TIMEOUT_S = 20
# The name Haskap goes by, as it registers itself (start): some services' firewalls (HeyGen's) turn
# away the name Python's own requests carry.
AGENT = {"User-Agent": "Haskap"}
# How long a started sign-in may wait for the person's browser to come back.
PENDING_S = 900
# Refreshed when less than this is left of the access token.
REFRESH_MARGIN_S = 300
# The store's keys of an account's sign-in, beside its fields (never a field: never given out).
_KEYS = ("_oauth_refresh", "_oauth_expires", "_oauth_client_id", "_oauth_client_secret",
         "_oauth_token_endpoint", "_oauth_resource", "_oauth_scope")
# Sign-ins started and not yet back, by state: {state: {...}} (this process only).
_PENDING: dict[str, dict] = {}
_PENDING_LOCK = threading.Lock()


# How an account signs in with OAuth.
@dataclass(frozen=True)
class OAuth:
    # The field the access token is kept in (what pack.remote_mcp's token_env names).
    token_env: str
    # The MCP server it signs in to (the resource); "" for a service that is none, which names
    # its authorization server instead (its issuer: https://accounts.google.com).
    resource: str = ""
    server: str = ""
    # More words of the sign-in page's address the service asks for (Google's
    # "access_type=offline&prompt=consent": it gives a refresh token only then).
    authorize: str = ""
    # The scopes asked for ("" for the server's own scopes_supported).
    scope: str = ""
    # Fields of the person's own OAuth client, where the service registers none (Google's);
    # ``client_optional``: used when filled in, a client registered on the spot otherwise.
    client_id_env: str = ""
    client_secret_env: str = ""
    client_optional: bool = False
    # Fields the person may fill in where the server says too little of its sign-in: the scopes to
    # ask for, and the addresses of its sign-in page and of its tokens.
    scope_env: str = ""
    pages: tuple[str, ...] = ()


# Why a sign-in failed. ``needs``: what the person could fill in for it to work ("client": their own
# OAuth client; "pages": the addresses of the service's sign-in), "" for nothing.
class OAuthError(ValueError):

    def __init__(self, words: str, needs: str = "") -> None:
        super().__init__(words)
        self.needs = needs


# (Python's HTTP modules are loaded only for a sign-in: every program of Haskap's that knows the
#   accounts loads this file.)
def urlopen(request, timeout: float):
    from harness.runtime import egress_guard

    return egress_guard.urlopen(request, timeout=timeout)


def _get_json(url: str, headers: dict | None = None) -> dict:
    import urllib.request

    req = urllib.request.Request(url, headers={"Accept": "application/json", **AGENT,
                                               **(headers or {})})
    with urlopen(req, timeout=TIMEOUT_S) as r:
        return json.loads(r.read(1 << 20).decode("utf-8"))


def _post(url: str, data: dict, *, as_json: bool = False) -> dict:
    import urllib.request

    body = (json.dumps(data) if as_json else urllib.parse.urlencode(data)).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Accept": "application/json", **AGENT,
        "Content-Type": "application/json" if as_json else "application/x-www-form-urlencoded"})
    try:
        with urlopen(req, timeout=TIMEOUT_S) as r:
            return json.loads(r.read(1 << 20).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            said = json.loads(exc.read(1 << 16).decode("utf-8"))
        except (ValueError, OSError):
            said = {}
        raise OAuthError(str(said.get("error_description") or said.get("error")
                             or f"it answered {exc.code}")) from exc


def _https(url: str, what: str) -> str:
    p = urllib.parse.urlsplit(url or "")
    if p.scheme != "https" or not p.hostname:
        raise OAuthError(f"{what} is not an https:// address")
    return url


# Returns: The resource's protected resource metadata (RFC 9728).
def _resource_metadata(resource: str) -> dict:
    import urllib.request

    where = ""
    try:
        with urlopen(urllib.request.Request(resource, method="GET", headers=AGENT),
                     timeout=TIMEOUT_S):
            pass
    except urllib.error.HTTPError as exc:
        for part in str(exc.headers.get("WWW-Authenticate") or "").split(","):
            k, _, v = part.strip().partition("=")
            if k.strip().lower().endswith("resource_metadata"):
                where = v.strip().strip('"')
    except OSError:
        pass
    p = urllib.parse.urlsplit(resource)
    tries = [where] if where else []
    tries += [f"{p.scheme}://{p.netloc}/.well-known/oauth-protected-resource{p.path}",
              f"{p.scheme}://{p.netloc}/.well-known/oauth-protected-resource"]
    for url in tries:
        try:
            doc = _get_json(_https(url, "its resource metadata"))
        except (OSError, ValueError):
            continue
        if doc.get("authorization_servers"):
            return doc
    # (A server of before June 2025 is its own authorization server, or names none at all.)
    origin = f"{p.scheme}://{p.netloc}"
    with contextlib.suppress(OAuthError):
        _server_metadata(origin)
        return {"authorization_servers": [origin]}
    raise OAuthError("its MCP server names no authorization server", needs="pages")


# Returns: The authorization server's metadata (RFC 8414, else OpenID Connect discovery).
def _server_metadata(issuer: str) -> dict:
    p = urllib.parse.urlsplit(_https(issuer, "its authorization server"))
    path = p.path.rstrip("/")
    base = f"{p.scheme}://{p.netloc}"
    for url in (f"{base}/.well-known/oauth-authorization-server{path}",
                f"{base}/.well-known/openid-configuration{path}",
                f"{issuer.rstrip('/')}/.well-known/openid-configuration"):
        try:
            doc = _get_json(url)
        except (OSError, ValueError):
            continue
        if doc.get("authorization_endpoint") and doc.get("token_endpoint"):
            return doc
    raise OAuthError("its authorization server publishes no metadata", needs="pages")


# Starts account ``account_id``'s sign-in, coming back to ``redirect_uri``.
# Returns: The address of the service's sign-in page to open in the person's browser.
# Errors: OAuthError naming what failed (discovery, registration, a missing client field).
def start(account_id: str, redirect_uri: str) -> str:
    from harness.entries import accounts

    a = accounts.ACCOUNTS.get(account_id)
    if a is None or a.oauth is None:
        raise OAuthError("it does not sign in with OAuth")
    o = a.oauth
    saved = accounts._read().get(account_id, {})
    pages = [saved.get(name, "") for name in o.pages]
    if o.pages and all(pages):
        prm, meta = {}, {"authorization_endpoint": pages[0], "token_endpoint": pages[1]}
    else:
        prm = {"authorization_servers": [o.server]} if o.server else \
            _resource_metadata(_https(o.resource, "its MCP server"))
        meta = _server_metadata(prm["authorization_servers"][0])
    if o.client_id_env and (saved.get(o.client_id_env) or not o.client_optional):
        client_id = saved.get(o.client_id_env, "")
        client_secret = saved.get(o.client_secret_env, "") if o.client_secret_env else ""
        if not client_id:
            raise OAuthError(f"fill in your own {a.name} OAuth client first")
    elif meta.get("registration_endpoint"):
        reg = _post(_https(meta["registration_endpoint"], "its registration endpoint"), {
            "client_name": "Haskap", "redirect_uris": [redirect_uri],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "token_endpoint_auth_method": "none"}, as_json=True)
        client_id, client_secret = str(reg.get("client_id") or ""), str(
            reg.get("client_secret") or "")
        if not client_id:
            raise OAuthError("its authorization server did not register Haskap")
    else:
        raise OAuthError("its authorization server registers no client, and the account has "
                         "no client of yours", needs="client")
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()) \
        .decode().rstrip("=")
    state = secrets.token_urlsafe(32)
    scope = saved.get(o.scope_env) or o.scope or " ".join(prm.get("scopes_supported") or [])
    entry = {"account": account_id, "verifier": verifier, "client_id": client_id,
             "client_secret": client_secret, "redirect_uri": redirect_uri,
             "token_endpoint": _https(meta["token_endpoint"], "its token endpoint"),
             "resource": o.resource, "at": time.time()}
    with _PENDING_LOCK:
        for old in [k for k, v in _PENDING.items() if entry["at"] - v["at"] > PENDING_S]:
            del _PENDING[old]
        _PENDING[state] = entry
    query = {"response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri,
             "code_challenge": challenge, "code_challenge_method": "S256", "state": state,
             **({"resource": o.resource} if o.resource else {}),
             **({"scope": scope} if scope else {}), **dict(urllib.parse.parse_qsl(o.authorize))}
    auth = _https(meta["authorization_endpoint"], "its authorization endpoint")
    return auth + ("&" if "?" in auth else "?") + urllib.parse.urlencode(query)


# Finishes the sign-in ``state`` names with the ``code`` the service sent back.
# Returns: The account's id. Errors: OAuthError for an unknown or expired state, or a refused
#   exchange.
def finish(state: str, code: str) -> str:
    with _PENDING_LOCK:
        p = _PENDING.pop(state or "", None)
    if p is None or time.time() - p["at"] > PENDING_S:
        raise OAuthError("this sign-in is not one Haskap started, or it took too long: start it "
                         "again")
    tok = _post(p["token_endpoint"], {
        "grant_type": "authorization_code", "code": code, "redirect_uri": p["redirect_uri"],
        "client_id": p["client_id"], "code_verifier": p["verifier"],
        **({"resource": p["resource"]} if p["resource"] else {}),
        **({"client_secret": p["client_secret"]} if p["client_secret"] else {})})
    _keep(p["account"], tok, p, signed_in=True)
    return p["account"]


# Keeps a token answer for ``account_id`` (its access token as the account's token field);
# ``signed_in``: it ends a sign-in (not a refresh), whose time is kept for its Setup, which
# waits for a new one after Sign in again (harness.entries.accounts.status "signed_in_at").
def _keep(account_id: str, tok: dict, client: dict, *, signed_in: bool = False) -> None:
    from harness.entries import accounts

    access = str(tok.get("access_token") or "")
    if not access:
        raise OAuthError("its authorization server gave no access token")
    o = accounts.ACCOUNTS[account_id].oauth
    with accounts._locked():
        data = accounts._read()
        mine = dict(data.get(account_id, {}))
        mine[o.token_env] = access
        mine["_oauth_expires"] = str(int(time.time() + float(tok.get("expires_in") or 3600)))
        if tok.get("refresh_token"):
            mine["_oauth_refresh"] = str(tok["refresh_token"])
        mine["_oauth_client_id"] = client["client_id"]
        if client.get("client_secret"):
            mine["_oauth_client_secret"] = client["client_secret"]
        mine["_oauth_token_endpoint"] = client["token_endpoint"]
        mine["_oauth_resource"] = client["resource"]
        if tok.get("scope"):
            mine["_oauth_scope"] = str(tok["scope"])
        if signed_in:
            mine["_oauth_signed_in"] = str(time.time())
        data[account_id] = mine
        accounts._write(data)


# Returns: What ``account_id``'s sign-in may do, as its service said when it last gave a token
#   (the person may leave some of it out on the service's own page): its scopes, or those asked
#   for when it said none; () when it is not signed in.
def granted(account_id: str) -> tuple[str, ...]:
    from harness.entries import accounts

    a = accounts.ACCOUNTS.get(account_id)
    saved = accounts._read().get(account_id, {})
    if a is None or a.oauth is None or not saved.get(a.oauth.token_env):
        return ()
    return tuple((saved.get("_oauth_scope") or a.oauth.scope).split())


# Holds ``account_id``'s refresh for the caller, in every process of Haskap: a service that gives a new
# refresh token each time ends the sign-in when an old one is used twice.
@contextlib.contextmanager
def _refreshing(account_id: str):
    from harness.entries import accounts

    path = accounts.store_path().with_suffix(f".{account_id}.lock")
    accounts.guard_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        file_lock.fchmod(fh.fileno(), 0o600)
        file_lock.flock(fh.fileno(), file_lock.LOCK_EX)
        try:
            yield
        finally:
            file_lock.flock(fh.fileno(), file_lock.LOCK_UN)


# Refreshes ``account_id``'s access token when little of it is left (its refresh token).
# Returns: Whether it holds a usable access token now. Never raises: a failed refresh leaves the
#   account to sign in again.
def fresh(account_id: str) -> bool:
    from harness.entries import accounts

    a = accounts.ACCOUNTS.get(account_id)
    if a is None or a.oauth is None:
        return False
    saved = accounts._read().get(account_id, {})
    if not saved.get(a.oauth.token_env):
        return False
    if _left(saved) > REFRESH_MARGIN_S:
        return True
    try:
        with _refreshing(account_id):
            return _refresh(account_id, a)
    except OSError:
        return False


# Returns: How long the access token of ``saved`` still lasts, in seconds.
def _left(saved: dict) -> float:
    try:
        return float(saved.get("_oauth_expires") or 0) - time.time()
    except ValueError:
        return 0


# Does what fresh() says for account ``a``, held by its caller.
def _refresh(account_id: str, a) -> bool:
    from harness.entries import accounts

    saved = accounts._read().get(account_id, {})
    if not saved.get(a.oauth.token_env):
        return False
    left = _left(saved)
    if left > REFRESH_MARGIN_S:
        return True
    if not saved.get("_oauth_refresh") or not saved.get("_oauth_token_endpoint"):
        return left > 0
    client = {"client_id": saved.get("_oauth_client_id", ""),
              "client_secret": saved.get("_oauth_client_secret", ""),
              "token_endpoint": saved["_oauth_token_endpoint"],
              "resource": saved.get("_oauth_resource", a.oauth.resource)}
    try:
        tok = _post(client["token_endpoint"], {
            "grant_type": "refresh_token", "refresh_token": saved["_oauth_refresh"],
            "client_id": client["client_id"],
            **({"resource": client["resource"]} if client["resource"] else {}),
            **({"client_secret": client["client_secret"]} if client["client_secret"] else {})})
        if not tok.get("refresh_token"):
            tok = {**tok, "refresh_token": saved["_oauth_refresh"]}
        _keep(account_id, tok, client)
    except (OAuthError, OSError, ValueError):
        return False
    return True
