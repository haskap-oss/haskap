# tests/providers/test_card_details_ui.py
# Purpose: Checks that each Model providers card shows one Warning line and ends
#   with one Learn more link, and nothing else of the provider's facts.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Every connection that can charge says so in one line, "Warning: <one
# sentence>" (per token on an API; on a subscription, the paid usage its
# provider can add past the plan), with no link inside it. The provider's facts
# are in Help: each card ends with one Learn more, a link to its provider's Help
# section (#help/provider-<route>), reached by the keyboard. The cards fit a
# phone. Desktop and phone widths; HASKAP_TEST_SHOTS names a directory for
# screenshots.

from __future__ import annotations

import pytest

from harness.providers import connections
from tests.providers.test_connection_switch_ui import key
from tests.providers.test_provider_cards_ui import (  # noqa: F401
    cards,
    open_page,
    shot,
)
from tests.providers.test_provider_keys import _call
from tests.support.browser import CHROME

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

CODING_KEY = "a1b2c3d4e5f60718293a4b5c6d7e8f90.FakeCodingKey001"
# The GLM card is the GLM Coding Plan alone (the GLM API is no longer supported).
ROUTES = ["claude-code", "anthropic", "chatgpt", "openai", "kimi-code", "kimi", "glm-coding"]

# Each route as drawn: its Warning line and its Learn more.
STATE = """return Object.fromEntries(%s.map(id => {
  const c = document.getElementById('route-' + id), w = document.getElementById('warning-' + id);
  const lm = c.querySelectorAll('[data-part=learn-more]'), a = c.querySelector('[data-part=learn-more] a');
  const shown = e => !!e && e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
  return [id, {warning: shown(w) ? w.innerText.trim() : '', bold: w && w.querySelector('b') ? w.querySelector('b').innerText : '',
    warning_links: w ? w.querySelectorAll('a').length : -1, warnings: c.querySelectorAll('[data-part=warning]').length,
    learn: lm.length, href: a ? a.getAttribute('href') : '', last: c.lastElementChild === lm[0],
    toggles: c.querySelectorAll('[aria-controls^=more-]').length, visible: c.innerText,
    head: c.querySelector('.phead').innerText.trim(), why: (c.querySelector('#state-why-' + id) || {}).innerText || '',
    state: (c.querySelector('[data-part=route-state]') || {dataset: {}}).dataset.state || ''}];
}))"""

# What the cards no longer say: in Help instead.
REMOVED = ("Usage credits:", "can pay for requests", "Extra Usage: not verified", "Cash and bonus",
           "Automatic recharge: not verified", "offers no usage reading", "Each call is held to",
           "Each request counts against", "More in Help", "Show less")


# Returns each route card's drawn Warning line, its bold label, link counts,
# Learn more count and target, whether Learn more is last, toggle count and
# visible text.
def state(page) -> dict:
    import json

    return page.js(STATE % json.dumps(ROUTES))


# Returns whether the page and the chat column fit the viewport width, with up
# to six provider-card elements that overflow it.
def fits(page) -> dict:
    return page.js("""const c = document.getElementById('chat');
        return {ok: document.documentElement.scrollWidth <= innerWidth + 1 && c.scrollWidth <= c.clientWidth + 1,
          over: [...document.querySelectorAll('#provider-cards *')].filter(e => e.getBoundingClientRect().right > innerWidth + 1)
            .map(e => e.id || e.className || e.tagName).slice(0, 6)}""")


# The server's listing: each route's warning is one sentence of at most 140
# characters ending in ".", its Help id is "provider-<route>", and there are no
# per-card notes.
def test_every_connection_has_one_short_warning_and_its_help_section():
    for rid in ROUTES:
        warning = connections.WARNINGS[rid]
        assert warning and warning.endswith(".") and len(warning) <= 140, (rid, warning)
        assert warning.count(". ") == 0, ("one sentence", rid, warning)
        assert connections.help_id(rid) == "provider-" + rid
    assert not hasattr(connections, "NOTES"), "no per-card notes repeat what Help says"


# On the real page (desktop and phone): each card has one bold "Warning:" line
# with the server's sentence and no link, one status (Available, Unavailable, or the
# reason alone), nothing else on the card saying it again
# (Kimi Code's Extra Usage once), one Learn more as its last line to its
# Help section, no toggles and none of the removed texts; Enter on the focused
# GLM Learn more opens its Help section, and the cards fit the width.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_each_card_shows_its_warning_line_and_ends_with_one_learn_more_link(cards, tmp_path, size):  # noqa: F811
    assert _call(cards, "POST", "/api/providers/glm-coding/key", {"key": CODING_KEY})[0] == 200
    page = open_page(cards, tmp_path, size)
    try:
        page.js("await until(() => document.getElementById('learn-more-glm-coding')); return 1")
        seen = state(page)
        wide = fits(page)
        shot(page, f"glm-card-{size}.png", "provider-glm")
        page.js("document.getElementById('route-chatgpt').scrollIntoView({block: 'start'}); return 1")
        shot(page, f"chatgpt-card-{size}.png", "route-chatgpt")
        # Learn more by the keyboard: focused, Enter follows it to the provider's Help section.
        page.js("document.getElementById('learn-more-link-glm-coding').focus(); return 1")
        focus = page.js("return document.activeElement.id")
        key(page, "Enter")
        landed = page.js("await until(() => location.hash === '#help/provider-glm-coding', 15000); return location.hash")
        assert not page.errors, page.errors
    finally:
        page.close()
    for rid in ROUTES:
        c = seen[rid]
        # "Warning:" in bold, then the server's one sentence; nothing else in the line.
        assert c["warnings"] == 1 and c["bold"] == "Warning:", (rid, c)
        assert c["warning"] == "Warning: " + connections.WARNINGS[rid], (rid, c["warning"])
        assert c["warning_links"] == 0, ("no Help or settings link in the Warning", rid)
        # One Learn more, the card's last line, to the provider's own Help section; no toggles.
        assert c["learn"] == 1 and c["last"] and c["href"] == "#help/provider-" + rid, (rid, c)
        assert c["toggles"] == 0, rid
        for gone in REMOVED:
            assert gone not in c["visible"], (rid, gone)
        # The Warning is said once: no other line of the card says it again.
        said = [s.strip() for s in c["visible"].replace("\n", " ").split(". ") if s.strip()]
        assert len(said) == len(set(said)), (rid, said)
    # One status per card, as shown: Available, Unavailable, or (unavailable with a reason)
    # the reason alone, never "Unavailable" beside "Not connected.".
    for rid in ROUTES:
        c = seen[rid]
        shown = [w for w in ("Available", "Unavailable") if w in c["head"].split()]
        assert len(shown) + bool(c["why"]) == 1, (rid, c["head"])
        assert c["state"] in ("available", "unavailable") and (not c["why"] or c["state"] == "unavailable"), c
    assert seen["kimi-code"]["why"] == "Not connected." and seen["kimi-code"]["head"].endswith("Not connected.")
    assert seen["kimi-code"]["visible"].count("Extra Usage") \
        == connections.WARNINGS["kimi-code"].count("Extra Usage"), seen["kimi-code"]["visible"]
    assert "balance" in seen["glm-coding"]["warning"] and "not verified" in seen["glm-coding"]["warning"]
    assert focus == "learn-more-link-glm-coding" and landed == "#help/provider-glm-coding"
    assert wide["ok"] and wide["over"] == [], wide
