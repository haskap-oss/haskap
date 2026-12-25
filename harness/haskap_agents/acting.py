# harness/haskap_agents/acting.py
# Purpose: How agents take part in group chats. There is no setting of its own for it: it follows
#   the approval mode (harness.runtime.approval_settings: the chip in the chat box and Settings,
#   one mode for every chat and run), read when something happens, so the mode in force then
#   counts:
#     Ask (the default)  an agent speaks when the person @mentions it; when something lands in
#                        its area it asks first, "Critic has something to add", with Let it speak
#                        and Not now. Haskap asks before it replies to the agents' points and
#                        revises the plan from them (Let Haskap reply, Not now).
#     Checks pass        agents join in by themselves when something lands in their area; Haskap
#                        still asks, as it does before it changes a run's plan in this mode.
#     Full auto          they join in and work with the others: an agent may @mention another in
#                        the chat to ask it something ("@reviewer, check this"), which then
#                        answers, and @you to get the person's attention (a "needs you"
#                        notification); Haskap replies and revises the plan itself.
#   An agent the person @mentions always answers, in every mode. Whether an agent that is not in
#   the chat may join it follows the same mode (harness.haskap_agents.places).
# Used by: harness.haskap_agents.groupchat (_turns, brief, reply_to_guests, allow),
#   harness.haskap_agents.places, tests/haskap_agents/test_acting.py.

from __future__ import annotations

HASKAP = "haskap"
# What an agent, and Haskap, does on its own in each approval mode.
AGENTS = {"ask": "ask", "auto_checks": "join", "full_auto": "team"}
HASKAPS = {"ask": "ask", "auto_checks": "ask", "full_auto": "join"}


# Returns: The approval mode in force now ("ask" when it cannot be read).
def mode() -> str:
    from harness.runtime import approval_settings

    try:
        return str(approval_settings.current()["mode"])
    except Exception:  # noqa: BLE001 - an unreadable settings file: the strictest mode
        return "ask"


# Returns: How agent ``agent_id`` takes part now: "ask", "join" or "team" (Haskap: "ask" or
#   "join").
def level(agent_id: str) -> str:
    return (HASKAPS if agent_id == HASKAP else AGENTS).get(mode(), "ask")


# Returns: Whether agent ``agent_id`` speaks on its own (join or team).
def on(agent_id: str) -> bool:
    return level(agent_id) != "ask"


# Returns: Whether agent ``agent_id`` works with the others (team): it may @mention them and you.
def team(agent_id: str) -> bool:
    return level(agent_id) == "team"
