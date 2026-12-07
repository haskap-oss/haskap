# harness/catalog/agent_settings.py
# Purpose: The Web search, Downloads, Communication and Interrupts declarations and defaults of each agent profile.
# Used by: harness.catalog, harness.runtime (search_settings, agent_profiles, risk_checker), harness.record.storage, harness.ui.server.

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

ON = "on"
OFFLINE, REGISTRIES, OPEN = "offline", "registries", "open"
BLIND, HANDOFFS, BOARD = "blind", "handoffs", "board"
SILENT, NOTIFY, ASK, APPROVAL, APPROVE_ALL = "silent", "notifies", "asks", "approval", "approve_all"
AGENT, WORKFLOW, RUN = "agent", "workflow", "run"
SOURCE_WORDS = {AGENT: "From the agent profile", WORKFLOW: "Set by this workflow",
                RUN: "Changed for this run"}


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
    # Web search is on for every agent that can search, with no search limit (the owner's
    # decision, 2026-11-20): there is no other choice.
    "web_search": Trait("web_search", "Web search", ON, (
        Choice(ON, "On", "May search the web when the run allows it."),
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


def declarations() -> dict[str, dict]:
    return {key: trait.view() for key, trait in TRAITS.items()}


# Returns: Whether an Interrupts value includes the named lower-or-equal capability.
def interrupts_allow(value: str, required: str) -> bool:
    levels = TRAITS["interrupts"].values
    return value in levels and required in levels and levels.index(value) >= levels.index(required)


# Returns: The catalogue profile whose declarations profile_id reads: itself when it is one, else
#   the home profile its agent definition names (agent_profiles.ProfileDef.variant_of).
def _base_id(profile_id: str, cat, ap) -> str:
    if profile_id in cat.profiles:
        return profile_id
    definition = ap.BY_ID.get(profile_id)
    return definition.variant_of if definition is not None and definition.variant_of \
        else profile_id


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
    return {key: ON if key == "web_search" else str(getattr(own, key, "") or getattr(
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


