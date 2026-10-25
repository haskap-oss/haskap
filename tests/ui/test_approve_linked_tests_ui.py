# tests/ui/test_approve_linked_tests_ui.py
# Purpose: Checks in Chrome that a criterion Run verification can verify names the tests that link
#   to it, on the Approve tab's Verification rows and in the Review tab's criterion details
#   ("tests/test_wordtools.py: 2 tests (not yet run on this candidate)"), and says "None linked"
#   only for a criterion no test links.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The run is tests/review_gate/test_targeted_linked_tests.py's world (its `world` fixture, served
# by the real UI over the GitHub stand-in): a word counting module whose unittest cases carry
# covers: markers, with a completeness record that holds only the reviewers' accounts. Records
# are synthetic. HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import pytest

from harness.github import auth
from tests.review_gate.test_targeted_linked_tests import (
    world,  # noqa: F401 - the run this module serves
)
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.github_world import TOKEN
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("approve-summary")
SIZES = {"desktop": (1280, 900), "tablet": (768, 1024), "phone": (375, 812)}

# Each Verification row's "Test or check" and "Evidence missing" values, by criterion, with Show
# criteria open.
ROWS = """await until(() => document.querySelector('[data-part=approve-exceptions] [data-part=exc-tests]'), 60000);
  document.querySelector('[data-part=exceptions-criteria]').open = true;
  return Object.fromEntries([...document.querySelectorAll('[data-part=approve-exceptions] li[data-criterion]')]
    .map(li => [li.dataset.criterion, [li.querySelector('[data-part=exc-tests]').textContent,
      li.querySelector('[data-part=exc-missing]').textContent]]));"""


# AC1 names its two linked tests (by file, not yet run), AC4 and AC5 none (AC5's only test
# inspects files, which is no evidence); Review's details of AC1 name the same tests.
@pytest.mark.parametrize("world", ["unlinked"], indirect=True)
def test_linked_tests_are_named_where_run_verification_is_offered(ui, tmp_path):
    from tests.support.browser import Page

    auth.save_token(TOKEN)
    page = Page(tmp_path / "chrome", *SIZES["desktop"])
    try:
        signin.open_signed_in(page, ui, "/#run/run-1/approve")
        rows = page.js(ROWS)
        run = page.js("return (document.querySelector('[data-part=run-verification]') || {dataset: {}}).dataset.criteria || ''")
        if SHOTS.parts:
            page.js("document.querySelector('[data-part=approve-exceptions]').scrollIntoView({block: 'start'}); return 1")
            for name, (width, _h) in SIZES.items():
                page.screenshot(SHOTS / f"11-linked-tests-{name}.png", width=width)
            page.size(*SIZES["desktop"])
        page.js("selectTab('review'); await until(() => document.querySelector('#panel-review li[data-criterion=AC1]'), 30000); return 1")
        review = page.js("""const li = document.querySelector('#panel-review li[data-criterion=AC1]');
          const more = li.querySelector('details.ck-more'); if (more) more.open = true; await new Promise(r => setTimeout(r, 100));
          return li.textContent""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert run == "AC1", run
    assert {k: v[0] for k, v in rows.items()} == {"AC1": "tests/test_wordtools.py: 2 tests (not yet run on this candidate)",
                                                  "AC4": "None linked", "AC5": "None linked"}, rows
    # What is missing agrees: the linked tests exist but have not run; the others have no test.
    assert rows["AC1"][1] == "Its linked tests have not run on this candidate", rows
    assert rows["AC4"][1] == "No test, check or record of Haskap shows it", rows
    assert "tests/test_wordtools.py: 2 tests (not yet run on this candidate)" in review, review
