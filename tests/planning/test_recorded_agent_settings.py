# tests/planning/test_recorded_agent_settings.py
# Purpose: Checks that missing historical agent-setting records are not recomputed from current profiles.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.catalog import agent_settings
from harness.runtime import search_settings


def test_old_run_without_effective_settings_does_not_inherit_current_profile_edits():
    params = {"agents": {"builder-a": {"profile": "builder"}}}
    search_settings.save_profile("builder", "off")
    assert agent_settings.recorded(params) == {}


def test_new_run_records_the_effective_values_at_start():
    search_settings.save_profile("builder", "auto")
    params = agent_settings.attach({"agents": {"builder-a": {"profile": "builder"}}})
    search_settings.save_profile("builder", "off")
    row = agent_settings.recorded(params)["builder-a"]
    # (Web search is On for every agent: no per-agent choice, 2026-11-20.)
    assert row["web_search"] == agent_settings.ON
    assert row["communication"] == agent_settings.HANDOFFS
    assert row["interrupts"] == agent_settings.SILENT
