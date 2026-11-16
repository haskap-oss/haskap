# tests/ui/test_graph_language.py
# Purpose: Checks one visual language for a loop workflow's graph, a plan's preview and
#   a run's graph (harness/ui/page/graph.js, harness/ui/loop_graph.py,
#   harness/ui/process_graph.py), in real Chrome.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Two views and one switch: every step of every workflow first (a run, a plan's preview;
# desktop and phone), and "Fold workflows" folds each into one card; pressed again, the
# very same drawing comes back. Nothing opens or folds one workflow alone, so no third
# view exists; the choice holds for the other graphs while the page is open.
# A solid line is a move from one step to another; only a step that runs on a condition
# (Documentation, the dependency check, a branch step) is drawn dashed, as a card, in a workflow, a
# preview and a run alike. The key lists exactly what the graph draws.
# A workflow's view and a run's stand in the same places: the steps of Build in milestones
# are where its workflow draws them, what it uses above them (harness/ui/workflow_view.py).
# Legible on desktop and phone, for a single loop run, a composed run, a non-loop run
# and a stacked one: at Fit every word is at least the readable size
# (graph_fit.READ_PX), with every step shown and folded; the whole graph fits inside the
# canvas through the overview; the first view's words are 7.5 px or more.
# Simulated records on the plans the compiler makes; previews and runs send no model
# request (no agent ran).

from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from harness.record import events
from harness.ui import loop_graph
from tests.planning.test_blueprints import (
    CONFIG,
    world,  # noqa: F401 - the fixed team
)
from tests.planning.test_blueprints import _definition as _stack_definition
from tests.support import audit_fixture as af
from tests.support import graph_fit
from tests.support import graph_world as gw
from tests.ui.test_process_graph import DONE, loop_run
from tests.ui.test_process_graph_browser import IDS, standin_chain

LEGIBLE = 7.5
STACK = ["prepare", "test-design", "implement", "independent-review"]
# The branch steps of the stand-in chain's loops (off their main way: dashed, with their rule).
BRANCHES = ("state:long-horizon:repair", "state:long-horizon:final_repair", "state:quality-refinement:revise")
LOOPS = ["evidence-research", "computational-research", "diagnose-repair",
         "measured-optimization", "long-horizon", "quality-refinement"]


# Returns the plan preview graph for `stack` from harness.ui.plan_preview.
# Errors: AssertionError when the preview does not answer 200.
def _plan(world, stack):  # noqa: F811
    from harness.ui import plan_preview

    code, g = plan_preview.plan_graph({"stack": stack}, world["cfg"], CONFIG)
    assert code == 200, g
    return g


# Writes a finished run of a stacked plan without loops (Research, Tests first, a build
# and its independent review) that waits for approval, and returns its directory.
def stacked_run(root: Path, world) -> Path:  # noqa: F811
    d = _stack_definition(world, STACK)
    c = gw.Clock(datetime(2026, 10, 12, 9, 0, 0, tzinfo=UTC))
    log, run = gw._start(root, "run-lang-stack", d, c)
    builder = next(s["id"] for s in d["slots"] if s["role"] == "builder")
    t = [1.0]

    # Records event `e` seven simulated seconds after the previous one.
    def at(e):
        t[0] += 7
        log.record(e.model_copy(update={"ts": c(t[0])}))
    at(events.TicketValidated(ticket_id="T-1"))
    for stage, role in (("compare", "rnd_compare"), ("test_design", "test_engineer")):
        at(af.role_started(stage=stage, role=role, ticket_id=None, builder_id=None, round=None))
        at(af.role_ended(stage=stage, role=role, ticket_id=None, builder_id=None, round=None))
    at(af.round_start(1))
    at(af.role_started(builder_id=builder, candidate_id="candidate-a", round=1))
    at(af.role_ended(builder_id=builder, candidate_id="candidate-a", round=1))
    at(af.build(builder_id=builder, candidate_id="candidate-a", round=1, model=gw.CLAUDE["model"],
                family="anthropic"))
    for role in ("security_reviewer", "architecture_reviewer"):
        at(af.role_started(stage="review", role=role, builder_id=None, candidate_id="candidate-a", round=1))
        at(af.role_ended(stage="review", role=role, builder_id=None, candidate_id="candidate-a", round=1))
        at(af.verdict(role=role, verdict="pass", round=1))
    at(events.Gate(ticket_id="T-1", round=1, branch="b1", passed=False, failures=["human_approval"],
                   findings=[]))
    at(af.outcome("awaiting_approval"))
    at(af.run_end())
    return run


# ------------------------------------------------------------------ the data



# A study's output is its own report: Computational research's card names the study report and
# describes what a study reports (answers from recorded measurements), never a sourced report of
# quoted claims; Research from sources's output is still the sourced report.
def test_a_studys_output_card_describes_the_study_report(world):  # noqa: F811
    # Returns: (label, what it holds) of blueprint bid's report output card.
    def out(bid):
        [n] = [n for n in loop_graph.fragment(bid, world["cfg"], CONFIG)["nodes"] if n["id"] == "io:out:report"]
        return n["label"], n["assignment"]

    label, what = out("computational-research")
    assert label == "Study report" and "measurements" in what, what
    assert "quotation" not in what and "source" not in what, what
    label, what = out("evidence-research")
    assert label == "Sourced report" and "quotation" in what, what


# ------------------------------------------------------------------ the page

# Starts a UI server on a scratch port over the runs folder `root`.
# Returns: (server, base address); the caller shuts the server down.
def _serve(root: Path):
    from harness.config import load_config
    from harness.ui import server

    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=root.parent / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


# What a graph host draws, read the same way for a run, a preview and a workflow.
DRAWN = """
  const host = HOST;
  const dash = e => getComputedStyle(e).strokeDasharray;
  const nodes = [...host.querySelectorAll('.g-canvas svg .g-node')];
  const btn = host.querySelector('[id$=graph-groups]');
  return {ids: nodes.map(n => n.dataset.node).sort(),
    groups: nodes.filter(n => n.dataset.kind === 'group').map(n => n.dataset.node),
    button: btn && !btn.hidden ? btn.textContent : '',
    toggles: host.querySelectorAll('[data-group-toggle], [data-part=graph-process-toggle]').length,
    dashedLines: [...host.querySelectorAll('.g-canvas path.g-edge')].filter(p => dash(p) !== 'none').map(p => p.dataset.edge),
    lines: host.querySelectorAll('.g-canvas path.g-edge').length,
    dashedCards: nodes.filter(n => dash(n.querySelector('.g-card')) !== 'none').map(n => n.dataset.node).sort(),
    condCards: nodes.filter(n => n.classList.contains('g-cond')).map(n => n.dataset.node).sort(),
    key: [...host.querySelectorAll('.g-legend :is([data-k], [data-line], [data-mark])')].map(x => x.dataset.k || x.dataset.line || x.dataset.mark)};
"""
# At Fit: every card inside the canvas, and the smallest word's size on screen.
FIT = """
  const host = HOST;
  host.querySelector('[id$=graph-fit]').click();
  await new Promise(r => setTimeout(r, 400));
  const c = host.querySelector('.g-canvas').getBoundingClientRect(), out = [];
  for (const e of host.querySelectorAll('.g-canvas svg .g-node, .g-canvas svg .g-group')) {
    const r = e.getBoundingClientRect();
    if (r.left < c.left - 1 || r.right > c.right + 1 || r.top < c.top - 1 || r.bottom > c.bottom + 1)
      out.push(e.dataset.node || e.dataset.group);
  }
  return {out, min: MIN, zoom: +host.dataset.zoom};
"""
MIN = """Math.min(...[...host.querySelectorAll('.g-canvas svg text')]
  .filter(t => t.textContent.trim() && t.getBoundingClientRect().width)
  .map(t => parseFloat(getComputedStyle(t).fontSize) * t.getScreenCTM().a))"""
RUN = "document.querySelector('#panel-graph [data-part=graph]')"


# Navigates the page to the run's Graph tab and waits for that run's graph to draw and
# settle.
def _open_run(page, run: Path) -> None:
    page.js(f"location.hash = '#run/{run.name}/graph';"
            f" await until(() => document.querySelector('#panel-graph [data-part=graph]')"
            f" && document.querySelector('#panel-graph [data-part=graph]').dataset.run === {json.dumps(run.name)}"
            " && document.querySelector('#panel-graph svg .g-node'), 20000);"
            " await document.fonts.ready; await new Promise(r => setTimeout(r, 600)); return 1")


# Presses the fold switch of the graph in `host` (a JS expression; the run's graph by
# default) and waits for it to redraw.
def _switch(page, host: str = RUN) -> None:
    page.js(f"{host}.querySelector('[id$=graph-groups]').click(); await new Promise(r => setTimeout(r, 500)); return 1")


# In Chrome on desktop and phone, a loop, composed, plain and stacked run are readable
# at Fit, folded or not, fit whole in the canvas through the overview, and have a
# legible first view.
@pytest.mark.browser
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_each_kind_of_run_is_legible_at_fit(world, tmp_path, size):  # noqa: F811
    from tests.support import signin
    from tests.support.browser import CHROME, Page

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    root = tmp_path / "pr" / "runs"
    _a, chain = standin_chain(root, _stack_definition(world, IDS))
    single = loop_run(root, "run-lang-loop", DONE, ending="awaiting_approval", kind="completed")
    plain = gw.completed_run(root, "run-lang-plain")
    stacked = stacked_run(root, world)
    srv, base = _serve(root)
    w, h = {"desktop": (1440, 900), "phone": (390, 844)}[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    fit = FIT.replace("HOST", RUN).replace("MIN", MIN)
    # The whole graph: Fit, and when that shows a readable part, the overview's "Whole graph".
    whole = FIT.replace("host.querySelector('[id$=graph-fit]').click();", graph_fit.whole("host")).replace("HOST", RUN).replace("MIN", MIN)
    first = ("const host = HOST; await new Promise(r => setTimeout(r, 200)); return {min: MIN};"
             .replace("HOST", RUN).replace("MIN", MIN))
    got = {}
    try:
        signin.open_signed_in(page, base, "/", session=signin.owner_session(base))
        for name, run in (("loop", single), ("composed", chain), ("plain", plain), ("stacked", stacked)):
            _open_run(page, run)
            got[name + "-first"] = page.js(first)
            got[name] = page.js(fit)
            got[name + "-whole"] = page.js(whole)
            if name in ("loop", "composed"):
                _switch(page)
                got[name + "-folded"] = page.js(fit)
                got[name + "-folded-whole"] = page.js(whole)
                _switch(page)
        assert not page.errors, page.errors
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    # Every graph readable at Fit (whole when its words are readable
    # whole, else a readable part), whole inside the canvas through
    # the overview, and its first view legible; folded or every step.
    read = graph_fit.READ_PX[size]
    for name in ("loop", "composed", "plain", "stacked", "loop-folded", "composed-folded"):
        assert got[name]["min"] >= read - 0.01, (name, got[name])
        assert got[name + "-whole"]["out"] == [], (name, got[name + "-whole"])
    for name in ("loop", "composed", "plain", "stacked"):
        assert got[name + "-first"]["min"] >= LEGIBLE, (name, got[name + "-first"])
