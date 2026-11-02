# tests/ui/test_diagnose_repair_preview.py
# Purpose: Checks Fix a bug on the Workflows page and in its graphs, in
#   Chrome.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The Workflows page lists Fix a bug under "Build & Develop". Its "View
# graph" draws its own machine with the transitions it executes: inspect, reproduce, the
# reproduction run on the original, its check, repair, before and after, the original
# tests, the repair's check, final verdict, with the loop-backs (another reproduction; a
# repair sent back by its check or by the final verdict) and its ends; every edge's
# condition in words, nothing faded, every title readable. Its View workflow page lists
# the same states in the same order. A stacked plan [Fix a bug, Browser
# validation, Review independently] draws the machine, the browser acceptance and the
# reviewers inside the verdict, and Haskap's final checks and your decision.
# Connections are SIMULATED; previews send no model request. Screenshots go to
# HASKAP_TEST_SHOTS (labelled -preview).

from __future__ import annotations

import itertools
import json

import pytest

from harness.workflow import blueprints as bp
from tests.ui.test_blueprint_previews import _graph
from tests.ui.test_loop_previews import (
    _labels,
    _overlaps,
    _shot,
    _states,
    team,  # noqa: F401 - the shared world
)
from tests.ui.test_stack_ui import (  # noqa: F401
    ZERO,
    _model_requests,
    _page,
    _task,
    world,
)

pytestmark = pytest.mark.browser
DR = "diagnose-repair"
MAIN = ["inspect", "reproduce", "run_reproduction", "check_reproduction", "repair",
        "before_after", "regression_suite", "check_repair", "final", "done"]
BACK = [("check_reproduction", "reproduce"), ("check_repair", "repair"), ("final", "repair")]


# Returns the graph edge id of the hand-off from state a to state z of the
# diagnose-repair machine.
def _e(a: str, z: str) -> str:
    return f"handoff:state:{DR}:{a}->state:{DR}:{z}"


# At desktop and phone sizes, Fix a bug is under Build & Develop; its graph draws
# every state, the main path, loop-backs and ends with readable titles and
# non-overlapping labels; View workflow lists the states in the same order; no model
# request is made.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_workflows_page_offers_it_under_build_and_its_graph_shows_its_transitions(
        team, tmp_path, size):  # noqa: F811
    page = _page(team, tmp_path, size, "/#workflows")
    try:
        page.js("await until(() => document.getElementById('workflow-cards'), 30000); return 1")
        where = page.js("""return {cards: [...document.querySelectorAll('[data-part=workflow-card]')].map(c => c.id)}""")
        assert "wcard-diagnose-repair" in where["cards"], where
        b = bp.blueprint(DR)
        page.js(f"document.getElementById('graph-{DR}').click(); return 1")
        page.js(f"""await until(() => document.getElementById('plan-graph-title').textContent === {json.dumps(b.name)}
            && document.querySelector('#plan-graph-host .g-node[data-node]'), 30000); return 1""",
                timeout=60)
        g = _graph(page)
        drawn = set(g["ids"])
        assert {i for i in drawn if i.startswith("state:") and i.count(":") == 2} == _states(DR)
        edges = set(g["edges"])
        # The work as it goes when it goes well, then each loop-back.
        # (Its workflow view: the work up to Haskap's final checks, which are Haskap's part
        # around it, said under "What it does · Haskap around it", as are its ends.)
        work = MAIN[:MAIN.index("final")]
        assert {_e(a, z) for a, z in itertools.pairwise(work)} <= edges
        assert f"handoff:state:{DR}:check_repair->io:out:candidate" in edges, edges
        assert {_e(a, z).replace("handoff:", "revision:") for a, z in BACK if a != "final"} <= edges
        assert f"handoff:io:in:revision->state:{DR}:repair" in edges, edges
        assert not [e for e in edges if any(f":{x}" in e for x in ("final", "done", "not_reproduced",
                                                                     "no_progress", "blocked"))], edges
        # The cards say who acts: the builder at inspect, reproduce and repair; Haskap elsewhere.
        cards = page.js("""return [...document.querySelectorAll('#plan-graph-host .g-node[data-node^="state:"]')]
            .map(n => [n.dataset.node.split(':').pop(), (n.querySelector('.g-title') || {}).textContent || '',
                       (n.querySelector('.g-sub') || {}).textContent || '', n.getAttribute('aria-label') || ''])""")
        titles = {c[0]: (c[1], c[2]) for c in cards}
        named = {c[0]: c[3] for c in cards}

        # A card's title is its name, or as much as fits its card with "…" (the full name is in
        # its label and in the export).
        def says(step, name):
            shown = titles[step][0]
            return (shown == name or (shown.endswith("…") and name.startswith(shown[:-1]))) and name in named[step]

        assert says("run_reproduction", "Run on original"), (titles, named)
        assert says("before_after", "Before and after"), (titles, named)
        assert says("regression_suite", "Passing tests kept"), (titles, named)
        assert all(titles[s][0] == "Builder" for s in ("inspect", "reproduce", "repair")), titles
        for r in g["read"]:
            assert r["state"] == "planned" and r["op"] >= 0.99 and r["contrast"] >= 4.5, r
            assert r["px"] >= (9 if size == "phone" else 11), r
        labels = _labels(page)
        assert labels and not _overlaps(labels), _overlaps(labels)
        assert any(x["text"] == "Check failed: back to Reproduce, up to 3 times" for x in labels), \
            [x["text"] for x in labels]
        _shot(page, f"diagnose-repair-{size}-preview.png")
        page.js("document.getElementById('plan-graph-close').click(); return 1")
        # View workflow: the same states, in the graph's order, in words.
        page.js(f"document.getElementById('view-{DR}').click(); return 1")
        page.js("await until(() => document.getElementById('workflow-diagnose-repair'), 30000); return 1")
        listed = page.js("""return [...document.querySelectorAll('#workflow-diagnose-repair ol.flow > li')]
            .map(li => li.dataset.key)""")
        assert listed == [x["id"] for x in bp.loop_card(b)["states"]], listed
        assert [x for x in listed if x in MAIN] == MAIN[:9], listed
        if size == "desktop":
            _shot(page, "diagnose-repair-workflow-desktop-preview.png")
        assert _model_requests(team) == ZERO
    finally:
        page.quit()


# A stack of Fix a bug, Test in a browser and Review independently draws the
# repair machine, browser acceptance, the reviewers and Haskap's checks and approval,
# readable and without overlapping labels; no model request is made.
@pytest.mark.parametrize("size", ["desktop"])
def test_a_stack_with_browser_validation_draws_the_repair_loop_and_its_verdict(team, tmp_path,  # noqa: F811
                                                                              size):
    stack = ["diagnose-repair", "browser-validation", "independent-review"]
    shown = [x for x in stack if not bp.hidden_part(x)]       # Haskap's reviews have no row
    sid = _task(team, {"stack": stack,
                       "explanation": "Reproduce the checkout total defect, repair it, check it "
                                      "in the browser."})
    page = _page(team, tmp_path, size, f"/#setup/{sid}")
    try:
        page.js(f"""await until(() => JSON.stringify([...document.querySelectorAll('#stack-editor .stack-row')]
            .map(r => r.dataset.component)) === {json.dumps(json.dumps(shown, separators=(",", ":")))}
            && document.querySelector('#stack-editor[data-state=applied]'), 90000); return 1""",
                timeout=120)
        page.js("document.getElementById('view-plan-graph').click(); return 1")
        page.js("await until(() => document.querySelector('#plan-graph-host .g-node[data-node]'), 30000);"
                " return 1", timeout=60)
        g = _graph(page)
        drawn = set(g["ids"])
        assert {i for i in drawn if i.startswith("state:") and i.count(":") == 2} == _states(DR)
        assert {"step:ticket", "step:gate", "step:approve"} <= drawn
        assert {"agent:security-reviewer", "agent:design-reviewer"} <= drawn
        assert any(i.startswith("agent:browser") for i in drawn), drawn
        # Each check's loop-back, and the final verdict's (from Haskap's reviews) to Repair.
        assert {_e(a, z).replace("handoff:", "revision:") for a, z in BACK if a != "final"} \
            | {f"revision:verdict:reviews->state:{DR}:repair"} <= set(g["edges"]), g["edges"]
        for r in g["read"]:
            assert r["op"] >= 0.99 and r["contrast"] >= 4.5, r
        labels = _labels(page)
        assert not _overlaps(labels), _overlaps(labels)
        _shot(page, f"diagnose-repair-browser-stack-{size}-preview.png")
        assert _model_requests(team) == ZERO
    finally:
        page.quit()
