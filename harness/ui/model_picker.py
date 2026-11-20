# harness/ui/model_picker.py
# Purpose: The composer's model picker: the models each connection's own client lists
#   (harness.providers.client_models), every connection at once, each under its plan's own name
#   (harness.providers.plan_names), the one in use, the ones chosen last, and choosing one, which
#   sets this conversation's model and Haskap's model for new conversations (its agent
#   profile's primary).
# Used by: harness.ui.agents_routes (get, post: after the owner's session and the same-site rule
#   were checked); harness/ui/page/composer_models.js; tests/ui/test_model_picker.py.
#
# GET  /api/composer/models?conversation=<id>&refresh=1&route=<route>&cached=1 (cached: the last
#        lists only, no client asked; for the picker's label; refresh with route: that one only)
#        {"current": {route, model, effort, name, plan, plan_short}, "plans": [one section per
#         connection Haskap can run on, plans first: {route, kind, name ("Claude Max 20x"),
#         short ("Max"), tier, provider, listing: client_models.listing with each model once
#         (rows_of), each row with "available", "reason", "kind", "tag" and "route"; and,
#         where no plan is named and the card offers the choice, plan_choice: {label
#         ("Which ChatGPT plan?"), href (the card)}}],
#         "recent": [{route, model}], "several"}
#      With profile=<agent profile id> (View agent's Change, page/myagents.js), the same lists
#        judged for that agent's needs, and "current" its saved primary (never a conversation's).
# POST /api/composer/model {route, model, effort, conversation}
#        200 {"ok", "current"}: Haskap's primary is that model (its backups kept as saved), and
#        conversation ``conversation`` (when given) moves to it; 400 {"error"} when the model is
#        not one the connection lists or Haskap cannot use it; 409 while that conversation's turn
#        runs.
#
# The picker picks the model, nothing else: no agent profiles, backups or chains are shown.
# The one source of truth for new conversations stays the profile ("spec"); a conversation keeps
# its own model in its record.
#
# The model in use is named as its client names it (``name``: "Opus 5.5", the picker's own row
# name), never by its id: from the client's last list, else the name kept when it was chosen
# (client_models.keep_name: the UI writes no file itself), else models.yaml's name, else "".

from __future__ import annotations

import contextlib

from harness import providers

PROFILE = "spec"
# How many models chosen last the picker shows under Recent.
RECENT = 3


# A blocked model's tag in the list, by availability's kind; its full reason is in the row's
# title and the picker's Help.
TAGS = {"credit_billed": "Needs usage credits", "not_in_plan": "Not in your plan",
        "tier_unknown": "Choose your plan", "limited": "At its limit",
        "not_offered": "Not offered to you", "capability": "Can’t use tools",
        "context_limited": "Window too small", "retired": "Retired",
        "runtime_version": "Needs a newer client", "restricted": "Not allowed here",
        "unsupported": "No longer supported", "unknown_model": "Not known to Haskap",
        "route_mismatch": "Not served here", "expired": "Sign in again",
        "not_connected": "Not connected", "not_installed": "Client not installed",
        "rejected": "Sign in again", "not_permitted": "Not allowed here",
        "other_method": "Signed in another way"}


# Returns: (name, line): a listed row as the picker shows it. Where the client's line leads with
#   the model it stands for ("Opus 5.5 · Best for ..." of the row "Opus", or of the client's
#   default row), that is the name and the rest the line; else the client's name and line.
def _display(row: dict) -> tuple[str, str]:
    name, d = str(row.get("name") or ""), str(row.get("description") or "")
    lead, sep, rest = d.partition(" · ")
    if sep and lead and (row.get("default") or lead.lower().startswith(name.lower())):
        return lead, rest
    return name, d


# Returns: A listing's rows as the picker shows them, each model once: the client's default row
#   ("Default (recommended)") folded into the row of the model it resolves to, which is marked
#   ``default``; a default with no such row stays, named for its model. Each row keeps the
#   client's own name as ``client_name``; the default first, then the client's order.
def rows_of(models: list[dict]) -> list[dict]:
    rows = []
    for r in models or []:
        name, line = _display(r)
        rows.append({**r, "client_name": r.get("name") or "", "name": name, "description": line})
    drop = set()
    for i, d in enumerate(rows):
        if not d.get("default"):
            continue
        for j, r in enumerate(rows):
            if j != i and j not in drop and r.get("model") == d.get("model") and not r.get("default"):
                r["default"] = True
                drop.add(i)
                break
    out = [r for i, r in enumerate(rows) if i not in drop]
    out.sort(key=lambda r: not r.get("default"))
    return out


# Returns: A listed row's short name as the picker shows it ("Opus 5.5").
def _short(row: dict) -> str:
    return _display(row)[0]


# Returns: What ``model`` on ``route`` is called (module comment), never its id; "" unknown.
def _name(route: str, model: str) -> str:
    from harness.providers import client_models

    if not route or not model:
        return ""
    with contextlib.suppress(Exception):
        for row in rows_of(client_models.last(route).get("models") or []):
            if row.get("model") == model and row.get("name"):
                return row["name"]
    kept = client_models.kept_name(route, model)
    if kept:
        return kept
    with contextlib.suppress(Exception):
        from harness.catalog.enforcement import model_info

        named = str(model_info(model).get("name") or "")
        if named and named not in (model, providers.split(model)[1]):
            return named
    return ""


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


# Returns: The model in use: the conversation's own, else agent ``profile``'s primary (Haskap's
#   by default; {} without one).
def _current(cid: str, profile: str = PROFILE) -> dict:
    if cid:
        from harness.haskap_agents import hosting, planner

        with contextlib.suppress(Exception):
            v = planner.get(cid)
            route, model = hosting.split(str(v.get("connection") or ""))
            a = providers.adapter(route)
            ref = model if "/" in model or a is None else f"{a.serves}/{model}"
            return {"route": route, "model": ref, "effort": str(v.get("effort") or ""),
                    "name": _name(route, ref)}
    from harness.runtime import agent_profiles as ap

    cfg = ap.get(profile)
    if not cfg:
        return {}
    route, model = cfg.primary["route"], cfg.primary["model"]
    return {"route": route, "model": model, "effort": "", "name": _name(route, model)}


# Returns: route_id's section of the picker: its plan's name (plan_names.plan), its kind, and
#   its listing (client_models.listing, or ``last`` when ``cached``) with the rows as the picker
#   shows them (rows_of), each with "available", "reason", "kind" and "tag" (TAGS) and "route",
#   judged for agent ``profile``'s needs.
def _section(rid: str, kind: str, rts, *, cached: bool, refresh: bool,
             profile: str = PROFILE) -> dict:
    from harness.providers import availability, client_models, plan_names
    from harness.runtime import agent_profiles as ap

    listing = (client_models.last(rid) if cached
               else client_models.listing(rid, refresh=refresh, rts=rts))
    needs = ap.BY_ID[profile].needs
    rows = []
    for row in rows_of(listing.get("models") or []):
        a = availability.of({"route": rid, "model": row["model"]}, needs, profile=profile,
                            rts=rts)
        rows.append({**row, "route": rid, "available": a["available"], "reason": a["reason"],
                     "kind": a["kind"], "tag": "" if a["available"] else
                     TAGS.get(a["kind"], "Unavailable")})
    p = plan_names.plan(rid)
    out = {"route": rid, "kind": kind, "name": p["name"], "short": p["short"],
           "tier": p["tier"], "provider": p["provider"], "listing": {**listing, "models": rows}}
    choice = _plan_choice(rid, p)
    if choice:
        out["plan_choice"] = choice
    return out


# Returns: {"label": "Which ChatGPT plan?", "href": the card's address} when route_id's plan is
#   not named (no tier reported or chosen) and its card offers the choice
#   (connections.plan_choice_offered); else None. Nothing is read from the provider.
def _plan_choice(rid: str, p: dict) -> dict | None:
    from harness.providers import connections, plan_names, quota

    if (p.get("tier") or rid not in plan_names.PROVIDER or not quota.tier_choices(rid)
            or not connections.plan_choice_offered(rid)):
        return None
    return {"label": f"Which {p['provider']} plan?", "href": f"#settings/models/{rid}"}


# Returns: GET /api/composer/models's answer: every connection Haskap can run on, plans first,
#   each its own section (``_section``), read from the clients at once (``cached``: the last
#   lists only, no client asked; ``refresh``: asked again, only ``route`` when given), and the
#   models chosen last that are still listed, the one in use left out (``recent``, newest first,
#   at most RECENT). With ``profile`` (an agent's id): its lists, judged for that agent, and its
#   primary as the model in use.
#   {"current": {route, model, effort, name, plan, plan_short}, "plans": [section], "recent":
#   [{route, model}], "several": more than one section}.
def models(route: str = "", cid: str = "", refresh: bool = False, cached: bool = False,
           profile: str = "") -> dict:
    from concurrent.futures import ThreadPoolExecutor

    from harness.providers import accounts, client_models

    rts = accounts.routes()
    want = [(r["route"], r["kind"]) for r in _routes(rts)]
    profile = profile or PROFILE
    current = _current("" if profile != PROFILE else cid, profile)
    cur = current.get("route") or ""
    if cur and cur not in [w[0] for w in want] and client_models.last(cur).get("models"):
        # The model in use is on a connection Haskap cannot run on now: its last list is shown,
        # its rows saying why they cannot be chosen.
        want.append((cur, "plan" if cur in providers.sessions().values() else "api"))

    def one(w):
        try:
            return _section(w[0], w[1], rts, cached=cached,
                            refresh=refresh and (not route or route == w[0]), profile=profile)
        except Exception:  # noqa: BLE001 - one connection that cannot be shown leaves the others
            return None

    with ThreadPoolExecutor(max_workers=max(1, min(8, len(want)))) as pool:
        plans = [p for p in pool.map(one, want) if p is not None]
    by = {p["route"]: p for p in plans}
    if cur in by:
        current = {**current, "plan": by[cur]["name"], "plan_short": by[cur]["short"]}
    listed = {(p["route"], r["model"]) for p in plans for r in p["listing"]["models"]}
    # (The model in use is ticked in its own section, not repeated under Recent.)
    here = (cur, current.get("model") or "")
    recent = [{"route": r, "model": m} for r, m in client_models.recent()
              if (r, m) in listed and (r, m) != here]
    # (A key whose provider has listed nothing yet has no section on the page.)
    shown = [p for p in plans if p["kind"] == "plan" or p["listing"]["models"]]
    return {"current": current, "plans": plans, "recent": recent[:RECENT],
            "several": len(shown) > 1}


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
    client_models.keep_name(rid, model, _short(rows[0]))
    if cid:
        bare = providers.split(model)[1] or model
        try:
            planner.set_model(cid, f"{rid}/{bare}", effort)
        except Exception as exc:  # noqa: BLE001 - said; the default above is already saved
            return 400, {"error": str(exc)}
    return 200, {"ok": True, "current": _current(cid) if cid else
                 {"route": rid, "model": model, "effort": effort, "name": _name(rid, model)}}


# Answers GET /api/composer/models. Returns: True when it answered.
def get(handler, path: str, query: dict) -> bool:
    if path != "/api/composer/models":
        return False
    q = lambda k: str((query.get(k) or [""])[0])  # one query value
    from harness.runtime import agent_profiles as ap

    if q("profile") and q("profile") not in ap.BY_ID:
        handler._json(404, {"error": "no such agent"})
        return True
    handler._json(200, models(q("route"), q("conversation"), refresh=q("refresh") == "1",
                              cached=q("cached") == "1", profile=q("profile")))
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
