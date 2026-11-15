# tests/ui/test_compact_pages_ui.py
# Purpose: Checks in Chrome that two long pages stay short enough to use: Models & usage's
#   Model providers group on a phone folds each connection's models, web search and usage under one button
#   (kept open across the page's redraws; all shown on a desktop), and Help shows one topic at a
#   time with the list of topics, the topics before and after it, and every question reachable
#   at its own address.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI on the journey stand-ins with signed-in subscriptions and usage readings
# (tests/ui/test_quota_cards_ui.py's cards fixture: simulated sign-ins, a Z.ai quota stand-in).

from __future__ import annotations

import pytest

from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder
from tests.ui.test_quota_cards_ui import (
    cards,  # noqa: F401 - the fixture these tests use
)

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("compact-pages")
# Model providers on a 390 px phone: at most this height per connection, folded (the whole page
# was over 6000 px for seven before folding). Measured on the Model providers group: Models &
# usage also holds Web search, Usage limits and Safety checks, each a group of its own.
PHONE_PER_CONNECTION = 500
# A Help page: at most this much text (the whole of Help was nearly 40 000 characters on one page).
HELP_PAGE = 12000

# The providers page as drawn: its height, and per card whether its details show and its toggle.
PROVIDERS = """const cards = [...document.querySelectorAll('[data-part=provider-route]')];
  return {height: document.getElementById('settings-group-providers').getBoundingClientRect().height,
    media: (document.getElementById('media-fold') || {}).open, cards: cards.map(c => {
    const d = c.querySelector('.pdetails'), t = c.querySelector('.pdetails-toggle');
    return {id: c.id, details: !!d && !!d.offsetParent, toggle: t ? [t.offsetParent ? t.textContent : '', t.getAttribute('aria-expanded')] : null}; })}"""


# Opens a signed-in page at width on address, once the providers' cards (or Help) are drawn.
# Returns: the Page.
def _open(w, tmp_path, width, address, ready):
    page = Page(tmp_path / f"chrome-{width}-{address.strip('/#').replace('/', '-')}", width, 844)
    signin.open_signed_in(page, w, address)
    page.js(f"await until(() => {ready}, 30000); return 1", timeout=60)
    return page


# On a phone each connection with models, web search or usage folds them under one button that
# names them, the Media group (keys for media entries) is folded under its heading, and the
# Model providers group lists every connection within PHONE_PER_CONNECTION each; an opened card
# stays open when the page draws its cards again. On a desktop everything shows, with no button.
def test_model_providers_fold_their_details_on_a_phone(cards, tmp_path):  # noqa: F811
    page = _open(cards, tmp_path, 390, "/#settings/providers",
                 "document.querySelectorAll('[data-part=provider-route]').length > 5")
    try:
        got = page.js(PROVIDERS)
        if SHOTS.parts:
            page.screenshot(SHOTS / "providers-phone.png", width=390)
        assert got["cards"] and got["height"] <= PHONE_PER_CONNECTION * len(got["cards"]), (got["height"], len(got["cards"]))
        # The Media group folds on a phone too (page drawn again: folded again).
        assert got["media"] is False, got
        folded = [c for c in got["cards"] if c["toggle"]]
        assert len(folded) >= 4 and all(not c["details"] and c["toggle"][1] == "false" for c in folded), got
        claude = next(c for c in folded if c["id"] == "route-claude-code")
        assert claude["toggle"][0] == "Models, web search and usage", claude
        page.click("#details-toggle-claude-code")
        page.js("await refreshRoutes('', null, true); return 1")
        again = next(c for c in page.js(PROVIDERS)["cards"] if c["id"] == "route-claude-code")
        assert again["details"] and again["toggle"][1] == "true", again
        assert page.js("return document.documentElement.scrollWidth <= innerWidth")
        assert not page.errors, page.errors
    finally:
        page.close()
    page = _open(cards, tmp_path, 1280, "/#settings/providers",
                 "document.querySelectorAll('[data-part=provider-route]').length > 5")
    try:
        got = page.js(PROVIDERS)
        if SHOTS.parts:
            page.shot(SHOTS / "providers-desktop.png")
        assert all(c["toggle"] is None or (c["details"] and c["toggle"][0] == "") for c in got["cards"]), got
    finally:
        page.close()


# Help lists its topics and shows one: #help the first, with every question listed under its
# topic; a question's address shows its topic, the question's heading focused, its topic marked in
# the list, and the topics before and after it as links. Every question is reachable, and no
# page holds more than HELP_PAGE characters.
def test_help_shows_one_topic_at_a_time_and_every_question_is_reachable(cards, tmp_path):  # noqa: F811
    page = _open(cards, tmp_path, 390, "/#help", "document.getElementById('help-heading')")
    try:
        ids = page.js("return HELP.map(x => x.id)")
        first = page.js("""return {toc: [...document.querySelectorAll('[data-part=help-toc] a')].map(a => a.getAttribute('href')),
            shown: [...document.querySelectorAll('[data-part=help-question]')].map(s => s.id),
            size: document.getElementById('help-page').innerText.length}""")
        assert first["toc"] == ["#help/" + i for i in ids], first["toc"]
        assert first["shown"] == ["help-getting-started"] and first["size"] <= HELP_PAGE, first
        sizes = {}
        for hid in ids:
            got = page.js(f"""location.hash = '#help/{hid}';
              await until(() => document.activeElement && document.activeElement.id === 'help-h-{hid}', 15000);
              return {{size: document.getElementById('help-page').innerText.length,
                current: (document.querySelector('[data-part=help-toc] a[aria-current]') || {{}}).textContent || '',
                steps: [...document.querySelectorAll('[data-part=help-steps] a')].map(a => a.textContent),
                wide: document.documentElement.scrollWidth <= innerWidth}}""")
            assert got["current"] and got["steps"] and got["wide"], (hid, got)
            sizes[hid] = got["size"]
        assert max(sizes.values()) <= HELP_PAGE, sizes
        if SHOTS.parts:
            page.js("location.hash = '#help/providers'; await until(() => document.activeElement.id === 'help-h-providers'); return 1")
            page.shot(SHOTS / "help-providers-phone.png")
            page.size(1280, 900)
            page.js("await new Promise(r => setTimeout(r, 200)); return 1")
            page.shot(SHOTS / "help-providers-desktop.png")
            page.size(390, 844)
        page.click("[data-part=help-steps] a:last-child")
        page.js("await until(() => location.hash !== '#help/troubleshooting'); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()
