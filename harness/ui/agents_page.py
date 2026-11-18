# harness/ui/agents_page.py
# Purpose: What Agents and workflows shows that no other answer has: the agents that join
#   conversations (each with its @ handle and its maker), for the composer's @ list.
# Used by: harness.ui.server (GET /api/agents/joiners), page/composer.js.

from __future__ import annotations

# Haskap's own agents are made by Haskap OSS; a person's are by their GitHub user.
MAKER = "@haskap-oss"


# Returns: The @ handle a conversation knows guest ``g`` by: its name when it is one word
#   (@Critic), else its id (@red-team), the two names groupchat.mentioned matches.
def handle_of(g) -> str:
    return g.name if len(g.name.split()) == 1 else g.id


# Returns: {"agents": [{"id", "name", "handle", "by", "does"}]}: every agent that joins a
#   conversation when it is @mentioned (harness.haskap_agents.groupchat.GUESTS).
def joiners() -> dict:
    from harness.haskap_agents import groupchat

    return {"agents": [{"id": g.id, "name": g.name, "handle": handle_of(g), "by": MAKER,
                        "does": g.does} for g in groupchat.GUESTS.values()]}
