# harness/haskap_agents/colors.py
# Purpose: Each agent's color: the mark beside its messages and on its chip in a group chat (its
#   first letter in a ring of that color), so agents tell apart at a glance. One of PALETTE: the
#   person's choice in its View agent, else one given by its place among the agents listed
#   (spread.agent_ids, Haskap left out: its mark is its logo), so the first agents never share
#   one. The page draws each key in a shade that reads in the light and dark themes
#   (page/new_planner.js: --ac-<key>).
# Used by: harness.haskap_agents.groupchat (here: the conversation's colors), harness.ui.agents_page,
#   harness.ui.agents_routes (the save), tests/haskap_agents/test_colors.py.

from __future__ import annotations

PALETTE = ("amber", "teal", "violet", "rose", "sky", "green", "orange", "fuchsia")


# Returns: Every listed agent's color ({id: key}; Haskap left out).
def all_colors() -> dict[str, str]:
    from harness.haskap_agents import spread
    from harness.runtime import agent_profiles as ap

    try:
        chosen = ap.agent_colors()
    except Exception:  # noqa: BLE001 - an unreadable settings file: the given ones
        chosen = {}
    ids = [a for a in spread.agent_ids() if a != spread.HASKAP]
    return {a: chosen[a] if chosen.get(a) in PALETTE else PALETTE[i % len(PALETTE)]
            for i, a in enumerate(ids)}


# Returns: Agent ``agent_id``'s color ("amber" for one not listed).
def color_of(agent_id: str) -> str:
    return all_colors().get(str(agent_id), PALETTE[0])


# Saves agent ``agent_id``'s color. Errors: ValueError for an agent not listed (or Haskap) or a
#   color not in PALETTE; OSError.
def set_color(agent_id: str, color: str) -> None:
    from harness.runtime import agent_profiles as ap

    if color not in PALETTE:
        raise ValueError(f"{color!r} is not a color")
    if agent_id not in all_colors():
        raise ValueError(f"there is no agent {agent_id!r}")
    ap.set_agent_color(agent_id, color)
