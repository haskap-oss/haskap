# tests/planning/test_adjust_plan.py
# Purpose: Checks Adjust plan: the plan as the person has it now goes with the change to the Task
#   Planner and is kept; the revised proposal is used (two builders, no web research, the
#   person's own workflow, a request ceiling that only lowers the limit); a spending approval
#   carries over only when nothing new is paid, the amount is not higher and the change did not
#   ask about spending; and a page state kept for the earlier version never overrides the revised
#   plan (the setup page's setupCache, in Chrome).
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server on the stand-ins (tests/conftest.py journey) with simulated connections
# (tests/support/team_world.routes). The Task Planner's turn is not run: change_task's turn start
# is recorded instead, and the revised answer is accepted the way harness.agents.spec.advance
# accepts one (ticket_doc.write with revises, recommendation_for), from a SpecOut. No model
# request is made and no run is started (the run spawn is replaced by a sentinel).

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.agents import spec
from harness.agents.schemas import SpecOut
from harness.decide import spec_session, ticket_doc
from harness.decide.requirement_changes import ticket_sha256
from harness.runtime import agent_profiles as ap
from harness.ui import plan_view
from tests.support import team_world as tw

GPT = {"route": "chatgpt", "model": "openai/gpt-6.1-sol"}
CLAUDE = {"route": "claude-code", "model": "anthropic/claude-opus-5-5"}
SONNET = {"route": "claude-code", "model": "anthropic/claude-sonnet-5"}
# A paid API route for the builders (another family than the reviewers'), and another one.
PAID = {"route": "openai", "model": "openai/gpt-5.6-sol"}
OTHER_PAID = {"route": "anthropic", "model": "anthropic/claude-sonnet-5"}
PROFILES = {"research": SONNET, "lead-researcher": SONNET, "research-helper": SONNET,
            "builder": GPT, "lead-builder": GPT, "builder-helper": GPT, "test-engineer": GPT,
            "documentation": GPT, "reviewer-security": CLAUDE, "reviewer-architecture": SONNET,
            "coordinator": SONNET, "dependency-check": SONNET, "escalation": SONNET,
            "evaluator": CLAUDE, "spec": CLAUDE}
CONSTRAINT = "No third-party dependencies."
TICKET = {"id": "T-1", "problem": "src/paginate.py:total_pages returns one page too many for an "
                                  "exact multiple of the page size. Fix it.",
          "expected_files": ["src/paginate.py"], "new_files": [], "new_symbols": [],
          "external_names": [], "protected_files": [], "limitations": [],
          "definition_of_done": "1. total_pages(10, 5) == 2. 2. The suite passes.",
          "acceptance_criteria": ["total_pages(10, 5) == 2", "The suite passes."],
          "constraints": [CONSTRAINT]}
ONE = {"stack": ["implement", "independent-review"], "builders": 1,
       "explanation": "One builder, then an independent review."}


# The stand-in installation with every profile saved on subscriptions, and the Task Planner's turn
# start recorded instead of run.
@pytest.fixture
def world(journey, monkeypatch):
    for d in ap.PROFILES:
        ap.clear(d.id)
    tw.routes(monkeypatch, connected=("claude-code", "chatgpt", "anthropic", "openai"))
    for pid, sel in PROFILES.items():
        ap.save(pid, sel, [])
    turns: list[str] = []
    monkeypatch.setattr(journey["state"], "_start_turn", lambda sid: turns.append(sid))
    yield {**journey, "turns": turns}


# Accepts a Task Planner answer (ticket fields, setup) on conversation s the way spec.advance
# does (spec.accepted_plan): the reply appended, the ticket written (linked to the version it
# revises), the recommendation made, the conversation ready. Returns the session, saved.
def _accept(state, s, ticket: dict, setup: dict, reply: str = "Ready.") -> spec_session.Session:
    out = SpecOut.model_validate({"ready": True, "reply": reply, "ticket": ticket, "setup": setup,
                                  "notes": "", "refusal": ""})
    root = Path(state.tickets_root)
    earlier = (s.ticket_versions or [{}])[-1]
    rec, ticket, said = spec.accepted_plan(s, out.setup, spec._to_ticket(out), reply,
                                           state.config, root)
    spec_session.append(s, "spec", said)
    path = ticket_doc.write(ticket, root, notes="", source="spec",
                            revises=earlier.get("path", ""), revises_sha256=earlier.get("sha256", ""))
    s.recommendation = rec
    s.status, s.ticket_path, s.problems = "ready", str(path), []
    spec_session.save(s, root)
    return s


# Opens a ready conversation with the first proposal (setup), in repository repo when given.
# Returns its session id.
def _ready(state, setup: dict, ticket: dict = TICKET, repo: str = "") -> str:
    root = Path(state.tickets_root)
    root.mkdir(parents=True, exist_ok=True)
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="Fix total_pages.",
                             repo_path=repo)
    spec_session.append(s, "human", "Fix total_pages.")
    _accept(state, s, ticket, setup)
    return s.session_id


# Asks for a change (POST /api/session/<id>/change-task as the page sends it), then accepts the
# planner's revised answer. Returns the change's status and answer.
def _adjust(world, sid: str, text: str, plan: dict | None, setup: dict, ticket: dict = TICKET):
    state = world["state"]
    status, out = state.change_task(sid, text, "req-" + text[:8].replace(" ", "-"), plan=plan)
    if status == 202:
        _accept(state, spec_session.load(state.tickets_root, sid), ticket, setup, "Revised.")
    return status, out


# The parameters the setup page starts from, checked (POST /api/workflow/check with the session).
def _checked(state, sid: str, **change) -> tuple[dict, dict]:
    params = {**state.setup(sid)["parameters"], **change}
    return params, state.workflow_check(parameters=params, version=4, session_id=sid)


# The plan's paid route, as the setup resolves it with the builders on OpenAI's API, and the
# conversation's earlier and current task digests. Returns (params approved at usd, v1 sha, sid).
def _paid_world(world, tmp_path, text: str, usd: float = 5.0, then_usd: float = 5.0):
    state = world["state"]
    for pid in ("builder", "lead-builder", "builder-helper", "documentation"):
        ap.save(pid, PAID, [])
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    sid = _ready(state, ONE, repo=str(repo))
    v1 = spec_session.load(state.tickets_root, sid).ticket_path
    sha1 = ticket_sha256(Path(v1).read_bytes())
    p1 = {**state.setup(sid)["parameters"], "allowance_approved": True, "run_usd": then_usd}
    plan = {"stack": p1["stack"], "builders": 1, "allowance_approved": True, "run_usd": then_usd,
            "paid_routes": [{"route": r, "model": m} for r, m in plan_view.paid_routes(
                {"parameters": p1})]}
    assert plan["paid_routes"], "the builders are on a paid route"
    _adjust(world, sid, text, plan, ONE)
    params = {**state.setup(sid)["parameters"], "allowance_approved": True, "run_usd": usd}
    return params, sha1, sid


# Raised in place of starting a run's process: the start passed every check before it.
class Spawned(Exception):
    pass


# Starts conversation sid's current task with workflow params and the approval given on version
# `approved`. Returns start_run's answer, or "spawned" when it got as far as starting the run.
def _start(world, monkeypatch, sid: str, params: dict, approved: str):
    state = world["state"]

    def spawn(*a, **kw):
        raise Spawned()

    monkeypatch.setattr(state, "_spawn_controlled", spawn)
    path = spec_session.load(state.tickets_root, sid).ticket_path
    try:
        return state.start_run(ticket_path=Path(path).name, workflow={"parameters": params},
                               approved_ticket_sha256=approved)
    except Spawned:
        return "spawned"
    except ValueError as exc:
        # The definition itself was then refused: also past the approval check.
        return "checked: " + str(exc)


ARM_TICKET = {**TICKET, "problem": "Model the desk lamp's arm.", "expected_files": [],
              "new_files": ["cad/model.py"], "constraints": [],
              "definition_of_done": "The arm is modelled as specified.",
              "acceptance_criteria": ["The arm measures 80 x 10 x 10 mm in its local coordinates.",
                                      "The arm has 1 hole of diameter 5 mm."],
              "criteria_evidence": [{"id": "AC1", "verify_by": "measure"},
                                    {"id": "AC2", "verify_by": "measure"}]}
CAD = {"stack": ["cad-design"], "explanation": "Design a CAD part."}
# The Task Planner's answer in a real run: its own steps in place of Design a CAD part.
STEPS = {"stack": [], "explanation": "Steps.", "steps": [
    {"id": "s1", "agent": "cad-builder", "label": "Build the model", "do": "work",
     "assignment": "Model the arm."},
    {"id": "s2", "agent": "cad-reviewer", "label": "Review in 3D", "do": "review", "of": "s1",
     "assignment": "Review the model in 3D."},
    {"id": "s3", "agent": "cad-reviewer", "label": "Architecture reviewer", "do": "review", "of": "s1",
     "assignment": "Review the design."}]}


# An adjustment that asks nothing of the workflow keeps it: "let the CAD check and the builder's
# tests show the measured criteria" answered with the Task Planner's own steps in place of CAD
# design keeps Design a CAD part (said in Haskap's notes); what changed is Haskap's comparison of the
# two plans, never the planner's "everything else unchanged". A request that asks for a step
# changes the workflow, said plainly.
def test_an_adjustment_keeps_the_workflow_it_does_not_ask_to_change(world):
    state = world["state"]
    sid = _ready(state, CAD, ARM_TICKET)
    first = spec_session.load(state.tickets_root, sid)
    assert first.recommendation["composed"]["id"] == "cad-design"
    v1, _ = ticket_doc.parse(Path(first.ticket_path).read_text())
    # D17: a fact Haskap's CAD check measures is its evidence, not an evaluator's measure.
    assert [c.verify_by for c in v1.criteria_checks] == ["cad_check", "cad_check"]
    tests = {**ARM_TICKET, "criteria_evidence": [{"id": "AC1", "verify_by": "tests"},
                                                  {"id": "AC2", "verify_by": "cad_check"}]}
    state.change_task(sid, "Let the CAD check and the builder's tests show the measured "
                      "criteria.", "req-adjust-1")
    s = spec_session.load(state.tickets_root, sid)
    _accept(state, s, tests, STEPS, "AC1 is now shown by tests; everything else unchanged.")
    s = spec_session.load(state.tickets_root, sid)
    rec = s.recommendation
    assert rec["composed"]["id"] == "cad-design", rec["composed"]
    assert any(n.startswith("the workflow Design a CAD part is kept: you did not ask to change it")
               for n in rec["notes"]), rec["notes"]
    assert rec["changes"] == ("Changed from the plan before: how AC1 is shown (cad_check to "
                              "tests). Everything else is unchanged."), rec["changes"]
    assert s.turns[-1].text == "AC1 is now shown by tests."

    state.change_task(sid, "Add an architecture reviewer step.", "req-adjust-2")
    s = spec_session.load(state.tickets_root, sid)
    _accept(state, s, tests, STEPS, "Added a design review.")
    rec = spec_session.load(state.tickets_root, sid).recommendation
    assert rec["composed"]["name"] == spec.PROPOSED_STEPS
    assert rec["changes"] == ("This changes the workflow from Design a CAD part to Steps proposed by "
                              "the Task Planner. Everything else is unchanged."), rec["changes"]
