# tests/ui/test_builtin_agents_ui.py
# Purpose: Checks a built-in agent's saved Downloads (applied as saved; no page edits it now) and
#   the declared defaults (Documentation Offline, the Evaluator Open).
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server on the stand-ins (the journey fixture of tests/conftest.py) with its own
# isolated configuration. No model request is sent.

from __future__ import annotations


# Built-ins have the shared Downloads setting, not the retired Network switch. A saved choice
# (through the store: no page edits it now) is what the server reports, after a fresh read too;
# Documentation's declared default is Offline and the Evaluator's is Open.
def test_built_in_agents_use_shared_downloads_with_their_profile(journey):
    from harness.runtime import search_settings
    from tests.planning.test_agent_profiles_ui import view_of

    assert search_settings.save_profile_settings("builder", {"downloads": "registries"})["ok"]
    assert search_settings.current().trait_of("builder", "downloads") == "registries"
    for _ in range(2):
        b = view_of(journey, "builder")
        assert b["agent_settings"]["downloads"]["value"] == "registries" and "network" not in b
    assert view_of(journey, "documentation")["agent_settings"]["downloads"]["value"] == "offline"
    assert view_of(journey, "evaluator")["agent_settings"]["downloads"]["value"] == "open"
