# harness/catalog/protocols.py
# Purpose: The capabilities of an agent (a person's saved agent, or a built-in profile as a
#   template), their labels in a sentence, and the sentence for an agent none of whose models can
#   do its work.
# Used by: harness.catalog.custom; tests.
#
# Capabilities are harness.catalog.enforcement.CAPABILITIES_SELECTABLE ids: a saved agent's are
# its own; a built-in profile's are derived from its tools, never from its name. No model,
# network or SDK imports.

from __future__ import annotations

from harness.catalog.enforcement import BASES, capabilities_of_tools
from harness.catalog.enforcement import CAPABILITIES_SELECTABLE as CAPS

# The web capability: given only when the run lets the agent search.
WEB = frozenset({"web_access"})


# Returns: The custom agent record (harness.catalog.custom.CustomAgent) agent names, from the
#   catalogue now (a run's snapshot first), or Haskap's own agent in that format
#   (custom.builtin_agent); agent itself when it is one; None otherwise.
def _custom(agent):
    from harness.catalog import custom

    if isinstance(agent, custom.CustomAgent):
        return agent
    if isinstance(agent, str) and agent in custom.BUILTIN_IDS:
        return custom.builtin_agent(agent)
    if isinstance(agent, str) and custom.ID_RE.match(agent):
        from harness import catalog as cat_mod

        return cat_mod.catalog().custom.get(agent)
    return None


# The roles a task's project context is given to (a built-in profile's Project context
# capability).
CONTEXT_ROLES = frozenset({"builder", "security_reviewer", "architecture_reviewer", "synthesizer",
                           "rnd_compare", "test_engineer", "evaluator"})


# Returns: The sentence for an agent none of whose models can do what it needs (lacking:
#   "vision", "tool_calls").
def no_model_sentence(name: str, lacking) -> str:
    words = [w for n, w in (("vision", "reads images"), ("tool_calls", "calls tools"))
             if n in lacking] or ["can do its work"]
    return f"None of {name}'s models {' and '.join(words)}, so it cannot run. Add one in Agents."


# Returns: The capabilities of agent: a custom agent's own (an id, its record or record
#   dict), a built-in profile's derived from its tools, its base and whether its role is
#   given project context (CONTEXT_ROLES); None for an unknown agent.
def capabilities_of(agent) -> frozenset[str] | None:
    if isinstance(agent, dict):
        caps = agent.get("capabilities")
        return frozenset(c for c in caps if isinstance(c, str)) \
            if isinstance(caps, list | tuple) else None
    a = _custom(agent)
    if a is not None:
        return frozenset(a.capabilities)
    if not isinstance(agent, str):
        return None
    from harness import catalog as cat_mod

    cat = cat_mod.catalog()
    p = cat.profiles.get(agent)
    if p is None:
        return None
    ex = BASES.get(p.executor)
    return capabilities_of_tools(p.tools, web=bool(ex and ex.web_when_allowed),
                                 needs=p.model.needs, context=p.role in CONTEXT_ROLES)


# Returns: The labels of capability ids, joined with "and".
def labels(caps) -> str:
    names = [CAPS[c].label if c in CAPS else c for c in sorted(caps, key=_rank)]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


# Returns: The sort key of a capability id: its place in the catalogue.
def _rank(cid: str) -> int:
    order = list(CAPS)
    return order.index(cid) if cid in order else len(order)
