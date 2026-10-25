# tests/ui/test_process_graph_browser.py
# Purpose: Checks the run page's Graph of a composed, resumed run in Chrome
#   (harness/ui/process_graph.py, harness/ui/page/graph.js).
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_graph_language.py (IDS, standin_chain),
#   tests/ui/test_graph_overview.py (IDS, standin_chain),
#   tests/ui/test_graph_readable.py (IDS, standin_chain).
#
# Every step of every workflow is shown first, its first view legible, readable at Fit
# and the whole chain inside the view through the overview; "Fold workflows" folds each
# workflow into one card, readable at Fit on a desktop and on a phone, and pressing a
# folded card shows every step again; the 300-DPI export draws the graph as it is shown
# (folded or open).
# The stand-in chain has the shape of a live composed run: Research and preparation,
# Long-horizon project, Quality refinement (paused once in its verdict and resumed by a
# later run), the browser check and the reviews in the final verdict. SIMULATED records
# on the plan the compiler makes for that stack; no agent ran.

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from harness.record import events
from tests.planning.test_blueprints import _definition as _stack_definition
from tests.planning.test_blueprints import world  # noqa: F401 - the fixed team
from tests.support import audit_fixture as af
from tests.support import graph_fit
from tests.support import graph_world as gw
from tests.support.shots import shots_folder

SHOTS = shots_folder("process-graph-browser")
IDS = ["prepare", "long-horizon", "quality-refinement", "browser-validation", "independent-review"]
T = "T-1"
C2, C5 = "2" * 40, "5" * 40
# The smallest rendered size any word of the graph may have at Fit (px).
LEGIBLE = 7.5


# Writes the composed chain as two runs: run A does research, Long-horizon project (two
# increments), the hand-off and Quality refinement up to a failed browser check in its
# verdict, then pauses; run B resumes it with the revision, its scores and a passing
# verdict.
# Inputs: d is the stack's workflow definition.
# Returns: the two run folders (A, B).
def standin_chain(root: Path, d: dict) -> tuple[Path, Path]:
    c = gw.Clock(datetime(2026, 10, 14, 9, 0, 0, tzinfo=UTC))
    slot = {s["role"]: s["id"] for s in d["slots"]}
    log, a = gw._start(root, "run-chain-first", d, c)
    t = [1.0]

    # Records event e in log lg one simulated second after the previous one.
    def at(lg, e):
        t[0] += 1
        lg.record(e.model_copy(update={"ts": c(t[0])}))

    # Records a role's start and end for stage and role.
    def call(lg, stage, role, **kw):
        at(lg, af.role_started(stage=stage, role=role, ticket_id=T, **kw))
        at(lg, af.role_ended(stage=stage, role=role, ticket_id=T, **kw))

    # Records the loop decisions for pairs of states of blueprint bp, with a builder or
    # evaluator call before each state that has one.
    def moves(lg, bp, pairs, it0=1):
        for k, (x, y) in enumerate(pairs):
            if x in ("plan", "increment", "revise"):
                call(lg, "build", "builder", builder_id=slot["builder"], candidate_id="candidate-a", round=k + 1)
            if x in ("score", "confirm"):
                call(lg, "evaluate", "evaluator", builder_id=None, candidate_id="candidate-a-b2", round=None)
            at(lg, events.LoopDecision(ticket_id=T, blueprint=bp, iteration=it0 + k // 4, from_state=x,
                                       to_state=y, guard="verified" if y in ("checkpoint", "done") else "else",
                                       reason=f"{x} -> {y}", state_version=2 + k))
    at(log, events.TicketValidated(ticket_id=T))
    call(log, "compare", "rnd_compare", builder_id=None, candidate_id=None, round=None)
    at(log, events.LoopHandoff(ticket_id=T, outcome="handed", from_blueprint="prepare", to_blueprint="long-horizon",
                               to_phase=0, upstream_outcome="completed",
                               artifacts=[{"artifact": "plan", "from": "prepare", "into": "plan"}],
                               carried={"approaches": [{"id": "A1"}, {"id": "A2"}, {"id": "A3"}]},
                               words="Handed plan (3 approaches) from Research and preparation to Long-horizon "
                                     "project", sha256="f" * 64))
    at(log, events.LoopStarted(ticket_id=T, blueprint="long-horizon", phase_index=0, spec_sha256="e" * 64,
                               bounds={"iterations": 8}, success=["all_required_verified"], scope_sha256="a" * 64,
                               state_version=1))
    moves(log, "long-horizon", [("plan", "check_plan"), ("check_plan", "increment"), ("increment", "verify"),
                                ("verify", "checkpoint"), ("checkpoint", "increment"), ("increment", "verify"),
                                ("verify", "checkpoint"), ("checkpoint", "final"), ("final", "done")])
    at(log, events.LoopOutcome(ticket_id=T, blueprint="long-horizon", kind="completed", status="handed_on",
                               detail="Completed (simulated)", iterations=2,
                               best={"candidate_id": "candidate-a-b2", "commit": C2}, state_version=20))
    at(log, events.LoopHandoff(ticket_id=T, outcome="handed", from_blueprint="long-horizon", from_phase=0,
                               to_blueprint="quality-refinement", to_phase=1, upstream_outcome="completed",
                               artifacts=[{"artifact": "candidate", "from": "long-horizon", "into": "produce"}],
                               candidate_id="candidate-a-b2", commit=C2,
                               words="Handed candidate candidate-a-b2 from Long-horizon project to Quality "
                                     "refinement", sha256="f" * 64))
    at(log, events.LoopStarted(ticket_id=T, blueprint="quality-refinement", phase_index=1, spec_sha256="e" * 64,
                               bounds={"iterations": 6}, success=["verified"], scope_sha256="a" * 64,
                               state_version=21))
    moves(log, "quality-refinement", [("produce", "mechanical"), ("mechanical", "score"), ("score", "decide"),
                                      ("decide", "confirm"), ("confirm", "final")])
    call(log, "acceptance", "browser_acceptance", builder_id=None, candidate_id="candidate-a", round=2)
    at(log, events.SpecialistChecked(ticket_id=T, round=2, stage="acceptance", role="browser_acceptance",
                                     profile="browser-acceptance@1", revision=C2, outcome="failed",
                                     authority="blocking", blocking=True, summary="1 assertion failed",
                                     candidate_id="candidate-a"))
    at(log, events.LoopDecision(ticket_id=T, blueprint="quality-refinement", iteration=2, from_state="final",
                                to_state="revise", guard="repairable & repairs_left", reason="final -> revise",
                                state_version=30))
    at(log, af.outcome("paused_by_owner", ticket_id=T))
    at(log, af.run_end())
    log, b = gw._start(root, "run-chain-later", d, c, resumed_from=a.name)
    at(log, events.TicketValidated(ticket_id=T))
    at(log, events.ResumeTakeUp(kind="answer", origin_run_id=a.name, ticket_id=T, stage="compare",
                                agent_role="rnd_compare", detail=f"Taken up from {a.name}: Research and "
                                "preparation finished there; it is not asked again (simulated)."))
    moves(log, "quality-refinement", [("revise", "mechanical"), ("mechanical", "score"), ("score", "decide"),
                                      ("decide", "confirm"), ("confirm", "final")], it0=2)
    call(log, "acceptance", "browser_acceptance", builder_id=None, candidate_id="candidate-a", round=3)
    at(log, events.SpecialistChecked(ticket_id=T, round=3, stage="acceptance", role="browser_acceptance",
                                     profile="browser-acceptance@1", revision=C5, outcome="passed",
                                     authority="blocking", blocking=False, summary="All assertions held",
                                     candidate_id="candidate-a"))
    for role in ("security_reviewer", "architecture_reviewer"):
        call(log, "review", role, builder_id=None, candidate_id="candidate-a", round=3)
        at(log, af.verdict(round=3, candidate_id="candidate-a", role=role, ticket_id=T))
    at(log, events.StageSkipped(ticket_id=T, round=3, stage="dependency_check", role="dependency_check",
                                condition="no dependency manifest changed in the candidate"))
    at(log, events.Gate(ticket_id=T, round=3, branch="b3", passed=False, failures=["human_approval"], findings=[]))
    at(log, events.LoopDecision(ticket_id=T, blueprint="quality-refinement", iteration=3, from_state="final",
                                to_state="done", guard="verified", reason="final -> done", state_version=40))
    at(log, events.LoopOutcome(ticket_id=T, blueprint="quality-refinement", kind="completed",
                               status="awaiting_approval", detail="Completed (simulated)", iterations=3,
                               best={"candidate_id": "candidate-a-b5", "commit": C5}, state_version=41))
    at(log, af.outcome("awaiting_approval", ticket_id=T, rounds_used=3))
    at(log, af.run_end())
    return a, b


MEASURE = """
  const LEGIBLE = LEGIBLE_PX;
  await document.fonts.ready;
  const host = document.querySelector('#panel-graph [data-part=graph]');
  host.querySelector('[id$=graph-fit]').click();
  await new Promise(r => setTimeout(r, 500));
  const canvas = host.querySelector('.g-canvas').getBoundingClientRect();
  const out = [], small = [];
  for (const e of host.querySelectorAll('.g-canvas svg .g-node, .g-canvas svg .g-group')) {
    const r = e.getBoundingClientRect();
    if (r.left < canvas.left - 1 || r.right > canvas.right + 1 || r.top < canvas.top - 1 || r.bottom > canvas.bottom + 1)
      out.push(e.dataset.node || e.dataset.group);
  }
  let min = 99;
  for (const t of host.querySelectorAll('.g-canvas svg text')) {
    if (!t.textContent.trim() || !t.getBoundingClientRect().width) continue;
    const px = parseFloat(getComputedStyle(t).fontSize) * t.getScreenCTM().a;
    if (px < min) min = px;
    if (px < LEGIBLE) small.push([t.textContent.slice(0, 30), px]);
  }
  return {out, min, small: small.slice(0, 5), zoom: +host.dataset.zoom,
          ids: [...host.querySelectorAll('.g-canvas svg .g-node')].map(e => e.dataset.node)};
""".replace("LEGIBLE_PX", str(LEGIBLE))


# At desktop and phone sizes, the resumed chain's graph shows every step legibly and
# whole at Fit, folds into one readable card per workflow, unfolds on a card press,
# exports at 300 DPI what is shown, and gives one line per workflow and the final
# candidate's verdict.
# Serves its own UI server on a free port; screenshots when HASKAP_TEST_SHOTS is set.
@pytest.mark.browser
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_whole_chain_fits_legibly_folds_and_exports(world, tmp_path, size):  # noqa: F811
    from harness.config import load_config
    from harness.ui import server
    from tests.support import signin
    from tests.support.browser import CHROME, Page

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    root = tmp_path / "pr" / "runs"
    _a, b = standin_chain(root, _stack_definition(world, IDS))
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "pr" / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    w, h = {"desktop": (1440, 900), "phone": (390, 844)}[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)

    # Takes a screenshot of the graph canvas named name when HASKAP_TEST_SHOTS is set;
    # does nothing otherwise.
    def shot(name):
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("document.querySelector('#panel-graph .g-canvas').scrollIntoView({block: 'start'});"
                    " window.scrollBy(0, -46); await new Promise(r => setTimeout(r, 400)); return 1")
            page.shot(SHOTS / f"{name}-{size}-standin.png")
    try:
        signin.open_signed_in(page, base, "/", session=signin.owner_session(base))
        page.js(f"location.hash = '#run/{b.name}/graph';"
                " await until(() => document.querySelector('#panel-graph svg .g-node'), 20000);"
                " document.querySelector('#panel-graph .g-canvas').scrollIntoView({block: 'start'});"
                " await new Promise(r => setTimeout(r, 600)); return 1")
        # Every step first: its first view legible, the whole of it in view at Fit.
        early = page.js(MEASURE.replace("host.querySelector('[id$=graph-fit]').click();", ""))
        first = page.js(MEASURE)
        shot("rungraph-every-step")
        first_whole = page.js(MEASURE.replace("host.querySelector('[id$=graph-fit]').click();", graph_fit.whole("host")))
        lines = page.js("return [...document.querySelectorAll('#panel-graph [data-part=graph-process-line]')]"
                        ".map(l => [l.dataset.blueprint, l.innerText])")
        final = page.js("return document.querySelector('#panel-graph [data-part=graph-loop-final]').innerText")
        key = page.js("return document.querySelector('#panel-graph [data-part=graph]').dataset.run")
        exp_all = page.js(f"const m = await HaskapGraph.exportPng({key!r}, {{download: false}});"
                          " return m && {nodes: m.nodes, ids: Object.keys(m.states)}")
        # The one switch: every workflow folded into its card.
        page.js("document.querySelector('#panel-graph [id$=graph-groups]').click();"
                " await new Promise(r => setTimeout(r, 500)); return 1")
        folded = page.js(MEASURE)
        shot("rungraph-folded")
        folded_whole = page.js(MEASURE.replace("host.querySelector('[id$=graph-fit]').click();", graph_fit.whole("host")))
        exp = page.js(f"const m = await HaskapGraph.exportPng({key!r}, {{download: false}});"
                      " return m && {nodes: m.nodes, dpi: m.dpi, ids: Object.keys(m.states), w: m.width, h: m.height}")
        # A folded workflow's card, pressed: every step again.
        page.js("document.querySelector('#panel-graph .g-node[data-node=\"group:long-horizon\"]')"
                ".dispatchEvent(new MouseEvent('click', {bubbles: true})); await new Promise(r => setTimeout(r, 500));"
                " return 1")
        every = page.js(MEASURE)
        assert not page.errors, page.errors
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    # Every step first; its first view legible, readable at Fit, and the
    # whole chain in view through the overview.
    read = graph_fit.READ_PX[size]
    ids = set(first["ids"])
    assert not [i for i in ids if i.startswith("group:")], ids
    assert {"state:long-horizon:increment", "state:quality-refinement:revise", "agent:security-reviewer"} <= ids
    assert "state:quality-refinement:final" not in ids, ids      # the verdict: its reviews are drawn
    assert first["min"] >= read - 0.01 and first_whole["out"] == [] and early["min"] >= LEGIBLE, (first, first_whole, early)
    # Folded: each workflow one card, every word readable at Fit, desktop and phone.
    assert folded["min"] >= read - 0.01 and folded_whole["out"] == [], (folded, folded_whole)
    assert {"group:prepare", "group:long-horizon", "group:quality-refinement"} <= set(folded["ids"])
    assert not [i for i in folded["ids"] if i.startswith("state:")], folded["ids"]
    # A folded card pressed shows every step of every workflow: the first view's cards.
    assert set(every["ids"]) == ids
    # The export draws what is shown, whole: folded, its cards; every step, every step.
    assert exp["dpi"] == 300 and set(exp["ids"]) == set(folded["ids"]) and exp["nodes"] == len(folded["ids"])
    assert not [i for i in exp_all["ids"] if i.startswith("group:")]
    assert {"state:long-horizon:increment", "state:quality-refinement:revise"} <= set(exp_all["ids"])
    assert set(exp_all["ids"]) == ids
    # One short line per workflow; the final verdict is the final candidate's.
    assert [x[0] for x in lines] == ["prepare", "long-horizon", "quality-refinement"], lines
    assert "Completed, handed on" in lines[1][1] and "best candidate-a-b5" in lines[2][1], lines
    assert final.startswith("Final verdict: 2 reviews passed, Browser acceptance: passed"), final
    assert "failed" not in final, final
