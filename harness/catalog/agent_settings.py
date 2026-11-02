# harness/catalog/agent_settings.py
# Purpose: The Web search, Downloads, Communication and Interrupts declarations, defaults and workflow inheritance.
# Used by: harness.catalog, harness.research.search_policy, harness.workflow, harness.ui and Designer.

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

AUTO, ON, OFF = "auto", "on", "off"
OFFLINE, REGISTRIES, OPEN = "offline", "registries", "open"
BLIND, HANDOFFS, BOARD = "blind", "handoffs", "board"
SILENT, NOTIFY, ASK, APPROVAL, APPROVE_ALL = "silent", "notifies", "asks", "approval", "approve_all"
AGENT, WORKFLOW, RUN = "agent", "workflow", "run"
SOURCE_WORDS = {AGENT: "From the agent profile", WORKFLOW: "Set by this workflow",
                RUN: "Changed for this run"}
REVIEW_ROLES = frozenset({"security_reviewer", "architecture_reviewer", "evaluator"})
REASON_MAX = 200


@dataclass(frozen=True)
class Choice:
    value: str
    label: str
    meaning: str
    available: bool = True

    def view(self) -> dict:
        return {"value": self.value, "label": self.label, "meaning": self.meaning,
                "available": self.available}


@dataclass(frozen=True)
class Trait:
    id: str
    label: str
    default: str
    choices: tuple[Choice, ...]

    @property
    def values(self) -> tuple[str, ...]:
        return tuple(c.value for c in self.choices)

    def choice(self, value: str) -> Choice:
        return next(c for c in self.choices if c.value == value)

    def view(self) -> dict:
        return {"id": self.id, "label": self.label, "default": self.default,
                "choices": [c.view() for c in self.choices]}


TRAITS = {
    "web_search": Trait("web_search", "Web search", AUTO, (
        Choice(AUTO, "Auto", "Searches when the task needs current outside information."),
        Choice(ON, "On", "May search the web when the run allows it."),
        Choice(OFF, "Off", "Does not search unless this run explicitly allows it."),
    )),
    "downloads": Trait("downloads", "Downloads", OPEN, (
        Choice(OFFLINE, "Offline", "Commands cannot download, including from package registries."),
        Choice(REGISTRIES, "Registries only", "Commands may download packages from the configured "
                                               "registries, but nothing from other hosts."),
        Choice(OPEN, "Open", "Commands may download from other hosts too; Haskap's own services "
                             "and cloud metadata addresses stay closed."),
    )),
    "communication": Trait("communication", "Communication", HANDOFFS, (
        Choice(BLIND, "Blind", "Sees only its own scrubbed task packet: who made the work, "
                              "which model, and other agents' reasoning are removed."),
        Choice(HANDOFFS, "Hand-offs", "Reads the typed results earlier steps passed to it, "
                                      "not their conversations."),
        Choice(BOARD, "Shared board", "Reads and posts typed artifacts on the run's shared board; "
                                      "everything posted is recorded."),
    )),
    "interrupts": Trait("interrupts", "Interrupts", SILENT, (
        Choice(SILENT, "Silent", "Works and reports at the end. Never interrupts."),
        Choice(NOTIFY, "Notifies", "May raise a notice without stopping."),
        Choice(ASK, "Asks", "May pause to ask the person a question and wait."),
        Choice(APPROVAL, "Requests approval", "May pause and ask for a decision with consequences."),
        Choice(APPROVE_ALL, "Approve everything",
               "Haskap pauses for your approval before each download or install, each new website, "
               "and each hand-off from this agent's step to the next."),
    )),
}
FIELDS = tuple(TRAITS)
PARAMETER_KEYS = frozenset({*FIELDS, "reason"})


def declarations() -> dict[str, dict]:
    return {key: trait.view() for key, trait in TRAITS.items()}


# Returns: Whether an Interrupts value includes the named lower-or-equal capability.
def interrupts_allow(value: str, required: str) -> bool:
    levels = TRAITS["interrupts"].values
    return value in levels and required in levels and levels.index(value) >= levels.index(required)


def _base_id(profile_id: str, cat, ap) -> str:
    seen = set()
    current = profile_id
    while current and current not in seen:
        seen.add(current)
        if current in cat.profiles:
            return current
        if current in cat.variants:
            current = cat.variants[current].variant_of[0]
            continue
        definition = ap.BY_ID.get(current)
        current = definition.variant_of if definition is not None else ""
    return profile_id


# Returns: A profile's declared Web-search default, before any saved per-profile choice.
def declared_web_search(profile_id: str) -> str:
    from harness import catalog as cat_mod
    from harness.catalog import custom
    from harness.runtime import agent_profiles as ap

    cat = cat_mod.catalog()
    agent = cat.custom.get(profile_id) or custom.builtin_agent(profile_id)
    base = _base_id(agent.home if agent is not None else profile_id, cat, ap)
    profile = cat.profiles.get(base)
    definition = ap.BY_ID.get(profile_id)
    own = agent or profile or definition
    return str(getattr(own, "web_search", "") or getattr(
        profile or definition, "web_search", TRAITS["web_search"].default))


# Returns: A profile's declared values before saved per-profile choices.
def declared_values(profile_id: str) -> dict[str, str]:
    from harness import catalog as cat_mod
    from harness.catalog import custom
    from harness.runtime import agent_profiles as ap

    cat = cat_mod.catalog()
    agent = cat.custom.get(profile_id) or custom.builtin_agent(profile_id)
    base = _base_id(agent.home if agent is not None else profile_id, cat, ap)
    profile = cat.profiles.get(base)
    definition = ap.BY_ID.get(profile_id)
    own = agent or profile or definition
    return {key: str(getattr(own, key, "") or getattr(
        profile or definition, key, TRAITS[key].default)) for key in FIELDS}


def profile_values(profile_id: str, *, settings=None) -> dict[str, str]:
    from harness.runtime import search_settings

    current = settings if settings is not None else search_settings.current()
    declared = declared_values(profile_id)
    return {key: current.mode_of(profile_id) if key == "web_search"
            else current.trait_of(profile_id, key, declared[key]) if hasattr(current, "trait_of")
            else declared[key] for key in FIELDS}


def _setting(key: str, value: str, source: str, reason: str = "") -> dict:
    trait = TRAITS[key]
    choice = trait.choice(value)
    return {"value": value, "label": choice.label, "meaning": choice.meaning,
            "source": source, "source_label": SOURCE_WORDS[source], "reason": reason}


def describe(row: Mapping) -> dict:
    out = {"profile": str(row.get("profile") or "")}
    for key in FIELDS:
        out[key] = _setting(key, str(row.get(key) or TRAITS[key].default),
                            str((row.get("sources") or {}).get(key) or AGENT),
                            str((row.get("reasons") or {}).get(key) or ""))
    return out


def profile_view(profile_id: str, *, settings=None) -> dict:
    values = profile_values(profile_id, settings=settings)
    return describe({"profile": profile_id, **values})


def workflow_view(profile_id: str, parameters: Mapping | None, *, settings=None) -> dict:
    values = profile_values(profile_id, settings=settings)
    sources = {key: AGENT for key in FIELDS}
    reasons = {key: "" for key in FIELDS}
    mine = parameters or {}
    for key in FIELDS:
        if mine.get(key) in TRAITS[key].values:
            values[key] = mine[key]
            sources[key] = WORKFLOW
            reasons[key] = str(mine.get("reason") or "")[:REASON_MAX]
    return describe({"profile": profile_id, **values, "sources": sources, "reasons": reasons})


def effective(params: Mapping | None, *, settings=None) -> dict[str, dict]:
    from harness.research import search_policy
    from harness.workflow import agents as workflow_agents

    params = workflow_agents.inherit_agent_parameters(dict(params or {}))
    run_mode = str(params.get("search_mode") or search_policy.PROFILE)
    agents = params.get("agents") if isinstance(params.get("agents"), Mapping) else {}
    overrides = params.get("agent_parameters") \
        if isinstance(params.get("agent_parameters"), Mapping) else {}
    legacy = params.get("search_overrides") \
        if isinstance(params.get("search_overrides"), list) else []
    out = {}
    for aid, raw in agents.items():
        if not isinstance(raw, Mapping):
            continue
        profile = str(raw.get("profile") or "")
        values = profile_values(profile, settings=settings)
        sources = {key: AGENT for key in FIELDS}
        reasons = {key: "" for key in FIELDS}
        mine = overrides.get(aid) if isinstance(overrides.get(aid), Mapping) else {}
        for key in FIELDS:
            value = mine.get(key)
            if value in TRAITS[key].values:
                values[key] = value
                sources[key] = WORKFLOW
                reasons[key] = str(mine.get("reason") or "")[:REASON_MAX]
        if aid in legacy and "web_search" not in mine:
            values["web_search"] = ON
            sources["web_search"] = RUN
            reasons["web_search"] = "Allowed for this run."
        if run_mode == search_policy.ENABLE and values["web_search"] != OFF:
            values["web_search"] = ON
            sources["web_search"] = RUN
            reasons["web_search"] = "Enabled for this run."
        elif run_mode == search_policy.DISABLE:
            values["web_search"] = OFF
            sources["web_search"] = RUN
            reasons["web_search"] = "Turned off for this run."
        out[str(aid)] = {"profile": profile, **values, "sources": sources, "reasons": reasons}
    return out


def review_warnings(params: Mapping | None, rows: Mapping[str, Mapping]) -> list[dict]:
    from harness.research import search_policy
    from harness.workflow import composed

    agents = search_policy.team_agents(params or {})
    reviewing = {composed.slot_id(str(s.get("id"))) for s in composed.steps_of(params or {})
                 if s.get("mode") == "review"}
    out = []
    for aid, row in rows.items():
        communication = row.get("communication")
        if communication == BLIND or ((agents.get(aid) or {}).get("role") not in REVIEW_ROLES
                                      and aid not in reviewing):
            continue
        label = TRAITS["communication"].choice(str(communication)).label \
            if communication in TRAITS["communication"].values else str(communication)
        out.append({"agent": aid, "profile": row.get("profile", ""),
                    "communication": communication,
                    "message": f"Review independence is reduced: {aid} has Communication "
                               f"{label}, not Blind."})
    return out


def attach(params: Mapping, *, settings=None) -> dict:
    out = dict(params)
    rows = effective(out, settings=settings)
    out["effective_agent_settings"] = rows
    out["review_warnings"] = review_warnings(out, rows)
    return out


def recorded(params: Mapping | None, *, settings=None) -> dict[str, dict]:
    # Only the run's own record may answer this. An older run has no labels to show; recomputing
    # them from today's profiles would rewrite its history. New runs attach these at Start.
    params = params or {}
    rows = params.get("effective_agent_settings")
    if isinstance(rows, Mapping) and all(isinstance(row, Mapping) for row in rows.values()):
        return {str(aid): dict(row) for aid, row in rows.items()}
    return {}


def parameter_problems(params: Mapping) -> list[tuple[str, str]]:
    raw = params.get("agent_parameters")
    if raw is None:
        return []
    if not isinstance(raw, Mapping):
        return [("parameters.agent_parameters", "must be an object of agent settings")]
    agents = params.get("agents") if isinstance(params.get("agents"), Mapping) else {}
    out = []
    for aid, values in raw.items():
        path = f"parameters.agent_parameters.{aid}"
        if aid not in agents:
            out.append((path, "names an agent this workflow does not have"))
            continue
        if not isinstance(values, Mapping) or set(values) - PARAMETER_KEYS:
            out.append((path, "must contain only web_search, downloads, communication, interrupts and reason"))
            continue
        for key in FIELDS:
            if key in values and values[key] not in TRAITS[key].values:
                out.append((f"{path}.{key}",
                            f"must be one of: {', '.join(TRAITS[key].values)}"))
            elif key in values and not TRAITS[key].choice(values[key]).available:
                out.append((f"{path}.{key}",
                            f"{TRAITS[key].choice(values[key]).label} is not available in this build"))
        if "reason" in values and (not isinstance(values["reason"], str)
                                   or len(values["reason"]) > REASON_MAX):
            out.append((f"{path}.reason", f"must be text of at most {REASON_MAX} characters"))
    return out
