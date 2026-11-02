# tests/ui/test_agent_setting_payloads.py
# Purpose: Checks real profile, workflow and setup payloads render every agent setting with the right source.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.catalog import agent_settings
from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_workflow_pages import _page, _task

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


def test_real_profile_workflow_and_setup_payloads_render_all_settings(journey, tmp_path):
    registry = agent_settings.declarations()
    page = _page(journey, tmp_path)
    try:
        page.size(390, 844)
        page.js("location.hash = '#agent-profiles'; await until(() => document.getElementById('aprow-builder'), 30000); return 1")
        profiles = page.js("""return [...document.querySelectorAll('[data-part=profile-row]')].map(row =>
          [...row.querySelectorAll('[data-part=profile-agent-settings] [data-setting]')]
            .map(chip => chip.dataset.setting))""")
        assert profiles
        assert all(set(keys) == set(registry) and len(keys) == len(registry) for keys in profiles), profiles

        page.js("location.hash = '#workflows/implement'; await until(() => document.getElementById('workflow-implement'), 30000); return 1")
        workflow = page.js("""return [...document.querySelectorAll('[data-part=workflow-team] li[data-key]')].map(row => ({
          agent: row.dataset.key, option: (row.querySelector('.what .dim') || {}).textContent || '',
          settings: [...row.querySelectorAll('[data-setting]')].map(chip =>
            [chip.dataset.setting, chip.dataset.source])}))""")
        assert workflow
        for row in workflow:
            assert {key for key, _source in row["settings"]} == set(registry)
            expected = "workflow" if row["agent"] == "builder" and "As a team" in row["option"] \
                else "profile"
            assert dict(row["settings"])["communication"] == expected

        sid = _task(journey, "check the team settings")
        page.js(f"location.hash = '#setup/{sid}'; await until(() => "
                "document.querySelector('[data-part=team-list]:not([aria-busy=true])'), 60000); return 1")
        setup = page.js("""return [...document.querySelectorAll('[data-part=team-list] [data-part=setup-agent-settings]')]
          .map(group => [...group.querySelectorAll('[data-setting]')].map(chip =>
            [chip.dataset.setting, chip.dataset.source]))""")
        assert setup
        assert all({key for key, _source in row} == set(registry) for row in setup)
        sources = page.js("""return Object.fromEntries(['security-reviewer', 'design-reviewer', 'builder-a'].map(id => {
          const chip = document.querySelector('#agent-' + id + ' [data-setting=communication]');
          return [id, chip ? chip.dataset.source : 'missing']; }))""")
        assert sources == {"security-reviewer": "workflow", "design-reviewer": "workflow",
                           "builder-a": "profile"}, sources
        assert page.js("return document.documentElement.scrollWidth <= innerWidth") is True
        assert page.errors == []
    finally:
        page.close()
