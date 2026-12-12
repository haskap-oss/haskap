# harness/haskap_agents/acting.py
# Purpose: How each agent takes part in group chats (its View agent on Agents and workflows, beside
#   Spread models; the page's one control sets every agent at once: set_all). Three levels:
#     ask   (the default) it speaks when the person @mentions it; when something lands in its
#           area it asks first, "Critic has something to add", with Let it speak and Not now.
#     join  it joins in on its own when something lands in its area.
#     team  it joins in, and works with the others: it may @mention another agent in the chat to
#           ask it something ("@researcher, check this"), which then answers, and @you to get the
#           person's attention (a "needs you" notification) when the agents agree or the person
#           must decide.
#   Haskap has two: ask (it asks before it replies to the agents' points and revises the plan
#   from them: Let Haskap reply, Not now) and join (it replies as it sees fit). An agent the
#   person @mentions always answers.
# Used by: harness.haskap_agents.groupchat (_turns, brief, reply_to_guests, allow),
#   harness.ui.agents_page (the controls), harness.ui.agents_routes (their saves, the control for
#   all), tests/haskap_agents/test_acting.py.

from __future__ import annotations

HASKAP = "haskap"
LEVELS = ("ask", "join", "team")
HASKAP_LEVELS = ("ask", "join")
DEFAULT = "ask"


# Returns: Agent ``agent_id``'s level ("ask" when unset, unknown, or the settings cannot be read;
#   Haskap's at most "join").
def level(agent_id: str) -> str:
    from harness.runtime import agent_profiles as ap

    try:
        got = ap.acting_agents().get(str(agent_id), DEFAULT)
    except Exception:  # noqa: BLE001 - an unreadable settings file: it asks first
        got = DEFAULT
    ok = HASKAP_LEVELS if agent_id == HASKAP else LEVELS
    return got if got in ok else ("join" if agent_id == HASKAP and got == "team" else DEFAULT)


# Returns: Whether agent ``agent_id`` speaks on its own (join or team).
def on(agent_id: str) -> bool:
    return level(agent_id) != "ask"


# Returns: Whether agent ``agent_id`` works with the others (team): it may @mention them and you.
def team(agent_id: str) -> bool:
    return level(agent_id) == "team"


# Returns: Every listed agent's level: {"agents": {id: level}} (spread.agent_ids' order).
def state() -> dict:
    from harness.haskap_agents import spread

    return {"agents": {a: level(a) for a in spread.agent_ids()}}


# Saves agent ``agent_id``'s level. Errors: ValueError for an agent that is not one or a level
#   that is not one of its; OSError.
def set_level(agent_id: str, value: str) -> None:
    from harness.haskap_agents import spread
    from harness.runtime import agent_profiles as ap

    if agent_id not in spread.agent_ids():
        raise ValueError(f"there is no agent {agent_id!r}")
    if value not in (HASKAP_LEVELS if agent_id == HASKAP else LEVELS):
        raise ValueError(f"{value!r} is not a level for {agent_id}")
    ap.set_acting_agents({agent_id: value})


# The control for all: sets every listed agent's level to ``value`` (Haskap's to join for team).
#   Returns: state().  Errors: ValueError for a level that is not one.
def set_all(value: str) -> dict:
    from harness.haskap_agents import spread
    from harness.runtime import agent_profiles as ap

    if value not in LEVELS:
        raise ValueError(f"{value!r} is not a level")
    ap.set_acting_agents({a: ("join" if a == HASKAP and value == "team" else value)
                          for a in spread.agent_ids()})
    return state()
