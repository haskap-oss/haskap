# harness/ui/model_picker.py
# Purpose: The composer's model picker: the models each connection's own client lists
#   (harness.providers.client_models), the one in use, and choosing one, which sets this
#   conversation's model and Haskap's model for new conversations (its agent profile's primary).
# Used by: harness.ui.agents_routes (get, post: after the owner's session and the same-site rule
#   were checked); harness/ui/page/composer_models.js; tests/ui/test_model_picker.py.
#
# GET  /api/composer/models?route=<route>&conversation=<id>&refresh=1&cached=1 (cached: the last
#        list only, no client asked; for the picker's label)
#        {"current": {route, model, effort}, "routes": [{route, route_name, kind}],
#         "listing": client_models.listing of ``route`` (the current one when not given), each row
#         with "available" and "reason" (availability.of for Haskap), "route"}
# POST /api/composer/model {route, model, effort, conversation}
#        200 {"ok", "current"}: Haskap's primary is that model (its backups kept as saved), and
#        conversation ``conversation`` (when given) moves to it; 400 {"error"} when the model is
#        not one the connection lists or Haskap cannot use it; 409 while that conversation's turn
#        runs.
#
# The picker picks the model, nothing else: no agent profiles, backups or chains are shown.
# The one source of truth for new conversations stays the profile ("spec"); a conversation keeps
# its own model in its record.

from __future__ import annotations

import contextlib

from harness import providers

PROFILE = "spec"


# Returns: The connections Haskap can run on now, plans first: [{route, route_name, kind}].
def _routes(rts) -> list[dict]:
    from harness.haskap_agents import hosting
    from harness.providers import availability

    plans = list(providers.sessions().values())
    out = []
    for rid in plans + [r for r in rts if r not in plans]:
        r = rts.get(rid)
        if r is None or rid == "local" or not availability.connection_status(r).get("available"):
            continue
        if rid not in plans and hosting.refusal(f"{rid}/x"):
            continue
        out.append({"route": rid, "route_name": r.adapter.name,
                    "kind": "plan" if rid in plans else "api"})
    return out


# Returns: The model in use: the conversation's own, else Haskap's primary ({} without one).
def _current(cid: str) -> dict:
    if cid:
        from harness.haskap_agents import hosting, planner

        with contextlib.suppress(Exception):
            v = planner.get(cid)
            route, model = hosting.split(str(v.get("connection") or ""))
            a = providers.adapter(route)
            ref = model if "/" in model or a is None else f"{a.serves}/{model}"
            return {"route": route, "model": ref, "effort": str(v.get("effort") or "")}
    from harness.runtime import agent_profiles as ap

    cfg = ap.get(PROFILE)
    return {"route": cfg.primary["route"], "model": cfg.primary["model"], "effort": ""} if cfg else {}


# Returns: GET /api/composer/models's answer.
def models(route: str = "", cid: str = "", refresh: bool = False, cached: bool = False) -> dict:
    from harness.providers import accounts, availability, client_models
    from harness.runtime import agent_profiles as ap

    rts = accounts.routes()
    routes = _routes(rts)
    current = _current(cid)
    rid = route or current.get("route") or (routes[0]["route"] if routes else "")
    listing = (None if not rid else client_models.last(rid) if cached
               else client_models.listing(rid, refresh=refresh, rts=rts))
    if listing is not None:
        # The account's plan exactly as its provider or client names it ("" when not reported).
        with contextlib.suppress(Exception):
            t = accounts.plan_tier(rid)
            listing["plan"] = str(t.get("name") or t.get("provider_name") or "") \
                if t.get("source") == "provider" else ""
        needs = ap.BY_ID[PROFILE].needs
        for row in listing["models"]:
            a = availability.of({"route": rid, "model": row["model"]}, needs, profile=PROFILE,
                                rts=rts)
            row.update(route=rid, available=a["available"], reason=a["reason"])
    return {"current": current, "routes": routes, "listing": listing}


# Returns: (status, POST /api/composer/model's answer).
def choose(body: dict) -> tuple[int, dict]:
    from harness.haskap_agents import planner
    from harness.providers import accounts, availability, client_models
    from harness.runtime import agent_profiles as ap

    rid, model = str(body.get("route") or ""), str(body.get("model") or "")
    effort, cid = str(body.get("effort") or ""), str(body.get("conversation") or "")
    if not rid or not model:
        return 400, {"error": "Choose a model."}
    rts = accounts.routes()
    rows = [r for r in client_models.last(rid)["models"] if r["model"] == model]
    if not rows:
        return 400, {"error": f"{providers.adapter(rid).name if providers.adapter(rid) else rid} "
                              "does not list this model."}
    if effort and effort not in (rows[0].get("efforts") or []):
        return 400, {"error": "That model does not take this effort level."}
    a = availability.of({"route": rid, "model": model}, ap.BY_ID[PROFILE].needs,
                        profile=PROFILE, rts=rts)
    if not a["available"]:
        return 400, {"error": a["reason"] or "Haskap cannot use this model now."}
    cfg = ap.get(PROFILE)
    backups = [b for b in (cfg.backups if cfg else []) if (b["route"], b["model"]) != (rid, model)]
    try:
        ap.save(PROFILE, {"route": rid, "model": model}, backups, rts=rts)
    except ap.SelectionRefused as exc:
        # A backup that cannot be kept is left out rather than refusing the choice.
        try:
            ap.save(PROFILE, {"route": rid, "model": model}, [], rts=rts)
        except ap.SelectionRefused:
            return 400, {"error": str(exc)}
    if cid:
        bare = providers.split(model)[1] or model
        try:
            planner.set_model(cid, f"{rid}/{bare}", effort)
        except Exception as exc:  # noqa: BLE001 - said; the default above is already saved
            return 400, {"error": str(exc)}
    return 200, {"ok": True, "current": _current(cid) if cid else
                 {"route": rid, "model": model, "effort": effort}}


# Answers GET /api/composer/models. Returns: True when it answered.
def get(handler, path: str, query: dict) -> bool:
    if path != "/api/composer/models":
        return False
    q = lambda k: str((query.get(k) or [""])[0])  # one query value
    handler._json(200, models(q("route"), q("conversation"), refresh=q("refresh") == "1",
                              cached=q("cached") == "1"))
    return True


# Answers POST /api/composer/model. Returns: True when it answered.
def post(handler, path: str, body: dict) -> bool:
    if path != "/api/composer/model":
        return False
    cid = str(body.get("conversation") or "")
    if cid:
        from harness.ui import agents_routes

        if not agents_routes._ID.match(cid):
            handler._json(404, {"error": "no such conversation"})
            return True
        busy = agents_routes._busy(cid)
        if busy is not None:
            handler._json(*busy)
            return True
    status, out = choose(body)
    # The picker shows the reasons this module gives (plain words); anything else it says plainly.
    handler._json(status, out if status == 200 else {**out, "kind": "picker"})
    return True
