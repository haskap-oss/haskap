# harness/ui/entry_accounts_routes.py
# Purpose: The API of the accounts catalog entries use themselves (harness.entries.accounts), for
#   an entry's Setup and its Connect pop-up: each account with whether it is connected (never a
#   value: a masked tail for a secret), the person's paste to connect one, and Disconnect.
# Used by: harness.ui.agents_routes (hands these paths here, after the owner's session and the
#   same-site rule were checked); harness/ui/page/entry_setup.js and page/catalog.js (the
#   Connect pop-up, Sign in and Sign out); tests/entries/test_entry_accounts.py,
#   tests/entries/test_vendor_signin_session.py.
#
# GET  /api/entry-accounts[?entry=<id>]   {"accounts": accounts.status()}: every account, or
#                                          only those entry <id> declares
# POST /api/entry-accounts/<id> {values: {env: value}}   saves what is given; answers its status
# POST /api/entry-accounts/<id>/disconnect               removes it; answers its status
#
# A skill pack's own account with its vendor (harness.entries.vendor_signins: Unity, Steam,
# Burp Suite, Impeccable), signed in by the vendor's own command in a sandbox of its own
# (harness.entries.vendor_signin_session):
# GET  /api/entry-signin/<entry id>                 where its sign-in stands (its view)
# POST /api/entry-signin/<entry id> {answer?}       starts its sign-in (its answer to the question
#                                                   it asks first, when it asks one)
# POST /api/entry-signin/<entry id>/signout         starts its sign-out
# POST /api/entry-signin/<entry id>/answer {text}   the person's answer to its next question
#                                                   (written to it, never kept)
# POST /api/entry-signin/<entry id>/cancel          stops it

from __future__ import annotations

import re

_ONE = re.compile(r"^/api/entry-accounts/([a-z0-9][a-z0-9-]{0,40})(/disconnect)?$")
_SIGNIN = re.compile(r"^/api/entry-signin/([a-z0-9][a-z0-9-]{1,62})(?:/(signout|answer|cancel))?$")


# Returns: Listed entry ``entry_id`` when it has an account of its own with its vendor, else
#   None (answered 404).
def _signin_entry(handler, entry_id: str):
    from harness.entries import registry

    e = registry.get(entry_id)
    if e is None or e.manifest.pack is None or e.manifest.pack.account is None:
        handler._json(404, {"error": "It has no account of its own to sign in to."})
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
            handler._json(200, sessions.start(e, "signout" if m.group(2) else "signin",
                                              str(body.get("answer") or "")))
    except ValueError as exc:
        handler._json(409, {"error": str(exc)})
    return True


def _one(account_id: str) -> dict:
    from harness.entries import accounts

    return next(a for a in accounts.status([account_id]))


# Answers the GETs this module owns. Returns: True when it answered.
def get(handler, path: str, query: dict) -> bool:
    if signin(handler, path, None):
        return True
    if path != "/api/entry-accounts":
        return False
    from harness.entries import accounts, registry

    entry = (query.get("entry") or [""])[0]
    if entry:
        e = registry.get(entry)
        if e is None:
            handler._json(404, {"error": "no such entry"})
            return True
        handler._json(200, {"accounts": accounts.status(e.manifest.accounts)})
        return True
    handler._json(200, {"accounts": accounts.status()})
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
    except ValueError as exc:
        handler._json(400, {"error": str(exc)})
        return True
    handler._json(200, {"account": _one(account_id)})
    return True
