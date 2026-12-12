# harness/ui/run_keys_routes.py
# Purpose: The API of the person's keys for runs (harness.runtime.run_keys), for the Keys for runs
#   card in Settings, Machines and keys: every key (never a value: its name, the service's
#   addresses, what it is for, whether one is a model provider's, and a masked tail), saving one
#   and removing one.
# Used by: harness.ui.agents_routes (hands these paths here, after the owner's session and the
#   same-site rule were checked; a run never reaches them); harness/ui/page/run_keys.js;
#   tests/runtime/test_run_keys.py.
#
# GET  /api/run-keys                              {"keys": listing}
# POST /api/run-keys {name, value, hosts, about}  saves it (an empty value keeps a saved key's
#                                                 own); answers {"keys"}
# POST /api/run-keys/remove {name}                removes it; answers {"keys"}
#   A key is entered from another computer only over HTTPS (as a provider key is).

from __future__ import annotations

from harness.ui.words import tr

PATH, REMOVE = "/api/run-keys", "/api/run-keys/remove"


# Answers the GET of every key. Returns: True when it answered.
def get(handler, path: str, query: dict) -> bool:
    if path != PATH:
        return False
    from harness.runtime import run_keys

    handler._json(200, {"keys": run_keys.listing()})
    return True


# Answers a save or a removal. Returns: True when it answered.
def post(handler, path: str, body: dict) -> bool:
    if path not in (PATH, REMOVE):
        return False
    from harness.runtime import run_keys

    body = body if isinstance(body, dict) else {}
    try:
        if path == REMOVE:
            if not run_keys.remove(str(body.get("name") or "")):
                handler._json(404, {"error": tr("There is no such key.")})
                return True
        else:
            why = handler._secret_transport() if hasattr(handler, "_secret_transport") else ""
            if why:
                handler._json(403, {"error": why})
                return True
            run_keys.save(str(body.get("name") or ""), str(body.get("value") or ""),
                          body.get("hosts") or [], str(body.get("about") or ""))
        handler._json(200, {"keys": run_keys.listing()})
    except ValueError as exc:
        handler._json(400, {"error": str(exc)})
    return True
