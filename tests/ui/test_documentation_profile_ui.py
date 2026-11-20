# tests/ui/test_documentation_profile_ui.py
# Purpose: Checks the Documentation agent's saved models through the server: a primary with three
#   ordered backups is stored in that order and read back, and clearing it (the store's clear)
#   touches no other agent. (Its editor page, which drew this, is gone; View agent's Change sets
#   only the primary: tests/ui/test_view_agent_model_ui.py.)
# Used by: pytest (scripts/run_tests.py collects it).
# The server runs in this process on the stand-ins; the connections are local records.

from __future__ import annotations

from harness.runtime import agent_profiles as ap
from tests.planning.test_agent_profiles_ui import (  # noqa: F401 - fixture used by name
    OPUS,
    SOL,
    SONNET,
    TERRA,
    call,
    chain_of,
    journey,
    stored,
    view_of,
)


# The Documentation profile saves a primary and three backups in the order given, reads back the
# same, and clears; no other profile changes.
def test_the_documentation_profile_saves_a_primary_with_three_ordered_backups_and_clears(journey):  # noqa: F811
    others = stored()
    v = view_of(journey, "documentation")
    assert v["saved"] is None and "Markdown documentation" in (v.get("purpose") or ""), v
    status, out = call(journey, "PUT", "/api/agent-profiles/documentation",
                       {"primary": SONNET, "backups": [SOL, OPUS, TERRA]})
    assert status == 200 and out["ok"]
    assert chain_of("documentation") == [SONNET, SOL, OPUS, TERRA]
    names = [c.get("name") for c in view_of(journey, "documentation")["chain"]]
    assert names == ["Claude Sonnet 5", "GPT-5.6 Sol", "Claude Opus 5", "GPT-5.6 Terra"], names
    assert 3 <= ap.MAX_BACKUPS
    ap.clear("documentation")
    assert chain_of("documentation") == [] and view_of(journey, "documentation")["saved"] is None
    assert stored() == others, "only this agent changed"
