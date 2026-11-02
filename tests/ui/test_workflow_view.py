# tests/ui/test_workflow_view.py
# Purpose: Checks that every workflow's graph is its workflow view (the Build workflow's style), alone, in a plan and in a run.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Every built-in workflow (each one the catalogue lists: the built-in blueprints and the
# workflows made agent by agent, such as Design a CAD part) is drawn, through the real POST
# /api/plan/graph, as its workflow view: what it uses first, its own steps in order, what it
# produces last; no engine ending, verdict or "else" move as a card or a line; every card
# joined. In Chrome, each one's "View graph" on the Workflows page draws few crossing lines and
# Build's chrome. A plan of Design a CAD part draws Haskap's frame around its steps. A CAD
# design run with one revision (stand-in records written by the harness's own writers; no
# agent runs) lights the same view: "Rounds: 2 of up to 3", the revision edge taken, the
# reviewer's step accepted. HASKAP_TEST_SHOTS names a directory for screenshots
# (workflow-view/*-STAND-IN.png).

from __future__ import annotations

import contextlib
import json
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from harness.loop import state as loop_state
from harness.record import events
from tests.support import audit_fixture as af
from tests.support import graph_world as gw
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder
from tests.ui.test_graph_browser import served  # noqa: F401 - fixture used by name

REPO = Path(__file__).resolve().parents[2]
SHOTS = shots_folder("workflow-view")
browser = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
T = "T-1"


# Returns: the config and its path, as the UI server loads them.
def _config():
    from harness.config import load_config

    path = REPO / "config/pipeline.yaml"
    return load_config(path), path


# Returns: {workflow id: the POST /api/plan/graph body of its "View graph"} for every built-in
#   workflow the catalogue lists (the blueprints a person chooses, never a part of one, and the
#   workflows made agent by agent).
def _builtin() -> dict[str, dict]:
    from harness.workflow import blueprints as bp
    from harness.workflow import builtin_workflows as bw

    out: dict[str, dict] = {b: {"component": b} for b in bp.selectable()}
    for wid in bw.listing():
        out[wid] = {"custom_workflow": dict(bw.get(wid)["body"])}
    return out


# Returns: the graph POST /api/plan/graph answers for body.
def _graph(body: dict) -> dict:
    from harness.ui import plan_preview

    config, path = _config()
    code, g = plan_preview.plan_graph(body, config, path)
    assert code == 200, g
    return g


# Returns: the ids of the top-level cards no edge joins.
def _alone(g: dict) -> set[str]:
    ends = {x for e in g["edges"] for x in (e["from"], e["to"])}
    return {n["id"] for n in g["nodes"] if not n.get("parent") and n["id"] not in ends}


# Returns: the steps a loop workflow draws, in the order its definition declares them (Haskap's
#   CAD check right after the step it checks, as the compiler means it): every state but its
#   endings, its final verdict or report, its stall diagnosis and the steps run at once inside
#   another.
def _steps(spec: dict) -> list[str]:
    from harness.loop.spec import LoopSpec
    from harness.ui import workflow_view
    from harness.workflow.composed import (
        CAD_SUFFIX,
        PROOFS_FIND_SUFFIX,
        PROOFS_VERIFY_SUFFIX,
    )

    s = LoopSpec.model_validate(spec)
    kinds = workflow_view._kinds(s)
    inside = {m for st in s.states.values() for m in st.group}
    declared = [x for x in spec["states"] if kinds[x] == "step" and x not in inside]

    # A protected check (CAD check, proofs re-run) is placed right after the unit it checks.
    def place(x: str) -> float:
        for suf in (CAD_SUFFIX, PROOFS_FIND_SUFFIX, PROOFS_VERIFY_SUFFIX):
            if x.endswith(suf):
                return declared.index(x[:-len(suf)]) + 0.5
        return declared.index(x)

    return sorted(declared, key=place)


# Every built-in workflow's own graph is its workflow view: Uses first, Produces last, its own
# steps in order between them, no ending, verdict or "else", and every card joined.
@pytest.mark.parametrize("wid", sorted(_builtin()))
def test_every_built_in_workflow_draws_its_workflow_view(wid):
    body = _builtin()[wid]
    g = _graph(body)
    rows = [r["id"] for r in g["rows"]]
    assert rows[0] == "row:in" and rows[-1] == "row:out", rows
    assert [r["label"] for r in g["rows"]][::len(rows) - 1] == ["Uses", "Produces"]
    assert not [r for r in g["rows"] if r.get("machine") or r.get("side_of")], g["rows"]
    kinds = {n["kind"] for n in g["nodes"]}
    assert "outcome" not in kinds, wid
    labels = {n["label"] for n in g["nodes"]}
    assert not labels & {"Verdict", "Completed", "Blocked", "Target not met", "Steps end"}, labels
    assert not [e for e in g["edges"] if "else" in str(e.get("label") or "").split()], g["edges"]
    # Haskap's frame is around it, not in it.
    assert not [n["id"] for n in g["nodes"] if n.get("step") in ("ticket", "gate", "approve", "report",
                                                                    "read")], wid
    assert any(n["id"].startswith("io:in:") for n in g["nodes"] if n["row"] == "row:in")
    assert any(n["id"].startswith("io:out:") for n in g["nodes"] if n["row"] == "row:out")
    assert not _alone(g), _alone(g)
    assert (g.get("blueprint") or {}).get("purpose") and (g.get("stack") or {}).get("gates"), wid
    spec, bid = _loop_of(body)
    if spec is None:
        return
    # A loop workflow: one stage per step, in order, each with its card.
    assert g["view"] == "workflow"
    want = [f"row:{bid}:{s}" for s in _steps(spec)]
    got = [r for r in rows if r in want]
    assert got == want, (got, want)
    drawn = {n["id"] for n in g["nodes"]}
    assert all(f"state:{bid}:{s}" in drawn or any(x.startswith(f"state:{bid}:") and n_row == f"row:{bid}:{s}"
                                                  for x, n_row in ((n["id"], n["row"]) for n in g["nodes"]))
               for s in _steps(spec)), wid
    # The rounds a revision repeats: a box with its bound, around the steps it goes back over.
    for e in g["edges"]:
        if e["kind"] == "revision" and e["from"].startswith("state:"):
            box = [lp for lp in g["loops"] if _row(g, e["to"]) in lp["rows"]]
            assert box and box[0]["label"].startswith("Up to "), (e, g["loops"])
            assert _row(g, e["from"]) in box[0]["rows"], (e, box)
            assert ": back to " in e["label"], e


# Returns: the row of card nid in g.
def _row(g: dict, nid: str) -> str:
    return next(n["row"] for n in g["nodes"] if n["id"] == nid)


# Returns: (the loop spec dict, its workflow id) of a View graph body's loop workflow, or
#   (None, "") for one that is not a loop.
def _loop_of(body: dict):
    from harness.workflow import blueprints as bp
    from harness.workflow import composed
    from harness.workflow import custom_workflows as cw

    if "component" in body:
        b = bp.blueprints()[body["component"]]
        return (b.loop.model_dump(mode="json", by_alias=True), b.id) if b.loop is not None else (None, "")
    rec = cw.parse(body["custom_workflow"])[0]
    return composed.machine(cw.compile_steps(rec)), composed.COMPONENT


# Design a CAD part alone: its two agent steps and Haskap's CAD check between them, in one box of three
# rounds; the review's and the CAD check's revisions back to the build in plain words; the
# Candidate it produces; Haskap's frame said in "Haskap around it".
def test_cad_design_reads_as_its_steps_with_their_revisions():
    from harness.workflow import builtin_workflows as bw

    g = _graph({"custom_workflow": dict(bw.get("cad-design")["body"])})
    by = {n["id"]: n for n in g["nodes"]}
    s1, cad, s2 = (by[f"state:agent-steps:{x}"] for x in ("s1", "s1-cad", "s2"))
    assert (s1["label"], s1["sub"], s1["kind"]) == ("CAD Builder", "Builds and commits", "agent")
    assert (s2["label"], s2["sub"]) == ("CAD Reviewer", "Reviews in 3D")
    assert cad["kind"] == "check" and cad["haskap"], cad
    assert [r["label"] for r in g["rows"]] == ["Uses", "Build the model", "Haskap checks",
                                               "Review the model in 3D", "Produces"]
    [box] = g["loops"]
    assert box["label"] == "Up to 3 rounds" and len(box["rows"]) == 3, box
    rev = {(e["from"], e["to"]): e["label"] for e in g["edges"] if e["kind"] == "revision"}
    assert rev[(s2["id"], s1["id"])] == "Changes asked: back to Build the model, up to 2 times", rev
    assert rev[(cad["id"], s1["id"])] == "CAD check failed: back to Build the model, up to 2 times", rev
    assert rev[("io:in:revision", s1["id"])].endswith("back to Build the model"), rev
    gates = [x["label"] for x in g["stack"]["gates"]]
    assert gates[:4] == ["Task checked", "Tests on each candidate", "Independent reviews",
                         "Dependency check"] and gates[-2:] == ["Final checks", "Your approval"], gates
    assert g["blueprint"]["purpose"] == bw.get("cad-design")["body"]["description"], g["blueprint"]
    assert [c["name"] for c in g["stack"]["components"]] == ["Design a CAD part"], g["stack"]["components"]


# A plan with Design a CAD part (the Proposed plan's graph) draws Haskap's frame as cards around the
# steps, as an Build plan does: the task check first, then the steps (the CAD Builder,
# Haskap's CAD check and the CAD Reviewer), the final checks and your decision last. A CAD plan
# has no code independent review, so there is no "Review" row.
def test_a_cad_design_plan_draws_haskap_around_its_steps():
    from harness.workflow import builtin_workflows as bw
    from harness.workflow import custom_workflows as cw

    config, _p = _config()
    params = cw.to_parameters(cw.editable(dict(bw.get("cad-design")["body"])), config)
    g = _graph({"parameters": params})
    assert [r["label"] for r in g["rows"]] == ["Task", "Build the model", "Haskap checks",
                                               "Review the model in 3D", "Final checks",
                                               "Your decision"], g["rows"]
    # The rounds are the steps; Haskap's final checks come after them, in its own row.
    [box] = g["loops"]
    assert box["rows"] == ["row:agent-steps:s1", "row:agent-steps:s1-cad", "row:agent-steps:s2"], box
    # A CAD plan has no code independent review, so there is no services row.
    assert not any(r["id"] == "row:services" for r in g["rows"]), g["rows"]
    revs = [e for e in g["edges"] if e["kind"] == "revision"]
    assert {e["to"] for e in revs} == {"state:agent-steps:s1"} and len(revs) == 3, revs
    assert not _alone(g) and g["view"] == "workflow" and not g.get("groups"), _alone(g)
    assert not [n for n in g["nodes"] if n["kind"] == "outcome"]


# ------------------------------------------------------------------ a run

# The Design a CAD part definition a run saves (v4.canonical of its parameters, its agents derived).
def _cad_definition() -> dict:
    from harness.workflow import agents, v4
    from harness.workflow import builtin_workflows as bw
    from harness.workflow import custom_workflows as cw

    config, path = _config()
    params = cw.to_parameters(cw.editable(dict(bw.get("cad-design")["body"])), config)
    return v4.canonical(agents.derive(params), config, path)


# Writes a Design a CAD part run with one revision: the build, Haskap's CAD check, the review asking
# for changes, the build and the CAD check again, the review accepting; `done` then the final
# verdict (both reviewers pass, the final checks pass) and the completed ending awaiting your
# approval, else the run is at the final verdict and alive. With blocked (and done), the final
# checks fail and the run ends "Not verified" from the final verdict.
# Returns: the run directory.
def cad_run(root: Path, run_id: str, *, done: bool, blocked: bool = False,
            moves: list | None = None) -> Path:
    c = gw.Clock(datetime(2026, 10, 21, 9, 0, 0, tzinfo=UTC))
    log, run_dir = gw._start(root, run_id, _cad_definition(), c)
    t = [1.0]

    # Records e one simulated second after the previous record.
    def at(e):
        t[0] += 1
        log.record(e.model_copy(update={"ts": c(t[0])}))
    at(events.TicketValidated(ticket_id=T))
    at(events.LoopStarted(ticket_id=T, blueprint="agent-steps", phase_index=0, spec_sha256="e" * 64,
                          bounds={"iterations": 7}, success=["verified"], scope_sha256="a" * 64,
                          state_version=1))
    moves = moves or [("s1", "s1-cad", "else"), ("s1-cad", "s2", "else"),
                      ("s2", "s1", "review_revise & step_rounds_left"),
                      ("s1", "s1-cad", "else"), ("s1-cad", "s2", "else"),
                      ("s2", "final", "review_accepted")]
    if done:
        moves.append(("final", "unverified", "else") if blocked else ("final", "done", "verified"))
    for k, (a, b, guard) in enumerate(moves):
        n = 1 + (k >= 3)
        if a == "s1":
            at(af.role_started(builder_id="builder-anthropic", candidate_id="candidate-a", round=n, ticket_id=T))
            at(af.build(round=n, builder_id="builder-anthropic", candidate_id="candidate-a", branch=f"b{n}",
                        ticket_id=T, files=["cad/model.py"]))
            at(af.role_ended(builder_id="builder-anthropic", candidate_id="candidate-a", round=n, ticket_id=T))
        if a == "s2":
            at(af.role_started(stage="review", role="evaluator", builder_id="", candidate_id="candidate-a",
                               round=n, ticket_id=T))
            at(af.role_ended(stage="review", role="evaluator", builder_id="", candidate_id="candidate-a",
                             round=n, ticket_id=T))
        if a == "final":
            for role in ("security_reviewer", "architecture_reviewer"):
                at(af.role_started(stage="review", role=role, builder_id="", candidate_id="candidate-a",
                                   round=2, ticket_id=T))
                at(af.verdict(role=role, round=2, ticket_id=T))
                at(af.role_ended(stage="review", role=role, builder_id="", candidate_id="candidate-a",
                                 round=2, ticket_id=T))
            if blocked:
                at(events.Gate(ticket_id=T, round=2, branch="b2", passed=False,
                               failures=["required_check:tests", "human_approval"],
                               findings=[{"check": "required_check:tests", "passed": False,
                                          "detail": "the suite ran and failed"}]))
        at(events.LoopDecision(ticket_id=T, blueprint="agent-steps", iteration=n, from_state=a, to_state=b,
                               guard=guard, reason=f"{a} -> {b}", state_version=2 + k))
    if done and blocked:
        at(events.LoopOutcome(ticket_id=T, blueprint="agent-steps", kind="external_blocker",
                              status="blocked_external",
                              detail="Not verified: Haskap's final checks failed: required_check:tests",
                              iterations=2, best={"candidate_id": "candidate-a-b2"}, state_version=20))
        at(af.outcome("blocked_external", ticket_id=T, rounds_used=2))
        at(af.run_end())
    elif done:
        at(events.LoopOutcome(ticket_id=T, blueprint="agent-steps", kind="completed", status="awaiting_approval",
                              detail="simulated", iterations=2, best={"candidate_id": "candidate-a-b2"},
                              state_version=20))
        at(af.outcome("awaiting_approval", ticket_id=T, rounds_used=2))
        at(af.run_end())
    else:
        # At the final verdict: the security review at work.
        at(af.role_started(stage="review", role="security_reviewer", builder_id="", candidate_id="candidate-a",
                           round=2, ticket_id=T))
        gw.beat(run_dir)
    # The loop's own record of its builds: each made by the Design a CAD part's first step (step-s1).
    doc = loop_state.initial(
        run_id=run_id, root_run_id=run_id,
        goal={"ticket_id": T, "title": "A sensor enclosure (simulated)", "ticket_sha256": "b" * 64, "summary": ""},
        scope={"accepted_sha256": "a" * 64, "requirements": ["AC1"], "approved_plan_sha256": "c" * 64},
        constraints=[], protected={"manifest_sha256": "d" * 64, "paths": []},
        permissions={"network": "none", "spending": {"api_limit_usd": None}, "delegation": False},
        workflow={"phases": ["agent-steps", "independent-review"], "phase": "agent-steps",
                  "blueprint": "agent-steps", "phase_index": 0, "state": "final", "iteration": 2, "milestone": ""},
        ledger={"items": [], "findings": []}, bounds={"limits": {"iterations": 7}})
    loop_state.write(run_dir, doc, "start")
    doc = loop_state.advance(loop_state.latest(run_dir), candidates=[
        {"candidate_id": f"candidate-a-b{n}", "commit": str(n) * 40, "outcome": "verified" if n == 2 else "not_verified",
         "round": n, "agent": "step-s1"} for n in (1, 2)])
    loop_state.write(run_dir, doc, "candidates")
    return run_dir


# A Design a CAD part run with one revision draws the same view lit: the box says its round, the build
# and the review are in round 2 of 3, the review's revision edge was taken once ("sent back
# once"), the review's last move was its acceptance; no ending or verdict card, every card joined.
@pytest.mark.parametrize("done", [False, True], ids=["mid-run", "completed"])
def test_a_cad_design_run_lights_its_round_and_its_revision(tmp_path, done):
    from harness.ui import run_graph

    run = cad_run(tmp_path / "runs", "run-cad-view", done=done)
    g = run_graph.build(run)
    by = {n["id"]: n for n in g["nodes"]}
    assert g["view"] == "workflow" and not g.get("groups"), g.get("view")
    assert not [n for n in g["nodes"] if n["kind"] == "outcome"], [n["id"] for n in g["nodes"]]
    assert not _alone(g), _alone(g)
    [box] = g["loops"]
    assert box["label"] == "Rounds: 2 of up to 3", box
    s1, s2 = by["state:agent-steps:s1"], by["state:agent-steps:s2"]
    assert (s1["state"], s1["line"]) == ("completed", "Round 2 of 3"), s1
    assert (s2["state"], s2["line"]) == ("completed", "Round 2 of 3"), s2
    assert "review accepts" in s2["result"], s2["result"]
    [rev] = [e for e in g["edges"] if e["kind"] == "revision" and e["from"] == s2["id"]]
    assert rev["state"] == "done" and rev["taken"] == 1, rev
    assert rev["label"] == "Changes asked: sent back to Build the model once (up to 2)", rev
    untaken = [e for e in g["edges"] if e["kind"] == "revision" and e["from"] != s2["id"]]
    assert untaken and all(e["state"] in ("untaken", "planned") for e in untaken), untaken
    rows = [r["label"] for r in g["rows"]]
    assert rows[0] == "Task" and rows[-2:] == ["Final checks", "Your decision"], rows


# A Design a CAD part run that ended at its final verdict (the reviews accepted, the final checks
# failed): "Ended" is said on the final checks' card, where it ended, never on the CAD
# Reviewer's step, whose last move was its acceptance.
def test_a_run_ended_by_its_final_checks_says_so_on_the_final_checks(tmp_path):
    from harness.ui import run_graph

    run = cad_run(tmp_path / "runs", "run-cad-blocked", done=True, blocked=True)
    g = run_graph.build(run)
    ended = [n for n in g["nodes"] if str(n.get("line") or "").startswith("Ended: ")]
    assert [n["id"] for n in ended] == ["step:gate"], [(n["id"], n.get("line")) for n in ended]
    s2 = next(n for n in g["nodes"] if n["id"] == "state:agent-steps:s2")
    assert s2["line"] == "Round 2 of 3" and "review accepts" in s2["result"], s2
    assert "ended after this step" not in str(s2.get("result"))
    assert "The workflow ended here" in str(ended[0].get("result")), ended[0]


# A Design a CAD part run whose CAD check failed on both versions (the builder sent back each time,
# the run still at work): the CAD check's card follows the check's result, failed, never
# "Completed"; the build's card is not failed.
def test_a_cad_check_that_failed_is_drawn_failed(tmp_path):
    from harness.ui import run_graph

    back = "not cad_check_passed & step_rounds_left"
    run = cad_run(tmp_path / "runs", "run-cad-failed", done=False,
                  moves=[("s1", "s1-cad", "else"), ("s1-cad", "s1", back),
                         ("s1", "s1-cad", "else"), ("s1-cad", "s1", back)])
    g = run_graph.build(run)
    by = {n["id"]: n for n in g["nodes"]}
    check = by["state:agent-steps:s1-cad"]
    assert check["state"] == "failed" and check.get("result_tone") == "err", check
    assert "not the CAD check passed" in check["result"], check["result"]
    assert by["state:agent-steps:s1"]["state"] != "failed"
    # Passed on its last visit: completed.
    run = cad_run(tmp_path / "runs", "run-cad-passed", done=False,
                  moves=[("s1", "s1-cad", "else"), ("s1-cad", "s1", back),
                         ("s1", "s1-cad", "else"), ("s1-cad", "s2", "else")])
    check = next(n for n in run_graph.build(run)["nodes"] if n["id"] == "state:agent-steps:s1-cad")
    assert check["state"] == "completed", check


# ------------------------------------------------------------------ in Chrome

# Counts the pairs of drawn lines in the graph host that cross: each line sampled every 3 px,
# pairs that share a card left out, a meeting within 10 px of a line's ends not counted.
CROSSINGS = """const host = %s;
  const ps = [...host.querySelectorAll('path.g-edge')].map(p => { const L = p.getTotalLength(), pts = [];
    for (let d = 0; d <= L; d += 3) { const q = p.getPointAtLength(d); pts.push([q.x, q.y]); }
    return {id: p.dataset.edge, a: p.dataset.from, z: p.dataset.to, pts}; });
  const hit = (p, q, r, s) => { const d = (q[0]-p[0])*(s[1]-r[1]) - (q[1]-p[1])*(s[0]-r[0]); if (!d) return false;
    const u = ((r[0]-p[0])*(s[1]-r[1]) - (r[1]-p[1])*(s[0]-r[0])) / d, v = ((r[0]-p[0])*(q[1]-p[1]) - (r[1]-p[1])*(q[0]-p[0])) / d;
    return u > 0 && u < 1 && v > 0 && v < 1; };
  const near = (x, e) => Math.hypot(x[0] - e[0], x[1] - e[1]) < 10;
  const out = [];
  for (let i = 0; i < ps.length; i++) for (let j = i + 1; j < ps.length; j++) {
    const A = ps[i], B = ps[j];
    if (A.a === B.a || A.z === B.z || A.a === B.z || A.z === B.a) continue;
    let x = false;
    for (let m = 1; m < A.pts.length && !x; m++) for (let n = 1; n < B.pts.length && !x; n++) {
      const p = A.pts[m - 1];
      if (hit(p, A.pts[m], B.pts[n - 1], B.pts[n]) && ![A.pts[0], A.pts[A.pts.length - 1], B.pts[0], B.pts[B.pts.length - 1]].some(e => near(p, e))) x = true;
    }
    if (x) out.push(A.id + ' x ' + B.id);
  }
  return out;"""
HOST = "document.querySelector('#plan-graph-host')"


# Takes a screenshot named name when HASKAP_TEST_SHOTS is set.
def _shot(page, name: str) -> None:
    if SHOTS.parts:
        page.shot(SHOTS / name)


# Opens a signed-in Chrome page of size on the Workflows page.
# Returns: the Page; the caller closes it.
def _workflows(served, tmp_path, size: str) -> Page:  # noqa: F811
    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    signin.open_signed_in(page, served["base"], "/#workflows", session=served["session"])
    page.js("await until(() => document.querySelector('[id^=graph-]'), 30000); await document.fonts.ready; return 1")
    return page


# Opens workflow wid's "View graph" and waits for its cards.
# Returns: what the dialog shows: {cards, rows, key, overview (the Whole graph list), disclosure,
#   tools (the toolbar's buttons), crossings}.
def _view(page, wid: str) -> dict:
    page.js("const d = document.querySelector('#plan-graph-close'); if (d && d.offsetParent) d.click(); return 1")
    page.js(f"const b = document.getElementById('graph-{wid}'); b.scrollIntoView({{block: 'center'}}); b.click();"
            " await until(() => document.querySelector('#plan-graph-host .g-node[data-node]'), 30000);"
            " await new Promise(r => setTimeout(r, 700)); return 1", timeout=60)
    got = page.js(f"""const host = {HOST}, dlg = host.closest('[role=dialog]') || document;
        return {{cards: [...host.querySelectorAll('.g-node[data-node]')].map(n => n.dataset.node),
          rows: [...host.querySelectorAll('.g-row-label')].map(t => t.textContent),
          key: [...dlg.querySelectorAll('.g-legend span, [data-part=graph-key] span')].map(s => s.textContent).filter(Boolean),
          overview: [...dlg.querySelectorAll('[data-part=graph-overview] li, .g-ov li')].map(l => l.textContent),
          disclosure: (dlg.querySelector('[data-part=plan-shape] summary') || {{}}).textContent || '',
          tools: [...dlg.querySelectorAll('button')].map(b => b.getAttribute('aria-label') || b.textContent).filter(Boolean)}}""")
    got["crossings"] = page.js(CROSSINGS % HOST)
    return got


# Each built-in workflow's "View graph" draws its workflow view with Build's chrome
# (Uses, the steps, Produces; the "What it does · Haskap around it" disclosure; Fit, Export PNG
# and Full screen) and at most two crossing lines, on a desktop and a phone.
@pytest.mark.parametrize("size", [pytest.param(s, marks=browser) for s in SIZES])
def test_every_view_graph_is_the_workflow_view_with_few_crossings(served, tmp_path, size):  # noqa: F811
    page = _workflows(served, tmp_path, size)
    seen = {}
    try:
        ids = page.js("return [...document.querySelectorAll('button[id^=graph-]')].map(b => b.id.slice(6))")
        for wid in ids:
            seen[wid] = _view(page, wid)
            if size == "desktop" or wid in ("implement", "browser-validation", "cad-design",
                                            "diagnose-repair", "computational-research",
                                            "security-testing"):
                _shot(page, f"view-graph-{wid}-{size}-STAND-IN.png")
                page.js("document.querySelector('#plan-graph-host [id$=graph-fit]').click(); await new Promise(r => setTimeout(r, 500)); return 1")
                _shot(page, f"view-graph-{wid}-{size}-fit-STAND-IN.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert set(_builtin()) <= set(seen), set(_builtin()) - set(seen)
    for wid, got in seen.items():
        # (A workflow that is not a loop is drawn as it always was: Review independently's three
        # inputs fan in to its two reviewers side by side.)
        if _loop_of(_builtin()[wid])[0] is not None:
            assert len(got["crossings"]) <= 2, (wid, got["crossings"])
        if size == "desktop":
            assert got["rows"][0] == "Uses" and got["rows"][-1] == "Produces", (wid, got["rows"])
        assert got["disclosure"].startswith("What it does · Haskap around it"), (wid, got["disclosure"])
        assert not [c for c in got["cards"] if c.endswith((":done", ":blocked", ":final", ":unmet",
                                                             ":unverified", ":exhausted"))], (wid, got["cards"])


# Each helper option is said plainly and whole on its workflow's graph: the role's card says
# the lead it runs as when the option is on (words past the card's line go on to its last
# line, never cut), and the helper group names the option (its role's name giving way first
# in a narrow group), never "required" (it is an option).
@pytest.mark.parametrize("size", [pytest.param(s, marks=browser) for s in SIZES])
def test_the_use_helpers_option_is_said_whole_on_its_workflow_graph(served, tmp_path, size):  # noqa: F811
    page = _workflows(served, tmp_path, size)
    got = {}
    try:
        for wid, card in (("prepare", "agent:research"), ("implement", "agent:builder-a")):
            _view(page, wid)
            got[wid] = page.js(f"""const host = {HOST}, n = host.querySelector('.g-node[data-node="{card}"]');
                return {{lines: [...n.querySelectorAll('text.g-model')].map(t => t.textContent),
                         heads: [...host.querySelectorAll('.g-chead')].map(t => t.textContent)}}""")
            _shot(page, f"view-graph-{wid}-{size}-use-helpers-STAND-IN.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    for wid, lead, role, option in (("prepare", "Lead Researcher", "Research", "Use helpers"),
                                    ("implement", "Lead Builder", "Builder", "As a team")):
        words = " ".join(got[wid]["lines"])
        assert f"{lead} when {option} is on" in words and "…" not in words, (wid, got[wid])
        assert [h for h in got[wid]["heads"] if h in (f"{role}: 1 helper, with {option}",
                                                      f"1 helper, with {option}")], (wid, got[wid])
        assert not [h for h in got[wid]["heads"] if "required" in h], (wid, got[wid])


# A workflow of the person's own agents (My workflows' "View graph") and a Designer proposal card
# draw the same view: its steps (two at once, one on a condition) between Uses and Produces; the
# card opens on its own steps.
MINE = {"name": "Change, review, notes",
        "description": "A change with a review, docs when the review accepts, and two summaries at once.",
        "stages": [{"type": "agent", "id": "s1", "agent": "builder", "label": "Make the change", "do": "work",
                    "outputs": [{"kind": "candidate", "required": True}]},
                   {"type": "agent", "id": "s2", "agent": "reviewer-architecture", "label": "Review the design",
                    "do": "review", "of": "s1", "revisions": 2},
                   {"type": "agent", "id": "s3", "agent": "documentation", "label": "Write the docs",
                    "do": "work", "when": "review_accepted"},
                   {"type": "agent", "id": "s4", "agent": "research", "label": "Summarise the change", "do": "work"},
                   {"type": "agent", "id": "s5", "agent": "research", "label": "List the risks", "do": "work",
                    "with": "s4"}],
        "connections": [], "settings": {"approval": "required"}}


@pytest.mark.parametrize("size", [pytest.param(s, marks=browser) for s in SIZES])
def test_my_workflow_and_a_proposal_card_draw_the_same_view(served, tmp_path, size):  # noqa: F811
    from tests.ui.test_check_outcome_pages import CARD, _proposal_record

    page = _workflows(served, tmp_path, size)
    try:
        page.js(f"openPlanGraph({{title: 'Change, review, notes', body: {{custom_workflow: {json.dumps(MINE)}}},"
                " key: 'plan:custom:fix'}); await until(() => document.querySelector('#plan-graph-host .g-node[data-node]'), 30000);"
                " await new Promise(r => setTimeout(r, 700)); return 1", timeout=60)
        mine = {"cards": page.js(f"return [...{HOST}.querySelectorAll('.g-node[data-node]')].map(n => n.dataset.node)"),
                "crossings": page.js(CROSSINGS % HOST)}
        _shot(page, f"my-workflow-{size}-STAND-IN.png")
        page.js("document.querySelector('#plan-graph-close').click(); return 1")
        page.js(CARD % json.dumps(_proposal_record(4)))
        card = page.js("""const host = document.querySelector('#fix-card .g-host');
            return {fit: host.dataset.fit || '', cards: [...host.querySelectorAll('.g-node[data-node]')].map(n => n.dataset.node)}""")
        card["crossings"] = page.js(CROSSINGS % "document.querySelector('#fix-card .g-host')")
        _shot(page, f"designer-proposal-card-{size}-STAND-IN.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert {f"state:agent-steps:s{i}" for i in range(1, 6)} <= set(mine["cards"]), mine
    assert "state:agent-steps:together-s4" not in mine["cards"] and len(mine["crossings"]) <= 2, mine
    assert "step:approve" not in card["cards"] and len(card["crossings"]) <= 2, card
    if size == "desktop":
        assert card["fit"] == "work", card


# A Design a CAD part run's Graph tab, at the final verdict and after it completed: the same view lit.
@pytest.mark.parametrize("size", [pytest.param(s, marks=browser) for s in SIZES])
def test_a_cad_design_run_graph_tab_is_the_workflow_view(served, tmp_path, size):  # noqa: F811
    root = served["root"]
    runs = {"mid-run": cad_run(root, "run-cad-mid", done=False), "completed": cad_run(root, "run-cad-done", done=True)}
    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    got = {}
    try:
        signin.open_signed_in(page, served["base"], "/", session=served["session"])
        for name, run in runs.items():
            page.js(f"location.hash = '#run/{run.name}/graph'; await until(() => document.querySelector('.g-node[data-node]'), 30000);"
                    " await new Promise(r => setTimeout(r, 900)); return 1", timeout=60)
            host = "document.querySelector('.g-node[data-node]').closest('.g-host')"
            got[name] = {"cards": page.js(f"return [...{host}.querySelectorAll('.g-node[data-node]')].map(n => n.dataset.node)"),
                         "crossings": page.js(CROSSINGS % host),
                         "box": page.js(f"return [...{host}.querySelectorAll('.g-loop-label')].map(t => t.textContent)"),
                         "loop": page.js("return (document.querySelector('[data-part=run-loop]') || {}).textContent || ''"),
                         "header": page.js("return document.body.innerText"),
                         # The step's card as the graph lays it out (graph units).
                         "card": page.js(f"return HaskapGraph.state({run.name!r}).size['state:agent-steps:s1']")}
            _shot(page, f"run-graph-cad-design-{name}-{size}-STAND-IN.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    for name, x in got.items():
        assert x["box"] == ["Rounds: 2 of up to 3"], (name, x)
        # Build's card size: drawn as its workflow, not as a loop machine's process.
        assert x["card"] == [220, 72], (name, x["card"])
        assert not [c for c in x["cards"] if c.endswith((":done", ":final", ":blocked"))], (name, x)
        assert len(x["crossings"]) <= 2, (name, x)
    # The header in the Graph's words: the round, Haskap's review, the CAD Builder's model.
    assert "round 2 of 3 · Haskap’s review" in got["mid-run"]["loop"].replace("'", "’"), got["mid-run"]["loop"]
    assert "Verdict" not in got["mid-run"]["loop"] and "iteration" not in got["mid-run"]["loop"], got["mid-run"]["loop"]
    assert "reviewing the CAD Builder’s model" in got["mid-run"]["header"], got["mid-run"]["header"]


# A workflow of the person's own agents for Markdown fixes: the Builder, then a review that can
# send the change back once.
MARKDOWN = {"name": "Markdown fixes with review", "description": "Fix Markdown, then review it.",
            "stages": [{"type": "agent", "id": "s1", "agent": "builder", "label": "Fix Markdown",
                        "do": "work", "outputs": [{"kind": "candidate", "required": True}]},
                       {"type": "agent", "id": "s2", "agent": "reviewer-architecture",
                        "label": "Review spelling and links", "do": "review", "of": "s1",
                        "revisions": 1}],
            "connections": [], "settings": {"approval": "required"}}


# The definition a run of MARKDOWN saves (as _cad_definition, from the person's workflow).
def _markdown_definition() -> dict:
    from harness.workflow import agents, v4
    from harness.workflow import custom_workflows as cw

    config, path = _config()
    params = cw.to_parameters(cw.editable(dict(MARKDOWN)), config)
    return v4.canonical(agents.derive(params), config, path)


# Writes a run of an agent-steps definition paused at its request limit before its second
# review (the build, the CAD check when it has one, the review asking for changes, the build
# again), and a later run resumed from it that paused the same way: a graph across two runs.
# With live, the later run is left at work (a heartbeat) before its pause.
# Returns: (the later run's directory, a function that pauses it when live, else None).
def paused_resumed_runs(root: Path, definition: dict, *, live: bool = False):
    c = gw.Clock(datetime(2026, 10, 21, 9, 0, 0, tzinfo=UTC))
    cad = any(s.get("id") == "s1-cad" for s in definition["parameters"].get("steps") or ())
    for run_id, origin in (("run-steps-first", ""), ("run-steps-again", "run-steps-first")):
        log, run_dir = gw._start(root, run_id, definition, c,
                                 **({"resumed_from": origin} if origin else {}))
        t = [1.0]

        # Records e one simulated second after the previous record.
        def at(e, log=log, t=t):
            t[0] += 1
            log.record(e.model_copy(update={"ts": c(t[0])}))
        at(events.TicketValidated(ticket_id=T))
        if not origin:
            at(events.LoopStarted(ticket_id=T, blueprint="agent-steps", phase_index=0,
                                  spec_sha256="e" * 64, bounds={"iterations": 7}, success=["verified"],
                                  scope_sha256="a" * 64, state_version=1))
            moves = ([("s1", "s1-cad", "else"), ("s1-cad", "s2", "else")] if cad else
                     [("s1", "s2", "else")]) + [("s2", "s1", "review_revise & step_rounds_left")]
            for k, (a, b, guard) in enumerate(moves):
                if a == "s1":
                    at(af.role_started(builder_id="builder-anthropic", candidate_id="candidate-a",
                                       round=1, ticket_id=T))
                    at(af.role_ended(builder_id="builder-anthropic", candidate_id="candidate-a",
                                     round=1, ticket_id=T))
                at(events.LoopDecision(ticket_id=T, blueprint="agent-steps", iteration=1, from_state=a,
                                       to_state=b, guard=guard, reason=f"{a} -> {b}",
                                       state_version=2 + k))
        at(af.role_started(builder_id="builder-anthropic", candidate_id="candidate-a", round=2,
                           ticket_id=T))

        # Ends the run: its builder paused at the request limit.
        def pause(at=at, run_dir=run_dir):
            at(af.role_ended(builder_id="builder-anthropic", candidate_id="candidate-a", round=2,
                             ticket_id=T, outcome="paused"))
            at(af.outcome("paused_scope", ticket_id=T, rounds_used=2))
            at(af.run_end())
            (run_dir / "heartbeat.json").unlink(missing_ok=True)
        if origin and live:
            gw.beat(run_dir)
            return run_dir, pause
        pause()
    return run_dir, None


# Reloads the page and waits until the new document (never the one before the reload, which
# can still answer for a moment) shows `selector`.
# Errors: AssertionError when it does not within 30 s.
def _reload(page, selector: str) -> None:
    page.js("window.__beforeReload = 1; location.reload(); return 1")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        with contextlib.suppress(AssertionError):
            if page.js(f"return !window.__beforeReload && !!document.querySelector({selector!r})"):
                return
        time.sleep(0.2)
    raise AssertionError(f"the reloaded page did not show {selector} within 30 s")


# JS: the cards of the run's graph in view, each with its edges relative to the canvas (px), the
# lineage line and the status chip's mark.
EDGES = """const host = document.querySelector('#panel-graph .g-host'), svg = host.querySelector('svg');
  const c = svg.getBoundingClientRect();
  const cards = [...host.querySelectorAll('.g-node[data-node]')].map(n => { const r = n.getBoundingClientRect();
    return {id: n.dataset.node, left: r.left - c.left, right: r.right - c.left, top: r.top - c.top, bottom: r.bottom - c.top}; })
    .filter(r => r.right > 0 && r.left < c.width && r.bottom > 0 && r.top < c.height);
  return {cards, width: c.width, lineage: (host.querySelector('.g-pnote') || {}).textContent || '',
          chip: (host.querySelector('[data-part=graph-status] .g-dot') || {}).className || ''}"""
EDGE_SIZES = {"desktop": (1440, 900), "laptop": (1366, 900), "small-laptop": (1280, 800),
              "phone": (390, 844)}


# The Graph tab of a paused agent-steps run across two runs opens with every card it shows
# whole and clear of the canvas's left edge (Fit's margin, not flush), on a desktop and a phone.
@pytest.mark.parametrize("size", [pytest.param(s, marks=browser) for s in EDGE_SIZES])
@pytest.mark.parametrize("flow", ["markdown", "cad-design"])
def test_a_resumed_steps_run_graph_opens_clear_of_the_left_edge(served, tmp_path, size, flow):  # noqa: F811
    run, pause = paused_resumed_runs(served["root"], _cad_definition() if flow == "cad-design"
                                     else _markdown_definition(), live=True)
    w, h = EDGE_SIZES[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    try:
        signin.open_signed_in(page, served["base"], f"/#run/{run.name}/graph", session=served["session"])
        page.js("await until(() => document.querySelector('#panel-graph .g-node[data-node]'), 30000);"
                " await document.fonts.ready; await new Promise(r => setTimeout(r, 900)); return 1", timeout=60)
        views = {"live": page.js(EDGES)}
        # It pauses while the page is open: the graph the page polls for is the paused one.
        pause()
        page.js("await until(() => (document.querySelector('#panel-graph .g-host') || {dataset: {}}).dataset.phase === 'paused', 30000);"
                " await new Promise(r => setTimeout(r, 900)); return 1", timeout=60)
        views["first"] = page.js(EDGES)
        _reload(page, "#panel-graph .g-node[data-node]")
        page.js("await document.fonts.ready; await new Promise(r => setTimeout(r, 900)); return 1", timeout=60)
        views["reload"] = page.js(EDGES)
        page.js("document.querySelector('#tab-graph').scrollIntoView({block: 'start'}); return 1")
        _shot(page, f"run-graph-resumed-{flow}-{size}-STAND-IN.png")
        page.js("document.querySelector('#panel-graph [id$=graph-fit]').click();"
                " await new Promise(r => setTimeout(r, 600)); return 1")
        views["fit"] = page.js(EDGES)
        _shot(page, f"run-graph-resumed-{flow}-{size}-fit-STAND-IN.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    first = views["first"]
    assert "across runs" in first["lineage"], first["lineage"]
    # The run is paused: its chip has the paused mark, not the failed one.
    assert "p-paused" in first["chip"], first["chip"]
    for name, v in views.items():
        assert v["cards"], (name, v)
        near = [x for x in v["cards"] if x["left"] < 12]
        assert not near, (size, name, near)


# JS: every card and every line's words of the run's graph, relative to the canvas (px).
DRAWN = """const host = document.querySelector('#panel-graph .g-host'), svg = host.querySelector('svg');
  const c = svg.getBoundingClientRect();
  const rel = (el, id) => { const r = el.getBoundingClientRect();
    return {id, left: r.left - c.left, right: r.right - c.left, top: r.top - c.top, bottom: r.bottom - c.top}; };
  return {width: c.width, height: c.height,
          cards: [...host.querySelectorAll('.g-node[data-node]')].map(n => rel(n, n.dataset.node)),
          words: [...host.querySelectorAll('.g-elabel')].map(t => rel(t, t.textContent)),
          ended: [...host.querySelectorAll('.g-node[data-node]')].filter(n => /Ended:/.test(n.textContent)).map(n => n.dataset.node)}"""


# The Graph tab of a completed Design a CAD part run (one the final checks ended, one awaiting your
# approval) opens, and fits, on a desktop with no card and no line's words cut at the canvas's
# left edge (a revision's words in the lanes left of the cards were cut); where the final checks
# ended the run, their card is whole and "Ended" is on it. A phone shows one card at a time (its stepper, More to
# either side): the final checks' card whole where they ended the run.
@pytest.mark.parametrize("size", [pytest.param(s, marks=browser) for s in SIZES])
@pytest.mark.parametrize("ending", ["blocked", "completed"])
def test_a_completed_cad_run_graph_is_drawn_whole(served, tmp_path, size, ending):  # noqa: F811
    run = cad_run(served["root"], f"run-cad-{ending}", done=True, blocked=ending == "blocked")
    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    views = {}
    try:
        signin.open_signed_in(page, served["base"], f"/#run/{run.name}/graph", session=served["session"])
        page.js("await until(() => document.querySelector('#panel-graph .g-node[data-node]'), 30000);"
                " await document.fonts.ready; await new Promise(r => setTimeout(r, 900)); return 1", timeout=60)
        views["first"] = page.js(DRAWN)
        page.js("document.querySelector('#tab-graph').scrollIntoView({block: 'start'}); return 1")
        _shot(page, f"run-graph-cad-{ending}-{size}-STAND-IN.png")
        page.js("document.querySelector('#panel-graph [id$=graph-fit]').click();"
                " await new Promise(r => setTimeout(r, 600)); return 1")
        views["fit"] = page.js(DRAWN)
        _shot(page, f"run-graph-cad-{ending}-{size}-fit-STAND-IN.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    for name, v in views.items():
        shown = [x for x in v["cards"] + v["words"] if x["right"] > 0 and x["left"] < v["width"]
                 and x["bottom"] > 0 and x["top"] < v["height"]]
        assert shown, (name, v)
        if size == "phone":
            if ending == "blocked":
                gate = next(x for x in v["cards"] if x["id"] == "step:gate")
                assert gate["left"] >= 0 and gate["right"] <= v["width"], (name, gate)
            continue
        # Cut at the left edge: more than its outline's few pixels of it on each side. (A card
        # past the right edge is where More says there is more.)
        cut = [x for x in shown if x["left"] < 2 and x["right"] > 6]
        assert not cut, (size, name, cut)
        if ending == "blocked":
            gate = next(x for x in v["cards"] if x["id"] == "step:gate")
            assert gate["left"] >= 0 and gate["right"] <= v["width"], (size, name, gate)
    if ending == "blocked":
        assert views["first"]["ended"] == ["step:gate"], views["first"]["ended"]


# JS: the leftmost card and row name of the run's graph in view, relative to the canvas (px).
LEFTMOST = """const host = document.querySelector('#panel-graph .g-host'), svg = host.querySelector('svg');
  const c = host.getBoundingClientRect();
  const shown = [...host.querySelectorAll('.g-node[data-node], .g-row-label')].map(n => n.getBoundingClientRect())
    .filter(r => r.width && r.right > c.left && r.left < c.right && r.bottom > c.top && r.top < c.bottom);
  return {left: Math.min(...shown.map(r => r.left - c.left)), count: shown.length}"""


# The Graph tab of a paused Design a CAD part run that a later run continued (the run a real CAD run
# paused in, its builder at work when the limit came), and of a completed one, opens and fits
# with a small margin between the drawing (its cards and its rows' names) and the canvas's left
# border: never flush with it.
@pytest.mark.parametrize("size", [pytest.param(s, marks=browser) for s in EDGE_SIZES
                                  if s != "phone"])
def test_a_cad_run_graph_keeps_a_margin_at_the_left(served, tmp_path, size):  # noqa: F811
    paused_resumed_runs(served["root"], _cad_definition())
    done = cad_run(served["root"], "run-cad-margin", done=True)
    w, h = EDGE_SIZES[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    got = {}
    try:
        for name, run_id in (("paused", "run-steps-first"), ("completed", done.name)):
            signin.open_signed_in(page, served["base"], f"/#run/{run_id}/graph",
                                  session=served["session"])
            page.js("await until(() => document.querySelector('#panel-graph .g-node[data-node]'), 30000);"
                    " await document.fonts.ready; await new Promise(r => setTimeout(r, 900)); return 1",
                    timeout=60)
            got[name] = page.js(LEFTMOST)
            page.js("document.querySelector('#tab-graph').scrollIntoView({block: 'start'}); return 1")
            _shot(page, f"run-graph-left-margin-{name}-{size}-STAND-IN.png")
            page.js("document.querySelector('#panel-graph [id$=graph-fit]').click();"
                    " await new Promise(r => setTimeout(r, 600)); return 1")
            got[name + "-fit"] = page.js(LEFTMOST)
        assert page.errors == [], page.errors
    finally:
        page.close()
    for name, v in got.items():
        assert v["count"] and v["left"] >= 10, (size, name, v)
