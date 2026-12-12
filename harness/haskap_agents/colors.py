# harness/haskap_agents/colors.py
# Purpose: Each agent's color: the mark beside its messages and on its chip in a group chat (its
#   first letter, or its picture, in a ring of that color, and its message's edge), so agents tell
#   apart at a glance. The person's choice in its View agent (one of PALETTE, or any color as
#   "#rrggbb"), else one given by its place among the agents listed (spread.agent_ids, Haskap left
#   out: its mark is its logo): the first ones PALETTE's, the next ones hues spread around the
#   wheel (auto_color), so no two of the first agents share one, however many there are. The page
#   mixes every color with the theme's ink, so it reads in light and dark themes alike
#   (page/new_planner.js: --ac-<key>, agentColorCss).
# Used by: harness.haskap_agents.groupchat (here: the conversation's colors), harness.ui.agents_page,
#   harness.ui.agents_routes (the save), tests/haskap_agents/test_colors.py.

from __future__ import annotations

import colorsys
import re

PALETTE = ("amber", "teal", "violet", "rose", "sky", "green", "orange", "fuchsia")
HEX = re.compile(r"^#[0-9a-f]{6}$")


# Returns: The color given to the agent at place ``i`` past PALETTE ("#rrggbb"): hues stepped by
#   the golden angle from one between PALETTE's, so each new one lands in the widest gap left,
#   at one saturation and lightness the page's mix with the theme's ink keeps readable.
def auto_color(i: int) -> str:
    h = (12.0 + 137.508 * i) % 360.0
    r, g, b = colorsys.hls_to_rgb(h / 360.0, 0.46, 0.62)
    return "#" + "".join(f"{round(x * 255):02x}" for x in (r, g, b))


# Returns: Whether ``color`` is one an agent may have: a PALETTE name or "#rrggbb".
def valid(color: str) -> bool:
    return color in PALETTE or bool(HEX.match(str(color or "")))


# Returns: Every listed agent's color ({id: key}; Haskap left out).
def all_colors() -> dict[str, str]:
    from harness.haskap_agents import spread
    from harness.runtime import agent_profiles as ap

    try:
        chosen = ap.agent_colors()
    except Exception:  # noqa: BLE001 - an unreadable settings file: the given ones
        chosen = {}
    ids = [a for a in spread.agent_ids() if a != spread.HASKAP]
    n = len(PALETTE)
    return {a: chosen[a] if valid(chosen.get(a, "")) else
            (PALETTE[i] if i < n else auto_color(i - n)) for i, a in enumerate(ids)}


# Returns: Agent ``agent_id``'s color ("amber" for one not listed).
def color_of(agent_id: str) -> str:
    return all_colors().get(str(agent_id), PALETTE[0])


# Saves agent ``agent_id``'s color (a PALETTE name or "#rrggbb", any case). Errors: ValueError for
#   an agent not listed (or Haskap) or a color that is neither; OSError.
def set_color(agent_id: str, color: str) -> None:
    from harness.runtime import agent_profiles as ap

    color = str(color or "").strip().lower()
    if not valid(color):
        raise ValueError(f"{color!r} is not a color")
    if agent_id not in all_colors():
        raise ValueError(f"there is no agent {agent_id!r}")
    ap.set_agent_color(agent_id, color)
