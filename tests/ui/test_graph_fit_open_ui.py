# tests/ui/test_graph_fit_open_ui.py
# Purpose: Checks in headless Chrome that a graph opens fitted (page/graph.js mountGraph's fit:
#   Fit's view once its box has its final size): the plan card's workflow graph (page/plan.js),
#   a workflow's View graph on Agents & workflows (page/myagents.js) and an entry's View graph
#   on the Catalog (page/catalog.js), at desktop and phone widths. Fitted: the drawing fills its
#   canvas, and every card is inside the view, or the graph is too large to read whole and a
#   "More" pointer says where the rest is (the one tests/ui/test_graph_overlaps_ui.py accepts).
#   A View graph moved and closed opens fitted again.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.runtime import confine
from harness.ui import agents_page
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.planning.test_team_tree_ui import world  # noqa: F401
from tests.support import signin
from tests.support.browser import Page
from tests.ui.test_agents_page_ui import _workflows

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

# How the graph inside SEL shows on screen, once its view stopped moving: data-fit (Fit's view),
# the canvas's and its drawing's heights, the cards cut by the view's edges, the "More" pointers
# shown (each visible) and the zoom.
FITTED = """
const host = await until(() => { const h = document.querySelector(SEL + ' .g-host');
  return h && h.dataset.fit && h.querySelector('g.g-vp .g-node') && h; }, 20000);
let zoom = '';
for (let i = 0; i < 40 && zoom !== host.dataset.zoom; i++) { zoom = host.dataset.zoom; await new Promise(r => setTimeout(r, 150)); }
const svg = host.querySelector('g.g-vp').ownerSVGElement, r = svg.getBoundingClientRect();
const canvas = host.querySelector('.g-canvas');
const cut = [...svg.querySelectorAll('g.g-vp .g-node > rect.g-card')].map(c => c.getBoundingClientRect())
  .filter(b => b.width && (b.left < r.left - 1 || b.right > r.right + 1 || b.top < r.top - 1 || b.bottom > r.bottom + 1)).length;
const more = (host.dataset.more || '').split(' ').filter(Boolean);
return {fit: host.dataset.fit, zoom: +host.dataset.zoom, cut, more,
  moreShown: more.every(d => { const b = host.querySelector('.g-more[data-dir=' + d + ']'); return b && !b.hidden && b.offsetWidth > 0; }),
  // (The column stands under the drawing in a slim place.)
  drawing: Math.round(r.height + (canvas.classList.contains('g-stack') ? canvas.querySelector('.g-side').getBoundingClientRect().height : 0)), canvas: Math.round(canvas.clientHeight)};
"""


def _fitted(page, sel: str) -> dict:
    return page.js(f"const SEL = {sel!r};" + FITTED)


# Fitted: Fit's view on a drawing as tall as its canvas, every card in view or a "More" pointer.
def _check(got: dict, where: str) -> None:
    assert got["fit"] in ("whole", "readable"), (where, got)
    assert abs(got["drawing"] - got["canvas"]) <= 3, (where, got)
    assert got["cut"] == 0 or (got["more"] and got["moreShown"]), (where, got)


@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_graphs_open_fitted(world, tmp_path, monkeypatch, width, height):  # noqa: F811
    from harness.entries import install
    from tests.support import planner_standin

    monkeypatch.setattr(agents_page, "workflows", _workflows)
    # The plan's entries count as installed here, whatever this computer has: Haskap asks before
    # planning with one that is not (f5950f42), which is not what this test is about.
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    standin = planner_standin.install(monkeypatch)
    standin.queue.append([("call", "propose_task", {
        "title": "Build it and check it", "goal": "A tested build",
        "kill_criteria": ["the build fails"], "plan": [
            {"entry": "superpowers", "entry_point": "plan-and-build", "does": "build it"},
            {"entry": "gitleaks", "entry_point": "scan", "does": "look for secrets"}]}),
        ("text", "Here is the plan.")])
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        signin.open_signed_in(page, world, "/#agent-profiles")
        # A workflow's View graph: a wide pop-up, fitted as it opens.
        page.js("""await until(() => document.getElementById('aw-tab-workflows'), 30000);
            document.getElementById('aw-tab-workflows').click();
            document.querySelector('#workflow-card-c-1 [data-part=view-graph]').click(); return 1""")
        first = _fitted(page, ".modal.aw-graph")
        _check(first, "View graph")
        if width > 600:
            # Wide enough to read whole: the whole graph, every card in view.
            assert first["fit"] == "whole" and first["cut"] == 0, first
        # Moved, closed and opened again: fitted again.
        moved = page.js("""const m = document.querySelector('.modal.aw-graph'), h = m.querySelector('.g-host');
            m.querySelector('[id$=graph-zoom-out]').click();
            const z = +h.dataset.zoom;
            m.querySelector('[data-part=pop-close]').click();
            await until(() => !document.querySelector('.modal.aw-graph'), 5000);
            document.querySelector('#workflow-card-c-1 [data-part=view-graph]').click(); return z""")
        again = _fitted(page, ".modal.aw-graph")
        _check(again, "View graph opened again")
        assert abs(moved - first["zoom"]) > 0.01 and abs(again["zoom"] - first["zoom"]) < 0.01, (moved, first, again)
        # An entry's View graph on the Catalog.
        page.js("""document.querySelector('.modal.aw-graph [data-part=pop-close]').click();
            location.hash = '#catalog/claude-code/graph'; return 1""")
        _check(_fitted(page, "[data-part=entry-graph-sheet]"), "Catalog View graph")
        # The plan card's workflow graph.
        page.js("""location.hash = '#catalog'; const r = await post('/api/agents/planner', {request: 'Build it and check it',
                connection: '""" + planner_standin.CONNECTION + """'});
            location.hash = '#planner/' + r.id; return 1""")
        _check(_fitted(page, "#plan-card [data-part=plan-workflow-graph]"), "plan card")
        assert not page.errors, page.errors
    finally:
        page.close()
