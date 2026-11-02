# tests/support/chain_billing.py
# Purpose: A run's billing frame as a definition with per-agent chains makes it, for role calls outside a full run.
# Used by: tests/delegation/test_delegation_routes.py, tests/delegation/test_delegation_runner.py,
#   tests/delegation/test_glm_delegation.py, tests/planning/test_team_tree_ui.py,
#   tests/delegation/test_delegation_paths.py and 8 other test modules.
# Every call runs on its agent's chain entry (harness.agents.chain), the one routing a run has: a
# test that wants a role on a subscription gives that role a chain whose entry is the subscription,
# never a run-level usage policy.
#     billing(("builder", "chatgpt", "openai/gpt-6"), ("security_reviewer", "anthropic", "anthropic/claude-sonnet-5"))
# Each (engine role, route, model) adds an entry, in order, to that role's agent (the team slot its
# role stands for: ROLE_AGENTS, builder-a for a builder, the role itself otherwise); `agents` gives
# a full parameters.agents instead.

from __future__ import annotations

from pathlib import Path

from harness.agents import chain as chain_mod
from harness.runtime import agent_profiles as ap
from harness.subscription import policy


# A profile that plays `role` (the first such; helpers may inherit from their lead).
# Errors: KeyError when no profile plays it.
def profile_for(role: str) -> str:
    for d in ap.PROFILES:
        if d.role == role and (d.helper or (not d.variant_of and not d.lead)):
            return d.id
    raise KeyError(role)


# The parameters.agents for `entries`: each (role, route, model) appended to its agent's chain.
def agents_for(*entries: tuple[str, str, str]) -> dict:
    out: dict[str, dict] = {}
    for role, route, model in entries:
        aid = "builder-a" if role == "builder" else chain_mod.ROLE_AGENTS.get(role, role)
        a = out.setdefault(aid, {"profile": profile_for(role), "parent": None, "edited": False,
                                 "chain": []})
        a["chain"].append({"route": route, "model": model})
    return out


# A RunBilling made from a definition with these agents (or `agents`), the API allowance approved
# when `allowance` is non-zero.
# Returns: the billing, with `audit` and `kimi_via` set.
def billing(*entries: tuple[str, str, str], agents: dict | None = None, allowance: float = 0.0,
            run_dir: Path | None = None, audit=None, kimi_via: str = "") -> policy.RunBilling:
    params = {"agents": agents if agents is not None else agents_for(*entries),
              "run_usd": allowance, "allowance_approved": allowance if allowance else False}
    b = policy.RunBilling.from_definition({"parameters": params}, run_dir)
    b.audit, b.kimi_via = audit, kimi_via
    return b
