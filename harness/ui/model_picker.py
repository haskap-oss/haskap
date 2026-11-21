# harness/ui/model_picker.py
# Purpose: The composer's model picker: the models each connection's own client lists
#   (harness.providers.client_models), every connected connection at once (one at its usage
#   limit, signed out or turned off included, saying so), each under its plan's own name
#   (harness.providers.plan_names), the one in use, the models the person starred, and choosing
#   one, which sets this conversation's model and Haskap's model for new conversations (its
#   agent profile's primary).
# Used by: harness.ui.agents_routes (get, post: after the owner's session and the same-site rule
#   were checked); harness/ui/page/composer_models.js; tests/ui/test_model_picker.py.
#
# GET  /api/composer/models?conversation=<id>&refresh=1&route=<route>&cached=1 (cached: the last
#        lists only, no client asked; for the picker's label; refresh with route: that one only)
#        {"current": {route, model, effort, name, plan, plan_short}, "plans": [one section per
#         connected connection, in ORDER (plans, then API keys, then the local model): {route,
#         kind ("plan", "api", "local"), name ("Claude Max 20x"), short ("Max"), tier,
#         provider, status (_status: whether it can be used now and, when not, why in a few
#         words, "at its limit", with its reset time), big (more than BIG models), suggested
#         (a big one's models to offer first, _suggested), listing: client_models.listing with
#         each model once (rows_of), each row with "available", "reason", "kind", "tag",
#         "route" and "maker"; a list that cannot be read now is the last one read, else
#         Haskap's pinned one (client_models.pinned_list); and, where no plan is named and the
#         card offers the choice, plan_choice: {label ("Which ChatGPT plan?"), href (the
#         card)}}], "pins": [{route, model}] (the starred models, newest first), "several",
#         "spread" (the Spread models pill: the conversation's, else the general switch),
#         "spread_general" (the person's general switch, Agents and workflows)}
#      With profile=<agent profile id> (View agent's Change, page/myagents.js), the same lists
#        judged for that agent's needs, and "current" its saved primary (never a conversation's).
# POST /api/composer/model {route, model, effort, conversation}
#        200 {"ok", "current"}: Haskap's primary is that model (its backups kept as saved), and
#        conversation ``conversation`` (when given) moves to it; 400 {"error"} when the model is
#        not one the connection lists or Haskap cannot use it; 409 while that conversation's turn
#        runs.
# POST /api/composer/spread {on, conversation}
#        200 {"ok", "spread"}: the composer's Spread models pill (harness.haskap_agents.spread)
#        for that conversation only (everyone there picks again; the general switch is not
#        changed). Without a conversation nothing is saved: the home keeps the choice for the
#        conversation it starts (POST /api/agents/planner's "spread"), and the answer says the
#        general switch is on Agents and workflows. 409 while that conversation's turn runs.
# POST /api/composer/pin {route, model, pinned}
#        200 {"ok", "pins"}: the model starred (pinned true) or not; 400 {"error"} without one.
#        Kept with the person's other model choices, in Haskap's state (PINS), not the browser.
#
# The picker picks the model, nothing else: no agent profiles, backups or chains are shown.
# The one source of truth for new conversations stays the profile ("spec"); a conversation keeps
# its own model in its record.
#
# The model in use is named as its client names it (``name``: "Opus 5.5", the picker's own row
# name), never by its id: from the client's last list, else the name kept when it was chosen
# (client_models.keep_name: the UI writes no file itself), else models.yaml's name, else "".
#
# Every connected connection has its section, whether it can be used now or not: a plan at its
# usage limit, signed out or turned off is still listed, its rows dimmed with the reason, from
# the last list its client gave (or Haskap's pinned one), so a plan never disappears from the
# picker while it waits for its reset.

from __future__ import annotations

import contextlib
import json
import os
import re

from harness import providers

PROFILE = "spec"
# The order of the picker's sections: the plans, then the API keys (pay per use), then the local
# model. A connection not named here comes after the others of its kind.
ORDER = ("claude-code", "chatgpt", "kimi-code", "glm-coding", "copilot",
         "anthropic", "openai", "openrouter", "kimi", "glm", "qwen", "gemini", "local")
# A section with more models than this is drawn small (page/composer_models.js): the starred
# models, Suggested, then one folded group per maker.
BIG = 15
# How many models a big section suggests.
SUGGESTED = 6
# The starred models: <state>/composer-model-pins.json (0600), ["route|model"], newest first.
PINS = "composer-model-pins.json"
PINS_KEPT = 200
# Who makes a model: by the first part of an OpenRouter-style id ("anthropic/claude-opus-5.5"),
# else by the start of its id ("claude-", "gpt-"), else the maker the connection serves.
MAKERS = {"anthropic": "Anthropic", "openai": "OpenAI", "~openai": "OpenAI", "google": "Google",
          "~google": "Google", "qwen": "Qwen", "alibaba": "Qwen", "meta-llama": "Meta",
          "meta": "Meta", "mistralai": "Mistral", "deepseek": "DeepSeek", "x-ai": "xAI",
          "z-ai": "Z.ai", "moonshotai": "Moonshot AI", "~moonshotai": "Moonshot AI",
          "nvidia": "NVIDIA", "microsoft": "Microsoft", "cohere": "Cohere",
          "perplexity": "Perplexity", "minimax": "MiniMax", "amazon": "Amazon",
          "bytedance-seed": "ByteDance", "bytedance": "ByteDance", "tencent": "Tencent",
          "xiaomi": "Xiaomi", "liquid": "Liquid AI", "inclusionai": "inclusionAI",
          "baidu": "Baidu", "ai21": "AI21", "nousresearch": "Nous Research", "ibm-granite": "IBM"}
STARTS = (("claude", "Anthropic"), ("gpt", "OpenAI"), ("o1", "OpenAI"), ("o3", "OpenAI"),
          ("o4", "OpenAI"), ("o9", "OpenAI"), ("codex", "OpenAI"), ("gemini", "Google"),
          ("gemma", "Google"), ("qwen", "Qwen"), ("qwq", "Qwen"), ("llama", "Meta"),
          ("mistral", "Mistral"), ("devstral", "Mistral"), ("codestral", "Mistral"),
          ("deepseek", "DeepSeek"), ("grok", "xAI"), ("glm", "Z.ai"), ("kimi", "Moonshot AI"),
          ("k2", "Moonshot AI"), ("k3", "Moonshot AI"))
SERVES = {"anthropic": "Anthropic", "openai": "OpenAI", "kimi": "Moonshot AI",
          "kimi-code": "Moonshot AI", "glm": "Z.ai", "glm-coding": "Z.ai", "gemini": "Google",
          "qwen": "Qwen"}
# The makers whose newest flagship Suggested offers where Haskap's catalogue names too few, in
# this order; a model whose id has one of SMALL's words is not a maker's flagship.
FLAGSHIP_MAKERS = ("Anthropic", "OpenAI", "Google", "Qwen", "DeepSeek", "Moonshot AI", "Z.ai",
                   "xAI", "Mistral", "Meta")
SMALL = ("mini", "nano", "flash", "lite", "haiku", "small", "tiny", "luna", "air", "preview",
         "free", "image", "audio", "tts", "embed", "guard", "vl", "ocr", "search", "realtime")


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
        "rejected": "Sign in again", "not_permitted": "Turned off",
        "other_method": "Signed in another way", "hosting": "Can’t run Haskap here"}

# A connection that cannot be used now, in a few words for its section's header, by its
# state (accounts.Route.state).
STATE_WORDS = {"limited": "at its limit", "expired": "signed out", "rejected": "signed out",
               "not_permitted": "turned off", "not_installed": "client not installed",
               "other_method": "signed in another way", "restricted": "not allowed here",
               "unsupported": "no longer supported", "not_connected": "not connected"}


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


# Returns: A model's id as a name, where nothing better names it: "anthropic/claude-opus-5.5"
#   is "Claude Opus 5.5", "gpt-6.1-mini" is "GPT 6.1 Mini", "...:batch" ends "(batch)".
def pretty(mid: str) -> str:
    base, _, how = mid.rsplit("/", 1)[-1].partition(":")
    words = [w for w in re.split(r"[-_ ]+", base) if w]
    up = {"gpt", "glm", "ai", "vl", "tts", "ocr", "r1", "qwq"}
    name = " ".join(w.upper() if w.lower() in up else (w[:1].upper() + w[1:]) for w in words)
    return (f"{name} ({how})" if how else name) or mid


# Returns: Who makes ``row``'s model on route_id ("Anthropic"), "" when nothing says.
def maker(rid: str, row: dict) -> str:
    mid = str(row.get("id") or providers.split(str(row.get("model") or ""))[1] or "")
    head, sep, rest = mid.partition("/")
    if sep and rest:
        return MAKERS.get(head.lower()) or head.replace("-", " ").title()
    low = mid.lower()
    for start, who in STARTS:
        if low.startswith(start):
            return who
    a = providers.adapter(rid)
    return SERVES.get(rid) or SERVES.get(a.serves if a else "", "")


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


# Returns: The kind of route_id's section: "plan" (a subscription's sign-in), "local" (a model
#   on this computer) or "api" (a key, paid per use).
def _kind(rid: str) -> str:
    if rid in providers.sessions().values():
        return "plan"
    return "local" if rid == "local" else "api"


# Returns: Whether route ``r`` can be used now, and when not why: {"usable", "kind", "words"
#   (a few words for the section's header: "at its limit", "signed out", "turned off"),
#   "reason" (the full sentence), "reset_at" (when a usage limit resets, seconds; None)}.
#   ``hosting`` is why Haskap's agents cannot run on it ("" when they can).
def _status(r, hosting: str = "") -> dict:
    from harness.providers import availability

    st = availability.connection_status(r)
    if st.get("available") and r.switch:
        if hosting:
            return {"usable": False, "kind": "hosting", "words": "can’t run Haskap here",
                    "reason": hosting, "reset_at": None}
        return {"usable": True, "kind": "", "words": "", "reason": "", "reset_at": None}
    state = r.state if r.switch else "not_permitted"
    reset = (r.limit or {}).get("reset_at") if state == "limited" else None
    return {"usable": False, "kind": state, "words": STATE_WORDS.get(state, "can’t be used now"),
            "reason": str(st.get("reason") or r.reason or ""),
            "reset_at": reset if isinstance(reset, int | float) else None}


# Returns: The connections the picker lists, in ORDER: every connected one, whether it can be
#   used now or not (a plan at its usage limit stays). [{route, kind, status}].
def _routes(rts) -> list[dict]:
    from harness.haskap_agents import hosting

    plans = set(providers.sessions().values())
    rank = {rid: i for i, rid in enumerate(ORDER)}
    kinds = {"plan": 0, "api": 1, "local": 2}
    out = []
    for rid, r in rts.items():
        if r is None or not r.connected or r.disconnected:
            continue
        why = "" if rid in plans or rid == "local" else hosting.refusal(f"{rid}/x")
        out.append({"route": rid, "kind": _kind(rid), "status": _status(r, why)})
    out.sort(key=lambda w: (kinds[w["kind"]], rank.get(w["route"], len(ORDER)), w["route"]))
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


# Returns: The refs of models.yaml's own entries served on route_id, in its order, legacy ones
#   left out (not the models a client listed: capabilities.models adds those).
def _catalogued(rid: str) -> list[str]:
    from harness.catalog import capabilities

    out = []
    with contextlib.suppress(Exception):
        for ref, info in (capabilities.raw().get("models") or {}).items():
            if isinstance(info, dict) and rid in (info.get("served_on") or {}) \
                    and info.get("lifecycle") != "legacy":
                out.append(str(ref))
    return out


# Returns: (released, version) of a row, to sort it newest first: its release day as models.dev
#   gives it, then the version in its id ("5.5" before "5"; a size such as "120b" or a date such
#   as "2512" is not a version). page/composer_models.js sorts maker groups the same way.
def newest_key(row: dict) -> tuple:
    mid = str(row.get("id") or "").rsplit("/", 1)[-1].split(":")[0]
    version: tuple = ()
    for num, tail in re.findall(r"(\d+(?:\.\d+)*)([a-zA-Z]?)", mid):
        if tail.lower() not in ("b", "k", "m") and float(num.split(".")[0]) < 100:
            version = tuple(int(x) for x in num.split("."))
            break
    return (str(row.get("released") or ""), version)


# Returns: The models a big section offers first (at most SUGGESTED refs): Haskap's catalogue's
#   own models on that connection (the ones its recommended setups choose from) that the list
#   has, then the newest flagship of each major maker (FLAGSHIP_MAKERS) to fill the rest.
def _suggested(rid: str, rows: list[dict]) -> list[str]:
    usable = [r for r in rows if r.get("available")] or rows
    by = {r["model"]: r for r in usable}
    small = lambda r: any(w in re.split(r"[-_/:. ]+", str(r.get("id") or "").lower())
                          for w in SMALL)
    # The catalogue's own, each maker's flagships before its small models, newest first.
    cat = sorted((by[ref] for ref in _catalogued(rid) if ref in by), key=newest_key, reverse=True)
    out = [r["model"] for r in sorted(cat, key=small)][:SUGGESTED]
    for who in FLAGSHIP_MAKERS:
        if len(out) >= SUGGESTED:
            break
        if any(r.get("maker") == who and r["model"] in out for r in usable):
            continue
        mine = [r for r in usable if r.get("maker") == who and not small(r)]
        if mine:
            out.append(max(mine, key=newest_key)["model"])
    return out


# Returns: route_id's section of the picker: its plan's name (plan_names.plan), its kind, its
#   status (_status), and its listing (client_models.listing, or ``last`` when ``cached``; when
#   that has no models, Haskap's pinned list, client_models.pinned_list) with the rows as the
#   picker shows them (rows_of), each with "available", "reason", "kind" and "tag" (TAGS),
#   "route" and "maker", judged for agent ``profile``'s needs; a big one's Suggested.
def _section(w: dict, rts, *, cached: bool, refresh: bool, profile: str = PROFILE) -> dict:
    from harness.providers import availability, client_models, plan_names
    from harness.runtime import agent_profiles as ap

    rid, status = w["route"], w["status"]
    listing = (client_models.last(rid) if cached
               else client_models.listing(rid, refresh=refresh, rts=rts))
    if not listing.get("models"):
        pinned = client_models.pinned_list(rid)
        if pinned.get("models"):
            listing = {**pinned, "error": listing.get("error") or "", "fresh": False}
    needs = ap.BY_ID[profile].needs
    a_name = (providers.adapter(rid).name if providers.adapter(rid) else rid)
    rows = []
    for row in rows_of(listing.get("models") or []):
        a = availability.of({"route": rid, "model": row["model"]}, needs, profile=profile,
                            rts=rts)
        if a["available"] and not status["usable"]:
            a = {"available": False, "kind": status["kind"], "reason": status["reason"]}
        name = str(row.get("name") or "")
        for tail in (f" · {a_name}", " · OpenRouter"):
            name = name.removesuffix(tail)
        if not name or name == row.get("id") or "/" in name:
            name = pretty(str(row.get("id") or row["model"]))
        rows.append({**row, "name": name, "route": rid, "maker": maker(rid, row),
                     "available": a["available"], "reason": a["reason"], "kind": a["kind"],
                     "tag": "" if a["available"] else TAGS.get(a["kind"], "Unavailable")})
    p = plan_names.plan(rid)
    out = {"route": rid, "kind": w["kind"], "name": p["name"], "short": p["short"],
           "tier": p["tier"], "provider": p["provider"], "status": status,
           "big": len(rows) > BIG, "listing": {**listing, "models": rows}}
    if out["big"]:
        out["suggested"] = _suggested(rid, rows)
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


# Returns: The starred models, newest first: [{route, model}] ([] when none or unreadable).
def pins() -> list[dict]:
    from harness.paths import state_dir

    with contextlib.suppress(OSError, ValueError):
        got = json.loads((state_dir() / PINS).read_text())
        if isinstance(got, list):
            out = []
            for k in got:
                route, sep, model = str(k).partition("|")
                if sep and route and model:
                    out.append({"route": route, "model": model})
            return out
    return []


# Stars (``on``) or unstars ``model`` on ``route``. Returns: the starred models (pins()).
# Side effects: Writes <state>/composer-model-pins.json (0600); a failed write keeps nothing.
def pin(route: str, model: str, on: bool) -> list[dict]:
    from harness.paths import state_dir

    keys = [f"{p['route']}|{p['model']}" for p in pins()]
    key = f"{route}|{model}"
    keys = [k for k in keys if k != key]
    if on:
        keys.insert(0, key)
    path = state_dir() / PINS
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(keys[:PINS_KEPT]))
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    return pins()


# Returns: GET /api/composer/models's answer: every connected connection, in ORDER, each its own
#   section (``_section``), read from the clients at once (``cached``: the last lists only, no
#   client asked; ``refresh``: asked again, only ``route`` when given), and the starred models.
#   With ``profile`` (an agent's id): its lists, judged for that agent, and its primary as the
#   model in use. {"current": {route, model, effort, name, plan, plan_short}, "plans":
#   [section], "pins": [{route, model}], "several": more than one section}.
def models(route: str = "", cid: str = "", refresh: bool = False, cached: bool = False,
           profile: str = "") -> dict:
    from concurrent.futures import ThreadPoolExecutor

    from harness.providers import accounts, client_models

    rts = accounts.routes()
    want = _routes(rts)
    profile = profile or PROFILE
    current = _current("" if profile != PROFILE else cid, profile)
    cur = current.get("route") or ""
    if cur and cur not in [w["route"] for w in want] and cur in rts \
            and client_models.last(cur).get("models"):
        # The model in use is on a connection that is not connected now: its last list is
        # shown, its rows saying why they cannot be chosen.
        want.append({"route": cur, "kind": _kind(cur), "status": _status(rts[cur])})

    def one(w):
        try:
            return _section(w, rts, cached=cached,
                            refresh=refresh and (not route or route == w["route"]),
                            profile=profile)
        except Exception:  # noqa: BLE001 - one connection that cannot be shown leaves the others
            return None

    with ThreadPoolExecutor(max_workers=max(1, min(8, len(want)))) as pool:
        plans = [p for p in pool.map(one, want) if p is not None]
    by = {p["route"]: p for p in plans}
    if cur in by:
        current = {**current, "plan": by[cur]["name"], "plan_short": by[cur]["short"]}
    from harness.haskap_agents import spread

    return {"current": current, "plans": plans, "pins": pins(), "several": len(plans) > 1,
            "spread": spread_state("" if profile != PROFILE else cid),
            "spread_general": spread.general()}


# Returns: Whether the composer's Spread models pill is on: conversation ``cid``'s own state
#   (harness.haskap_agents.spread.is_on: its own pill, else the general switch), or on the home
#   (no conversation) the person's general switch, which a new conversation follows.
def spread_state(cid: str = "") -> bool:
    from harness.haskap_agents import spread

    if cid:
        from harness.haskap_agents import planner

        with contextlib.suppress(Exception):
            return spread.is_on(planner.get(cid))
    return spread.general()


# Returns: (status, POST /api/composer/spread's answer): the Spread models pill set ``on`` for
#   conversation ``conversation`` only (everyone there picks again). With none nothing is saved
#   (the home keeps it for the conversation it starts): {"ok", "spread": on, "general", "note"}.
#   200 {"ok", "spread"}; 404 for a conversation that is not one; 409 while its turn runs; 400
#   without ``on``.
def spread_choose(body: dict) -> tuple[int, dict]:
    from harness.haskap_agents import spread

    on, cid = body.get("on"), str(body.get("conversation") or "")
    if not isinstance(on, bool):
        return 400, {"error": "Say whether to spread the models.", "kind": "picker"}
    if not cid:
        return 200, {"ok": True, "spread": on, "general": spread.general(),
                     "note": "For the conversation you start next. Your general setting is on "
                             "Agents and workflows."}
    from harness.haskap_agents import planner
    from harness.ui import agents_routes

    if not agents_routes._ID.match(cid):
        return 404, {"error": "no such conversation"}
    busy = agents_routes._busy(cid)
    if busy is not None:
        return busy
    try:
        v = planner.set_spread(cid, on)
    except Exception as exc:  # noqa: BLE001 - said in plain words
        return 400, {"error": str(exc), "kind": "picker"}
    return 200, {"ok": True, "spread": spread.is_on(v)}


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


# Answers POST /api/composer/model, /api/composer/pin and /api/composer/spread. Returns: True when
#   it answered.
def post(handler, path: str, body: dict) -> bool:
    if path == "/api/composer/spread":
        handler._json(*spread_choose(body))
        return True
    if path == "/api/composer/pin":
        route, model = str(body.get("route") or ""), str(body.get("model") or "")
        if not route or not model or len(route) > 100 or len(model) > 300 or "|" in route:
            handler._json(400, {"error": "Choose a model to star.", "kind": "picker"})
            return True
        handler._json(200, {"ok": True, "pins": pin(route, model, bool(body.get("pinned")))})
        return True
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
