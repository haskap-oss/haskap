# tests/entries/test_entry_notices.py
# Purpose: Checks an entry's notices (its manifest's `notices`: what a person should know before
#   using it) reach its catalog card and show in its View workflow: Trail of Bits Skills says why
#   second-opinion's Antigravity review isn't offered.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.entries import registry
from harness.ui import entries_routes
from tests.support.browser import CHROME


def _entry(eid):
    return registry.entries()[eid]


def test_trail_of_bits_says_why_antigravity_is_not_offered():
    m = _entry("trail-of-bits-skills").manifest
    assert len(m.notices) == 1 and "Antigravity isn't offered" in m.notices[0]
    card = entries_routes.card(_entry("trail-of-bits-skills"))
    assert card["notices"] == [" ".join(m.notices[0].split())]
    # An entry without notices carries an empty list.
    assert entries_routes.card(_entry("gitleaks"))["notices"] == []


@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_view_workflow_shows_the_notice(journey, tmp_path):
    from tests.support import signin
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome", 1280, 900)
    try:
        signin.open_signed_in(page, journey, "/#catalog/trail-of-bits-skills")
        got = page.js("""await until(() => document.querySelector('[data-part=entry-workflow-sheet] [data-part=catalog-notice]'), 20000);
            return [...document.querySelectorAll('[data-part=catalog-notice]')].map(n => n.innerText)""")
        assert len(got) == 1 and got[0].startswith("second-opinion asks Codex and Google's Antigravity"), got
        assert not page.errors, page.errors
    finally:
        page.close()
