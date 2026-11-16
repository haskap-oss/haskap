# tests/journeys/test_ui_journey.py
# Purpose: Runs the whole journey through the real UI in a browser: choose a GitHub
#   repository, describe the task, review task and team, start, watch, review the exact
#   change and publish it; plus stop and resume, delegation, a review block and the
#   repository picker.
# Used by: pytest (scripts/run_tests.py collects it); 26 other test modules import its
#   CAN, CHROME and WHY skip conditions; tests/journeys/test_workflows_page_journey.py imports
#   _connect_and_describe.
#
# The UI server is the real one with real children: `harness spec-turn`,
# `harness run` (sandboxed, confined, the target's real suite) and
# `harness publish` through its clean room. The only stand-ins are the model
# (scripted by role in every child the UI starts) and GitHub (a bare repository
# on disk with its REST answers read from it). Real providers and real GitHub
# are not exercised here.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support import earlier_planner, signin
from tests.support.browser import CHROME
from tests.support.github_world import FULL, TOKEN

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

# The `journey` fixture (the real UI on the stand-ins) is in tests/conftest.py.

# The first-run checklist's first step: Connect GitHub.
CONNECT_GITHUB = ("(await until(() => document.querySelector('[data-part=first-run-step][data-key=\"1\"] button'))).click();"
                  " await until(() => document.querySelector('input[type=password]')); return 1")


# Returns: The CSS selector of the repository picker's row for full.
def _repo_row(full: str) -> str:
    return f'[data-part=repo-row][data-key="{full}"]'


# Signs in, connects GitHub, chooses the repository and talks with the spec agent up to
# the setup page (steps 1 to 3 of the journey).
def _connect_and_describe(page, journey):
    signin.open_signed_in(page, journey)
    page.js(CONNECT_GITHUB)
    page.js(f"const i = document.querySelector('input[type=password]'); i.value = '{TOKEN}';"
            " document.querySelector('[role=dialog] [data-part=github-connect]').click();"
            f" (await until(() => document.querySelector({_repo_row(FULL)!r}))).click();"
            " (await until(() => document.querySelector('[data-part=github-access] [data-part=access-continue]'), 60000)).click();"
            " return 1")
    page.js("const i = document.getElementById('input');"
            f" {earlier_planner.start_js('Pagination drops the last partial page in total_pages.')}"
            " await until(() => document.body.textContent.includes('return 0 or 1?'), 90000);"
            f" {earlier_planner.IDLE}"
            f" {earlier_planner.say_js('No pages; raise ValueError.')}"
            " (await until(() => document.getElementById('plan-details'), 90000)).click();"
            " await until(() => document.querySelector('[data-part=team-list]:not([aria-busy=true])')); return 1")


# With a slow GitHub status call and a second click, choosing a repository shows one
# picker and one access sheet.
def test_choosing_a_repository_shows_its_access_once(journey, tmp_path):
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome")
    try:
        signin.open_signed_in(page, journey)
        page.js(CONNECT_GITHUB)
        page.js(f"const i = document.querySelector('input[type=password]'); i.value = '{TOKEN}';"
                " document.querySelector('[role=dialog] [data-part=github-connect]').click();"
                f" await until(() => document.querySelector({_repo_row(FULL)!r}));"
                " document.querySelector('.modal').remove(); return 1")
        # GitHub's latency: the status call the picker waits on takes a second.
        out = page.js(f"""
            const real = window.fetch; let pending = 0;
            window.fetch = async (u, o) => {{ if (!String(u).endsWith('/api/github')) return real(u, o);
                pending++; try {{ await new Promise(r => setTimeout(r, 1000)); return await real(u, o); }}
                finally {{ pending--; }} }};
            document.getElementById('target').click();
            // The second click lands while the first is waiting on GitHub (the behaviour under test).
            await new Promise(r => setTimeout(r, 300));
            document.getElementById('target').click();
            // Every status call either click made has answered, the picker is
            // drawn with its repositories, and the number of sheets has stopped changing.
            await until(() => !pending && document.querySelector('.modal {_repo_row(FULL)}'), 30000);
            let last = -1, same = 0;
            await until(() => {{ const n = document.querySelectorAll('.modal').length;
                same = n === last ? same + 1 : 0; last = n; return same >= 2; }});
            const pickers = document.querySelectorAll('.modal').length;
            document.querySelector('{_repo_row(FULL)}').click();
            await until(() => document.querySelector('[data-part=github-access]'), 60000);
            // An absence window, deliberately fixed: no second access sheet follows.
            await new Promise(r => setTimeout(r, 1500));
            return [pickers, [...document.querySelectorAll('.modal')].map(m => [m.dataset.part || '',
                    m.querySelector('[role=dialog] h3').textContent.includes({json.dumps(FULL)})])];""")
        assert not page.errors, page.errors
    finally:
        page.close()
    pickers, sheets = out
    assert pickers == 1, pickers
    assert sheets == [["github-access", True]], "one access sheet, for the repository chosen"
