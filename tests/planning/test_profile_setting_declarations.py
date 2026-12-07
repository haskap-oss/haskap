# tests/planning/test_profile_setting_declarations.py
# Purpose: Checks the agent settings every profile declares: Web search On for every one, and the
#   builder's Interrupts.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.catalog import agent_settings
from harness.runtime import agent_profiles as ap
from harness.runtime import search_settings


def test_every_profile_searches_the_web():
    for definition in ap.PROFILES:
        assert agent_settings.profile_values(definition.id)["web_search"] == agent_settings.ON
        assert search_settings.role_default(definition.id) == agent_settings.ON


def test_the_builder_does_not_ask_questions_by_default():
    assert agent_settings.profile_values("builder")["interrupts"] == "silent"
