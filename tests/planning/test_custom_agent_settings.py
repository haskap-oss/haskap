# tests/planning/test_custom_agent_settings.py
# Purpose: Checks custom-agent Communication and Interrupts persistence, inheritance, export and import.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness import catalog as cat_mod
from harness.catalog import agent_settings, custom
from tests.planning.test_custom_agents import EXPERIMENTER


def test_custom_agent_settings_round_trip_and_export_import():
    agent = custom.create({**EXPERIMENTER, "communication": "blind", "interrupts": "asks"})
    saved = custom.get(agent.id)
    assert saved.communication == "blind" and saved.interrupts == "asks"
    assert agent_settings.profile_values(agent.id)["communication"] == "blind"
    assert agent_settings.profile_values(agent.id)["interrupts"] == "asks"

    exported = custom.export_agent(agent.id)
    assert exported["agent"]["communication"] == "blind"
    assert exported["agent"]["interrupts"] == "asks"
    imported = custom.import_agent({**exported, "agent": {
        **exported["agent"], "name": "Imported experimenter"}})
    assert imported.communication == "blind" and imported.interrupts == "asks"

    parsed = custom.parse_import({**exported, "agent": {
        **exported["agent"], "communication": "everyone"}})
    assert not parsed["ok"]
    assert any(p["field"] == "communication" for p in parsed["problems"])


def test_empty_custom_values_follow_the_home_profile_and_catalogue_defaults():
    agent = custom.create(EXPERIMENTER)
    assert agent.communication == agent.interrupts == ""
    assert agent_settings.profile_values(agent.id)["communication"] == agent_settings.HANDOFFS
    assert agent_settings.profile_values(agent.id)["interrupts"] == agent_settings.SILENT

    cat = cat_mod.catalog()
    for profile in cat.profiles.values():
        assert profile.communication in agent_settings.TRAITS["communication"].values
        assert profile.interrupts in agent_settings.TRAITS["interrupts"].values
    assert cat.profile("reviewer-security").communication == agent_settings.BLIND
    assert cat.profile("reviewer-architecture").communication == agent_settings.BLIND
    assert custom.builtin_agent("cad-reviewer").communication == agent_settings.HANDOFFS
    assert agent_settings.profile_values("designer")["interrupts"] == agent_settings.ASK
