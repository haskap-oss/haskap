# tests/ui/test_settings_notice_ui.py
# Purpose: Checks in Chrome that Settings > Execution and Settings > Web search say which saved
#   values could not be used (and the restricted value used instead), and that a settings
#   variable in the server's environment overrides the saved values.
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


# Damaged request, token and web search values are named on their cards with the value used
# instead, the fields show those strict values, and the web search switch shows off; then a
# settings variable set in the server's environment is said to override the saved values.
def test_the_settings_pages_name_damaged_values_and_an_environment_override(
        world, tmp_path, monkeypatch):  # noqa: F811
    cfg = paths.config_dir()
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / rs.NAME).write_text(json.dumps({"version": 1, "ceiling": "500", "planning": 80,
                                           "tokens": {"task_limit": -1}}))
    (cfg / ss.NAME).write_text(json.dumps({"version": 1, "enabled": "false",
                                           "limit_per_run": 1e9}))
    page = _page(world, tmp_path, "desktop", "/#settings/execution")
    try:
        page.js("await until(() => document.getElementById('token-task-limit') && "
                "document.getElementById('request-ceiling'), 30000); return 1", timeout=60)
        got = page.js("""const t = s => (document.querySelector(s) || {}).innerText || '';
          return {req: t('[data-part=request-settings-notice]'), tok: t('[data-part=token-settings-notice]'),
                  ceiling: document.getElementById('request-ceiling').value,
                  planning: document.getElementById('request-planning').value,
                  task: document.getElementById('token-task-limit').value}""")
        assert '"Most a run can be given" is not a whole number from 10 to 10000, so 10 is used' \
            in got["req"]
        assert "Model requests per conversation" not in got["req"], "the valid field is not named"
        assert "500,000 is used" in got["tok"]
        assert (got["ceiling"], got["planning"], got["task"]) == ("10", "80", "500,000")
        page.js("location.hash = '#settings/search'; await until(() => "
                "document.getElementById('ws-enabled'), 30000); return 1", timeout=60)
        ws = page.js("""return {notice: (document.querySelector('[data-part=web-search-notice]') || {}).innerText || '',
                  on: document.getElementById('ws-enabled').checked, limit: document.getElementById('ws-limit').value}""")
        assert '"Allow agents to search the web" is not on or off, so off is used' in ws["notice"]
        assert '"Searches per run"' in ws["notice"] and ws["on"] is False and ws["limit"] == "1"
        # The server's environment hands it other request settings: the card says they win.
        assert rs.save({"ceiling": 600})["ok"]
        monkeypatch.setenv(rs.ENV, json.dumps({"ceiling": 40}))
        page.js("location.hash = '#settings/execution'; await until(() => "
                "document.querySelector('[data-part=request-settings-notice]'), 30000); return 1",
                timeout=60)
        env = page.js("return {notice: document.querySelector('[data-part=request-settings-notice]').innerText,"
                      " ceiling: document.getElementById('request-ceiling').value}")
        assert rs.ENV in env["notice"] and "in force instead of the saved ones" in env["notice"]
        assert env["ceiling"] == "40"
        assert json.loads((cfg / rs.NAME).read_text())["ceiling"] == 600
    finally:
        page.close()
