# tests/ui/test_loop_compose_previews.py
# Purpose: Checks the setup page's plan preview of loop compositions, in Chrome on the
#   real page with no model request.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Improve a measured result hands its candidate to Refine against a rubric, which keeps its fixed
# evaluator; Delegated research and preparation hands its plan to Build in milestones;
# and Plan a change before a loop that takes no plan is refused beside it
# with that loop's reason.
# HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import time

import pytest

from tests.ui.test_blueprint_previews import SHOTS
from tests.ui.test_loop_previews import (  # noqa: F401 - the shared world
    _labels,
    _open_graph,
    _open_setup,
    _overlaps,
    _shot,
    _wait_applied,
    team,
)
from tests.ui.test_stack_ui import ZERO, _model_requests, world  # noqa: F401

pytestmark = pytest.mark.browser


# Chooses workflow bid in the stack editor's add list and presses Add.
def _add(page, bid: str) -> None:
    page.js(f"const s = document.getElementById('stack-add-select'); s.value = '{bid}';"
            " document.getElementById('stack-add').click(); return 1")


# Refine against a rubric added after Improve a measured result receives its candidate and keeps
# the fixed evaluator from Improve a measured result, with readable, non-overlapping labels.
@pytest.mark.parametrize("size", ["desktop"])
def test_refinement_after_optimisation_is_drawn_keeping_the_fixed_evaluator(team, tmp_path,  # noqa: F811
                                                                           size):
    sid, page = _open_setup(team, tmp_path, size, ["measured-optimization", "independent-review"])
    try:
        _add(page, "quality-refinement")
        composed = ["measured-optimization", "quality-refinement", "independent-review"]
        _wait_applied(page, composed)
        assert page.js(f"return setupCache.get('{sid}').choice.stack") == composed
        g = _open_graph(page)
        assert "handoff:io:quality-refinement:in:candidate->state:quality-refinement:produce" in g["edges"]
        assert any(e.startswith("handoff:state:measured-optimization:")
                   and e.endswith("->io:quality-refinement:in:candidate") for e in g["edges"]), g["edges"]
        cards = page.js("return Object.fromEntries([...document.querySelectorAll("
                        "'#plan-graph-host .g-node[data-node^=\"io:quality-refinement:in:\"]')]"
                        ".map(n => [n.dataset.node, n.textContent]))")
        assert "From Improve a measured result" in cards["io:quality-refinement:in:candidate"], cards
        kept = cards["io:quality-refinement:in:evaluator"]
        assert kept.startswith("Fixed evaluator") and "Kept from Improve a measured result" in kept, kept
        assert not _overlaps(_labels(page)), _overlaps(_labels(page))
        for r in g["read"]:
            assert r["op"] >= 0.99 and r["contrast"] >= 4.5, r
        _shot(page, f"compose-mo-qr-{size}-preview.png")
        assert _model_requests(team) == ZERO
    finally:
        page.quit()


# Plan a change with its Use helpers option, added before Build in milestones,
# hands its plan on through a hand-off edge, with no overlapping labels.
@pytest.mark.parametrize("size", ["desktop"])
def test_delegated_research_hands_its_plan_to_long_horizon_in_the_preview(team, tmp_path, size):  # noqa: F811
    _sid, page = _open_setup(team, tmp_path, size, ["long-horizon", "independent-review"])
    try:
        _add(page, "prepare")
        _wait_applied(page, ["prepare", "long-horizon", "independent-review"])
        page.js("document.querySelector('#stack-prepare input[data-option=helpers]').click(); return 1")
        composed = ["prepare-delegated", "long-horizon", "independent-review"]
        _wait_applied(page, composed)
        g = _open_graph(page)
        assert any("long-horizon" in e and "handoff" in e for e in g["edges"]), g["edges"]
        assert not _overlaps(_labels(page)), _overlaps(_labels(page))
        _shot(page, f"compose-delegated-lh-{size}-preview.png")
        assert _model_requests(team) == ZERO
    finally:
        page.quit()


# Plan a change added before Refine against a rubric is refused beside it because
# Refine against a rubric takes no plan; the plan graph is disabled and the stack is not
# changed.
@pytest.mark.parametrize("size", ["desktop"])
def test_research_before_a_loop_that_takes_no_plan_is_refused_beside_it(team, tmp_path, size):  # noqa: F811
    from tests.ui.test_stack_ui import _rows

    stack = ["quality-refinement", "independent-review"]
    sid, page = _open_setup(team, tmp_path, size, stack)
    try:
        _add(page, "prepare")
        page.js("await until(() => document.querySelector('#stack-editor[data-state=invalid]'), 30000);"
                " return 1", timeout=60)
        bad = {r["id"]: r["why"] for r in _rows(page) if r["bad"]}
        assert list(bad) == ["prepare"], bad
        assert bad["prepare"].startswith("Its plan has no use here: Refine against a rubric does not "
                                         "take a plan (it produces one version"), bad
        assert page.js("return document.getElementById('view-plan-graph').disabled") is True
        assert page.js(f"return setupCache.get('{sid}').choice.stack") == stack
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("document.getElementById('stack-editor').scrollIntoView({block: 'start'}); return 1")
            time.sleep(0.4)
            page.shot(SHOTS / f"compose-refused-prepare-qr-{size}-preview.png")
        assert _model_requests(team) == ZERO
    finally:
        page.quit()
