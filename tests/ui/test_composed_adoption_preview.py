# tests/ui/test_composed_adoption_preview.py
# Purpose: Checks that the composed plan's preview draws only the stages that run,
#   showing Haskap's adoption of a handed candidate instead of a producer.
# Used by: pytest (scripts/run_tests.py collects it).
#
# In [prepare, long-horizon, quality-refinement, browser-validation,
# independent-review], Refine against a rubric is handed Build in milestones's verified
# candidate: the engine adopts it as the first version at its produce state, with no
# producer call, no rebuild and no Documentation pass
# (harness.loop.engine.Engine._adopts).
# The preview draws that state as "Adopts candidate" (Haskap adopts the handed
# candidate) with only the way on the engine takes; the producer still appears where it
# runs (each revision), and a Refine against a rubric handed nothing still produces its own
# first version.
# HASKAP_TEST_SHOTS names a directory for the page's screenshot.

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from tests.planning.test_blueprints import CONFIG, world  # noqa: F401 - the fixed team
from tests.support.shots import shots_folder

SHOTS = shots_folder("composed-adoption-preview")
COMPOSED = ["prepare", "long-horizon", "quality-refinement", "browser-validation",
            "independent-review"]
PRODUCE = "state:quality-refinement:produce"


# Builds the plan preview graph for the stage list `stack` with the fixed team; asserts
# the call answered 200.
# Returns: the graph dict (nodes and edges).
def _plan(world, stack):  # noqa: F811
    from harness.ui import plan_preview

    code, g = plan_preview.plan_graph({"stack": stack}, world["cfg"], CONFIG)
    assert code == 200, g
    return g


# In the composed plan, Refine against a rubric's produce state is a Haskap "Adopts
# candidate" check with no agent, no Documentation pass and one way on; the producer
# appears only at revise.
def test_the_composed_preview_draws_the_adoption_not_a_producer(world):  # noqa: F811
    g = _plan(world, COMPOSED)
    nodes = {n["id"]: n for n in g["nodes"]}
    n = nodes[PRODUCE]
    assert (n["kind"], n["label"], n.get("haskap"), n["owner"]) == (
        "check", "Adopts candidate", True, "haskap")
    assert n["sub"] == "Haskap adopts the handed candidate"
    assert not n["agent"] and not n["planned_model"] and "Build in milestones" in n["detail"]
    # No Documentation pass on a build that does not happen.
    assert f"{PRODUCE}:documentation" not in nodes
    # Only the way on with the candidate: never "nothing was committed".
    out = [e for e in g["edges"] if e["from"] == PRODUCE]
    assert [e["to"] for e in out] == ["state:quality-refinement:mechanical"], out
    # Handed on into it through its input card (its "Uses" column, as its workflow draws it).
    card = "io:quality-refinement:in:candidate"
    assert any(e["from"] == "state:long-horizon:checkpoint" and e["to"] == card for e in g["edges"])
    assert any(e["from"] == card and e["to"] == PRODUCE for e in g["edges"])
    # The builder runs where it does: each revision of the best version.
    rev = nodes["state:quality-refinement:revise"]
    assert rev["kind"] == "agent" and rev["label"] == "Builder" and rev["planned_model"]
    # Every agent node drawn on Refine against a rubric is one that is asked.
    asked = {x["id"] for x in g["nodes"] if x["kind"] == "agent"
             and x["id"].startswith("state:quality-refinement:")}
    assert PRODUCE not in asked and "state:quality-refinement:revise" in asked


# A Refine against a rubric with no stage before it keeps a Builder agent at produce, leading to
# mechanical (the stall diagnosis is the engine's, not a step drawn).
def test_a_quality_refinement_handed_nothing_still_produces_its_first_version(world):  # noqa: F811
    g = _plan(world, ["quality-refinement", "independent-review"])
    n = next(x for x in g["nodes"] if x["id"] == PRODUCE)
    assert n["kind"] == "agent" and n["label"] == "Builder"
    assert {e["to"] for e in g["edges"] if e["from"] == PRODUCE} == {"state:quality-refinement:mechanical"}


READ = """
  // The preview shows every step first (its one switch folds them).
  await until(() => document.querySelector('#plan-graph-host [id$=graph-groups]:not([hidden])'), 30000);
  await until(() => document.querySelector('#plan-graph-host [data-node="state:quality-refinement:produce"]'), 30000);
  await new Promise(r => setTimeout(r, 600));
  const host = document.getElementById('plan-graph-host');
  const n = host.querySelector('[data-node="state:quality-refinement:produce"]');
  return {label: n.getAttribute('aria-label') || n.textContent, state: n.dataset.state,
          producers: [...host.querySelectorAll('.g-node[data-node^="state:quality-refinement:"]')]
            .filter(x => /Builder/.test(x.getAttribute('aria-label') || x.textContent)).map(x => x.dataset.node)};
"""


# In Chrome, the opened composed-plan preview labels the produce node "Adopts candidate"
# in the planned state, and the only Builder node is revise.
# Starts a signed-in UI server on a free port with an empty runs folder; stops it
# afterwards.
@pytest.mark.browser
def test_the_preview_page_shows_the_adoption(world, tmp_path):  # noqa: F811
    from harness.config import load_config
    from harness.ui import server
    from tests.support import signin
    from tests.support.browser import CHROME, Page

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    root = tmp_path / "runs"
    root.mkdir()
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=1440, height=1000)
    try:
        signin.open_signed_in(page, base, "/", session=signin.owner_session(base))
        page.js("await until(() => typeof openPlanGraph === 'function', 20000);"
                f" openPlanGraph({{title: 'Composed plan', body: {{stack: {COMPOSED!r}}}, key: 'minor21'}});"
                " return 1")
        got = page.js(READ)
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("const n = document.querySelector('#plan-graph-host [data-node=\"state:quality-refinement:produce\"]');"
                    " n.dispatchEvent(new MouseEvent('click', {bubbles: true}));"
                    " await new Promise(r => setTimeout(r, 500)); return 1")
            page.shot(SHOTS / "composed-adoption-preview.png")
        assert not page.errors, page.errors
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    assert "Adopts candidate" in got["label"], got
    assert got["state"] == "planned"
    assert got["producers"] == ["state:quality-refinement:revise"], got
