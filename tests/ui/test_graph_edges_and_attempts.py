# tests/ui/test_graph_edges_and_attempts.py
# Purpose: Checks a run page in Chrome: an answer Haskap did not accept is not a block,
#   a stage is completed only when all its steps are, and the first graph view cuts no
#   card at its edges.
# Used by: pytest (scripts/run_tests.py collects it).
#
# At a desktop (1440x900) and a phone (390x844):
# Activity: the security reviewer's first answer, which Haskap did not accept as a
# review (review_invalid, retried), is shown as not accepted and asked again, with a
# warning; never "blocked". The graph's earlier attempt is not shown as completed
# either.
# Graph: the dependency-check stage, not reached, is not "Completed"; nor is a loop
# plan's final verdict group with a check not reached.
# Graph: the first view of a graph too large to read whole cuts no card at the drawing's
# left or right edge (beside the overview column a cut card reads as covered by it), and
# Fit keeps that.
# Records are simulated (tests/support/graph_world.reviewed_once_run on the plan the
# compiler makes for test design, implementation and independent review); no agent runs.
# HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import time

import pytest

from tests.planning.test_blueprints import _definition as _stack_definition
from tests.planning.test_blueprints import world  # noqa: F401 - the fixed team
from tests.support import graph_world as gw
from tests.support.shots import shots_folder
from tests.ui.test_graph_readable import FIT, HOST, SIZES, _open, _serve

SHOTS = shots_folder("graph-edges-attempts")

# The cards of the drawing that cross its left or right edge (partly shown).
CUT = """
  const host = HOST; await new Promise(r => setTimeout(r, 350));
  const c = host.querySelector('.g-canvas > svg').getBoundingClientRect(), cut = [], whole = [];
  for (const e of host.querySelectorAll('.g-canvas > svg .g-node[data-node]')) {
    const r = e.getBoundingClientRect();
    if (r.bottom <= c.top || r.top >= c.bottom || r.right <= c.left + 0.5 || r.left >= c.right - 0.5) continue;
    if ((r.left < c.left - 0.5 && r.right > c.left + 0.5) || (r.left < c.right - 0.5 && r.right > c.right + 0.5)) cut.push(e.dataset.node);
    else whole.push(e.dataset.node);
  }
  return {cut, whole, overview: host.dataset.overview || '', k: HaskapGraph.state(host.dataset.run).t.k,
          read: HaskapGraph.state(host.dataset.run).read};
""".replace("HOST", HOST)


# Opens a signed-in Chrome page of the given size on the home page; skips the test when
# there is no headless Chrome.
# Returns: the Page (the caller closes it).
def _page(tmp_path, base, session, size):
    from tests.support import signin
    from tests.support.browser import CHROME, Page

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", *SIZES[size])
    signin.open_signed_in(page, base, "/", session=session)
    return page


# Saves a screenshot under SHOTS when HASKAP_TEST_SHOTS is set.
def _shot(page, name):
    if SHOTS.parts:
        page.shot(SHOTS / name)


STACK = ["test-design", "implement", "independent-review"]


# Activity shows the reviewer's rejected first answer as a warning that was asked again,
# with one real block; the graph shows the dependency stage not reached and no attempt
# card completed.
# In Chrome at desktop and phone sizes; screenshots when HASKAP_TEST_SHOTS is set.
@pytest.mark.browser
@pytest.mark.parametrize("size", list(SIZES))
def test_an_answer_not_accepted_is_no_block_and_a_stage_is_completed_only_when_its_steps_are(
        world, tmp_path, size):  # noqa: F811
    from tests.support import signin

    root = tmp_path / "pr" / "runs"
    run = gw.reviewed_once_run(root, definition=_stack_definition(world, STACK))
    srv, base = _serve(root)
    page = None
    try:
        session = signin.owner_session(base)
        page = _page(tmp_path, base, session, size)
        rows = page.js(f"location.hash = '#run/{run.name}/activity'; await until(() => document.querySelectorAll("
                       "'#panel-activity li.tl').length > 6 && document.querySelector('#panel-activity').offsetParent, 20000);"
                       " await new Promise(r => setTimeout(r, 400));"
                       " [...document.querySelectorAll('#panel-activity li.tl')].find(li => /not accepted/.test(li.textContent))"
                       ".scrollIntoView({block: 'center'});"
                       " return [...document.querySelectorAll('#panel-activity li.tl')].map(li => ({st: li.dataset.st || '',"
                       " text: li.querySelector('.tl-what').textContent})).filter(r => /Security reviewer/.test(r.text))")
        _shot(page, f"activity-{size}.png")
        said = [(r["st"], r["text"]) for r in rows]
        [first] = [r for r in said if "not accepted" in r[1]]
        assert first[0] == "warning" and "Haskap asked it again" in first[1], said
        assert "opened no changed file" in first[1] and "blocked" not in first[1], said
        assert [r for r in said if r[0] == "blocked"] == [r for r in said if "reviewer blocked" in r[1]], said
        assert len([r for r in said if "reviewer blocked" in r[1]]) == 1, said
        _open(page, run.name)
        _shot(page, f"graph-{size}.png")
        got = page.js(f"""const host = {HOST};
            const st = [...host.querySelectorAll('[data-part=graph-stages] button')].map(b => [b.dataset.stage, b.dataset.state]);
            const at = [...host.querySelectorAll('.g-canvas > svg .g-node[data-node^="attempt:"]')].map(e => e.dataset.state || e.getAttribute('class'));
            return {{stages: Object.fromEntries(st), attempts: at}}""")
        assert got["stages"]["row:deps"] == "not_reached", got
        assert got["stages"]["agent:coordinator"] == "completed", got
        assert got["attempts"] and all("completed" not in a for a in got["attempts"]), got
        assert not page.errors, page.errors
    finally:
        if page is not None:
            page.close()
        srv.shutdown()
        srv.server_close()


# On a desktop the first view and Fit of a graph too large to read whole show the review
# cards whole beside the overview column, at a readable scale; on a phone the overview
# is the line above the drawing.
@pytest.mark.browser
@pytest.mark.parametrize("size", list(SIZES))
def test_the_first_view_of_a_large_graph_cuts_no_card_at_its_edges(world, tmp_path, size):  # noqa: F811
    from tests.support import signin

    root = tmp_path / "pr" / "runs"
    b = gw.reviewed_once_run(root, definition=_stack_definition(world, STACK))
    srv, base = _serve(root)
    page = None
    try:
        session = signin.owner_session(base)
        page = _page(tmp_path, base, session, size)
        _open(page, b.name)
        first = page.js(CUT)
        _shot(page, f"large-first-{size}.png")
        assert first["k"] >= first["read"] - 1e-6, "readable, as before"
        if size == "phone":
            # No column beside the drawing: a line above it names the stage in view.
            assert first["overview"] == "nav", first
            return
        assert first["overview"] == "side" and first["cut"] == [], first
        assert {"agent:security-reviewer", "agent:design-reviewer"} <= set(first["whole"]), first
        fit = page.js(FIT + CUT)
        assert fit["cut"] == [] and fit["k"] >= fit["read"] - 1e-6, fit
    finally:
        if page is not None:
            page.close()
        srv.shutdown()
        srv.server_close()


# harness.ui.loop_graph.groups marks a loop plan's final verdict group not reached while
# one of its checks was never reached on a finished run, and completed once every check
# is.
def test_a_final_verdict_group_is_completed_only_when_every_check_in_it_is():
    from harness.ui import loop_graph

    g = {"stack": {"phases": [{"blueprint": "quality-refinement", "kind": "loop"}]},
         "rows": [{"id": "row:quality-refinement:produce"}, {"id": "row:services"}]}
    nodes = [{"id": "state:quality-refinement:produce", "row": "row:quality-refinement:produce",
              "state": "completed"},
             {"id": "agent:security-reviewer", "row": "row:services", "state": "completed",
              "label": "Security reviewer"},
             {"id": "step:gate", "row": "row:services", "state": "not_reached", "label": "Final checks"}]
    [verdict] = [x for x in loop_graph.groups(g, nodes, preview=False, over=True) if x["kind"] == "verdict"]
    assert verdict["state"] == "not_reached", verdict
    nodes[2]["state"] = "completed"
    [verdict] = [x for x in loop_graph.groups(g, nodes, preview=False, over=True) if x["kind"] == "verdict"]
    assert verdict["state"] == "completed", verdict
