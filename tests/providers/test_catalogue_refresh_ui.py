# tests/providers/test_catalogue_refresh_ui.py
# Purpose: Checks a provider card's "Last used successfully" line and its
#   Refresh model list in the browser.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A model list read on request is never shown as a request that worked; only a
# completed request is.

from __future__ import annotations

import time

import pytest

from harness.providers import accounts, last_used
from harness.subscription import claude_code
from tests.providers.test_provider_cards_ui import INSTALLED, open_page
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("catalogue-refresh-ui")


# Provides the journey UI (the real UI on the stand-ins) with Claude Code
# reported as installed; function scope.
@pytest.fixture
def cards(journey, monkeypatch):
    monkeypatch.setattr(claude_code, "installed", lambda: INSTALLED)
    return journey


# Returns the state and text of the route's "last used" line on the page, or
# None when the line is not drawn.
def _line(page, route):
    return page.js(f"""const e = document.getElementById('last-used-{route}');
        return e ? {{state: e.dataset.state, text: e.innerText}} : null""")


# Refreshing the OpenAI model list leaves the line "Not yet used by Haskap."
# and records no use; after a completed request and a reload the line reads
# "Last used successfully" with the model's name. Desktop and phone sizes; no
# horizontal overflow and no page errors.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_refreshing_the_model_list_is_not_use_and_a_completed_request_is(cards, tmp_path, size):
    page = open_page(cards, tmp_path, size)
    try:
        before = _line(page, "openai")
        assert before == {"state": "not-used", "text": "Not yet used by Haskap."}, before
        assert page.js("return !!document.getElementById('list-models-openai')")
        # A connection's row opens with its chevron to show its models and Refresh model list.
        if page.js("return document.getElementById('route-fold-openai-body').hidden"):
            page.click('[aria-controls="route-fold-openai-body"]')
        page.click("#list-models-openai")
        page.js("await until(() => !document.getElementById('list-models-openai')?.disabled "
                "&& document.getElementById('last-used-openai')); return 1")
        time.sleep(0.3)
        after_list = _line(page, "openai")
        # The list was read (the key's check is recorded), and nothing says it was used.
        from harness.runtime import provider_keys as pk

        assert pk.status("openai")["state"] in ("accepted", "rejected", "unavailable")
        assert after_list["state"] == "not-used" and last_used.of("openai") is None
        # A request that completed (what a run's call reports).
        accounts.api_outcome("openai", "openai/gpt-5.6-terra", completed=True)
        # A reload interrupts any script waiting in the old page, so the new
        # page's line is polled from here until it has drawn (or 30 s pass).
        page.js("location.reload(); return 1")
        used, deadline = None, time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                used = _line(page, "openai")
            except Exception:  # noqa: BLE001 - the page is between documents
                used = None
            if used and used["state"] == "used":
                break
            time.sleep(0.25)
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("document.getElementById('route-openai').scrollIntoView({block: 'start'}); return 1")
            time.sleep(0.4)
            page.shot(SHOTS / f"last-used-{size}.png")
        wide = page.js("return document.documentElement.scrollWidth <= innerWidth")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert used["state"] == "used" and used["text"].startswith("Last used successfully ")
    assert "GPT-5.6 Terra" in used["text"]
    assert wide
