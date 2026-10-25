# tests/ui/test_plain_words_ui.py
# Purpose: Checks in Chrome that the run page names things as a person reads them: a run by its
#   number or task (never its id), a candidate without its internal branch, every time on one
#   24-hour clock, and the password fields' Show buttons by whose password they show.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server over tests/support/github_world.py's world (run-1 awaiting approval, GitHub
# stood in). The page's own functions are asked for their words; no model is asked anything.

from __future__ import annotations

import re

import pytest

from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("plain-words")
RAW_ID = re.compile(r"\brun[- ][0-9a-f]{6,}|harness/run-|\(s\)")


# The Approve tab's candidate line, a link to a run (the list's or an unknown one), a candidate
# taken up from an earlier run, a wait's time and a diagnostics time: no run id, no branch, no
# "(s)"; a time is said the same way everywhere ("5 Jan 14:07", on a 24-hour clock). The sign-in
# screen's Show button names the Haskap password with its capital.
def test_runs_candidates_times_and_password_buttons_in_plain_words(ui, tmp_path):
    page = Page(tmp_path / "chrome", 1280, 900)
    try:
        signin.open_signed_in(page, ui, "/#run/run-1/approve")
        page.js("await until(() => document.querySelector('[data-part=cand-line]') && sidebarData.runs.length, 30000); return 1")
        got = page.js("""const at = new Date(2026, 0, 5, 14, 7);
          return {line: document.querySelector('[data-part=cand-line]').textContent,
            link: runLink('run-1').textContent, unknown: runLink('run-0abc12345678').textContent,
            taken: candidateLine({run_id: 'run-1'}, {candidate_id: 'builder-a', round: 2, built_in: 'run-0abc12345678',
              branch: 'harness/run-0abc12345678/abc', commit: 'a'.repeat(40)}).textContent,
            when: whenText(at.toISOString()), wait: atTime(at.getTime() / 1000), dx: dxTime(at.getTime() / 1000),
            wait_today: atTime(Date.now() / 1000)}""")
        for k in ("line", "link", "unknown", "taken"):
            assert got[k] and not RAW_ID.search(got[k]) and "branch" not in got[k], (k, got[k])
        assert "built in an earlier run, verified in this run" in got["taken"], got
        when = "5 Jan" + ("" if got["when"].startswith("5 Jan 14") else " 2026") + " 14:07"
        assert got["when"] == when and got["wait"] == when and got["dx"] == when, got
        assert re.fullmatch(r"\d\d:\d\d", got["wait_today"]), got
        if SHOTS.parts:
            page.shot(SHOTS / "approve-candidate-desktop.png")
            page.size(390, 844)
            page.js("await new Promise(r => setTimeout(r, 300)); return 1")
            page.shot(SHOTS / "approve-candidate-phone.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    page = Page(tmp_path / "chrome-out", 1280, 900)
    try:
        page.goto(ui["base"] + "/")
        name = page.js("const b = await until(() => document.getElementById('signin-password-show'), 15000);"
                       " return b.getAttribute('aria-label')")
        assert name == "Show Haskap password", name
    finally:
        page.close()
