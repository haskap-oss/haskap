# harness/haskap_agents/spread.py
# Purpose: Every agent's roster of models, the general Spread models switch, each agent's own
#   Spread pill and the composer's per-conversation "Spread models" pill. A roster is an
#   agent's ordered list of models ({"route", "model"}, the composer picker's rows): Haskap's is
#   its agent profile's chain ("spec"), a custom agent's is its own profile's chain, and a
#   built-in guest's (groupchat.GUESTS) is its default (default_roster: built from the connected
#   plans and local models as Haskap's default chain is, ordered for its job, never a
#   pay-per-use model) until the person edits it, then theirs, kept with the person's settings
#   (agent_profiles.guest_roster_saved). Without Spread an agent uses the first model of its
#   roster that is available (an empty roster: what Haskap did before, harness.haskap_agents.
#   hosting.choose_guest for a guest, the run's model for a plan's step). Spread is on in a
#   conversation by its own composer pill (``doc["spread"]``, set only there), else by the
#   person's general switch (Agents and workflows, agent_profiles.spread_choice). An agent takes
#   part only when Spread is on there and its own pill is on (agent_profiles.spread_agent,
#   default on; a plan's steps follow Haskap's). Then each such agent takes the first model of
#   its roster, then of the other connected plans and local models, whose model family differs
#   from the families already in use: Haskap's own first, then the guests in the order they
#   joined, then the plan's steps in order. A pay-per-use model is picked only when it is in that
#   agent's roster. When no different family is available the agent stays on its first model and
#   a quiet system line says so. Each choice is recorded with its reason where the agent's model
#   is recorded (a guest's row, a plan step's "model" and "model_why"; "Spread off for this
#   agent" and "spread_off" when its pill keeps it out), and everyone picks again when Haskap's
#   model changes or the pill is switched.
# Used by: harness.haskap_agents.groupchat (invite), harness.haskap_agents.planner (create,
#   set_model, propose_task, modifiers_of), harness.ui.agents_page (rosters and pills on Agents
#   and workflows), harness.ui.agents_routes (the pills' and rosters' saves), harness.ui.
#   model_picker (the composer pill's state), tests/haskap_agents/test_spread.py.
#
# The earlier planner's hidden "spread reviewers" question (setup["spread_reviewers"]) is read
# as the pill's state for a conversation saved before the pill (no "spread" in its record).

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from harness import providers

HASKAP = "haskap"
PROFILE = "spec"
UNKNOWN = "unknown"
# What a step or a guest records when its own Spread pill keeps it out (said where Spread's
# reasons are said: a plan card, a step's details).
OFF_FOR_AGENT = "Spread off for this agent"
# The agent profile whose ORDERS kind ranks a built-in guest's default roster (the hints the code
# already has for its job: profile_defaults.ROLE_ORDER); Haskap's needs are a guest's, since it
# runs as one of Haskap's agents.
GUEST_WORK = {"critic": "lead-reviewer", "red-team": "reviewer-security",
              "assumptions": "reviewer-architecture", "reviewer": "evaluator",
              "explainer": "documentation", "researcher": "research"}


# A roster that cannot be saved (said in plain words).
class RosterRefused(ValueError):
    pass


# ----------------------------------------------------------------- references

# Returns: The host reference of a roster row ("chatgpt/gpt-6.2" of {"route": "chatgpt",
#   "model": "openai/gpt-6.2"}), "" for a row that is not one.
def ref_of(row: dict) -> str:
    route, model = str((row or {}).get("route") or ""), str((row or {}).get("model") or "")
    if not route or not model:
        return ""
    return f"{route}/{providers.split(model)[1] or model}"


# Returns: Whether ``ref``'s connection is paid per use (an API key or OpenRouter: not a plan's
#   sign-in and not the local model).
def is_paid(ref: str) -> bool:
    route = providers.split(ref)[0]
    return bool(route) and route != "local" and route not in providers.sessions().values()


# Returns: The model family of ``ref`` ("" when unknown).
def family(ref: str) -> str:
    try:
        f = providers.family_of(ref)
    except (ValueError, KeyError):
        return ""
    return "" if f == UNKNOWN else str(f or "")


# Returns: What ``ref``'s model is called ("Opus 5.5"), as the composer's picker names it; its
#   id made readable when nothing names it.
def name_of(ref: str) -> str:
    route, bare = providers.split(str(ref or ""))
    if not bare:
        return str(ref or "")
    from harness.ui import model_picker

    a = providers.adapter(route)
    model = bare if "/" in bare or a is None or not a.serves else f"{a.serves}/{bare}"
    try:
        return model_picker._name(route, model) or model_picker.pretty(bare)
    except Exception:  # noqa: BLE001 - a name is never a reason to fail
        return model_picker.pretty(bare)


# ----------------------------------------------------------------- rosters

# Returns: Whether ``agent_id`` is a built-in guest.
def _guest(agent_id: str) -> bool:
    from harness.haskap_agents import groupchat

    return agent_id in groupchat.GUESTS


# Returns: The agent profile whose chain is ``agent_id``'s roster ("spec" for Haskap, a custom
#   agent's own id), or "" for a built-in guest.
# Errors: RosterRefused for an agent that is not one.
def _profile(agent_id: str) -> str:
    from harness.runtime import agent_profiles as ap

    if agent_id in (HASKAP, PROFILE):
        return PROFILE
    if _guest(agent_id):
        return ""
    d = ap.BY_ID.get(agent_id)
    if d is None or not d.custom:
        raise RosterRefused("there is no such agent")
    return agent_id


# Returns: The models a built-in guest's default roster is built from: the options Haskap's own
#   profile has now (harness.runtime.recommend.option_list, local records only), as Haskap's
#   default chain is built from them. [] when they cannot be read.
def default_options(rts=None) -> list:
    try:
        from harness.providers import accounts
        from harness.runtime import recommend as rc

        return rc.option_list(PROFILE, accounts.routes() if rts is None else rts)
    except Exception:  # noqa: BLE001 - unreadable connections: no default
        return []


# Returns: ``rows`` reordered for a guest: first the first model of a family other than
#   ``avoid`` (Haskap's: the cross-family preference of hosting.choose_guest), then the first of
#   each other family in order, then the rest in order (spread over several families).
def _for_guest(rows: list[dict], avoid: str) -> list[dict]:
    fams = [family(ref_of(r)) for r in rows]
    lead = next((i for i, f in enumerate(fams) if f and f != avoid), None)
    order = ([lead] if lead is not None else []) + [i for i in range(len(rows)) if i != lead]
    seen, first, rest = set(), [], []
    for i in order:
        (rest if fams[i] in seen else first).append(rows[i])
        seen.add(fams[i])
    return first + rest


# Returns: Built-in guest ``agent_id``'s default roster, as Haskap's default chain is built
#   (harness.runtime.profile_defaults.propose over the connected plans, ranked by the ORDERS kind
#   of the profile its job is like, GUEST_WORK; never a paid API), then the local models
#   connected, each one Haskap's agents can run on, reordered for a guest (_for_guest: a family
#   other than Haskap's ``planner`` first, else Haskap's first model's; then the other
#   families). At most agent_profiles.POSITIONS; [] when no plan or local model is connected.
# Inputs: ``options`` the recommend.Option list (None: default_options()).
def default_roster(agent_id: str, planner: str = "", options=None) -> list[dict]:
    from harness.haskap_agents import hosting
    from harness.runtime import agent_profiles as ap
    from harness.runtime import profile_defaults as pd
    from harness.runtime.recommend import Seat

    if not _guest(agent_id):
        return []
    opts = default_options() if options is None else list(options)
    if not opts:
        return []
    spec = ap.BY_ID.get(PROFILE)
    needs = spec.needs if spec is not None else ("tool_calls",)
    seat = Seat(id=agent_id, profile=PROFILE, name=agent_id, side="other", needs=needs,
                kind=pd.kind_of(GUEST_WORK.get(agent_id, "lead-reviewer")))
    try:
        got = pd.propose([seat], {PROFILE: opts}, allow_api=False, evidence=None)
        chain = list((got.get("agents") or [{}])[0].get("proposed") or [])
    except Exception:  # noqa: BLE001 - no proposal: the local models only
        chain = []
    rows = [{"route": str(c["route"]), "model": str(c["model"])} for c in chain
            if isinstance(c, dict) and c.get("route") and c.get("model")]
    rows += [{"route": o.route, "model": o.model} for o in opts
             if o.route == "local" and o.available]
    out, keys = [], set()
    for r in rows:
        ref = ref_of(r)
        if not ref or (r["route"], r["model"]) in keys or is_paid(ref) or hosting.refusal(ref):
            continue
        keys.add((r["route"], r["model"]))
        out.append(r)
    if not planner:
        cfg = ap.get(PROFILE)
        planner = ref_of(cfg.primary) if cfg else ""
    return _for_guest(out, family(planner))[:ap.POSITIONS]


# Returns: Whether ``agent_id``'s roster is its default, following what is connected (a built-in
#   guest whose list the person never changed).
def follows_default(agent_id: str) -> bool:
    from harness.runtime import agent_profiles as ap

    return _guest(agent_id) and ap.guest_roster_saved(agent_id) is None


# Returns: ``agent_id``'s roster in order: [{"route", "model"}] ([] when there is none). A built-in
#   guest's is the person's own once they changed it, else its default (default_roster, for
#   Haskap on ``planner`` when given; ``options`` as there).
def roster(agent_id: str, planner: str = "", options=None) -> list[dict]:
    from harness.runtime import agent_profiles as ap

    try:
        prof = _profile(agent_id)
    except RosterRefused:
        return []
    if not prof:
        saved = ap.guest_roster_saved(agent_id)
        return saved if saved is not None else default_roster(agent_id, planner, options)
    cfg = ap.get(prof)
    return cfg.chain() if cfg else []


# Saves ``agent_id``'s roster (``rows`` in order; [] empties it, except Haskap's, which needs a
#   model to run on; for a built-in guest None goes back to its default, which follows what is
#   connected). A model new to the roster must be one Haskap can use now (as a profile's chain is
#   checked, agent_profiles.validate). A guest's saved list is kept as the person left it.
# Returns: The saved roster.  Errors: RosterRefused in plain words (nothing is written).
def save_roster(agent_id: str, rows, rts=None) -> list[dict]:
    from harness.providers import availability
    from harness.runtime import agent_profiles as ap

    prof = _profile(agent_id)
    if rows is None and not prof:
        ap.set_guest_roster(agent_id, None)
        return roster(agent_id)
    if not isinstance(rows, list):
        raise RosterRefused("the models could not be read")
    clean = [ap.normalise(r) if isinstance(r, dict) else None for r in rows]
    if any(r is None for r in clean):
        raise RosterRefused("each model needs its connection and its name")
    keys = [(r["route"], r["model"]) for r in clean]
    if len(set(keys)) != len(keys):
        raise RosterRefused("a model is in the list twice")
    if len(clean) > ap.POSITIONS:
        raise RosterRefused(f"an agent has at most {ap.POSITIONS} models")
    if prof:
        if not clean:
            if prof == PROFILE:
                raise RosterRefused("Haskap needs at least one model to run on")
            ap.clear(prof)
            return []
        try:
            cfg = ap.save(prof, clean[0], clean[1:], rts=rts)
        except ap.SelectionRefused as exc:
            raise RosterRefused(str(exc)) from None
        return cfg.chain()
    # A model already on its list (its default's, before the first change) needs no check.
    had = {(r["route"], r["model"]) for r in roster(agent_id)}
    for r in clean:
        if (r["route"], r["model"]) in had:
            continue
        a = availability.of(r, ap.BY_ID[PROFILE].needs, profile=PROFILE, rts=rts)
        if not a["available"] and a["kind"] in (availability.INCOMPATIBLE
                                                 | availability.NEEDS_CONNECTION
                                                 | availability.NEEDS_TIER):
            raise RosterRefused(a["reason"] or "Haskap cannot use this model now")
    return ap.set_guest_roster(agent_id, clean)


# Returns: ``agent_id``'s roster as Agents and workflows shows it: one {"route", "model", "ref",
#   "name" ("Opus 5.5"), "plan" (its connection's plan name, "Claude Max"), "paid" (paid per
#   use)} per model, in order. ``options`` as default_roster's (read once for a whole page).
def roster_view(agent_id: str, options=None) -> list[dict]:
    out = []
    for r in roster(agent_id, options=options):
        ref = ref_of(r)
        try:
            from harness.providers import plan_names

            plan = plan_names.plan(r["route"])["name"]
        except Exception:  # noqa: BLE001 - a plan's name is only words
            a = providers.adapter(r["route"])
            plan = a.name if a else r["route"]
        out.append({**r, "ref": ref, "name": name_of(ref), "plan": plan, "paid": is_paid(ref)})
    return out


# ----------------------------------------------------------------- the switches

# Returns: Whether Spread models is on for conversation record ``doc``: its own composer pill
#   (this conversation only), else (saved before the pill) its plan's earlier "spread
#   reviewers" answer, else the person's general switch.
def is_on(doc: dict | None) -> bool:
    doc = doc or {}
    if isinstance(doc.get("spread"), bool):
        return doc["spread"]
    setup = doc.get("setup") or {}
    if isinstance(setup, dict) and isinstance(setup.get("spread_reviewers"), bool):
        return setup["spread_reviewers"]
    return general()


# Returns: The person's general Spread models switch (Agents and workflows): every conversation
#   follows it unless its own composer pill was set there.
def general() -> bool:
    from harness.runtime import agent_profiles as ap

    try:
        return ap.spread_choice()
    except Exception:  # noqa: BLE001 - an unreadable settings file: off
        return False


# Saves the person's general switch. Errors: OSError (said by the caller).
def set_general(on: bool) -> None:
    from harness.runtime import agent_profiles as ap

    ap.set_spread_choice(bool(on))


# Returns: Whether agent ``agent_id``'s own Spread pill is on (default on; "spec" is Haskap's).
def takes_part(agent_id: str) -> bool:
    from harness.runtime import agent_profiles as ap

    try:
        return ap.spread_agent(HASKAP if agent_id == PROFILE else agent_id)
    except Exception:  # noqa: BLE001 - an unreadable settings file: on, the default
        return True


# Saves agent ``agent_id``'s own Spread pill (Haskap, a built-in guest, an agent of the
#   person's). Errors: RosterRefused for an agent that is not one; OSError.
def set_takes_part(agent_id: str, on: bool) -> None:
    from harness.runtime import agent_profiles as ap

    _profile(agent_id)
    ap.set_spread_agent(HASKAP if agent_id == PROFILE else agent_id, bool(on))


# Returns: The general switch and every agent's pill: {"general", "agents": {id: bool}} (an
#   agent not listed is on).
def state() -> dict:
    from harness.runtime import agent_profiles as ap

    try:
        agents = ap.spread_agents()
    except Exception:  # noqa: BLE001 - an unreadable settings file: every pill on
        agents = {}
    return {"general": general(), "agents": agents}


# ----------------------------------------------------------------- the rule

# One agent's model as the rule chose it: its reference and family, why ("spread: a different
# family from Haskap"), whether Spread chose it, and whether it stays on its first model because
# no other family it can use is connected.
@dataclass(frozen=True)
class Pick:
    connection: str
    family: str
    why: str
    spread: bool = False
    stays: bool = False


# Returns: "Haskap", "Haskap and Critic", "Haskap, Critic and step 1".
def _names(xs: list[str]) -> str:
    return xs[0] if len(xs) < 2 else ", ".join(xs[:-1]) + " and " + xs[-1]


# Picks one agent's model.
# Inputs: ``rows`` its roster; ``used`` (who, family) of the agents already working, Haskap's
#   first; ``usable(ref)`` whether a model can be used now; ``extra`` the other connected
#   models to try after the roster (only the free ones are: a plan's or the local model);
#   ``spread`` the pill; ``fam`` the family of a reference.
# Returns: The Pick, or None when the roster has no usable model and nothing else applies (the
#   caller then does what it did before rosters).
def pick(rows: list[dict], used: list[tuple[str, str]], *, usable: Callable[[str], bool],
         extra: Iterable[str] = (), spread: bool = False,
         fam: Callable[[str], str] = family) -> Pick | None:
    own = [r for r in (ref_of(x) for x in rows) if r]
    first = next((r for r in own if usable(r)), "")
    if not spread:
        return Pick(first, fam(first), "its first model that is available") if first else None
    taken = {f for _w, f in used if f}
    tried = own + [r for r in extra if r not in own and not is_paid(r)]
    for r in tried:
        if not usable(r):
            continue
        f = fam(r)
        if f and f not in taken:
            who = [w for w, f2 in used if f2] or ["Haskap"]
            return Pick(r, f, f"spread: a different family from {_names(who)}", spread=True)
    if first:
        return Pick(first, fam(first), "spread: no other model family it can use is connected",
                    spread=True, stays=True)
    return None


# Returns: (usable(ref), extra): what can be used now, from ``available`` (references, one or
#   more per connection; None: the connected ones, hosting.connected_refs with the paid ones):
#   a model is usable when its connection is among them and it can host Haskap's agents.
def _usable(planner: str, available: list[str] | None):
    from harness.haskap_agents import hosting

    avail = hosting.connected_refs(planner, paid=True) if available is None else list(available)
    routes = {providers.split(a)[0] for a in avail}

    def usable(ref: str) -> bool:
        return bool(ref) and providers.split(ref)[0] in routes and not hosting.refusal(ref)

    return usable, avail


# Returns: (who, family) of Haskap and the guests in ``doc`` before guest ``gid`` (all of them
#   when it is not here yet), in the order they joined.
def _used_before(doc: dict, gid: str = "") -> list[tuple[str, str]]:
    out = [("Haskap", family(str(doc.get("connection") or "")))]
    for x in doc.get("guests") or []:
        if x.get("id") == gid:
            break
        out.append((str(x.get("name") or x.get("id")), str(x.get("family") or "")))
    return out


# Returns: The line a guest's join says ("Critic joined the conversation"; "Critic joined · on
#   GPT-6.2 Astra (spread)" when Spread chose its model).
def join_line(name: str, row: dict) -> str:
    if row.get("spread") and not row.get("stays"):
        return f"{name} joined · on {name_of(row['connection'])} (spread)"
    return f"{name} joined the conversation"


# Returns: The quiet line when an agent stays on its first model ("Reviewer stays on Opus 5.5:
#   no other model family it can use is connected"), or "".
def stays_line(name: str, row: dict) -> str:
    if not row.get("stays"):
        return ""
    return (f"{name} stays on {name_of(row['connection'])}: no other model family it can use "
            "is connected")


# Picks guest ``gid``'s model as it joins conversation record ``doc``.
# Inputs: ``available`` the usable references (None: the connected ones); ``asked`` a model the
#   person chose for it (used as it is). With Spread on here but the guest's own pill off, it
#   takes its first available model and says so ("why" begins OFF_FOR_AGENT, "spread_off").
# Returns: {"connection", "family", "cross_family", "note", "why", "spread", "stays"} (and
#   "spread_off": True when its pill kept it out).
def choose_guest(doc: dict, gid: str, available: list[str] | None = None,
                 asked: str = "") -> dict:
    from harness.haskap_agents import hosting

    planner = str(doc.get("connection") or "")
    mine = family(planner)
    if asked:
        out = hosting.choose_guest(planner, available, asked)
        return {**out, "why": "you chose it", "spread": False, "stays": False}
    usable, avail = _usable(planner, available)
    # Spread is on here and this guest's own pill keeps it in; with the pill off it is said.
    off = is_on(doc) and not takes_part(gid)
    on = is_on(doc) and not off
    extra = {"spread_off": True} if off else {}
    got = pick(roster(gid, planner), _used_before(doc, gid), usable=usable, extra=avail,
               spread=on)
    if got is None:
        out = hosting.choose_guest(planner, available)
        if off:
            return {**out, "why": OFF_FOR_AGENT, "spread": False, "stays": False, **extra}
        if not on:
            return {**out, "why": "another model family than Haskap's, as before rosters",
                    "spread": False, "stays": False}
        # Spread with nothing at all to pick from: it stays on Haskap's own model.
        return {**out, "why": "spread: no other model family it can use is connected",
                "spread": True, "stays": not out["cross_family"]}
    return {"connection": got.connection, "family": got.family,
            "cross_family": bool(got.family) and got.family != mine,
            "note": "" if got.family != mine else (
                "It runs on Haskap's own model family, so its advice is not independent of "
                "Haskap's."),
            "why": f"{OFF_FOR_AGENT}: {got.why}" if off else got.why, "spread": got.spread,
            "stays": got.stays, **extra}


# Returns: Whether plan step ``step`` calls a model, and whether it works on ``ref`` (its
#   entry's support for that connection); (False, ...) for an entry not listed.
def _step_works(step: dict, ref: str) -> bool:
    try:
        from harness.entries import registry, support
        from harness.ui import entries_routes

        e = registry.get(str(step.get("entry") or ""))
        if e is None or entries_routes._protocol(e.manifest) == "none":
            return False
        return not support.refusal(e.manifest,
                                   support.connection_of(providers.split(ref)[0]))
    except Exception:  # noqa: BLE001 - unknown: not placed there
        return False


# Returns: Whether plan step ``step`` calls a model at all.
def _step_calls_model(step: dict) -> bool:
    try:
        from harness.entries import registry
        from harness.ui import entries_routes

        e = registry.get(str(step.get("entry") or ""))
        return e is not None and entries_routes._protocol(e.manifest) != "none"
    except Exception:  # noqa: BLE001 - unknown: no model of its own
        return False


# Records on each step of ``doc``'s plan the model Spread picks for it (its "model",
# "model_why" and "spread": True; a step with no other family left stays on the run's own model:
# no "model", "stays": True and why) when Spread is on here and Haskap's own pill is on (a plan's
# steps are Haskap's), else takes back the ones Spread recorded (the run's model is then every
# step's, as before); with Spread on but Haskap's pill off, each step that calls a model says so
# ("spread_off": True, "model_why": OFF_FOR_AGENT). A step's roster is the run's model
# (Haskap's), then the other connected plans its entry works on; the families in use are
# Haskap's, the guests' here, then the earlier steps'.
# Inputs: ``available`` as choose_guest; ``works(step, ref)`` and ``calls(step)`` for tests.
def assign_steps(doc: dict, available: list[str] | None = None, *,
                 works: Callable[[dict, str], bool] = _step_works,
                 calls: Callable[[dict], bool] = _step_calls_model) -> None:
    plan = [s for s in doc.get("plan") or [] if isinstance(s, dict)]
    off = is_on(doc) and not takes_part(HASKAP)
    if not is_on(doc) or off:
        for s in plan:
            if s.pop("spread", None):
                for k in ("model", "model_why", "stays"):
                    s.pop(k, None)
            if s.pop("spread_off", None):
                s.pop("model_why", None)
            if off and not (s.get("model") and not s.get("spread")) and calls(s):
                s.update(spread_off=True, model_why=OFF_FOR_AGENT)
        return
    planner = str(doc.get("connection") or "")
    usable, avail = _usable(planner, available)
    used = _used_before(doc)
    rows = [{"route": providers.split(planner)[0], "model": planner}] if planner else []
    for s in plan:
        if s.get("model") and not s.get("spread"):
            # A model the plan set itself stays.
            used.append((f"step {s.get('n')}", family(str(s["model"]))))
            continue
        if s.pop("spread_off", None):
            s.pop("model_why", None)
        if not calls(s):
            continue
        got = pick(rows, used, usable=lambda r, s=s: usable(r) and works(s, r), extra=avail,
                   spread=True)
        for k in ("spread", "model", "model_why", "stays"):
            s.pop(k, None)
        if got is None:
            continue
        if got.stays:
            # No other family: it runs on the run's own model, as without Spread (no model of
            # its own is set), and says why.
            s.update(model_why=got.why, spread=True, stays=True)
        else:
            s.update(model=got.connection, model_why=got.why, spread=True)
        used.append((f"step {s.get('n')}", got.family))


# Everyone in conversation ``conv`` (a harness.haskap_agents.conversation.Conversation) picks
# again (Haskap's model changed, or the pill was switched): each guest here in the order it
# joined, then the plan's steps. A guest the person put on a model of their choice keeps it.
# Returns: The quiet lines to add (a guest that now stays on its first model).
def repick(conv, available: list[str] | None = None) -> list[str]:
    lines = []
    with conv.mu:
        doc = conv.doc
        guests = list(doc.get("guests") or [])
        doc["guests"] = []
        for row in guests:
            if row.get("why") == "you chose it":
                doc["guests"].append(row)
                continue
            got = choose_guest(doc, str(row.get("id")), available)
            new = {**{k: v for k, v in row.items() if k != "spread_off"}, **got}
            doc["guests"].append(new)
            said = stays_line(str(row.get("name") or row.get("id")), new)
            if said and not row.get("stays"):
                lines.append(said)
        assign_steps(doc, available)
    return lines


# Sets the composer's pill for conversation ``conv`` (``on``: this conversation only; the
# general switch is not changed), and everyone picks again (repick), each quiet line added to the
# conversation. Saves it.
def set_on(conv, on: bool, available: list[str] | None = None) -> None:
    with conv.mu:
        conv.doc["spread"] = bool(on)
    for line in repick(conv, available):
        conv.add("system", line)
    conv.save()
