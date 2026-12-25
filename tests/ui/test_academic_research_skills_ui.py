# tests/ui/test_academic_research_skills_ui.py
# Purpose: Checks in a real Chrome that Academic Research Skills (CC BY-NC 4.0) is on the
#   Catalog's Research shelf with "CC BY-NC 4.0 · non-free" in its card's muted meta line, and
#   that its View graph pop-up draws its pipeline (its stages, a go-ahead between them, its
#   integrity checks) fitted in the pop-up, and each of its other entry points' own graph, at
#   1440 with nothing scrolling sideways. Screenshots of the card and the pop-up when
#   HASKAP_TEST_SHOTS is set.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder
from tests.ui.test_catalog_pages_ui import POP, _box, _overflows
from tests.ui.test_workflow_pages import _page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

ID = "academic-research-skills"
SHOTS = shots_folder("academic-research-skills")
CARD = f"[data-part=catalog-card][data-entry=\"{ID}\"]"
SHEET = "document.querySelector('[data-part=entry-graph-sheet]')"
# Waits for the pop-up's graph, with this entry's first own step drawn.
DRAWN = ("await until(() => document.querySelector('[data-part=entry-graph-sheet] .g-host.g-fill"
         " [data-node=\"own:researcher\"]'), 15000);")


def test_its_card_says_non_free_and_its_graph_opens_fitted(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        page.size(1440, 900)
        page.js("location.hash = '#catalog';"
                f" await until(() => document.querySelector('{CARD}'), 15000); return 1")
        page.click("[data-part=catalog-tabs] [role=tab][data-tab=research]")
        card = page.js(f"""const c = document.querySelector('{CARD}');
            c.scrollIntoView({{block: 'center'}});
            return {{shelf: c.closest('[data-part=catalog-shelf]').dataset.shelf,
              name: c.querySelector('h3, .cat-name, [data-part=catalog-card-name]')
                ? c.querySelector('h3, .cat-name, [data-part=catalog-card-name]').textContent : '',
              meta: [...c.querySelectorAll('.cat-meta span')].map(s => s.textContent),
              buttons: [...c.querySelectorAll('.cat-card-acts button')].map(b => [b.textContent, b.disabled])}}""")
        assert card["shelf"] == "research", card
        assert card["meta"][0].endswith(" · CC BY-NC 4.0 · non-free"), card
        assert ["View graph", False] in card["buttons"], card
        assert not _overflows(page)
        page.js("await new Promise(r => setTimeout(r, 300)); return 1")
        if SHOTS.name:
            page.shot(SHOTS / "card-1440.png")
        page.click(f"{CARD} [data-view=graph]")
        page.js(DRAWN + " await new Promise(r => setTimeout(r, 500)); return 1")
        box = _box(page)
        assert box["role"] == "dialog" and box["centred"], box
        got = page.js(f"""const s = {SHEET};
            const host = s.querySelector('.g-host'), svg = host.querySelector('.g-canvas svg').getBoundingClientRect();
            const nodes = [...host.querySelectorAll('[data-node]')];
            const seen = n => {{ const r = n.getBoundingClientRect();
              return r.left >= svg.left - 1 && r.right <= svg.right + 1 && r.top >= svg.top - 1 && r.bottom <= svg.bottom + 1; }};
            return {{hash: location.hash, title: s.querySelector('h3').textContent,
              credit: s.querySelector('[data-part=entry-credit-line]').innerText,
              nodes: nodes.map(n => n.dataset.node), inView: nodes.filter(seen).length,
              own: nodes.filter(n => n.dataset.node.startsWith('own:')).every(seen),
              more: [...host.querySelectorAll('.g-more')].some(m => !m.hidden),
              fit: host.dataset.fit, text: host.textContent}}""")
        assert got["hash"] == f"#catalog/{ID}/graph" and got["title"] == "Academic Research Skills"
        assert "CC BY-NC 4.0 · non-free · run unmodified" in got["credit"], got["credit"]
        for n in ("haskap:uses", "own:researcher", "own:go-research", "own:integrity",
                  "own:decision", "own:final", "own:go-final", "haskap:approve",
                  "haskap:produces"):
            assert n in got["nodes"], n
        assert "Your go-ahead" in got["text"] and "Integrity check" in got["text"]
        # Fitted: every card in view, or (its pipeline being Haskap's largest graph, kept
        # readable in the pop-up's room) its first stages, with "More" pointing to the rest.
        assert got["fit"] in ("whole", "readable"), got
        assert got["inView"] == len(got["nodes"]) or got["more"], got
        assert not _overflows(page)
        if SHOTS.name:
            page.shot(SHOTS / "graph-pipeline-1440.png")
            # The rest of it, as "More" shows it.
            page.js("const m = [...document.querySelectorAll('[data-part=entry-graph-sheet]"
                    " .g-more')].filter(b => !b.hidden && /↓/.test(b.textContent))[0];"
                    " if (m) m.click(); await new Promise(r => setTimeout(r, 700)); return 1")
            page.shot(SHOTS / "graph-pipeline-more-1440.png")
        # Each other entry point draws its own graph.
        for point, step in (("research", "devil-1"), ("review", "conformance"),
                            ("screen", "calibrate"), ("write", "citations")):
            page.js("const s = document.querySelector('[data-part=catalog-graph-point]');"
                    f" s.value = '{point}'; s.dispatchEvent(new Event('change'));"
                    " await until(() => document.querySelector('[data-part=entry-graph-sheet]"
                    f" [data-node=\"own:{step}\"]'), 15000);"
                    " await new Promise(r => setTimeout(r, 400)); return 1")
            assert not _overflows(page), point
            if SHOTS.name:
                page.shot(SHOTS / f"graph-{point}-1440.png")
        page.press("Escape")
        page.js(f"await until(() => !{POP} && location.hash === '#catalog', 15000); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()
