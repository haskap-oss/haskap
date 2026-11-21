# harness/haskap_agents/spread.py
# Purpose: Every agent's roster of models and the composer's "Spread models" pill. A roster is an
#   agent's ordered list of models ({"route", "model"}, the composer picker's rows): Haskap's is
#   its agent profile's chain ("spec"), a custom agent's is its own profile's chain, and a
#   built-in guest's (groupchat.GUESTS) is kept with the person's settings
#   (agent_profiles.guest_roster). Without Spread an agent uses the first model of its roster
#   that is available (an empty roster: what Haskap did before, harness.haskap_agents.hosting.
#   choose_guest for a guest, the run's model for a plan's step). With Spread on (per
#   conversation, ``doc["spread"]``, defaulting to the person's last choice) each agent working
#   in the conversation takes the first model of its roster, then of the other connected plans
#   and local models, whose model family differs from the families already in use: Haskap's
#   own first, then the guests in the order they joined, then the plan's steps in order. A
#   pay-per-use model is picked only when it is in that agent's roster. When no different family
#   is available the agent stays on its first model and a quiet system line says so. Each choice
#   is recorded with its reason where the agent's model is recorded (a guest's row, a plan step's
#   "model" and "model_why"), and everyone picks again when Haskap's model changes or the pill is
#   switched.
# Used by: harness.haskap_agents.groupchat (invite), harness.haskap_agents.planner (create,
#   set_model, propose_task, modifiers_of), harness.ui.agents_page (rosters on Agents and
#   workflows), harness.ui.model_picker (the pill's state), tests/haskap_agents/test_spread.py.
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


# Returns: ``agent_id``'s roster in order: [{"route", "model"}] ([] when none is saved).
def roster(agent_id: str) -> list[dict]:
    from harness.runtime import agent_profiles as ap

    try:
        prof = _profile(agent_id)
    except RosterRefused:
        return []
    if not prof:
        return ap.guest_roster(agent_id)
    cfg = ap.get(prof)
    return cfg.chain() if cfg else []


# Saves ``agent_id``'s roster (``rows`` in order; [] empties it, except Haskap's, which needs a
#   model to run on). A model new to the roster must be one Haskap can use now (as a profile's
#   chain is checked, agent_profiles.validate).
# Returns: The saved roster.  Errors: RosterRefused in plain words (nothing is written).
def save_roster(agent_id: str, rows, rts=None) -> list[dict]:
    from harness.providers import availability
    from harness.runtime import agent_profiles as ap

    prof = _profile(agent_id)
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
    had = {(r["route"], r["model"]) for r in ap.guest_roster(agent_id)}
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
#   use)} per model, in order.
def roster_view(agent_id: str) -> list[dict]:
    out = []
    for r in roster(agent_id):
        ref = ref_of(r)
        try:
            from harness.providers import plan_names

            plan = plan_names.plan(r["route"])["name"]
        except Exception:  # noqa: BLE001 - a plan's name is only words
            a = providers.adapter(r["route"])
            plan = a.name if a else r["route"]
        out.append({**r, "ref": ref, "name": name_of(ref), "plan": plan, "paid": is_paid(ref)})
    return out


# ----------------------------------------------------------------- the pill

# Returns: Whether Spread models is on for conversation record ``doc``: its own choice, else
#   (saved before the pill) its plan's earlier "spread reviewers" answer, else the person's
#   last choice.
def is_on(doc: dict | None) -> bool:
    doc = doc or {}
    if isinstance(doc.get("spread"), bool):
        return doc["spread"]
    setup = doc.get("setup") or {}
    if isinstance(setup, dict) and isinstance(setup.get("spread_reviewers"), bool):
        return setup["spread_reviewers"]
    return last_choice()


# Returns: The person's last choice of the pill (a new conversation starts with it).
def last_choice() -> bool:
    from harness.runtime import agent_profiles as ap

    try:
        return ap.spread_choice()
    except Exception:  # noqa: BLE001 - an unreadable settings file: off
        return False


# Keeps the person's last choice of the pill (never fails the caller).
def keep_choice(on: bool) -> None:
    import contextlib

    from harness.runtime import agent_profiles as ap

    with contextlib.suppress(OSError):
        ap.set_spread_choice(bool(on))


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
#   person chose for it (used as it is).
# Returns: {"connection", "family", "cross_family", "note", "why", "spread", "stays"}.
def choose_guest(doc: dict, gid: str, available: list[str] | None = None,
                 asked: str = "") -> dict:
    from harness.haskap_agents import hosting

    planner = str(doc.get("connection") or "")
    mine = family(planner)
    if asked:
        out = hosting.choose_guest(planner, available, asked)
        return {**out, "why": "you chose it", "spread": False, "stays": False}
    usable, avail = _usable(planner, available)
    on = is_on(doc)
    got = pick(roster(gid), _used_before(doc, gid), usable=usable, extra=avail, spread=on)
    if got is None:
        out = hosting.choose_guest(planner, available)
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
            "why": got.why, "spread": got.spread, "stays": got.stays}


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
# no "model", "stays": True and why) when the pill is on, else takes back the ones Spread
# recorded (the run's model is then every step's, as before). A step's roster is the run's
# model (Haskap's), then the other connected plans its entry works on; the families in use are
# Haskap's, the guests' here, then the earlier steps'.
# Inputs: ``available`` as choose_guest; ``works(step, ref)`` and ``calls(step)`` for tests.
def assign_steps(doc: dict, available: list[str] | None = None, *,
                 works: Callable[[dict, str], bool] = _step_works,
                 calls: Callable[[dict], bool] = _step_calls_model) -> None:
    plan = [s for s in doc.get("plan") or [] if isinstance(s, dict)]
    if not is_on(doc):
        for s in plan:
            if s.pop("spread", None):
                for k in ("model", "model_why", "stays"):
                    s.pop(k, None)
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
            new = {**row, **got}
            doc["guests"].append(new)
            said = stays_line(str(row.get("name") or row.get("id")), new)
            if said and not row.get("stays"):
                lines.append(said)
        assign_steps(doc, available)
    return lines


# Sets the pill for conversation ``conv`` (``on``), keeps it as the person's last choice, and
# everyone picks again (repick), each quiet line added to the conversation. Saves it.
def set_on(conv, on: bool, available: list[str] | None = None) -> None:
    with conv.mu:
        conv.doc["spread"] = bool(on)
    keep_choice(on)
    for line in repick(conv, available):
        conv.add("system", line)
    conv.save()
