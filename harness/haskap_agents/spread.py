# harness/haskap_agents/spread.py
# Purpose: Every agent's roster of models, each agent's own Spread models pill (its View agent
#   on Agents & workflows; the page's one button sets every pill at once: set_all), and a plan's
#   own Spread models switch (the plan card; is_on, set_on). The model the person picked runs every
#   step of a plan, unless they turn the switch on for that plan: it is off until then, and Haskap
#   has no pill. An agent in the conversation spreads only when its own pill is on. A roster is an
#   agent's ordered list of models ({"route", "model"}, the composer picker's rows): Haskap's is
#   its agent profile's chain ("spec"), a custom agent's is its own profile's chain, and a
#   built-in guest's (groupchat.GUESTS) is its default (default_roster: built from the connected
#   plans and local models as Haskap's default chain is, ordered for its job, never a
#   pay-per-use model) until the person edits it, then theirs, kept with the person's settings
#   (agent_profiles.guest_roster_saved). Without Spread an agent uses the first model of its
#   roster that is available (an empty roster: what Haskap did before, harness.haskap_agents.
#   hosting.choose_guest for a guest, the run's model for a plan's step). Each agent's pill is
#   saved with the person's settings (agent_profiles.spread_agent, default on); a plan's switch
#   is kept on its conversation's record ("plan_spread"). An agent whose pill is on takes
#   the first model of its roster, then of the other connected plans and local models, whose
#   model family no other agent in the conversation uses now, counting every other agent
#   (Haskap, the guests, the plan's steps) whether or not they spread: with 100 agents on Claude
#   it takes the first model on its list that isn't Claude. When every family it can use is in
#   use it takes the one the fewest others use, and a quiet system line says so. An agent
#   already on a family no one else uses keeps it, so agents do not flip-flop; they are resolved
#   in order (Haskap, the guests in the order they joined, the plan's steps). A pay-per-use model
#   is picked only when it is in that agent's roster. Each choice is recorded with its reason
#   where the agent's model is recorded (a guest's row, a plan step's "model" and "model_why";
#   "Spread off for this agent" and "spread_off" when its pill is off), and everyone picks again
#   when Haskap's model changes or a pill changes (repick, repick_open).
# Used by: harness.haskap_agents.groupchat (invite), harness.haskap_agents.planner (set_model,
#   propose_task, spread_plan, modifiers_of), harness.ui.agents_page (rosters and pills on Agents
#   and workflows), harness.ui.agents_routes (the pills' and rosters' saves, the button for all),
#   tests/haskap_agents/test_spread.py.

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from harness import providers

HASKAP = "haskap"
PROFILE = "spec"
UNKNOWN = "unknown"
# What a step or a guest records when its own Spread models pill is off (said where Spread's
# reasons are said: a plan card, a step's details).
OFF_FOR_AGENT = "Spread off for this agent"
# The agent profile whose ORDERS kind ranks a built-in guest's default roster (the hints the code
# already has for its job: profile_defaults.ROLE_ORDER); Haskap's needs are a guest's, since it
# runs as one of Haskap's agents.
GUEST_WORK = {"critic": "evaluator", "red-team": "reviewer-security",
              "assumptions": "reviewer-architecture", "reviewer": "evaluator",
              "novelty": "evaluator"}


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
                kind=pd.kind_of(GUEST_WORK.get(agent_id, "evaluator")))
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


# Returns: ``agent_id``'s roster as Agents & workflows shows it: one {"route", "model", "ref",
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


# ----------------------------------------------------------------- the pills

# Returns: Every agent Agents & workflows lists, by id: "haskap", the built-in guests not in
#   Trash, then the person's own agents.
def agent_ids() -> list[str]:
    from harness.haskap_agents import groupchat

    ids = [HASKAP]
    try:
        from harness.catalog import agent_trash

        ids += [g.id for g in agent_trash.guests()]
    except Exception:  # noqa: BLE001 - an unreadable Trash: every built-in guest
        ids += list(groupchat.GUESTS)
    try:
        from harness.catalog import custom

        ids += [str(a.id) for a in (custom.listing().get("agents") or {}).values()]
    except Exception:  # noqa: BLE001, S110 - an unreadable store: the built-in agents only
        pass
    return ids


# Returns: The agents that have a pill: every one of agent_ids but Haskap, whose plans each have
#   their own switch (is_on).
def pill_ids() -> list[str]:
    return [a for a in agent_ids() if a != HASKAP]


# Returns: Whether agent ``agent_id``'s own Spread models pill is on (default on; Haskap has none).
def takes_part(agent_id: str) -> bool:
    from harness.runtime import agent_profiles as ap

    if agent_id in (HASKAP, PROFILE):
        return False
    try:
        return ap.spread_agent(agent_id)
    except Exception:  # noqa: BLE001 - an unreadable settings file: on, the default
        return True


# Returns: Whether Spread models is on for the plan on conversation record ``doc`` (its steps, and
#   its run's reviewers, follow it): only when the person turned it on for that plan.
def is_on(doc: dict | None) -> bool:
    return (doc or {}).get("plan_spread") is True


# Turns Spread models on or off for the plan on record ``doc`` (its lock held); the steps' models
# are then set again (assign_steps).
def set_on(doc: dict, on: bool, available: list[str] | None = None) -> None:
    if on:
        doc["plan_spread"] = True
    else:
        doc.pop("plan_spread", None)
    assign_steps(doc, available)


# Returns: Whether any agent in conversation record ``doc`` spreads (its plan's steps, or a guest),
#   or a step has a model of its agent's own: they pick again when Haskap's model changes.
def anyone(doc: dict | None) -> bool:
    doc = doc or {}
    return is_on(doc) or any(takes_part(str(g.get("id") or "")) for g in doc.get("guests") or []) \
        or any(isinstance(s, dict) and s.get("saved_agent") for s in doc.get("plan") or [])


# Saves agent ``agent_id``'s own pill (a built-in guest, an agent of the person's); the agents in
# the open conversations then pick again (repick_open).
# Errors: RosterRefused for Haskap, which has none, and an agent that is not one; OSError.
def set_takes_part(agent_id: str, on: bool) -> None:
    from harness.runtime import agent_profiles as ap

    if _profile(agent_id) == PROFILE:
        raise RosterRefused("Haskap has no Spread models setting: turn it on for a plan, on the "
                            "plan's card")
    ap.set_spread_agent(agent_id, bool(on))
    repick_open()


# Returns: Every pill: {"agents": {id: bool}} (pill_ids' order).
def state() -> dict:
    from harness.runtime import agent_profiles as ap

    try:
        saved = ap.spread_agents()
    except Exception:  # noqa: BLE001 - an unreadable settings file: every pill on
        saved = {}
    return {"agents": {a: saved.get(a, True) for a in pill_ids()}}


# The button for all on Agents & workflows: sets every agent's pill to ``on`` at once
# (there is no separate general setting); the open conversations then pick again.
# Returns: state().  Errors: OSError.
def set_all(on: bool) -> dict:
    from harness.runtime import agent_profiles as ap

    ap.set_spread_agents({a: bool(on) for a in pill_ids()})
    repick_open()
    return state()


# ----------------------------------------------------------------- the rule

# One agent's model as the rule chose it: its reference and family, why ("spread: a different
# family from Haskap"), whether Spread chose it, and whether every model family on its list was
# already in use (it then takes the one fewest others use: "stays").
@dataclass(frozen=True)
class Pick:
    connection: str
    family: str
    why: str
    spread: bool = False
    stays: bool = False


# Why, when every model family an agent can use is already in use.
LEAST_USED = ("spread: every model on its list is already used by another agent here, so it "
              "shares the one used least")


# Returns: "Haskap", "Haskap and Critic", "Haskap, Critic and step 1"; past three, "Haskap,
#   Critic and 4 others".
def _names(xs: list[str]) -> str:
    if len(xs) > 3:
        return f"{xs[0]}, {xs[1]} and {len(xs) - 2} others"
    return xs[0] if len(xs) < 2 else ", ".join(xs[:-1]) + " and " + xs[-1]


# Picks one agent's model.
# Inputs: ``rows`` its roster; ``used`` (who, family) of every other agent in the conversation,
#   Haskap's first, whether or not they spread; ``usable(ref)`` whether a model can be used now;
#   ``extra`` the other connected models to try after the roster (only the free ones are: a
#   plan's or the local model); ``spread`` whether this agent's pill is on; ``fam`` the family
#   of a reference; ``keep`` the model it holds now (one already on a family no other agent uses
#   keeps it, so agents do not flip-flop).
# Returns: The Pick: without Spread, the first available model of its roster; with it, the first
#   model whose family no other agent uses (said by the first agent on each family in use), else
#   (every family in use) the one fewest others use, its list's order breaking a tie and the one
#   it holds kept on a tie. None when the roster has no usable model and nothing else applies
#   (the caller then does what it did before rosters).
def pick(rows: list[dict], used: list[tuple[str, str]], *, usable: Callable[[str], bool],
         extra: Iterable[str] = (), spread: bool = False,
         fam: Callable[[str], str] = family, keep: str = "") -> Pick | None:
    own = [r for r in (ref_of(x) for x in rows) if r]
    first = next((r for r in own if usable(r)), "")
    if not spread:
        return Pick(first, fam(first), "its first model that is available") if first else None
    counts: dict[str, int] = {}
    holders: dict[str, str] = {}
    for who, f in used:
        if f:
            counts[f] = counts.get(f, 0) + 1
            holders.setdefault(f, who)
    ok = [r for r in own + [x for x in extra if x not in own and not is_paid(x)] if usable(r)]
    why = f"spread: a different family from {_names(list(holders.values()) or ['Haskap'])}"
    if keep and keep in ok and fam(keep) and fam(keep) not in counts:
        return Pick(keep, fam(keep), why, spread=True)
    for r in ok:
        f = fam(r)
        if f and f not in counts:
            return Pick(r, f, why, spread=True)
    pool = [r for r in own if usable(r)]
    if not pool:
        return None

    def rank(r: str) -> tuple[int, int]:
        f = fam(r)
        return (0, counts.get(f, 0)) if f else (1, 0)

    low = min(rank(r) for r in pool)
    best = keep if keep in pool and rank(keep) == low else next(r for r in pool if rank(r) == low)
    return Pick(best, fam(best), LEAST_USED, spread=True, stays=True)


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


# Returns: Whether plan step ``step`` calls a model, and whether it works on ``ref`` (its
#   entry's support for that connection); (False, ...) for an entry not listed.
def _step_works(step: dict, ref: str) -> bool:
    try:
        from harness.entries import registry, support
        from harness.ui import entries_routes

        e = registry.get(str(step.get("entry") or ""))
        if e is None or entries_routes._protocol(e.manifest) == "none":
            return False
        # Its entry runs on that model's connection: its client reaches every provider of it,
        # as it is or translated by Haskap's proxy (support.runs_on).
        return support.runs_on(e.manifest, ref)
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


# Returns: (who, family) of every agent in conversation record ``doc`` but guest ``gid`` or plan
#   step ``step``, in order: Haskap, the guests in the order they joined, then the plan's steps
#   that call a model (a step with no model of its own runs on Haskap's). ``calls`` as
#   assign_steps' (None: whether its entry calls a model).
def _others(doc: dict, *, gid: str = "", step: dict | None = None,
            calls: Callable[[dict], bool] | None = None) -> list[tuple[str, str]]:
    calls = calls or _step_calls_model
    mine = family(str(doc.get("connection") or ""))
    out = [("Haskap", mine)]
    for x in doc.get("guests") or []:
        if not (gid and x.get("id") == gid):
            out.append((str(x.get("name") or x.get("id")), str(x.get("family") or "")))
    for s in doc.get("plan") or []:
        if not isinstance(s, dict) or s is step:
            continue
        if s.get("model"):
            out.append((f"step {s.get('n')}", family(str(s["model"]))))
        elif calls(s):
            out.append((f"step {s.get('n')}", mine))
    return out


# Returns: The line a guest's join says ("Critic joined the conversation"; "Critic joined · on
#   GPT-6.2 Astra (spread)" when Spread chose its model).
def join_line(name: str, row: dict) -> str:
    if row.get("spread") and not row.get("stays"):
        return f"{name} joined · on {name_of(row['connection'])} (spread)"
    return f"{name} joined the conversation"


# Returns: The quiet line when picking again leaves an agent sharing a model because every model
#   on its list is in use ("Reviewer shares Opus 5.5 with another agent here: every model on its
#   list is already in use"), or "".
def stays_line(name: str, row: dict) -> str:
    if not row.get("stays"):
        return ""
    return (f"{name} shares {name_of(row['connection'])} with another agent here: every model "
            "on its list is already in use")


# Returns: The quiet line when picking again moved an agent ("Critic is now on GPT-6.2 Astra
#   (spread)").
def moved_line(name: str, row: dict) -> str:
    return (f"{name} is now on {name_of(row['connection'])}"
            + (" (spread)" if row.get("spread") else ""))


# Returns: The model agent ``gid`` in conversation record ``doc`` moves to when its model failed
#   (``tried``: the ones it tried already): the next on its roster, then the other connected plans
#   and local models (a pay-per-use model only when it is on its roster), then Haskap's own; each
#   one Haskap can use now and not at a recorded usage limit. "" when none is left.
def backup(doc: dict, gid: str, tried) -> str:
    from harness.haskap_agents import hosting

    planner = str(doc.get("connection") or "")
    usable, avail = _usable(planner, None)
    mine = [ref_of(r) for r in roster(gid, planner)]
    for ref in [*mine, *[a for a in avail if not is_paid(a)], planner]:
        if ref and ref not in tried and usable(ref) and hosting.limit_now(ref) is None:
            return ref
    return ""


# Picks guest ``gid``'s model as it joins conversation record ``doc``, or as it picks again.
# Inputs: ``available`` the usable references (None: the connected ones); ``asked`` a model the
#   person chose for it (used as it is); ``keep`` the model it holds now (pick's). With its own
#   pill off it takes its first available model and says so ("why" begins OFF_FOR_AGENT,
#   "spread_off").
# Returns: {"connection", "family", "cross_family", "note", "why", "spread", "stays"} (and
#   "spread_off": True when its pill is off).
def choose_guest(doc: dict, gid: str, available: list[str] | None = None,
                 asked: str = "", keep: str = "") -> dict:
    from harness.haskap_agents import hosting

    planner = str(doc.get("connection") or "")
    mine = family(planner)
    if asked:
        out = hosting.choose_guest(planner, available, asked)
        return {**out, "why": "you chose it", "spread": False, "stays": False}
    usable, avail = _usable(planner, available)
    on = takes_part(gid)
    extra = {} if on else {"spread_off": True}
    got = pick(roster(gid, planner), _others(doc, gid=gid), usable=usable, extra=avail,
               spread=on, keep=keep)
    if got is None:
        out = hosting.choose_guest(planner, available)
        if not on:
            return {**out, "why": OFF_FOR_AGENT, "spread": False, "stays": False, **extra}
        # Spread with nothing on its list to pick from: the cross-family choice of before
        # rosters, or Haskap's own model when no other family is connected.
        if out["cross_family"]:
            return {**out, "why": "another model family than Haskap's, as before rosters",
                    "spread": True, "stays": False}
        return {**out, "why": "spread: no other model family it can use is connected",
                "spread": True, "stays": True}
    return {"connection": got.connection, "family": got.family,
            "cross_family": bool(got.family) and got.family != mine,
            "note": "" if got.family != mine else (
                "It runs on Haskap's own model family, so its advice is not independent of "
                "Haskap's."),
            "why": got.why if on else f"{OFF_FOR_AGENT}: {got.why}", "spread": got.spread,
            "stays": got.stays, **extra}


# Records on each step of ``doc``'s plan the model Spread picks for it (its "model",
# "model_why" and "spread": True; a step whose pick is the run's own model has no "model" of its
# own, "stays": True and why) when the plan's switch is on (is_on); with it off, takes back the ones
# Spread recorded, so every step runs on the run's model (one the plan pinned keeps its own, and
# one done by a saved agent uses that agent's own list: _assign_saved). A step's roster is
# the run's model (Haskap's), then the other connected plans its entry works on; the families in
# use are every other agent's here (_others), and a step already on a family no one else uses
# keeps it.
# Inputs: ``available`` as choose_guest; ``works(step, ref)`` and ``calls(step)`` for tests.
def assign_steps(doc: dict, available: list[str] | None = None, *,
                 works: Callable[[dict, str], bool] = _step_works,
                 calls: Callable[[dict], bool] = _step_calls_model) -> None:
    every = [s for s in doc.get("plan") or [] if isinstance(s, dict)]
    for s in every:
        if isinstance(s.get("saved_agent"), dict) and s["saved_agent"].get("id"):
            _assign_saved(doc, s, available, works=works, calls=calls)
    plan = [s for s in every if not isinstance(s.get("saved_agent"), dict)]
    if not is_on(doc):
        for s in plan:
            if s.pop("spread", None):
                for k in ("model", "model_why", "stays"):
                    s.pop(k, None)
        return
    planner = str(doc.get("connection") or "")
    usable, avail = _usable(planner, available)
    rows = [{"route": providers.split(planner)[0], "model": planner}] if planner else []
    for s in plan:
        if s.get("model") and not s.get("spread"):
            # A model the plan set itself stays (and counts as in use: _others).
            continue
        if not calls(s):
            continue
        keep = str(s.get("model") or "") if s.get("spread") else ""
        for k in ("spread", "model", "model_why", "stays"):
            s.pop(k, None)
        got = pick(rows, _others(doc, step=s, calls=calls),
                   usable=lambda r, s=s: usable(r) and works(s, r), extra=avail, spread=True,
                   keep=keep)
        if got is None:
            continue
        if got.connection == planner:
            # The run's own model (as without Spread: no model of its own), said why.
            s.update(model_why=got.why, spread=True, stays=True)
        else:
            s.update(model=got.connection, model_why=got.why, spread=True,
                     **({"stays": True} if got.stays else {}))


# Records on plan step ``s`` of ``doc``, done by one of the person's saved agents, the model its
# own roster gives it (its agent profile's chain, as every agent's roster): its first model that is
# available. With the plan's switch on, and its own Spread models pill too, the first model of the
# roster (then of the other connected plans) whose family no other agent here uses ("spread":
# True); its own pill off is said ("spread_off": True and why). The step's "model" is that model (none: the run's), with
# "model_why"; a roster with nothing available leaves it on the run's model, said.
def _assign_saved(doc: dict, s: dict, available: list[str] | None, *,
                  works: Callable[[dict, str], bool],
                  calls: Callable[[dict], bool]) -> None:
    aid = str(s["saved_agent"]["id"])
    keep = str(s.get("model") or "")
    for k in ("spread", "spread_off", "model", "model_why", "stays"):
        s.pop(k, None)
    if not calls(s):
        return
    asked = is_on(doc)
    on = asked and takes_part(aid)
    planner = str(doc.get("connection") or "")
    usable, avail = _usable(planner, available)
    got = pick(roster(aid, planner), _others(doc, step=s, calls=calls),
               usable=lambda r: usable(r) and works(s, r), extra=avail if on else (),
               spread=on, keep=keep)
    mark = {"spread": True} if on else {"spread_off": True} if asked else {}
    if got is None:
        s.update(model_why="none of its own models is available, so it uses the run's model",
                 **mark)
        return
    why = f"{OFF_FOR_AGENT}: {got.why}" if asked and not on else got.why
    if got.connection == planner:
        s.update(model_why=why, stays=True, **mark)
    else:
        s.update(model=got.connection, model_why=why, **mark,
                 **({"stays": True} if got.stays else {}))


# Everyone in conversation ``conv`` (a harness.haskap_agents.conversation.Conversation) picks
# again (Haskap's model or a pill changed): each guest here in the order it joined, each keeping
# a family no other agent uses (pick's ``keep``), then the plan's steps. A guest the person put
# on a model of their choice keeps it.
# Returns: The quiet lines to add: a guest that moved, or that now takes the least-used family.
def repick(conv, available: list[str] | None = None) -> list[str]:
    lines = []
    with conv.mu:
        doc = conv.doc
        guests = doc.get("guests") or []
        for i, row in enumerate(list(guests)):
            if row.get("why") == "you chose it":
                continue
            got = choose_guest(doc, str(row.get("id")), available,
                               keep=str(row.get("connection") or ""))
            new = {**{k: v for k, v in row.items() if k != "spread_off"}, **got}
            guests[i] = new
            name = str(row.get("name") or row.get("id"))
            moved = new.get("connection") != row.get("connection")
            if new.get("stays") and (moved or not row.get("stays")):
                lines.append(stays_line(name, new))
            elif moved:
                lines.append(moved_line(name, new))
        assign_steps(doc, available)
    return lines


# The agents in every conversation with Haskap open in this process
# (harness.haskap_agents.conversation._LIVE) pick again after a pill changed (repick); each quiet
# line is added to its conversation, which is saved only when something changed.
# Returns: How many conversations changed.
def repick_open() -> int:
    import json

    from harness.haskap_agents import conversation, planner

    def now(c) -> str:
        with c.mu:
            return json.dumps([c.doc.get("guests"), c.doc.get("plan")], sort_keys=True,
                              default=str)

    n = 0
    for conv in list(conversation._LIVE.values()):
        if not isinstance(conv, planner.Planner):
            continue
        try:
            before = now(conv)
            lines = repick(conv)
            if before == now(conv) and not lines:
                continue
            for line in lines:
                conv.add("system", line, spread=True)
            conv.save()
            n += 1
        except Exception:  # noqa: BLE001,S112 - one conversation never stops the others
            continue
    return n
