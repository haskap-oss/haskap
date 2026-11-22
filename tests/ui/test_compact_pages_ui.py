# tests/ui/test_compact_pages_ui.py
# Purpose: Checks in Chrome that two long pages stay short enough to use: Settings, Models shows
#   each connected connection as one row, its details under a chevron (kept open across the page's
#   redraws), and Help shows one topic at a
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
# Connected on a 390 px phone: at most this height per connection, each a row until opened (the
# whole page was over 6000 px for seven before folding).
PHONE_PER_CONNECTION = 120
# A Help page: at most this much text (the whole of Help was nearly 40 000 characters on one page).
# The longest is Model providers, one question per connection; it was 12 000 until the Local model
# question gained "Haskap runs it for you" (d489f108, the local models feature) and rose to about
# 12 600.
HELP_PAGE = 13000

# Connected as drawn: its height, and per row whether its details show and its chevron's state.
PROVIDERS = """const cards = [...document.querySelectorAll('#provider-cards > [data-part=provider-route]')];
  return {height: document.getElementById('provider-cards').getBoundingClientRect().height,
    cards: cards.map(c => {
    const d = c.querySelector('.set-fold-body'), t = c.querySelector('.set-fold-toggle');
    return {id: c.id, details: !!d && !!d.offsetParent, toggle: t ? [t.innerText, t.getAttribute('aria-expanded')] : null}; })}"""


# Opens a signed-in page at width on address, once the providers' cards (or Help) are drawn.
# Returns: the Page.
def _open(w, tmp_path, width, address, ready):
    page = Page(tmp_path / f"chrome-{width}-{address.strip('/#').replace('/', '-')}", width, 844)
    signin.open_signed_in(page, w, address)
    page.js(f"await until(() => {ready}, 30000); return 1", timeout=60)
    return page


# Each connected connection is one row, its models, plan, usage and actions under its chevron
# (closed at first, on a phone and a desktop alike), so Connected lists every connection within
# PHONE_PER_CONNECTION each; an opened row stays open when the page draws its rows again.
def test_model_providers_fold_their_details_on_a_phone(cards, tmp_path):  # noqa: F811
    for width in (390, 1280):
        page = _open(cards, tmp_path, width, "/#settings/providers",
                     "document.querySelectorAll('#provider-cards > [data-part=provider-route]').length > 3")
        try:
            got = page.js(PROVIDERS)
            if SHOTS.parts:
                page.shot(SHOTS / f"providers-{width}.png")
            assert got["cards"] and got["height"] <= PHONE_PER_CONNECTION * len(got["cards"]), (got["height"], len(got["cards"]))
            assert all(not c["details"] and c["toggle"][1] == "false" for c in got["cards"]), got
            claude = next(c for c in got["cards"] if c["id"] == "route-claude-code")
            assert claude["toggle"][0].startswith("Claude"), claude
            page.click("#route-claude-code .set-fold-toggle")
            page.js("await refreshRoutes('', null, true); return 1")
            again = next(c for c in page.js(PROVIDERS)["cards"] if c["id"] == "route-claude-code")
            assert again["details"] and again["toggle"][1] == "true", again
            assert page.js("return document.documentElement.scrollWidth <= innerWidth")
            assert not page.errors, page.errors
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
