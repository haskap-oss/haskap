# tests/ui/test_documentation_node.py
# Purpose: Checks that Documentation is its own role in the plan and loop previews,
#   never drawn as a builder's helper.
# Used by: pytest (scripts/run_tests.py collects it).
#
# In a loop preview each build state is followed by its own Documentation card in the
# build's row, then the verification: Builder, then Documentation (where the engine runs
# it), then the Haskap check that judges the build, as the run graph's Documentation
# stage sits between Build and Checks.
# In a plan preview it stays its own stage.
# The browser test uses a real Chrome on the real Library page at desktop size; the
# others call harness.ui.plan_preview.plan_graph, the handler of POST /api/plan/graph.
# Nothing runs.

from __future__ import annotations

import pytest

from tests.planning.test_blueprints import CONFIG, world  # noqa: F401 - the fixed team
from tests.support.browser import CHROME
from tests.ui.test_documentation_graph import _preview, _shot
from tests.ui.test_graph_browser import served  # noqa: F401 - fixture used by name

LOOP_STACKS = [["long-horizon", "independent-review"],
               ["test-design", "long-horizon", "independent-review"],
               ["diagnose-repair", "independent-review"]]


# Returns the preview graph that plan_preview.plan_graph builds for `stack` with the
# fixed team of tests/planning/test_blueprints.py.
# Errors: fails the test when the answer's status is not 200.
def _graph(world, stack):  # noqa: F811
    from harness.ui import plan_preview

    code, g = plan_preview.plan_graph({"stack": stack}, world["cfg"], CONFIG)
    assert code == 200, g
    return g


# In each loop stack, every Documentation node is a top-level agent in a stage of its own
# right after its build's (as in Implementation), handed off from the build and on to what
# follows the build, never back into the builder; no node is drawn as a builder's helper.
@pytest.mark.parametrize("stack", LOOP_STACKS, ids=lambda s: "+".join(s))
def test_a_loop_s_documentation_is_its_own_node_between_the_build_and_its_verdict(
        world, stack):  # noqa: F811
    g = _graph(world, stack)
    by = {n["id"]: n for n in g["nodes"]}
    docs = [n for n in g["nodes"] if n.get("role") == "documentation"]
    assert docs, "drawn"
    for d in docs:
        assert d["parent"] is None and d["kind"] == "agent", d
        build = by[d["id"].rsplit(":documentation", 1)[0]]
        rows = [r["id"] for r in g["rows"]]
        assert d["row"] == build["row"] + ":documentation" and rows.index(d["row"]) == rows.index(build["row"]) + 1, (build, d)
        into = [e for e in g["edges"] if e["to"] == d["id"]]
        out = [e for e in g["edges"] if e["from"] == d["id"]]
        assert [e["from"] for e in into] == [build["id"]] and into[0]["kind"] == "handoff"
        assert all(e["kind"] == "handoff" for e in out), out
        # On to what follows the build (as the build goes on; a repair going back to the check it
        # came from is said by its way in, and so is its Documentation's), never back into the
        # builder.
        ons = {e["to"] for e in g["edges"] if e["from"] == build["id"] and e["to"] != d["id"]
               and e["kind"] == "handoff"}
        assert {e["to"] for e in out} <= ons and build["id"] not in {e["to"] for e in out}, (out, ons)
    # Nothing is a helper of a builder unless the plan has builder helpers.
    assert not [n for n in g["nodes"] if n["kind"] == "helper"
                and by.get(n.get("parent") or "", {}).get("role") == "builder"]


# In a plan of Implementation and Independent review, the one Documentation node is
# top-level in the document row.
def test_a_plan_s_documentation_stays_its_own_stage(world):  # noqa: F811
    g = _graph(world, ["implement", "independent-review"])
    [d] = [n for n in g["nodes"] if n.get("role") == "documentation"]
    assert d["parent"] is None and d["row"] == "row:document"


# In Chrome, on the Library previews of long-horizon and implement: no group or pill
# encloses a Documentation card, and no group reads as a Builder's helper.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("bid,size", [("long-horizon", "desktop"), ("implement", "desktop")])
def test_the_preview_draws_no_builder_helper_group_around_documentation(
        served, tmp_path, bid, size):  # noqa: F811
    page = _preview(served, tmp_path, bid, size)
    try:
        page.click("#plan-graph-host [id$=graph-fit]")
        got = page.js("""await new Promise(r => setTimeout(r, 400));
          const host = document.querySelector('#plan-graph-host');
          const docs = [...host.querySelectorAll('.g-node[data-node]')].filter(n => /Documentation/.test(n.textContent));
          const groups = [...host.querySelectorAll('.g-cluster, .g-pill')];
          const inside = (a, b) => a.left >= b.left - 1 && a.right <= b.right + 1 && a.top >= b.top - 1 && a.bottom <= b.bottom + 1;
          return {docs: docs.map(n => n.dataset.node),
                  groups: groups.map(g => ({lead: g.dataset.cluster, text: g.textContent})),
                  wrapped: docs.filter(n => groups.some(g => inside(n.getBoundingClientRect(), (g.querySelector('rect') || g).getBoundingClientRect())))
                               .map(n => n.dataset.node)}""")
        _shot(page, f"graph-{bid}-documentation-own-node-{size}-preview.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert got["docs"], got
    assert got["wrapped"] == [], got
    assert not any("helper" in g["text"] and "Builder" in g["text"] for g in got["groups"]), got


# Diagnose and repair's plan graph draws Documentation after the repair and not after
# the tests-only reproduction, matching loop.engine.Engine._not_documented.
def test_documentation_is_drawn_only_where_the_engine_runs_it(world):  # noqa: F811
    g = _graph(world, ["diagnose-repair", "independent-review"])
    docs = [n["id"] for n in g["nodes"] if n.get("role") == "documentation"]
    assert any(":repair:" in d or d.endswith(":repair:documentation") or ":repair" in d
               for d in docs), docs
    assert not [d for d in docs if ":reproduce" in d], docs
