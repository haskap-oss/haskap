# harness/entries/named_servers.py
# Purpose: The remote tool servers (MCP) a task of the person's named that take their sign-in: each an
#   account of the entry whose task named it, signed in to in the person's own browser
#   (harness.entries.mcp_oauth) from that entry's Setup or from the page of the run that needs it.
#   * What a server asks for is looked up here, on the person's computer, by one request without a key
#     (look), only for an address the person wrote in a task, and kept beside the accounts.
#   * No run is given the tokens (Account.outside): the entry's sender uses them on this computer
#     (adapters/_shared/signed_in_mcp.py).
#   * Where the server says too little for the sign-in to start (it registers no client, or names no
#     sign-in page), its pop-up then asks the person for what is missing (needs).
# Used by: harness.entries.accounts (ACCOUNTS, uses, status), harness.ui.entry_accounts_routes,
#   harness.ui.run_connect, adapters/_shared/signed_in_mcp.py, adapters/qwen_code_adapter/runner.py;
#   tests/entries/test_named_servers.py.

from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.parse
import urllib.request

# In the accounts' store, beside the accounts: {this + an entry's id: {address: what it asks}}.
_LIST = "mcp-servers."
# What a server asks for: a sign-in; one it can do without; and, after either, what of the person's
# own its sign-in needs (needs).
SIGN_IN, MAY = "sign-in", "may"
TIMEOUT_S = 10
# The fields of such an account: its token (never shown), then what a sign-in may need.
TOKEN = "MCP_SERVER_TOKEN"
CLIENT_ID, CLIENT_SECRET, SCOPES = "MCP_CLIENT_ID", "MCP_CLIENT_SECRET", "MCP_SCOPES"
PAGES = ("MCP_AUTHORIZATION_URL", "MCP_TOKEN_URL")
WHAT = "A tool server you named on an mcp: line. Signed in, your runs use its tools as you, and Haskap asks " \
       "you before one changes anything."
_LABELS = {CLIENT_ID: "Client ID of your own OAuth app there",
           CLIENT_SECRET: "Client secret of your own OAuth app there",
           SCOPES: "Scopes to ask for, with spaces between",
           PAGES[0]: "Address of its sign-in page", PAGES[1]: "Address of its token service"}
# Every text of these a person reads (harness.entries.accounts.person_texts).
TEXTS = (WHAT, *_LABELS.values())


# Returns: The account's id for the server at ``url`` as entry ``entry_id`` uses it.
def account_id(entry_id: str, url: str) -> str:
    return "mcp-" + hashlib.sha256(f"{entry_id}\0{url}".encode()).hexdigest()[:16]


# Returns: {entry id: the ids of its servers' accounts}.
def every() -> dict[str, list[str]]:
    from harness.entries import accounts

    return {k[len(_LIST):]: [account_id(k[len(_LIST):], url) for url in sorted(servers)]
            for k, servers in accounts._read().items() if k.startswith(_LIST)}


# Returns: The ids of the accounts of the servers entry ``entry_id``'s tasks named.
def of(entry_id: str) -> list[str]:
    return every().get(entry_id, []) if entry_id else []


# Returns: How the person is told of the server at ``url``: its address without https://.
def name(url: str) -> str:
    return url.removeprefix("https://").rstrip("/")


# Returns: (the entry, the address, what it asks) of account ``key``, None for none.
def _found(key: str) -> tuple[str, str, str] | None:
    from harness.entries import accounts

    for k, servers in accounts._read().items():
        if k.startswith(_LIST):
            for url, asks in servers.items():
                if account_id(k[len(_LIST):], url) == key:
                    return k[len(_LIST):], url, asks
    return None


# Returns: The account ``key`` is (harness.entries.accounts.Account), None for none.
def account(key: str):
    from harness.entries import accounts
    from harness.entries.mcp_oauth import OAuth

    found = _found(key)
    if found is None:
        return None
    _entry, url, asks = found
    needs = asks.split(",")[1:]
    extra = [*([CLIENT_ID, CLIENT_SECRET, SCOPES] if "client" in needs or "pages" in needs else []),
             *(PAGES if "pages" in needs else [])]
    return accounts.Account(
        key, name(url), WHAT,
        (accounts.Field(TOKEN, "Token"),
         *(accounts.Field(env, _LABELS[env], secret=env == CLIENT_SECRET, required=False)
           for env in extra)),
        oauth=OAuth(token_env=TOKEN, resource=url, client_id_env=CLIENT_ID,
                    client_secret_env=CLIENT_SECRET, client_optional=True, scope_env=SCOPES,
                    pages=PAGES),
        outside=True)


# Keeps what the server at ``url`` asks (``asks``) for entry ``entry_id``.
def note(entry_id: str, url: str, asks: str) -> None:
    from harness.entries import accounts

    with accounts._locked():
        data = accounts._read()
        data[_LIST + entry_id] = {**data.get(_LIST + entry_id, {}), url: asks}
        accounts._write(data)


# Has account ``key`` ask the person for ``what`` its sign-in needs too ("client", "pages").
# Returns: Whether it asks for more than before.
def needs(key: str, what: str) -> bool:
    found = _found(key) if key.startswith("mcp-") and what else None
    if found is None or what in found[2].split(",")[1:]:
        return False
    note(found[0], found[1], f"{found[2]},{what}")
    return True


# Returns: Whether the person is signed in to the server at ``url`` for entry ``entry_id``.
def signed_in(entry_id: str, url: str) -> bool:
    from harness.entries import accounts

    key = account_id(entry_id, url)
    return key in accounts.ACCOUNTS and accounts.connected(key)


# Returns: What the server at ``url`` was last found to ask entry ``entry_id`` (SIGN_IN, MAY), "" for
#   nothing.
def asks(entry_id: str, url: str) -> str:
    from harness.entries import accounts

    return accounts._read().get(_LIST + entry_id, {}).get(url, "").partition(",")[0]


# Asks the server at ``url``, which a task of the person's named, whether it needs their sign-in, and keeps
#   the answer for entry ``entry_id``.
# Returns: SIGN_IN, MAY, or "" for a server that takes none or did not answer.
def look(entry_id: str, url: str) -> str:
    got = _look(url)
    if got and asks(entry_id, url) != got:
        note(entry_id, url, got)
    return got


# Looks whether the servers at ``urls``, which a task of the person's for ``entry`` names, need their
#   sign-in.
# Errors: EntryRefused naming those they are not signed in to: the run's page then has Connect for each
#   (harness.ui.run_connect, which finds them by these names).
def require(entry, urls) -> None:
    from harness.entries.refusals import EntryRefused

    wants = [name(u) for u in dict.fromkeys(urls)
             if not signed_in(entry.id, u) and look(entry.id, u) == SIGN_IN]
    if wants:
        raise EntryRefused("Sign in to {servers} first, in your browser: press Connect here or in the Setup of "
                           "{name}, then start this again", servers=", ".join(wants),
                           name=entry.manifest.name)


# Returns: What look() says of ``url``, asked now.
def _look(url: str) -> str:
    from harness.entries import mcp_oauth
    from harness.runtime.egress_guard import urlopen

    hello = json.dumps({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "Haskap", "version": "1"}}}).encode()
    # (A server that only streams answers a GET.)
    for body in (hello, None):
        req = urllib.request.Request(url, data=body, method="POST" if body else "GET", headers={
            **mcp_oauth.AGENT, "Accept": "application/json, text/event-stream" if body
            else "text/event-stream", **({"Content-Type": "application/json"} if body else {})})
        try:
            with urlopen(req, timeout=TIMEOUT_S):
                break
        except urllib.error.HTTPError as exc:
            if exc.code == 401 or (exc.code == 403 and exc.headers.get("WWW-Authenticate")):
                return SIGN_IN
        except (OSError, ValueError):
            return ""
    at = urllib.parse.urlsplit(url)
    for path in dict.fromkeys((at.path.rstrip("/"), "")):
        try:
            if mcp_oauth._get_json(f"{at.scheme}://{at.netloc}/.well-known/oauth-protected-resource{path}"
                                   ).get("authorization_servers"):
                return MAY
        except (OSError, ValueError, AttributeError):
            continue
    return ""
