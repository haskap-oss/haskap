# tests/ui/test_search_strict_ui.py
# Purpose: Checks the strict search limits setting and the provider cards' search-limit
#   notes.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Settings > Web search has the switch, on by default, with what it keeps and loses;
# turning it off is saved and starts no search; each provider card says how its route
# keeps a run's search limit.
# HASKAP_TEST_SHOTS names a directory for screenshots (labelled -standin). Nothing is
# sent to a provider.

from __future__ import annotations

import pytest

from harness.research import routes
from harness.runtime import search_settings
from tests.ui.test_search_ui import _page, _shot, world  # noqa: F401

pytestmark = pytest.mark.browser


# "Strict search limits" is on by default with its described line; turning it off is
# saved and starts no search. Strict is saved back on afterwards.
def test_settings_offer_strict_search_limits_on_by_default_and_save_the_change(
        world, tmp_path):  # noqa: F811
    page = _page(world, tmp_path, "/#settings/search")
    try:
        got = page.js("await until(() => document.getElementById('ws-strict'), 30000);"
                      " const c = document.getElementById('ws-strict');"
                      " return {checked: c.checked, label: c.parentElement.innerText,"
                      " line: document.getElementById('ws-strict-line').innerText,"
                      " described: c.getAttribute('aria-describedby')}")
        assert got["checked"] is True and got["label"].strip() == "Strict search limits"
        assert "hosted search tool is then not used" in got["line"] and got["described"] == "ws-strict-line"
        _shot(page, "settings-strict-search-limits-standin.png", "#ws-strict")
        page.js("document.getElementById('ws-strict').click(); await until(() =>"
                " document.getElementById('ws-settings-said').innerText.startsWith('Saved'), 30000);"
                " return 1")
        assert search_settings.current().strict is False
        assert world["searches"] == []
        assert page.errors == [], page.errors
    finally:
        page.quit()
        search_settings.save({"strict": True})


# The ChatGPT, Claude Code, Kimi Code and Kimi Platform cards end their search line with
# the route's limit note (harness.research.routes.LIMIT_NOTES), and no search starts.
def test_provider_cards_say_how_each_route_keeps_the_search_limit(world, tmp_path):  # noqa: F811
    page = _page(world, tmp_path, "/#settings/providers")
    try:
        lines = page.js("await until(() => document.querySelectorAll('[data-part=route-search]').length >= 5, 30000);"
                        " return Object.fromEntries([...document.querySelectorAll('[data-part=route-search]')]"
                        ".map(p => [p.id.slice(7), p.innerText]))")
        for c in ("chatgpt", "claude-code", "kimi-code", "kimi"):
            assert lines[c].endswith(routes.LIMIT_NOTES[c]), (c, lines[c])
        _shot(page, "provider-cards-search-limits-standin.png", "#search-chatgpt")
        assert world["searches"] == []
    finally:
        page.quit()
