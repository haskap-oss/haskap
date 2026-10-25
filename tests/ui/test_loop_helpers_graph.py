# tests/ui/test_loop_helpers_graph.py
# Purpose: Checks how evidence research's helper calls appear on the run graph.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The loop engine (harness.loop) runs the lead's fan-out as research calls on the helper
# agent's own chain, side by side, under the same role.
# Calls of one identity running side by side get their own records, in order.
# A loop helper's call is a helper card under its lead, named by the question its brief
# gave it, with its own model and its recorded outcome.
# A card is "Failed" only on a recorded failure, and the lead's card (like every loop
# agent's) has its Context section.
# The records are simulated (written with tests/support/audit_fixture); no agent runs.

from __future__ import annotations

import hashlib
import threading
import time
from pathlib import Path

import pytest

from harness.record import events
from harness.ui import context_view as cv
from harness.ui import run_graph
from harness.workflow import definition as wf
from tests.support import audit_fixture as af
from tests.support import graph_world as gw
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

SHOTS = shots_folder("loop-helpers-graph")
QUESTIONS = {"Q1": "Which encoding do the pages specify?", "Q2": "What record length do they state?",
             "Q3": "How is compression detected?"}
MODELS = {"Q1": "anthropic/claude-sonnet-5-5", "Q2": "openai/gpt-6.1-sol", "Q3": "kimi/kimi-k3"}


# Stores `text` as a loop brief under the run's loop/briefs, named by its SHA-256.
# Returns: the hex SHA-256.
def _brief(rd: Path, text: str) -> str:
    sha = hashlib.sha256(text.encode()).hexdigest()
    (rd / "loop" / "briefs").mkdir(parents=True, exist_ok=True)
    (rd / "loop" / "briefs" / f"{sha}.txt").write_text(text)
    return sha


# Writes a finished evidence-research run: the lead's decomposition call, then three
# helper calls started side by side, each answered with its own model and question
# brief.
# Returns: the run directory.
def research_run(root: Path, run_id: str = "run-research") -> Path:
    from harness.workflow import blueprints as bp

    rd = root / run_id
    rd.mkdir(parents=True)
    d = gw.team(helpers={"research--research-helper": {"profile": "research-helper", "parent": "research",
                                                       "edited": False, "chain": [gw.CLAUDE]}})
    spec = bp.blueprint("evidence-research").loop.model_dump(mode="json", by_alias=True)
    d["stack"] = {"components": ["evidence-research"], "plan_sha256": "",
                  "plan": {"phases": [{"blueprint": "evidence-research", "loop": spec}]}}
    sha = wf.save(rd, d)

    # Returns a role_started record for the rnd_compare role at the compare stage.
    def start():
        return af.role_started(stage="compare", role="rnd_compare", ticket_id=None, builder_id=None, round=None)

    # Returns a role_ended record for the rnd_compare role at the compare stage.
    def end():
        return af.role_ended(stage="compare", role="rnd_compare", ticket_id=None, builder_id=None, round=None)

    # Returns a successful PlanCall record for agent `agent` on model `model`, numbered
    # `n`.
    def call(agent, model, n):
        return events.PlanCall(call_id=f"plan-{n}", stage="compare", role="rnd_compare", model=model,
                               provider="claude-code", outcome="ok", requests=2, tool_calls=1,
                               route="claude-code", agent_id=agent)

    # Returns a ContextSupplied record of kind `kind` whose brief `text` is stored in
    # the run.
    def supplied(kind, text):
        return events.ContextSupplied(ticket_id="T-1", agent="research", role="helper" if kind == "helper"
                                      else "rnd_compare", conversation_id="", kind=kind,
                                      brief_sha256=_brief(rd, text), state_version=2, chars=len(text))
    recs = [af.run_start(workflow_sha256=sha),
            events.LoopStarted(ticket_id="T-1", blueprint="evidence-research", spec_sha256="e" * 64,
                               scope_sha256="a" * 64, state_version=1),
            start(), call("research", gw.SOL["model"], 0), end(), supplied("brief", "GOAL\nDecompose."),
            # The fan-out: three calls started side by side, each then answered and ended.
            start(), start(), start()]
    for n, (qid, q) in enumerate(QUESTIONS.items(), start=1):
        recs += [call("research--research-helper", MODELS[qid], n), end(),
                 supplied("helper", f"YOUR ASSIGNMENT\nAnswer it.\n\nQuestion {qid}: {q}\nAnswered when: quoted.\n")]
    recs += [events.LoopOutcome(ticket_id="T-1", blueprint="evidence-research", kind="completed",
                                status="report_ready", detail="Every required item is verified.", iterations=1,
                                state_version=9),
             af.outcome("report_ready"), af.run_end()]
    return af.write(rd, *recs)


# The fan-out is three completed helper cards under the lead, each with its question and
# model; no card is failed, the lead has no phantom attempts, and the helper is not
# listed as unused.
def test_the_fan_out_is_three_helper_cards_under_the_lead_none_failed(tmp_path):
    rd = research_run(tmp_path / "runs")
    g = cv.annotate(run_graph.build(rd), rd)
    helpers = [n for n in g["nodes"] if n["kind"] == "helper"]
    assert sorted(n["label"].rsplit(" · ", 1)[-1] for n in helpers) == ["Q1", "Q2", "Q3"]
    for n in helpers:
        qid = n["label"].rsplit(" · ", 1)[-1]
        assert n["parent"] == "agent:research" and n["state"] == "completed", n
        assert n["question"] == f"{qid}: {QUESTIONS[qid]}"
        assert n["model"]["ref"] == MODELS[qid]
    lead = next(n for n in g["nodes"] if n["id"] == "agent:research")
    assert lead["state"] == "completed" and lead["model"]["ref"] == gw.SOL["model"]
    # No card shows a failure nothing recorded, and the lead has no phantom attempts.
    assert not [n for n in g["nodes"] if n["state"] == "failed"]
    assert not [n for n in g["nodes"] if n["kind"] == "attempt" and n.get("attached_to") == "agent:research"]
    assert any(e["from"] == "agent:research" and e["to"] == helpers[0]["id"] for e in g["edges"])
    # The helper agent ran: it is not listed as configured and not used.
    assert not [a for a in g["available"] if a["id"] == "research--research-helper"], g["available"]


# Outside loops, a second start of one identity makes the first an earlier attempt, and
# with no end recorded it reads as interrupted, not failed.
def test_an_attempt_with_no_recorded_end_is_not_failed(tmp_path):
    rd = af.write(tmp_path / "runs" / "run-a", af.run_start(),
                  af.role_started(stage="compare", role="rnd_compare", ticket_id=None, builder_id=None, round=None),
                  af.role_started(stage="compare", role="rnd_compare", ticket_id=None, builder_id=None, round=None),
                  af.role_ended(stage="compare", role="rnd_compare", ticket_id=None, builder_id=None, round=None),
                  af.outcome("report_ready"), af.run_end())
    g = run_graph.build(rd)
    attempts = [n for n in g["nodes"] if n["kind"] == "attempt"]
    assert attempts and all(n["state"] == "interrupted" for n in attempts), attempts


# In Chrome, the lead's card opens to its Context section with what was supplied, a
# helper's card shows its question, and no card is failed.
# Desktop 1440x960; screenshots when HASKAP_TEST_SHOTS is set.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", ["desktop"])
def test_the_leads_card_has_its_context_and_the_helpers_their_questions(tmp_path, size):
    from harness.config import load_config
    from harness.ui import server

    root = tmp_path / "res" / "runs"
    research_run(root)
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "res" / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    w, h = {"desktop": (1440, 960), "phone": (390, 844)}[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    open_node = """
      const node = document.querySelector('#panel-graph .g-node[data-node="' + ID + '"]');
      node.focus(); node.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
      await until(() => document.querySelector('#panel-graph [data-part=graph-context]'), 10000);
      const d = document.querySelector('#panel-graph [data-part=graph-context]'); d.open = true;
      await until(() => document.querySelector('#panel-graph [data-part=ctx-size]'), 10000);
      return {supplied: !!document.querySelector('#panel-graph [data-part=ctx-supplied]'),
        question: (document.querySelector('#panel-graph [data-part=graph-question]') || {}).textContent || ''};
    """
    try:
        signin.open_signed_in(page, base, "/#run/run-research/graph", session=signin.owner_session(base))
        page.js("await until(() => document.querySelectorAll('#panel-graph .g-node[data-kind=helper]').length === 3, 20000);"
                " await document.fonts.ready; return 1")
        lead = page.js("const ID = 'agent:research';" + open_node)
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.shot(SHOTS / f"research-lead-context-{size}-standin.png")
        hid = page.js("return [...document.querySelectorAll('#panel-graph .g-node[data-kind=helper]')]"
                      ".find(n => /Q2/.test(n.getAttribute('aria-label'))).dataset.node")
        helper = page.js(f"const ID = '{hid}';" + open_node)
        if SHOTS.name:
            page.shot(SHOTS / f"research-helper-{size}-standin.png")
        failed = page.js("return document.querySelectorAll('#panel-graph .g-node[data-state=failed]').length")
        assert not page.errors, page.errors
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    assert lead["supplied"], lead
    assert helper["question"] == "Q2: " + QUESTIONS["Q2"], helper
    assert failed == 0
