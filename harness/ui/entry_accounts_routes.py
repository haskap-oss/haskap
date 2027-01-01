# harness/ui/entry_accounts_routes.py
# Purpose: The API of the accounts catalog entries use themselves (harness.entries.accounts), for
#   an entry's Setup and its Connect pop-up: each account with whether it is connected (never a
#   value: a masked tail for a secret), the person's paste to connect one, and Disconnect.
# Used by: harness.ui.agents_routes (hands these paths here, after the owner's session and the
#   same-site rule were checked); harness/ui/page/entry_setup.js and page/catalog.js (the
#   Connect pop-up, Sign in and Sign out, a database account's Server certificate);
#   tests/entries/test_entry_accounts.py, tests/entries/test_vendor_signin_session.py,
#   tests/ui/test_entry_certificate_ui.py.
#
# GET  /api/entry-accounts[?entry=<id>]   {"accounts": accounts.status()}: every account, or
#                                          only those entry <id> declares
# POST /api/entry-accounts/<id> {values: {env: value}}   saves what is given; answers its status
# POST /api/entry-accounts/<id>/disconnect               removes it; answers its status
# POST /api/entry-accounts/<id>/certificate              a database server's certificate as
#                                                         it shows it now, at the host:port its
#                                                         settings name (harness.entries.key_wire
#                                                         server_certificate): {where, sha256
#                                                         (AB:CD:...), checked, subject, issuer,
#                                                         not_after}; nothing is trusted yet
# POST /api/entry-accounts/<id>/trust {where, sha256}    trusts that certificate for the server
#                                                         at ``where`` (it must still be the one
#                                                         its settings name); answers its status
# POST /api/entry-accounts/<id>/forget                   forgets the certificate trusted;
#                                                         answers its status
#   (Only the owner, from the page: these paths come here, as every other, only after the owner
#   session and the same-site rule were checked; a run never reaches them.)
# POST /api/entry-accounts/<id>/oauth                    starts its OAuth sign-in
#                                                         (harness.entries.mcp_oauth): {url}
#                                                         of the service's sign-in page; or
#                                                         {error}, with {account} when it now
#                                                         asks for more fields
# GET  /api/entry-accounts/oauth/callback?code&state     where the service sends the person
#                                                         back: finishes the sign-in, answers a
#                                                         short page to close
#
# A skill pack’s own account with its vendor (harness.entries.vendor_signins: Impeccable),
# signed in by the vendor’s own command in a sandbox of its own# (harness.entries.vendor_signin_session):
# GET  /api/entry-signin/<entry id>                 where its sign-in stands (its view)
# POST /api/entry-signin/<entry id>                 starts its sign-in
# POST /api/entry-signin/<entry id>/signout         starts its sign-out
# POST /api/entry-signin/<entry id>/answer {text}   the person's answer to its next question
#                                                   (written to it, never kept)
# POST /api/entry-signin/<entry id>/cancel          stops it

from __future__ import annotations

import re
import struct

from harness.ui.words import catalog_text, tr

# (A custom entry's own account is custom-<its folder>.<its name>.)
_ONE = re.compile(r"^/api/entry-accounts/([a-z0-9][a-z0-9-]{0,40}|custom-[a-z0-9.-]{3,110})"
                  r"(/disconnect|/oauth|/certificate|/trust|/forget)?$")
CALLBACK = "/api/entry-accounts/oauth/callback"


# Returns: This page's own origin as the person's browser reaches it (the same-site rule has
#   checked an Origin sent with a write; else the Host the server accepted).
def _origin(handler) -> str:
    origin = (handler.headers.get("Origin") or "").rstrip("/")
    if origin.startswith(("http://", "https://")):
        return origin
    return "http://" + (handler.headers.get("Host") or "127.0.0.1")
_SIGNIN = re.compile(r"^/api/entry-signin/([a-z0-9][a-z0-9-]{1,62})(?:/(signout|answer|cancel))?$")


# Returns: Listed entry ``entry_id`` when it has an account of its own with its vendor, else
#   None (answered 404).
def _signin_entry(handler, entry_id: str):
    from harness.entries import registry

    e = registry.get(entry_id)
    if e is None or e.manifest.pack is None or e.manifest.pack.account is None:
        handler._json(404, {"error": tr("It has no account of its own to sign in to.")})
        return None
    return e


# Answers the sign-in paths (GET when ``body`` is None). Returns: True when it answered.
def signin(handler, path: str, body) -> bool:
    m = _SIGNIN.match(path)
    if not m:
        return False
    from harness.entries import vendor_signin_session as sessions

    e = _signin_entry(handler, m.group(1))
    if e is None:
        return True
    if body is None:
        if m.group(2):
            handler._json(405, {"error": "Use POST."})
        else:
            handler._json(200, sessions.view(e.id))
        return True
    body = body if isinstance(body, dict) else {}
    try:
        if m.group(2) == "answer":
            handler._json(200, sessions.send(e.id, str(body.get("text") or "")))
        elif m.group(2) == "cancel":
            handler._json(200, sessions.cancel(e.id))
        else:
            handler._json(200, sessions.start(e, "signout" if m.group(2) else "signin"))
    except ValueError as exc:
        handler._json(409, {"error": str(exc)})
    return True


def _one(account_id: str) -> dict:
    from harness.entries import accounts

    # (Its words in the person's language: harness.entries.accounts.shown.)
    return accounts.shown(list(accounts.status([account_id])))[0]


# Answers the GETs this module owns. Returns: True when it answered.
def get(handler, path: str, query: dict) -> bool:
    if signin(handler, path, None):
        return True
    if path == CALLBACK:
        _callback(handler, query)
        return True
    if path != "/api/entry-accounts":
        return False
    from harness.entries import accounts, named_servers, registry

    entry = (query.get("entry") or [""])[0]
    if entry:
        e = registry.get(entry)
        if e is None:
            handler._json(404, {"error": tr("There is no such entry in the catalog.")})
            return True
        handler._json(200, {"accounts": accounts.shown(accounts.status(
            (*e.manifest.accounts, *named_servers.of(e.id))))})
        return True
    handler._json(200, {"accounts": accounts.shown(accounts.status())})
    return True


# Answers the POSTs this module owns (body already parsed). Returns: True when it answered.
def post(handler, path: str, body: dict) -> bool:
    if signin(handler, path, body if body is not None else {}):
        return True
    m = _ONE.match(path)
    if not m:
        return False
    from harness.entries import accounts

    account_id = m.group(1)
    if account_id not in accounts.ACCOUNTS:
        handler._json(404, {"error": "no such account"})
        return True
    if m.group(2) == "/oauth":
        from harness.entries import mcp_oauth, named_servers

        try:
            url = mcp_oauth.start(account_id, _origin(handler) + CALLBACK)
        except (mcp_oauth.OAuthError, OSError) as exc:
            # (A tool server whose sign-in needs more of the person: its pop-up then asks for it.)
            more = named_servers.needs(account_id, getattr(exc, "needs", ""))
            handler._json(400, {"error": tr("Could not start the sign-in: {error}", error=exc),
                                **({"account": _one(account_id)} if more else {})})
            return True
        handler._json(200, {"url": url})
        return True
    if m.group(2) in ("/certificate", "/trust", "/forget"):
        _certificate(handler, account_id, m.group(2), body)
        return True
    if m.group(2):
        accounts.disconnect(account_id)
        handler._json(200, {"account": _one(account_id)})
        return True
    values = body.get("values") if isinstance(body, dict) else None
    if not isinstance(values, dict) or not all(isinstance(v, str) for v in values.values()):
        handler._json(400, {"error": "values must be {variable: text}"})
        return True
    try:
        accounts.save(account_id, values)
    except accounts.NotAnAmount as exc:
        handler._json(400, {"error": tr("{field}: enter a number, like 10 or 2.50, or leave it empty.",
                                        field=catalog_text(exc.label))})
        return True
    except ValueError as exc:
        handler._json(400, {"error": str(exc)})
        return True
    handler._json(200, {"account": _one(account_id)})
    return True


# Answers a database account's server certificate paths (``what``: /certificate, /trust,
# /forget): looks it up, trusts it by its fingerprint, or forgets it.
def _certificate(handler, account_id: str, what: str, body) -> None:
    from harness.entries import accounts, key_wire
    from harness.entries.intercept import SERVICES, KeyGate

    if not accounts.pinnable(account_id):
        handler._json(404, {"error": tr("This account has no server certificate to trust.")})
        return
    if what == "/forget":
        accounts.forget_certificate(account_id)
        handler._json(200, {"account": _one(account_id)})
        return
    where = accounts.pin_where(account_id)
    if not where:
        handler._json(409, {"error": tr("Enter its server's host first.")})
        return
    if what == "/trust":
        body = body if isinstance(body, dict) else {}
        try:
            accounts.pin_digits(str(body.get("sha256") or ""))
        except ValueError:
            handler._json(400, {"error": tr("That is not a SHA-256 fingerprint.")})
            return
        if str(body.get("where") or "") != where:
            handler._json(409, {"error": tr("Its server changed since its certificate was "
                                            "looked up: look it up again.")})
            return
        try:
            accounts.trust_certificate(account_id, where, str(body["sha256"]))
        except ValueError as exc:
            handler._json(409, {"error": str(exc)})
            return
        handler._json(200, {"account": _one(account_id)})
        return
    host, _, port = where.rpartition(":")
    protocol = next(w[1] for w in SERVICES[account_id].wire)
    try:
        got = key_wire.server_certificate(protocol, host, int(port),
                                          cafile=KeyGate.UPSTREAM_CAFILE)
    except key_wire.NoTLS:
        handler._json(409, {"error": tr("{where} does not take TLS: it has no certificate to "
                                        "trust.", where=where)})
        return
    except (OSError, ValueError, EOFError, struct.error) as exc:
        handler._json(502, {"error": tr("Could not reach {where}: {error}", where=where,
                                        error=exc)})
        return
    handler._json(200, {**got, "where": where, "sha256": accounts.pin_shown(got["sha256"])})


# Finishes an OAuth sign-in the service sent the person back from, and answers a short page.
def _callback(handler, query: dict) -> None:
    import html

    from harness.entries import accounts, mcp_oauth

    state = (query.get("state") or [""])[0]
    code = (query.get("code") or [""])[0]
    said = (query.get("error_description") or query.get("error") or [""])[0]
    try:
        if not code:
            raise mcp_oauth.OAuthError(said or tr("the service sent no sign-in code"))
        account_id = mcp_oauth.finish(state, code)
        words = tr("Signed in to {name}. You can close this tab.",
                   name=accounts.ACCOUNTS[account_id].name)
        status = 200
    except (mcp_oauth.OAuthError, OSError) as exc:
        words, status = tr("The sign-in did not finish: {error}", error=exc), 400
    page = ("<!doctype html><meta charset=utf-8><title>Haskap</title>"
            "<body style=\"font:16px system-ui;margin:3em\"><p>" + html.escape(words) + "</p>")
    handler._send(status, page.encode("utf-8"), "text/html; charset=utf-8",
                  policy="default-src 'none'; style-src 'unsafe-inline'")
