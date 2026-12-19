# tests/ui/test_settings_notice_ui.py
# Purpose: Checks in Chrome that Settings, Models (the spending cap for pay-per-use keys) says
#   which saved values could not be used (and the restricted value used instead).
# Used by: pytest (scripts/run_tests.py collects it).
# The saved files are damaged by hand in the test's own settings folder; the page shows the
# strictest value in the field and the line naming each damaged field above it. The
# connections are simulated (the world fixture of tests/ui/test_stack_ui.py).

from __future__ import annotations

import json

import pytest

from harness import paths
from harness.runtime import request_settings as rs
from harness.runtime import search_settings as ss
from tests.support.browser import CHROME
from tests.ui.test_stack_ui import (
    _page,
    world,  # noqa: F401 - fixture used by name
)

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]


# A damaged spending cap is named on Settings, Models with what is used instead (nothing spent on
# a key until it is saved again); Settings shows no usage limits for plans whatever the old file
# says, and no web search settings.
def test_the_settings_pages_name_damaged_values_and_an_environment_override(
        world, tmp_path, monkeypatch):  # noqa: F811
    from harness.runtime import key_spend_cap as kc

    cfg = paths.config_dir()
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / rs.NAME).write_text(json.dumps({"version": 1, "ceiling": "500", "planning": 80,
                                           "tokens": {"task_limit": -1}}), encoding="utf-8")
    (cfg / kc.NAME).write_text(json.dumps({"version": 1, "usd_per_day": "twenty"}), encoding="utf-8")
    (cfg / ss.NAME).write_text(json.dumps({"version": 1, "enabled": "false",
                                           "limit_per_run": 1e9}), encoding="utf-8")
    page = _page(world, tmp_path, "desktop", "/#settings/models")
    try:
        page.js("await until(() => document.getElementById('key-cap'), 30000); return 1", timeout=60)
        got = page.js("""return {cap: document.getElementById('key-cap').innerText,
                  value: document.getElementById('key-cap-usd').value,
                  limits: !!document.querySelector('#request-ceiling, #token-task-limit, [data-part=request-settings-notice]')}""")
        assert "could not be used" in got["cap"] and "until it is saved again" in got["cap"], got
        assert got["value"] == "0" and not got["limits"], got
        # (Settings has no Web search section now: web search has no search limit.)
        assert not page.js("return !!document.getElementById('ws-limit') || !!document.getElementById('web-search-settings')")
        # Saved again, the cap is in force and the notice goes.
        assert kc.save(20)["ok"]
        page.js("location.hash = '#settings/models'; await new Promise(r => setTimeout(r, 50)); return 1")
        page.reload()
        page.js("await until(() => document.getElementById('key-cap-usd')?.value === '20', 30000); return 1", timeout=60)
        assert "could not be used" not in page.js("return document.getElementById('key-cap').innerText")
    finally:
        page.close()
