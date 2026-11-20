# tests/ui/test_sources_card_ui.py
# Purpose: The Researcher's Sources card in a conversation, in the real UI in a browser, at a
#   desktop's width and a phone's (390px), in the light theme and the dark: the answer with
#   each citation number a link to its source, where its sources disagree, its numbered sources
#   (title and site, no icon fetched), nothing wider than the page, and the theme's own colours
#   (the dark theme's card is dark, its words light). The answer is made offline: a scripted
#   Researcher session and stand-in engines (harness.haskap_agents.researcher.ENGINES).
# Used by: pytest browser runs; no model or provider is contacted.

from __future__ import annotations

import pytest

from harness.haskap_agents import groupchat, planner, researcher
from harness.runtime import confine
from tests.haskap_agents.test_haskap_agents import CLAUDE, opener
from tests.haskap_agents.test_researcher import GROW, WIKI, Engines
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support import signin
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SHOTS = shots_folder("sources-card")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
ANSWER = {"answer": "Haskap is an edible blue honeysuckle berry [1]. It is hardy to about -46 C "
                    "[2], and ripens before strawberries [1][2].",
          "disagreement": "[1] gives -46 C; [2] says -40 C is safer for young plants.",
          "sources": [{"title": "Haskap - Wikipedia", "url": WIKI},
                      {"title": "Growing haskap in a cold climate: a long guide for gardeners",
                       "url": GROW}]}

# What the card shows, as the page draws it.
CARD = """
const c = await until(() => document.querySelector('[data-part=np-messages] [data-part=sources-card]'), 20000);
c.scrollIntoView({block: 'center'});
const cites = [...c.querySelectorAll('[data-part=source-cite]')].map(a => [a.textContent, a.getAttribute('href'), a.target]);
const rows = [...c.querySelectorAll('[data-part=sources-list] li')].map(li => [li.dataset.n, li.querySelector('.src-title').innerText, li.querySelector('.src-site').innerText, li.querySelector('a').getAttribute('href')]);
const r = c.getBoundingClientRect(), link = c.querySelector('[data-part=sources-list] a');
const bg = getComputedStyle(link).backgroundColor, ink = getComputedStyle(c.querySelector('.src-title')).color;
return {cites, rows, imgs: c.querySelectorAll('img').length,
        disagree: (c.querySelector('[data-part=sources-disagree]') || {}).innerText || '',
        overflow: document.documentElement.scrollWidth - innerWidth, right: r.right - innerWidth,
        bg, ink, who: c.closest('[data-part=np-sources]').querySelector('.np-who').innerText};
"""


# Returns: The sum of an rgb() colour's channels (a rough lightness: 0 black to 765 white).
def _light(rgb: str) -> int:
    import re

    return sum(int(x) for x in re.findall(r"\d+", rgb)[:3])


@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_sources_card_cites_links_and_fits_the_theme_and_a_phone(journey, tmp_path,
                                                                     monkeypatch, size):
    from tests.support.browser import Page

    monkeypatch.setattr(researcher, "ENGINES", Engines())
    op, _made = opener([[("text", "Hello! What would you like to do?")]],
                       [[("call", "quick_answer", {"question": "How hardy is haskap?"}),
                         ("call", "give_answer", ANSWER), ("text", "ok")]])
    v = planner.start("I want to grow haskap berries", CLAUDE, opener=op)
    view = groupchat.post(v["id"], "@Researcher how cold-hardy is haskap?", opener=op)
    assert view["answers"][0]["status"] == "answered", view["answers"]
    page = Page(tmp_path / "chrome", *SIZES[size])
    try:
        signin.open_signed_in(page, journey, f"/#planner/{v['id']}")
        light = page.js(CARD)
        assert light["who"].startswith("Researcher"), light
        # Each citation number is a link to its source, opened apart from Haskap.
        assert light["cites"] == [["1", WIKI, "_blank"], ["2", GROW, "_blank"],
                                  ["1", WIKI, "_blank"], ["2", GROW, "_blank"],
                                  ["1", WIKI, "_blank"], ["2", GROW, "_blank"]], light
        assert light["rows"] == [
            ["1", "Haskap - Wikipedia", "en.wikipedia.org", WIKI],
            ["2", "Growing haskap in a cold climate: a long guide for gardeners", "example.org",
             GROW]], light
        assert light["disagree"].startswith("Sources disagree."), light
        assert light["imgs"] == 0                        # no favicon is fetched
        assert light["overflow"] <= 1 and light["right"] <= 1, light
        if SHOTS.name:
            page.shot(SHOTS / f"sources-light-{size}.png")
        page.call("Emulation.setEmulatedMedia",
                  features=[{"name": "prefers-color-scheme", "value": "dark"}])
        dark = page.js(CARD)
        assert dark["overflow"] <= 1 and dark["right"] <= 1, dark
        # The theme's own colours: a dark card with light words, unlike the light theme's.
        assert _light(dark["bg"]) < 200 < _light(light["bg"]), (light["bg"], dark["bg"])
        assert _light(dark["ink"]) > 500 > _light(light["ink"]), (light["ink"], dark["ink"])
        if SHOTS.name:
            page.shot(SHOTS / f"sources-dark-{size}.png")
        assert not page.errors, page.errors
    finally:
        page.close()
