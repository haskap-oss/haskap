# tests/ui/test_process_preview.py
# Purpose: Checks the composed plan's graph preview on the setup page before Start,
#   unfolded and folded, in Chrome at desktop and phone sizes.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The composed stack (Research and preparation, Long-horizon project, Quality
# refinement, the browser check and the reviews) first shows every step of every
# workflow: its first view legible, readable at Fit and whole through the overview.
# "Fold workflows" folds each workflow into one card, the plan readable at Fit (on a
# phone in Full screen, since the dialog's header leaves little room), and pressed again
# the same drawing comes back.
# No model is asked: a preview sends nothing. HASKAP_TEST_SHOTS names a directory for
# screenshots.

from __future__ import annotations

import time

import pytest

from tests.support import graph_fit
from tests.ui.test_blueprint_previews import SHOTS, _graph
from tests.ui.test_loop_previews import (  # noqa: F401 - its fixture
    _open_graph,
    _open_setup,
    team,
)
from tests.ui.test_stack_ui import (  # noqa: F401 - the shared world
    ZERO,
    _model_requests,
    world,
)

pytestmark = pytest.mark.browser
STACK = ["prepare", "long-horizon", "quality-refinement", "browser-validation", "independent-review"]
LEGIBLE = 7.5

FIT = """
  const host = document.getElementById('plan-graph-host');
  host.querySelector('[id$=graph-fit]').click();
  await new Promise(r => setTimeout(r, 500));
  const canvas = host.querySelector('.g-canvas').getBoundingClientRect();
  const out = [];
  for (const e of host.querySelectorAll('.g-canvas svg .g-node')) {
    const r = e.getBoundingClientRect();
    if (r.left < canvas.left - 1 || r.right > canvas.right + 1 || r.top < canvas.top - 1 || r.bottom > canvas.bottom + 1)
      out.push(e.dataset.node);
  }
  let min = 99;
  for (const t of host.querySelectorAll('.g-canvas svg text')) {
    if (!t.textContent.trim() || !t.getBoundingClientRect().width) continue;
    min = Math.min(min, parseFloat(getComputedStyle(t).fontSize) * t.getScreenCTM().a);
  }
  return {out, min, ids: [...host.querySelectorAll('.g-canvas svg .g-node')].map(e => e.dataset.node)};
"""


FIRST = FIT.replace("host.querySelector('[id$=graph-fit]').click();", "")
# The whole plan: Fit, and when that shows a readable part, the overview's "Whole graph".
WHOLE = FIT.replace("host.querySelector('[id$=graph-fit]').click();", graph_fit.whole("host"))


# The plan graph first draws every step, including both loops' states, legibly and
# readable at Fit; folded, each workflow and the final verdict are one card each,
# readable and whole; unfolding again gives the same nodes; no model request is sent.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_composed_preview_shows_every_step_first_and_folds_legibly(team, tmp_path, size):  # noqa: F811
    _sid, page = _open_setup(team, tmp_path, size, STACK)
    try:
        _open_graph(page)
        early = page.js(FIRST)
        if size == "phone":
            # The dialog's header leaves a phone little room: Full screen gives the graph the window.
            page.js("document.querySelector('#plan-graph-host [id$=graph-full]').click();"
                    " await new Promise(r => setTimeout(r, 600)); return 1")
        every = page.js(FIT)
        every_whole = page.js(WHOLE)
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            time.sleep(0.4)
            page.shot(SHOTS / f"composed-plan-every-step-{size}-preview.png")
        page.js("document.querySelector('#plan-graph-host [id$=graph-groups]').click();"
                " await new Promise(r => setTimeout(r, 500)); return 1")
        got = page.js(FIT)
        got_whole = page.js(WHOLE)
        if SHOTS.name:
            time.sleep(0.4)
            page.shot(SHOTS / f"composed-plan-{size}-preview.png")
        page.js("document.querySelector('#plan-graph-host [id$=graph-groups]').click();"
                " await new Promise(r => setTimeout(r, 500)); return 1")
        again = _graph(page)
        assert _model_requests(team) == ZERO
    finally:
        page.quit()
    # Every step first: no workflow folded, both machines drawn, its first
    # view legible; readable at Fit, and the whole of it inside the canvas
    # through the overview.
    drawn = set(every["ids"])
    assert not [i for i in drawn if i.startswith("group:")], drawn
    assert {"state:long-horizon:increment", "state:quality-refinement:revise"} <= drawn
    read = graph_fit.READ_PX[size]
    assert early["min"] >= LEGIBLE and every["min"] >= read - 0.01 and every_whole["out"] == [], (early, every, every_whole)
    # Folded: each workflow one card, the final verdict's checks one more;
    # the whole plan readable at Fit, and whole through the overview.
    assert got["min"] >= read - 0.01 and got_whole["out"] == [], (got, got_whole)
    ids = set(got["ids"])
    assert {"group:prepare", "group:long-horizon", "group:quality-refinement", "group:verdict"} <= ids, ids
    assert not any(i.startswith("state:") for i in ids), ids
    # Pressed again: the very same drawing as first.
    assert set(again["ids"]) == drawn
