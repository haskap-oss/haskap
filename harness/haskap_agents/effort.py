# harness/haskap_agents/effort.py
# Purpose: How hard an agent thinks before it answers in a conversation: its reasoning effort,
#   sent with each of its turns where its connection's pinned client takes one
#   (harness.runtime.role_setup.ROUTE_EFFORT: Claude Code --effort, Codex turn/start effort, the
#   Copilot CLI's --reasoning-effort). Agents have no setting of their own for it: they mirror the
#   effort chosen for Haskap in that conversation, in the chat box's model menu (Conversation's
#   "effort"), read at each turn:
#     none chosen (Default)   what the agent's kind of work calls for (role_setup.effort_for on
#             the profile of its work, spread.GUEST_WORK: critique and review are "deep", high on
#             Claude and medium on ChatGPT; a saved agent's answers are "standard", medium);
#     a level, "low" to "max"   that level.
#   An agent can be on any model of its list, so a level its model does not take (the levels its
#   client listed for that model, harness.providers.client_models.efforts, else its route's) is
#   sent as the nearest lower one it does (_fit). A connection that takes no effort setting (Kimi
#   Code, the GLM Coding Plan) uses its own default either way. Runs are not changed by it: each
#   step's tool sends its own settings, as it does without Haskap.
# Used by: harness.haskap_agents.groupchat (each agent's turn), harness.haskap_agents.helpers,
#   tests/haskap_agents/test_effort.py.

from __future__ import annotations

# Every level a client may take, lowest first (the order _fit steps down in).
SCALE = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


# Returns: ``chosen`` as route ``route``'s client takes it for ``model``: itself when listed for
#   the model (client_models.efforts, else the route's levels), else the nearest lower level that
#   is; None when none is (the client's own default).
def _fit(chosen: str, route: str, model: str) -> str | None:
    from harness.providers import client_models
    from harness.runtime import role_setup

    takes = role_setup.ROUTE_EFFORT.get(route)
    if takes is None:
        return None
    if route == "claude-code" and not model.startswith(("anthropic/", "claude-")):
        return None
    try:
        listed = client_models.efforts(route, model)
    except Exception:  # noqa: BLE001 - an unreadable list: the route's levels
        listed = None
    from harness.catalog import capabilities

    accepted = set(listed or capabilities.route(route).effort_levels)
    if chosen not in SCALE:
        return None
    for lv in reversed(SCALE[:SCALE.index(chosen) + 1]):
        if lv in accepted:
            return lv
    return None


# Returns: The effort to send with one turn of agent ``agent_id`` on ``connection`` ("route/model")
#   in a conversation whose effort is ``chosen`` (the chat box's; None or "" for Default), or None
#   for the connection's own default: on Default as its work calls for, else the level chosen, each
#   as its model takes it (_fit).
def for_turn(agent_id: str, connection: str, chosen: str | None = None) -> str | None:
    from harness.haskap_agents import spread
    from harness.runtime import role_setup

    route, _, model = str(connection or "").partition("/")
    if not route or not model:
        return None
    if not chosen or chosen == "auto":
        chosen = role_setup.effort_for(spread.GUEST_WORK.get(str(agent_id), ""), route, model)
        if chosen is None:
            return None
    return _fit(chosen, route, model)
