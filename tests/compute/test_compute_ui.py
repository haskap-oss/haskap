# tests/compute/test_compute_ui.py
# Purpose: Checks Settings · Compute with This PC's editable limits at desktop and phone widths.
# Used by: pytest browser compute runs; no SSH host or provider is contacted.

from __future__ import annotations

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.planning.test_team_tree_ui import world  # noqa: F401
from tests.support import signin
from tests.support.browser import Page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_this_pc_limits_are_editable(world, tmp_path, width, height):  # noqa: F811
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        signin.open_signed_in(page, world, "/#settings/compute")
        page.js("await until(() => document.getElementById('compute-local'), 30000); return 1")
        got = page.js("""const card = document.getElementById('compute-local');
            return {text: card.innerText, mem: document.getElementById('compute-local-mem_mb').value,
              cpu: document.getElementById('compute-local-cpu_s').value,
              wall: document.getElementById('compute-local-timeout_s').value,
              save: !!document.getElementById('compute-save-local'),
              overflow: document.documentElement.scrollWidth - innerWidth}""")
        assert got["mem"] == "2048" and got["cpu"] == got["wall"] == "1800"
        assert got["save"] is True and "This PC" in got["text"] and "No GPU" in got["text"]
        assert got["overflow"] <= 1
        page.js("document.getElementById('compute-save-local').click();"
                " await until(() => !document.getElementById('compute-save-local').disabled, 15000); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()
