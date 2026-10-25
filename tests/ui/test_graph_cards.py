# tests/ui/test_graph_cards.py
# Purpose: Checks that a resumed run's Graph cards say what its own records say, for a
#   resume of a resume.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A call taken up from the run being resumed and then continued in this run's own thread
# (its own requests, a search) is this run's work: "Continued here", with its requests
# and searches in the details, never plain "Taken up"; a call only taken up (no request
# here) keeps "Taken up".
# A step this run's record skipped in its own round (the coordinator, "exactly one
# candidate is eligible") stays skipped with that reason; an earlier run's coordinator
# work in its own rounds is said in the details ("Earlier"), never drawn as this run's
# ("In run …").
# Final checks that failed only on checks that could not complete are drawn as could not
# complete (warning), not failed; a real failure stays failed.
# truthful.view_claims catches both wrong words.
# The records are simulated, written by the harness's own writers; no agent ran, and
# every name, text and value is made up.

from __future__ import annotations

import copy
import json
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from harness.record import events, truthful
from harness.record.audit import AuditLog
from harness.ui import reader, run_graph
from tests.support import audit_fixture as af
from tests.support import graph_world as gw
from tests.support import signin
from tests.support.browser import CHROME, Page

T = "T-1"
ONE = "exactly one candidate is eligible, so there is nothing to choose between"
CONTINUED = ("Taken up from the run being resumed, then continued in its own thread for the "
             "caller's check of its answer (simulated).")


# Writes a resumed run in the shape of a live one: research taken up and continued (5
# requests, one search), the test design only taken up, one candidate in round 1 so the
# coordinator is skipped, and final checks failing on the dependency check and on
# approval.
# Inputs: origin is the run being resumed; dependency is "incomplete" or "failed", the
# dependency check's result.
# Returns: the run folder "run-graph-cards" under root.
def resumed(root: Path, origin: Path, *, dependency: str = "incomplete") -> Path:
    c = gw.Clock(datetime(2026, 10, 12, 9, 0, 0, tzinfo=UTC))
    log, run_dir = gw._start(root, "run-graph-cards", gw.team(), c, resumed_from=origin.name)

    # Records event `e` with the clock's time at `t` seconds.
    def at(t, e):
        log.record(e.model_copy(update={"ts": c(t)}))
    at(0.1, events.RunResumed(resumed_from=origin.name, conversations="copied", detail="(simulated)"))
    at(1, events.TicketValidated(ticket_id=T))
    at(2, af.role_started(stage="compare", role="rnd_compare", ticket_id=T, builder_id=None, round=None))
    at(50, events.PlanCall(call_id="plan-r", stage="compare", role="rnd_compare", model=gw.SOL["model"],
                           provider="openai", outcome="ok", requests=5, tool_calls=4, resumed=True,
                           conversation_id="conv-r", route=gw.SOL["route"], agent_id="research",
                           ticket_id=T))
    at(51, af.role_ended(stage="compare", role="rnd_compare", ticket_id=T, builder_id=None, round=None))
    at(52, events.ResumeTakeUp(kind="answer", origin_run_id=origin.name, ticket_id=T, stage="compare",
                               agent_role="rnd_compare", detail=CONTINUED,
                               conversation_id="conv-r"))
    at(53, af.role_started(stage="test_design", role="test_engineer", ticket_id=T, builder_id=None,
                           round=None))
    at(54, events.PlanCall(call_id="plan-t", stage="test_design", role="test_engineer",
                           model=gw.GLM_FLASH["model"], provider="glm", outcome="replayed", requests=0,
                           tool_calls=0, route=gw.GLM_FLASH["route"], agent_id="test-engineer",
                           conversation_id="conv-t", ticket_id=T))
    # A new call of the same role in another thread: not the taken-up call continued.
    at(54.5, events.PlanCall(call_id="plan-t2", stage="test_design", role="test_engineer",
                             model=gw.GLM_FLASH["model"], provider="glm", outcome="ok", requests=2,
                             tool_calls=1, route=gw.GLM_FLASH["route"], agent_id="test-engineer",
                             conversation_id="conv-t2", ticket_id=T))
    at(55, af.role_ended(stage="test_design", role="test_engineer", ticket_id=T, builder_id=None,
                         round=None, outcome="replayed"))
    at(56, events.ResumeTakeUp(kind="answer", origin_run_id=origin.name, ticket_id=T, stage="test_design",
                               agent_role="test_engineer", conversation_id="conv-t",
                               detail="Taken up from the run being resumed (simulated)."))
    at(60, af.round_start(1))
    at(61, af.role_started(builder_id=gw.BUILDER_ID, candidate_id="candidate-a", round=1))
    at(90, af.role_ended(builder_id=gw.BUILDER_ID, candidate_id="candidate-a", round=1))
    at(91, af.build(builder_id=gw.BUILDER_ID, candidate_id="candidate-a", round=1, model=gw.CLAUDE["model"],
                    family="anthropic"))
    for role, t in (("security_reviewer", 100), ("architecture_reviewer", 105)):
        at(t, af.role_started(stage="review", role=role, builder_id=None, candidate_id="candidate-a", round=1))
        at(t + 2, af.role_ended(stage="review", role=role, builder_id=None, candidate_id="candidate-a",
                                round=1))
        at(t + 3, af.verdict(role=role, verdict="pass", round=1))
    at(120, events.StageSkipped(stage="synthesize", role="synthesizer", condition=ONE, ticket_id=T, round=1))
    detail = ("dependency_scan: incomplete — the dependency check could not complete: no advisory "
              "source answered (simulated)" if dependency == "incomplete" else
              "dependency_scan: failed — the dependency check refused acme-slugs 9.9.9 (simulated)")
    at(130, events.Gate(ticket_id=T, round=1, branch="b1", passed=False,
                        failures=["required_check:dependency_scan", "human_approval"],
                        findings=[{"check": "required_check:tests", "passed": True, "detail": "tests: passed"},
                                  {"check": "required_check:dependency_scan", "passed": False,
                                   "detail": detail}]))
    at(131, af.outcome("escalated_gate", rounds_used=1))
    at(132, af.run_end())
    with (run_dir / "research.jsonl").open("a") as f:
        f.write(json.dumps({"kind": "search", "agent": "rnd_compare", "role": "rnd_compare",
                            "at": c(30).isoformat(), "query": "acme-slugs latest release (simulated)",
                            "status": 200, "result_count": 3}) + "\n")
    return run_dir


# A completed origin run and the run that resumed it, under tmp_path/runs.
# Returns: (origin folder, resumed run folder).
@pytest.fixture
def chain(tmp_path):
    root = tmp_path / "runs"
    origin = gw.completed_run(root)
    return origin, resumed(root, origin)


# Indexes a graph's nodes by id.
def _by(g):
    return {n["id"]: n for n in g["nodes"]}


# Returns the six-character short id of a run folder (its name without "run-").
def _short(run: Path) -> str:
    return run.name.removeprefix("run-")[:6]


# Research, taken up and continued here, reads "Continued here" with its 5 requests and
# 1 search; the test engineer, only taken up, still reads "Taken up" beside its new call
# in another thread.
def test_a_taken_up_call_continued_in_this_run_says_continued_with_its_own_requests(chain):
    origin, run = chain
    nodes = _by(run_graph.build(run))
    r = nodes["agent:research"]
    assert r["line"] == "Continued here" and "in_run" not in r, r
    assert r["taken_up"] == {"from": _short(origin), "detail": CONTINUED, "kind": "answer",
                             "continued": True, "requests": 5, "searches": 1}, r["taken_up"]
    # A call only taken up (its thread not continued here) is still said taken up,
    # even beside a new call of the same role in another thread.
    t = nodes["agent:test-engineer"]
    assert t["line"] == f"Taken up: {_short(origin)}" and not t["taken_up"].get("continued"), t


# The coordinator skipped in this run's round stays "Skipped" with its reason; the
# earlier run's coordinator work is given as that run's round 1.
def test_this_runs_own_round_skip_is_not_replaced_by_an_earlier_runs_work(chain):
    origin, run = chain
    n = _by(run_graph.build(run))["agent:coordinator"]
    assert n["state"] == "skipped" and n["line"] == "Skipped: " + ONE, n
    assert "in_run" not in n and "taken_up" not in n, n
    # The earlier run's coordinator work is said where it belongs: that run, its round.
    assert n["earlier"] == {"id": origin.name, "short": _short(origin), "rounds": [1]}, n.get("earlier")


# Final checks that failed only on an incomplete dependency check are drawn as a
# warning, "Could not complete"; a real dependency refusal, or a later round's real
# failure, is drawn failed.
def test_final_checks_that_could_not_complete_are_not_drawn_failed(chain, tmp_path):
    _origin, run = chain
    gate = _by(run_graph.build(run))["step:gate"]
    assert gate["state"] == "warning" and gate["line"] == "Could not complete", gate
    assert gate["result"] == "Could not complete: dependency check" and gate["result_tone"] == "warn", gate
    # A real refusal is still a failure, drawn red.
    refused = resumed(tmp_path / "other", gw.completed_run(tmp_path / "other"), dependency="failed")
    g2 = _by(run_graph.build(refused))["step:gate"]
    assert g2["state"] == "failed" and g2["result_tone"] == "err" and not g2.get("line"), g2
    # A later round's real failure is drawn failed, without the earlier round's words.
    AuditLog(run.parent, run.name).record(events.Gate(
        ticket_id=T, round=2, branch="b2", passed=False, failures=["required_check:secrets_scan"],
        findings=[{"check": "required_check:secrets_scan", "passed": False,
                   "detail": "secrets_scan: failed — a key-shaped string (simulated)"}]))
    g3 = _by(run_graph.build(run))["step:gate"]
    assert g3["state"] == "failed" and not g3.get("line"), g3


# The records back every card, and truthful.view_claims reports a continued call drawn
# as only taken up and an incomplete gate drawn failed.
def test_the_records_back_the_cards_and_each_wrong_word_is_caught(chain):
    origin, run = chain
    assert truthful.unbacked(run) == []
    rows = truthful._rows(run)
    view = reader.live_view(run)
    graph = run_graph.build(run)
    assert truthful.view_claims(run, rows, view, graph) == []
    bad = copy.deepcopy(graph)
    for n in bad["nodes"]:
        if n["id"] == "agent:research":
            n["line"] = f"Taken up: {_short(origin)}"
            n["taken_up"].pop("continued")
        if n["id"] == "step:gate":
            n["state"] = "failed"
    said = truthful.view_claims(run, rows, view, bad)
    assert any(s.startswith("graph agent:research: says taken up") and "5 request" in s for s in said), said
    assert any(s.startswith("graph step:gate round 1: drawn failed") and "dependency check" in s
               for s in said), said
    # Dropping only the continuation flag is enough to be caught.
    bad2 = copy.deepcopy(graph)
    next(n for n in bad2["nodes"] if n["id"] == "agent:research")["taken_up"].pop("continued")
    assert [s for s in truthful.view_claims(run, rows, view, bad2) if "agent:research" in s], bad2
    # The test engineer's card, which really was only taken up, draws no claim.
    assert not [s for s in truthful.view_claims(run, rows, view, bad) if "agent:test-engineer" in s]


# ------------------------------------------------------------------ in Chrome

# A signed-in UI server on a free port over the resumed run's runs folder; stops the
# server afterwards.
# Returns: base URL, session, the resumed run and its origin.
@pytest.fixture
def served(chain):
    from harness.config import load_config
    from harness.ui import server

    repo = Path(__file__).resolve().parents[2]
    run = chain[1]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": run.parent})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=run.parent.parent / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        yield {"base": base, "session": signin.owner_session(base), "run": run, "origin": chain[0]}
    finally:
        srv.shutdown()
        srv.server_close()


# In Chrome, the Research, Coordinator and Final checks cards and their details panels
# read "Continued here", "Skipped" with the earlier run's round, and "Could not
# complete" in the warning style.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_the_cards_and_their_details_in_chrome(served, tmp_path):
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", 1440, 900)
    try:
        signin.open_signed_in(page, served["base"], f"/#run/{served['run'].name}/graph",
                              session=served["session"])
        got = page.js("""
          await until(() => document.querySelectorAll('.g-node').length > 5, 30000);
          const card = (name) => [...document.querySelectorAll('.g-node')]
            .find(n => (n.getAttribute('aria-label') || '').startsWith(name + ','));
          const out = {};
          for (const name of ['Research', 'Coordinator', 'Final checks']) {
            const n = card(name);
            out[name] = {label: n.getAttribute('aria-label'), text: n.textContent, cls: n.getAttribute('class')};
            n.dispatchEvent(new MouseEvent('click', {bubbles: true}));
            const d = await until(() => { const p = document.querySelector('[data-part="graph-details"]');
              return p && !p.hidden && p.textContent.includes(name) ? p : null; }, 10000);
            out[name].details = d.innerText;
          }
          return out;""")
        assert not page.errors, page.errors
    finally:
        page.close()
    short = _short(served["origin"])
    r = got["Research"]
    assert "Continued here" in r["label"] and "Taken up" not in r["text"], r
    assert f"In this run, from run {short}: 5 requests as its runtime reported, 1 search." in r["details"], r["details"]
    assert "not made again" not in r["details"], r["details"]
    c = got["Coordinator"]
    assert "Skipped: " + ONE in c["label"] and "In run" not in c["text"], c
    assert f"Ran in run {short} (its round 1)" in c["details"] and "not this run’s work" in c["details"], c
    f = got["Final checks"]
    assert "Could not complete" in f["label"] and "s-failed" not in f["cls"] and "s-warning" in f["cls"], f
