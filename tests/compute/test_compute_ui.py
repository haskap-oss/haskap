# tests/compute/test_compute_ui.py
# Purpose: Checks Settings, Machines at desktop and phone widths: This PC's card with its state,
#   memory, GPU and editable per-run limits; Add machine opens a centred dialog over the dimmed
#   page with the two ways in (an existing machine, a new one); the new machine's dialog asks for
#   the snippet; nothing scrolls sideways.
# Used by: pytest browser compute runs; no machine or provider is contacted.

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
def test_the_machines_screen(world, tmp_path, width, height):  # noqa: F811
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        signin.open_signed_in(page, world, "/#settings/machines")
        page.js("await until(() => document.getElementById('machine-this-pc'), 30000); return 1")
        got = page.js("""const card = document.getElementById('machine-this-pc');
            return {text: card.innerText, mem: document.getElementById('machine-local-mem_mb').value,
              cpu: document.getElementById('machine-local-cpu_s').value,
              wall: document.getElementById('machine-local-timeout_s').value,
              save: !!document.getElementById('machine-save-limits'),
              add: !!document.getElementById('machine-add'),
              heading: document.getElementById('settings-heading').innerText,
              overflow: document.documentElement.scrollWidth - innerWidth}""")
        assert got["mem"] == "2048" and got["cpu"] == got["wall"] == "1800"
        assert got["save"] and got["add"] and "This PC" in got["text"] and "GPU" in got["text"]
        assert "Machines" in got["heading"]
        assert got["overflow"] <= 1
        page.js("document.getElementById('machine-save-limits').click();"
                " await until(() => !document.getElementById('machine-save-limits').disabled, 15000);"
                " return 1")
        # Add machine: a centred dialog over the dimmed page, never full-screen.
        box = page.js("""document.getElementById('machine-add').click();
            await until(() => document.getElementById('machine-add-existing'), 10000);
            const sh = document.querySelector('.modal.mach-dialog .sheet').getBoundingClientRect();
            const wrap = getComputedStyle(document.querySelector('.modal.mach-dialog'));
            return {left: sh.left, right: innerWidth - sh.right, top: sh.top, w: sh.width,
              dim: wrap.backgroundColor, both: !!document.getElementById('machine-add-new'),
              overflow: document.documentElement.scrollWidth - innerWidth}""")
        assert box["both"] and box["overflow"] <= 1
        assert abs(box["left"] - box["right"]) <= 2 and box["w"] < width
        assert box["dim"] not in ("rgba(0, 0, 0, 0)", "transparent")
        new = page.js("""document.getElementById('machine-add-new').click();
            await until(() => document.getElementById('machine-new-make'), 10000);
            const t = document.querySelector('.modal.mach-dialog').innerText;
            return {text: t, overflow: document.documentElement.scrollWidth - innerWidth}""")
        assert "Debian 13" in new["text"] and "Make the setup snippet" in new["text"]
        assert new["overflow"] <= 1
        # Making it here, with no key in an SSH agent, says what to do instead of a snippet.
        said = page.js("""document.getElementById('machine-new-make').click();
            await until(() => document.querySelector('.modal.mach-dialog .mach-error').textContent
              || document.getElementById('machine-snippet'), 15000);
            const s = document.getElementById('machine-snippet');
            return s ? 'snippet:' + s.textContent.slice(0, 13)
              : document.querySelector('.modal.mach-dialog .mach-error').textContent""")
        assert said == "snippet:#cloud-config" or "ssh-add" in said, said
        assert not page.errors, page.errors
    finally:
        page.close()
