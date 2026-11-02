# tests/planning/test_profile_setting_declarations.py
# Purpose: Checks that Web-search defaults come from agent catalogue declarations rather than a role table.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.catalog import agent_settings
from harness.runtime import agent_profiles as ap
from harness.runtime import search_settings


def test_every_profile_web_search_default_is_declared_in_its_home_catalogue_entry():
    for definition in ap.PROFILES:
        declared = agent_settings.declared_web_search(definition.id)
        assert declared in search_settings.MODES
        assert search_settings.role_default(definition.id) == declared
    assert agent_settings.declared_web_search("reviewer-security") == search_settings.OFF
    assert agent_settings.declared_web_search("reviewer-architecture") == search_settings.OFF
    assert agent_settings.declared_web_search("cad-reviewer") == search_settings.OFF
    assert agent_settings.declared_web_search("designer") == search_settings.AUTO


def test_cad_builder_keeps_its_existing_question_capability():
    assert agent_settings.profile_values("cad-builder")["interrupts"] == "asks"
    assert agent_settings.profile_values("builder")["interrupts"] == "silent"
