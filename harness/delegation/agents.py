# harness/delegation/agents.py
# Purpose: The agents a run declares, and which helpers each one may ask for.
# Used by: harness.agents.sdk_stages, harness.delegation.
#
# A run's definition freezes, at Start, the model and connection of every agent
# that takes part (parameters.agents, harness.workflow.v4): the team's slots
# and, under each lead, the child templates it may instantiate:
#
#     "agents": {
#       "builder-a":    {"profile": "lead-builder", "parent": null,
#                        "chain": [{"route": "glm-coding", "model": "glm-coding/glm-5.3"}]},
#       "builder-a.h1": {"profile": "builder-helper", "parent": "builder-a",
#                        "chain": [{"route": "openai", "model": "openai/gpt-5.6-terra"},
#                                  {"route": "anthropic", "model": "anthropic/claude-sonnet-5"}]},
#     }
#
# A child template is an entry whose parent is set. A lead asks for a helper
# (delegate, assign) and the harness runs it as an instance of one of the
# templates declared under that lead: on that template's own chain (primary
# first, backups when the primary is unavailable or limited), with its own
# credential, capabilities and its kind's permissions. A lead can instantiate
# nothing not declared under it: the run's approval covered the configuration
# it was shown, so anything else is refused (harness.delegation.DelegationTree).
#
# A child may itself be a lead (nested leadership), to the run's depth limit.
# The rule is may_serve(): a helper has its lead's permissions or fewer, so a
# branch's permissions only shrink going down (builder, reviewer or reader,
# then readers only below a reader), and nothing that can edit is ever below a
# reviewer.
#
# This module only reads and checks the declaration. It holds no model,
# connection or credential: a template names a route (a harness.providers
# adapter id) and a model. No model, network or SDK imports.

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, NamedTuple

from harness.review.families import model_family
from harness.runtime.agent_profiles import (
    POSITIONS as MAX_CHAIN,  # an agent's chain: the profile's positions
)

# The team's slots by the engine role that runs in them (the same table as
# harness.workflow.resolve.ROLE_SLOTS, with the specialists' and the
# planner's slots; tests/delegation/test_delegation_agents.py holds the two to each
# other).
ROLE_SLOTS: dict[str, tuple[str, ...]] = {
    "builder": ("builder-a", "builder-b"),
    "rnd_compare": ("research",),
    "synthesizer": ("coordinator",),
    "security_reviewer": ("security-reviewer",),
    "architecture_reviewer": ("design-reviewer",),
    "dependency_check": ("dependency-check",),
    "escalation": ("escalation",),
    "planner": ("planner",),
    "spec": ("spec",),
    "test_engineer": ("test-engineer",),
    "evaluator": ("evaluator",),
    "documentation": ("documentation",),
}


# One link of an agent's chain: a connection and a model on it.
class Entry(NamedTuple):
    route: str
    model: str

    # Returns: The model's training family (harness.review.families).
    @property
    def family(self) -> str:
        return model_family(self.model)

    # Returns: "subscription" for a plan's connection, "api" for any other
    #   (including an unknown route).
    @property
    def billing(self) -> str:
        from harness import providers

        a = providers.adapter(self.route)
        return "subscription" if a is not None and a.route == providers.SUBSCRIPTION else "api"

    # Returns: What the entry's usage is counted against and gated by: its route
    #   id (one account per plan route, or the API connection).
    @property
    def account(self) -> str:
        return self.route

    # Returns: The entry as a dict with its family.
    def view(self) -> dict:
        return {"route": self.route, "model": self.model, "family": self.family}


# One declared agent: a team slot, or a child template under a lead. kind is
# its permissions ("builder", "reviewer", "reader", or "" when unknown); role
# is the engine role the run bills it as.
@dataclass(frozen=True)
class Template:
    id: str
    profile: str
    parent: str
    chain: tuple[Entry, ...]
    # What it may do as a helper, and what its own helpers may at most:
    # ``builder``, ``reviewer`` or ``reader`` (harness.delegation.PERMISSIONS);
    # "" when unknown.
    kind: str
    lead: bool
    helper: bool
    # The engine role its profile runs as (``builder`` for a Lead Builder,
    # ``helper`` for a helper profile): the role the run's billing routes name
    # for it, beside the model.
    role: str = ""
    edited: bool = False

    # Returns: The first entry of its chain.
    @property
    def primary(self) -> Entry:
        return self.chain[0]

    # Returns: The template as a dict.
    def view(self) -> dict:
        return {"id": self.id, "profile": self.profile, "parent": self.parent,
                "kind": self.kind, "lead": self.lead,
                "chain": [e.view() for e in self.chain]}


# Returns: True when an agent with permissions child may work for a lead with
#   lead's: the same, or "reader" (which only reads). Never more.
def may_serve(child: str, lead: str) -> bool:
    return bool(child) and bool(lead) and (child == lead or child == "reader")


# Returns: The permissions an agent of this profile has and gives its helpers:
#   its engine role's (harness.delegation.PERMISSIONS, or role's when given: the
#   slot it fills); for a helper profile, those of the lead profile that lists it as
#   a child (for Haskap's own helpers, agent_profiles.SYSTEM_HELPERS, of the agent it
#   works for); for a custom agent, those, or "reader" when its capabilities hold
#   neither Edit files nor Run commands (harness.catalog.protocols.helper_kind);
#   "" for an unknown profile.
def kind_of(profile_id: str, role: str = "") -> str:
    from harness.delegation import PERMISSIONS
    from harness.runtime import agent_profiles

    d = agent_profiles.definition(profile_id)
    if d is None:
        return ""
    if profile_id in agent_profiles.SYSTEM_HELPERS:
        return kind_of(agent_profiles.SYSTEM_HELPERS[profile_id][0])
    if d.helper:
        for lead in agent_profiles.PROFILES:
            if profile_id in lead.children:
                return kind_of(lead.id)
        return ""
    kind = PERMISSIONS.get(role or d.role) or ""
    if d.custom and kind:
        from harness.catalog import protocols

        mine = protocols.helper_kind(protocols.capabilities_of(profile_id) or (), kind)
        return mine if mine == "reader" else kind
    return kind


# Returns: The permissions an agent of profile_id has as a helper of a lead whose own are
#   lead_kind: a custom agent's from its capabilities (protocols.helper_kind), any other's
#   its profile's (kind_of).
def child_kind(profile_id: str, lead_kind: str) -> str:
    from harness.runtime import agent_profiles

    d = agent_profiles.BY_ID.get(profile_id)
    if d is not None and d.custom:
        from harness.catalog import protocols

        return protocols.helper_kind(protocols.capabilities_of(profile_id) or (), lead_kind)
    return kind_of(profile_id)


# Returns: An Entry from a {route, model} mapping, or None when either is
#   missing.
def _entry(raw: Any) -> Entry | None:
    if not isinstance(raw, Mapping):
        return None
    route, model = str(raw.get("route") or "").strip(), str(raw.get("model") or "").strip()
    return Entry(route, model) if route and model else None


# The declared agents of a run, by id, in declaration order.
class Roster:
    # Reads every well-formed entry of parameters.agents; one with no valid chain
    # or an unknown profile is left out (problems() reports it). A nested agent's
    # role is "helper" whatever its profile (chain.role_of()); its kind stays its
    # profile's.
    def __init__(self, agents: Mapping[str, Any]):
        from harness.agents.chain import role_of as chain_role_of
        from harness.runtime import agent_profiles

        self.templates: dict[str, Template] = {}
        customs: list[str] = []
        for aid, raw in (agents or {}).items():
            if not isinstance(raw, Mapping):
                continue
            chain = tuple(e for e in (_entry(x) for x in raw.get("chain") or ()) if e is not None)
            profile = str(raw.get("profile") or "")
            d = agent_profiles.definition(profile)
            if not chain or d is None:
                continue
            parent = str(raw.get("parent") or "")
            # The engine role the run bills it as (``chain.role_of``): a nested
            # agent is a helper, whatever its profile; ``kind`` (its permissions)
            # stays its profile's, so a nested reviewer still only reads.
            role = chain_role_of(str(aid), profile, parent or None)
            self.templates[str(aid)] = Template(
                id=str(aid), profile=profile, parent=parent, chain=chain,
                kind=kind_of(profile, "" if parent else role), lead=d.lead, helper=d.helper,
                role=role, edited=bool(raw.get("edited")))
            if d.custom and parent:
                customs.append(str(aid))
        # A custom agent declared as a helper has its lead's permissions, or a reader's
        # without Edit files and Run commands (protocols.helper_kind).
        for aid in customs:
            t = self.templates[aid]
            up = self.templates.get(t.parent)
            lead = up.kind if up is not None else ""
            self.templates[aid] = dataclasses.replace(
                t, kind=child_kind(t.profile, lead) if lead else "")

    # Returns: The roster a definition's parameters declare, or None when they
    #   declare no agents (no helper is offered then).
    @classmethod
    def of(cls, params: Mapping | None) -> Roster | None:
        agents = (params or {}).get("agents")
        return cls(agents) if isinstance(agents, Mapping) else None

    # Returns: The template agent_id, or None.
    def get(self, agent_id: str) -> Template | None:
        return self.templates.get(agent_id)

    # Returns: The templates declared under parent_id, in declaration order.
    def children(self, parent_id: str) -> list[Template]:
        return [t for t in self.templates.values() if t.parent and t.parent == parent_id]

    # Returns: True when agent_id is offered the delegate tool: it is a lead, or
    #   helpers are declared under it.
    def may_ask(self, agent_id: str) -> bool:
        t = self.get(agent_id)
        return t is not None and (t.lead or bool(self.children(agent_id)))

    # Returns: How many parents are above agent_id (0 for a team slot); -1 when
    #   the parents loop or name nobody.
    def depth_of(self, agent_id: str) -> int:
        depth, seen, cur = 0, set(), self.get(agent_id)
        while cur is not None and cur.parent:
            if cur.id in seen:
                return -1
            seen.add(cur.id)
            cur = self.get(cur.parent)
            depth += 1
            if cur is None:
                return -1
        return depth

    # Returns: What a lead is told of the helpers it may ask for: each one's id and
    #   profile name, never a model or a connection.
    def helpers_text(self, agent_id: str) -> str:
        from harness.runtime import agent_profiles

        out = []
        for t in self.children(agent_id):
            d = agent_profiles.BY_ID.get(t.profile)
            out.append(f'- "{t.id}": {d.name if d else t.profile}'
                       + (" (leads helpers of its own)" if t.lead else ""))
        return "\n".join(out)


# Returns: The team slot a role call belongs to: a declared top-level builder
#   id itself, a builder's slot by its position in config.builders, any other
#   role's first slot; "" when it has none.
def agent_of(role: str, builder_id: str, config, roster: Roster) -> str:
    if builder_id and roster.get(builder_id) is not None and not roster.get(builder_id).parent:
        return builder_id
    slots = ROLE_SLOTS.get(role, ())
    if role == "builder":
        ids = [b.id for b in getattr(config, "builders", ())]
        if builder_id in ids:
            i = ids.index(builder_id)
            return slots[i] if i < len(slots) else ""
        return slots[0] if len(ids) <= 1 and slots else ""
    return slots[0] if slots else ""


# Checks a parameters.agents declaration as far as delegation is concerned
# (not whether a connection is usable now).
# Returns: (path, message) pairs: unknown profiles; chains that are not 1 to
#   MAX_CHAIN valid, known and unique entries; a helper profile with no parent;
#   a parent that is not declared or not a lead; a child with more permissions
#   than its lead; parents that loop; depth beyond max_depth.
def problems(agents: Any, *, max_depth: int | None = None) -> list[tuple[str, str]]:
    from harness import providers
    from harness.runtime import agent_profiles

    if agents is None:
        return []
    if not isinstance(agents, Mapping):
        return [("parameters.agents", "must map each agent's id to its profile, parent and chain")]
    out: list[tuple[str, str]] = []
    for aid, raw in agents.items():
        path = f"parameters.agents.{aid}"
        if not isinstance(raw, Mapping):
            out.append((path, "must be an object with a profile, a parent and a chain"))
            continue
        d = agent_profiles.BY_ID.get(str(raw.get("profile") or ""))
        if d is None:
            from harness.catalog.custom import removed_sentence

            out.append((f"{path}.profile", removed_sentence(raw.get("profile"))
                        or f"{raw.get('profile')!r} is not an agent profile"))
        chain = raw.get("chain")
        if not isinstance(chain, list) or not 1 <= len(chain) <= MAX_CHAIN:
            out.append((f"{path}.chain", f"must list 1 to {MAX_CHAIN} choices, the primary first"))
        else:
            seen = set()
            for i, e in enumerate(chain):
                ent = _entry(e)
                if ent is None:
                    out.append((f"{path}.chain[{i}]", "must name a route and a model"))
                elif providers.adapter(ent.route) is None:
                    out.append((f"{path}.chain[{i}].route", f"{ent.route!r} is not a connection"))
                elif ent in seen:
                    out.append((f"{path}.chain[{i}]", "is already in this chain"))
                else:
                    seen.add(ent)
        parent = raw.get("parent")
        if d is not None and d.helper and not parent:
            out.append((f"{path}.parent", f"{d.name} works for a lead; name the lead it is under"))
        if not parent:
            continue
        up = agents.get(parent)
        if not isinstance(up, Mapping):
            out.append((f"{path}.parent", f"{parent!r} is not a declared agent"))
            continue
        pd = agent_profiles.BY_ID.get(str(up.get("profile") or ""))
        if d is None or pd is None:
            continue
        # A custom agent at the top leads only in a slot its workflow has lead
        # (harness.workflow.agents.check says which); its helpers then have its
        # permissions or fewer, like a built-in lead's.
        top_custom = pd.custom and not up.get("parent")
        if not (pd.lead or top_custom):
            out.append((f"{path}.parent",
                        f"{pd.name} does not lead helpers, so nothing can be declared under it"))
            continue
        from harness.agents.chain import role_of as chain_role_of

        lead_kind = kind_of(pd.id, chain_role_of(str(parent), pd.id) if top_custom else "")
        if not may_serve(child_kind(d.id, lead_kind), lead_kind):
            # Which profiles a lead may have is the team's to say
            # (harness.workflow.agents); what a helper may do is its lead's
            # permissions or fewer, whatever the team says.
            out.append((f"{path}.profile",
                        (f"{d.name} cannot work for {pd.name}: a helper has its lead's "
                         "permissions or fewer, never more")))
    roster = Roster({k: v for k, v in agents.items() if isinstance(v, Mapping)})
    for aid in roster.templates:
        depth = roster.depth_of(aid)
        if depth < 0:
            out.append((f"parameters.agents.{aid}.parent", "the parents form a loop"))
        elif max_depth is not None and depth > max_depth:
            out.append((f"parameters.agents.{aid}",
                        f"is {depth} levels below a team slot, but the run allows {max_depth}"))
    return out
