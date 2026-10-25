# tests/ui/test_security_run_graph.py
# Purpose: The Security testing run graph lights its testing roles, the proofs re-runs and the
#   Builder as the run moves, mid-run and completed (harness/ui/run_graph.py).
# Used by: pytest (scripts/run_tests.py collects it).
#
# SIMULATED records on the plan the compiler makes for the workflow; no agent ran. Screenshots
# are written under HASKAP_TEST_SHOTS when it is set.

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from harness.loop import state as loop_state
from harness.record import events
from tests.support import audit_fixture as af
from tests.support import graph_world as gw
from tests.support.shots import shots_folder

SHOTS = shots_folder("security-run-graph")
T = "T-1"


# The canonical plan definition the Security testing workflow compiles to.
def _sec_definition() -> dict:
    from harness.workflow import agents, v4
    from harness.workflow import builtin_workflows as bw
    from harness.workflow import custom_workflows as cw
    from tests.ui.test_workflow_view import _config

    config, path = _config()
    params = cw.to_parameters(cw.editable(dict(bw.get("security-testing")["body"])), config)
    return v4.canonical(agents.derive(params), config, path)


# Writes a Security testing run: the four Attackers run alongside one another, Haskap's proofs
# re-run keeps the proven findings, the Builder fixes them, Haskap's proofs re-run confirms the
# fix, and (done) the final verdict passes and the run awaits approval; else the run is mid-fix,
# at the Builder, alive.
# Returns: the run directory.
def sec_run(root: Path, run_id: str, *, done: bool) -> Path:
    c = gw.Clock(datetime(2026, 10, 21, 9, 0, 0, tzinfo=UTC))
    log, run_dir = gw._start(root, run_id, _sec_definition(), c)
    t = [1.0]

    def at(e) -> None:
        t[0] += 1
        log.record(e.model_copy(update={"ts": c(t[0])}))

    at(events.TicketValidated(ticket_id=T))
    at(events.LoopStarted(ticket_id=T, blueprint="agent-steps", phase_index=0, spec_sha256="e" * 64,
                          bounds={"iterations": 6}, success=["verified"], scope_sha256="a" * 64,
                          state_version=1))
    sv = 2
    for a, b, g in (("together-s1", "together-s1-proofs-find", "else"),
                    ("together-s1-proofs-find", "s5", "proofs_reproduced")):
        at(events.LoopDecision(ticket_id=T, blueprint="agent-steps", iteration=1, from_state=a,
                               to_state=b, guard=g, reason=f"{a} -> {b}", state_version=sv))
        sv += 1
    at(af.role_started(stage="build", role="builder", builder_id="builder-anthropic",
                       candidate_id="candidate-a", round=1, ticket_id=T))
    at(af.build(round=1, builder_id="builder-anthropic", candidate_id="candidate-a", branch="b1",
                ticket_id=T, files=["serve.py"]))
    if done:
        at(af.role_ended(stage="build", role="builder", builder_id="builder-anthropic",
                         candidate_id="candidate-a", round=1, ticket_id=T))
        for a, b, g in (("s5", "s5-proofs-verify", "else"),
                        ("s5-proofs-verify", "final", "else"), ("final", "done", "verified")):
            at(events.LoopDecision(ticket_id=T, blueprint="agent-steps", iteration=1, from_state=a,
                                   to_state=b, guard=g, reason=f"{a} -> {b}", state_version=sv))
            sv += 1
        at(events.LoopOutcome(ticket_id=T, blueprint="agent-steps", kind="completed",
                              status="awaiting_approval", detail="simulated", iterations=1,
                              best={"candidate_id": "candidate-a-b1"}, state_version=sv))
        at(af.outcome("awaiting_approval", ticket_id=T, rounds_used=1))
        at(af.run_end())
    else:
        gw.beat(run_dir)
    doc = loop_state.initial(
        run_id=run_id, root_run_id=run_id,
        goal={"ticket_id": T, "title": "A web service, security tested (simulated)",
              "ticket_sha256": "b" * 64, "summary": ""},
        scope={"accepted_sha256": "a" * 64, "requirements": ["AC1"], "approved_plan_sha256": "c" * 64},
        constraints=[], protected={"manifest_sha256": "d" * 64, "paths": []},
        permissions={"network": "none", "spending": {"api_limit_usd": None}, "delegation": False},
        workflow={"phases": ["agent-steps", "independent-review"], "phase": "agent-steps",
                  "blueprint": "agent-steps", "phase_index": 0,
                  "state": "done" if done else "s5", "iteration": 1, "milestone": ""},
        ledger={"items": [], "findings": []}, bounds={"limits": {"iterations": 6}})
    loop_state.write(run_dir, doc, "start")
    if done:
        doc = loop_state.advance(loop_state.latest(run_dir), candidates=[
            {"candidate_id": "candidate-a-b1", "commit": "1" * 40, "outcome": "verified",
             "round": 1, "agent": "step-s5"}])
        loop_state.write(run_dir, doc, "candidates")
    return run_dir


# The run graph draws the Security testing view with the two proofs re-runs, lit as the run
# moved: mid-run the Builder is at work and the first proofs re-run is done; completed, both
# proofs re-runs and the Builder are done.
@pytest.mark.parametrize("done", [False, True], ids=["mid-run", "completed"])
def test_the_run_graph_lights_the_proofs_re_runs(tmp_path, done):
    from harness.ui import run_graph

    run = sec_run(tmp_path / "runs", "run-sec-graph", done=done)
    g = run_graph.build(run)
    by = {n["id"]: n for n in g["nodes"]}
    find = by["state:agent-steps:together-s1-proofs-find"]
    verify = by["state:agent-steps:s5-proofs-verify"]
    assert find["kind"] == "check" and verify["kind"] == "check"
    assert find["state"] == "completed", find
    assert verify["state"] == ("completed" if done else "planned"), verify
    # The four Attackers are a parallel group; the Builder is the writing step.
    assert by["state:agent-steps:s5"]["state"] == ("completed" if done else "working"), \
        by["state:agent-steps:s5"]
    assert not [n for n in g["nodes"] if n["kind"] == "outcome"], [n["id"] for n in g["nodes"]]


# The run page's Graph tab, in Chrome, at mid-run and completed, on a desktop and a phone:
# a screenshot for the person (HASKAP_TEST_SHOTS).
@pytest.mark.browser
@pytest.mark.parametrize("done", [False, True], ids=["mid-run", "completed"])
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_run_graph_tab_draws_in_a_browser(tmp_path, done, size):
    import threading
    import time

    from harness.config import load_config
    from harness.ui import server
    from tests.support import signin
    from tests.support.browser import CHROME, Page

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    root = tmp_path / "runs"
    run = sec_run(root, "run-sec-shot", done=done)
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    w, h = {"desktop": (1440, 900), "phone": (390, 844)}[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    try:
        signin.open_signed_in(page, base, "/", session=signin.owner_session(base))
        page.js(f"location.hash = '#run/{run.name}/graph';"
                " await until(() => document.querySelector('#panel-graph svg .g-node'), 20000);"
                " document.querySelector('#panel-graph .g-canvas').scrollIntoView({block: 'start'});"
                " await new Promise(r => setTimeout(r, 600)); return 1")
        assert not page.errors, page.errors
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            phase = "mid-run" if not done else "completed"
            page.shot(SHOTS / f"run-graph-{phase}-{size}-STAND-IN.png")
    finally:
        page.close()
        srv.shutdown()
