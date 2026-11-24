# harness/ui/paid_search_view.py
# Purpose: Settings, Models, Paid web search: whether it is on, each connected key that can search
#   with its vendor's price, which one is used, and the plan a search is included with instead.
# Used by: harness.ui.server (GET and POST /api/paid-search, drawn by page/paid_search.js).
#
# Reads local records only; saving sends nothing to any provider (harness.runtime.search_settings).

from __future__ import annotations


# Returns: {"on", "chosen" ("" for Automatic), "keys" ([{"id", "name", "words", "available", "why"}]:
#   the connected keys Haskap can search with), "unusable" ([{"name", "why", ...}]: connected keys it
#   cannot, with the page that says so ("source", "named") and the day it was read ("read")),
#   "cap" (the spending cap for keys in dollars a day, None for none), "using" (the key's id a search would be billed to were no plan there; ""), "automatic"
#   (the key Automatic takes now; ""), "plan" (the connected plans that can search: "Claude plan";
#   ""), "as_of" ("24 Nov 2026"), "estimate" (what one search on the key in use is held at until
#   its cost is known: "$0.51"; ""), "supported" (the API keys that can search, to connect),
#   "notice" (a saved value that could not be used; "")}.
def view(rts=None) -> dict:
    from harness.entries import search_service
    from harness.providers import accounts
    from harness.providers.search import key_search, routes
    from harness.runtime import key_spend_cap, search_settings
    from harness.ui import catalog_needs

    rts = accounts.routes() if rts is None else rts
    w = search_service.ways(rts)
    keys = [k for k in w["keys"] if k["id"] in routes.PAID_ROUTES]
    plans = [p["name"] for p in w["plans"] if p["available"]]
    auto = next((k["id"] for k in keys if k["available"]), "")
    chosen = w["chosen"]
    using = chosen if any(k["id"] == chosen and k["available"] for k in keys) else \
        "" if chosen else auto
    estimate = ""
    if using:
        rec = rts.get(using)
        model = key_search.model_for(using, getattr(rec, "offered", None)) \
            if using in key_search.MODEL_PATHS else ""
        usd = key_search.estimate_usd(using, model)
        estimate = key_search.money(usd) if usd is not None else ""
    s = search_settings.saved()
    return {"on": w["on"], "chosen": chosen, "keys": keys,
            "unusable": [{"name": k["name"], **_why(k["id"])} for k in w["keys"]
                         if k["id"] not in routes.PAID_ROUTES],
            "cap": key_spend_cap.current()["usd_per_day"],
            "using": using, "automatic": auto,
            "plan": f"{catalog_needs._or(plans)} plan" if plans else "",
            "as_of": key_search.day_words(str(key_search.table().get("pinned") or "")),
            "estimate": estimate, "supported": w["supported"],
            "notice": " ".join(p for p in s.problems if "paid" in p.lower())}


# Returns: Why key ``conn`` cannot be searched with: {"why", "source", "named", "read"}.
def _why(conn: str) -> dict:
    from harness.providers.search import key_search

    row = (key_search.table().get("unusable") or {}).get(conn) or {}
    return {"why": str(row.get("why") or ""), "source": str(row.get("source") or ""),
            "named": str(row.get("named") or ""),
            "read": key_search.day_words(str(row.get("read") or ""))}


# Saves {"on"? (bool), "connection"? ("" Automatic, or a key), "confirm"? (true: the person was told
#   it bills the key)}. Returns: (200, {"ok", "paid_search": view()}) or (422, {"ok": False, "error"}).
def save(body) -> tuple[int, dict]:
    from harness.runtime import search_settings

    body = body if isinstance(body, dict) else {}
    out = search_settings.save_paid(on=body.get("on"), connection=body.get("connection"),
                                    confirm=body.get("confirm") is True)
    if not out["ok"]:
        return 422, out
    return 200, {"ok": True, "paid_search": view()}
