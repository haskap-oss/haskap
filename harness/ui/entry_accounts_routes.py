# harness/ui/entry_accounts_routes.py
# Purpose: The API of the accounts catalog entries use themselves (harness.entries.accounts), for
#   an entry's Setup and its Connect pop-up: each account with whether it is connected (never a
#   value: a masked tail for a secret), the person's paste to connect one, and Disconnect.
# Used by: harness.ui.agents_routes (hands these paths here, after the owner's session and the
#   same-site rule were checked); harness/ui/page/entry_accounts.js;
#   tests/entries/test_entry_accounts.py.
#
# GET  /api/entry-accounts[?entry=<id>]   {"accounts": accounts.status()}: every account, or
#                                          only those entry <id> declares
# POST /api/entry-accounts/<id> {values: {env: value}}   saves what is given; answers its status
# POST /api/entry-accounts/<id>/disconnect               removes it; answers its status

from __future__ import annotations

import re

_ONE = re.compile(r"^/api/entry-accounts/([a-z0-9][a-z0-9-]{0,40})(/disconnect)?$")


def _one(account_id: str) -> dict:
    from harness.entries import accounts

    return next(a for a in accounts.status([account_id]))


# Answers the GETs this module owns. Returns: True when it answered.
def get(handler, path: str, query: dict) -> bool:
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
