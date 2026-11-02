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
from tests.support import signin
from tests.support import team_world as tw
from tests.support.browser import CHROME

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


# "Use two independent builders": the plan the person has goes with the change (only its known
# fields: no model, key or unknown field is kept or told), as a CURRENT PLAN block before the
# accepted task (its constraint included); the revised proposal has two builders and the setup
# resolves to them.
def test_adjust_plan_sends_the_current_plan_and_the_revision_is_what_the_setup_uses(world):
    state = world["state"]
    sid = _ready(state, ONE)
    plan = {"stack": ["implement", "independent-review"], "builders": 1, "search_mode": "profile",
            "request_limit": 70, "request_limit_approved": False, "allowance_approved": False,
            "run_usd": None, "paid_routes": [], "edited_agents": ["builder-a"],
            "model": "openai/gpt-6.1-sol", "api_key": "sk-not-a-real-key"}
    status, out = _adjust(world, sid, "Use two independent builders.", plan,
                          {**ONE, "builders": 2})
    assert status == 202 and world["turns"] == [sid], out
    s = spec_session.load(state.tickets_root, sid)
    assert set(s.plan_state) == {"stack", "builders", "search_mode", "request_limit",
                                 "request_limit_approved", "run_usd", "allowance_approved",
                                 "paid_routes", "edited_agents", "asked_spending"}, s.plan_state
    assert s.ticket_versions[-1]["plan_state"] == s.plan_state
    change = next(t.text for t in s.turns if t.who == "system"
                  and t.text.startswith(spec_session.CHANGE_REQUESTED))
    assert ("CURRENT PLAN (as the person has it now): workflows: implement, independent-review; "
            "builders: 1; web search: as each agent's profile says; request limit: 70 (set by "
            "the person).") in change
    assert change.index("CURRENT PLAN") < change.index(CONSTRAINT), "then the accepted task"
    assert "sk-not-a-real-key" not in change and "gpt-6.1" not in change
    # The revision: two builders, the constraint kept in the task, the setup on the new version.
    assert s.recommendation["builders"] == 2
    revised, _ = ticket_doc.parse(Path(s.ticket_path).read_text())
    assert CONSTRAINT in revised.constraints
    assert state.setup(sid)["parameters"]["builders"] == 2


# "Keep it under 40 requests": the run's request limit is the ceiling asked for; a ceiling above
# what the plan allows changes nothing (Haskap never raises a limit from the planner's answer).
def test_a_request_ceiling_the_person_asks_for_only_lowers_the_limit(world):
    state = world["state"]
    plain = _checked(state, _ready(state, ONE))[1]["request_limit"]
    assert plain["limit"] > 40, plain
    low = _ready(state, ONE)
    _adjust(world, low, "Keep it under 40 requests.", None, {**ONE, "request_limit": 40})
    assert spec_session.load(state.tickets_root, low).recommendation["request_limit"] == 40
    _, checked = _checked(state, low)
    assert checked["request_limit"]["limit"] == 40 and checked["request_limit"]["asked"] == 40
    assert checked["plan"]["requests"]["limit"] == 40
    high = _ready(state, {**ONE, "request_limit": 4000})
    _, checked = _checked(state, high)
    assert checked["request_limit"]["limit"] == plain["limit"], (checked["request_limit"], plain)
    # The ceiling never raises the default either way.
    assert plan_view.requests_for(plain, 10000)["limit"] == plain["limit"]


# A request limit the Task Planner put in its own recommendation, which the person never asked
# for, is not "as you asked" and never lowers Haskap's estimate; one the person's words set is.
def test_the_planners_own_request_limit_is_not_the_persons(world):
    state = world["state"]
    plain = _checked(state, _ready(state, ONE))[1]["request_limit"]
    own = _ready(state, {**ONE, "request_limit": 40})
    assert "request_limit" not in spec_session.load(state.tickets_root, own).recommendation
    _, checked = _checked(state, own)
    assert checked["request_limit"]["limit"] == plain["limit"] and \
        "asked" not in checked["request_limit"], checked["request_limit"]
    # Read from a conversation saved with the planner's number: still Haskap's estimate.
    s = spec_session.load(state.tickets_root, own)
    s.recommendation["request_limit"] = 40
    spec_session.save(s, state.tickets_root)
    _, checked = _checked(state, own)
    assert checked["request_limit"]["limit"] == plain["limit"] and \
        "asked" not in checked["request_limit"]
    # The person's own words set it.
    spec_session.append(s, "human", "Use at most 35 model requests, please.")
    s.recommendation["request_limit"] = 35
    spec_session.save(s, state.tickets_root)
    _, checked = _checked(state, own)
    assert checked["request_limit"]["limit"] == 35 and checked["request_limit"]["asked"] == 35
    assert spec_session.person_set_requests(s, 35) and not spec_session.person_set_requests(s, 3)


# "No web research": a research plan that searched becomes one that does not: the revised
# recommendation does not require or allow search, and the plan's search line is gone.
def test_no_web_research_turns_the_plan_s_search_off(world):
    state = world["state"]
    research = {"stack": ["evidence-research"], "builders": 1, "search_required": True,
                "search": {"use": True, "why": "Current information.", "members": []}}
    sid = _ready(state, research)
    _, before = _checked(state, sid)
    assert before["plan"]["search"].startswith("Web search:"), before["plan"]
    _adjust(world, sid, "No web research.", {"stack": ["evidence-research"], "builders": 0},
            {**ONE, "search_required": False, "search": {"use": False, "why": "", "members": []}})
    rec = spec_session.load(state.tickets_root, sid).recommendation
    assert "search_required" not in rec and rec["search"]["use"] is False
    params, after = _checked(state, sid)
    assert after["plan"]["search"] == "" and not params.get("search_required"), after["plan"]


# "Use my custom research workflow": the planner names the person's saved workflow by its id; the
# recommendation holds it as saved (its stages in its order, the other workflows proposed beside it
# left out and said), the setup builds it with custom_workflows.to_parameters, and the plan's
# steps are its own.
def test_the_person_s_own_workflow_named_by_the_planner_runs_as_saved(world):
    from harness.workflow import custom_workflows

    state = world["state"]
    rec = custom_workflows.create(
        {"name": "Careful fix", "description": "Research first, two builders, review.",
         "stages": [{"workflow": "prepare", "purpose": "", "agents": {}},
                    {"workflow": "implement", "purpose": "", "agents": {}, "builders": 2},
                    {"workflow": "independent-review", "purpose": "", "agents": {}}],
         "settings": {"web_research": "default", "project_context": "default",
                      "approval": "required"}},
        config=state.config, config_path=state.config_path)
    assert rec.id in spec.workflows_section()
    sid = _ready(state, {**ONE, "stack": [rec.id, "test-design"]})
    got = spec_session.load(state.tickets_root, sid).recommendation
    assert got["custom_workflow"]["id"] == rec.id and got["stack"] == [
        "prepare", "implement", "independent-review"], got
    assert any("left out" in n for n in got["notes"]), got["notes"]
    setup = state.setup(sid)
    assert setup["ok"] and setup["custom_workflow"]["name"] == "Careful fix", setup.get("error")
    params = setup["parameters"]
    assert params["custom_workflow"]["id"] == rec.id and params["builders"] == 2
    steps = plan_view.steps({"parameters": params})["steps"]
    assert steps[0]["text"].startswith("Research") and any("Each builder" in x["text"] for x in steps)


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


# The approval given on version 1 carries over to the revised plan: the same paid route and the
# same amount after "Use two independent builders" (start goes past the approval check and the
# carry-over is recorded on the conversation); a higher amount, a new paid route or a change that
# asked about spending is refused as approval_stale, and nothing is recorded.
def test_a_spending_approval_carries_over_only_when_nothing_new_is_paid(world, tmp_path, monkeypatch):
    state = world["state"]
    params, sha1, sid = _paid_world(world, tmp_path, "Use two independent builders.")
    carry = plan_view.carry_over(spec_session.load(state.tickets_root, sid), {"parameters": params})
    assert carry["spending"] is True and carry["from_sha256"] == sha1, carry
    got = _start(world, monkeypatch, sid, params, sha1)
    assert got == "spawned" or str(got).startswith("checked: "), got
    s = spec_session.load(state.tickets_root, sid)
    assert s.approval_carried["from_sha256"] == sha1 and s.approval_carried["run_usd"] == 5.0
    assert s.approval_carried["to_sha256"] == ticket_sha256(Path(s.ticket_path).read_bytes())

    # More than was approved.
    params, sha1, sid = _paid_world(world, tmp_path / "b", "Use two independent builders.", usd=6.0)
    assert _start(world, monkeypatch, sid, params, sha1)["kind"] == "approval_stale"
    assert not spec_session.load(state.tickets_root, sid).approval_carried
    # A paid route the approval did not cover.
    params, sha1, sid = _paid_world(world, tmp_path / "c", "Use two independent builders.")
    params["agents"]["builder-a"]["chain"] = [PAID, OTHER_PAID]
    carry = plan_view.carry_over(spec_session.load(state.tickets_root, sid), {"parameters": params})
    assert carry["spending"] is False and "another paid route" in carry["why"], carry
    assert _start(world, monkeypatch, sid, params, sha1)["kind"] == "approval_stale"
    # A change that asked about spending is asked again.
    params, sha1, sid = _paid_world(world, tmp_path / "d", "Spend less on the paid API.")
    assert _start(world, monkeypatch, sid, params, sha1)["kind"] == "approval_stale"


# The page's kept state (setupCache) of version 1 does not override the revised plan: after the
# setup page was opened on version 1 (its stack and builder count kept in this browser), the
# revised version's card and Plan details show the revision's stack and two builders, and a
# setting the person made on version 1 that does not shape the plan is kept.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_a_revised_plan_is_not_overridden_by_the_page_kept_for_the_earlier_version(world, tmp_path):
    from tests.support.browser import Page

    state = world["state"]
    sid = _ready(state, ONE)
    ready = ("await until(() => document.getElementById('on-exhaustion') && document.querySelector('ul.agent-tree')"
             " && !document.querySelector('ul.agent-tree[aria-busy=true]'), 60000);"
             " await new Promise(r => setTimeout(r, 800)); return 1")
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, world, f"/#setup/{sid}")
        page.js(ready, timeout=90)
        page.js("const s = document.getElementById('on-exhaustion'); s.value = 'save_and_resume';"
                " s.dispatchEvent(new Event('change', {bubbles: true}));"
                " await until(() => !document.querySelector('ul.agent-tree[aria-busy=true]')"
                f" && (JSON.parse(localStorage.getItem('haskap_setup:{sid}') || '{{}}').params || {{}})"
                ".on_chain_exhausted === 'save_and_resume', 30000); return 1", timeout=60)
        kept = page.js(f"return JSON.parse(localStorage.getItem('haskap_setup:{sid}'))")
        assert kept["choice"]["stack"] == ["implement", "independent-review"] and kept["sha"], kept
        # Adjust plan, answered: version 2 has research first and two builders.
        _adjust(world, sid, "Research first, with two independent builders.", None,
                {**ONE, "stack": ["prepare", "implement", "independent-review"], "builders": 2})
        page.goto(world["base"] + f"/#session/{sid}")
        page.js("await until(() => document.querySelector('#plan-card [data-part=plan-workflow]')"
                " && document.querySelector('#plan-card [data-part=plan-steps] ol'), 90000); return 1",
                timeout=120)
        card = page.js("return document.querySelector('#plan-card [data-part=plan-workflow]').innerText")
        page.goto(world["base"] + f"/#setup/{sid}")
        page.js(ready, timeout=90)
        details = page.js("""return {rows: [...document.querySelectorAll('#stack-editor .stack-row')].map(r => r.dataset.component),
            builders: document.querySelectorAll('li.agent-node[data-agent^=builder-]:not([data-agent*="--"])').length,
            exhaustion: document.getElementById('on-exhaustion').value}""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "Plan a change" in card and "2 builders" in card, card
    # The Workflow box's rows: the workflows (Haskap's independent reviews have none).
    assert details["rows"] == ["prepare", "implement-compete", "independent-review"], details
    assert details["builders"] == 2 and details["exhaustion"] == "save_and_resume", details


# What the task asks of models (the planner's requirements) is kept in the definition the run
# saves (parameters.requirements), so local evidence can class its results; a malformed one is
# refused by the check.
def test_the_task_requirements_go_with_the_run_s_definition(world):
    state = world["state"]
    req = {"work": ["coding", "reasoning"], "difficulty": "hard", "long_context": False,
           "vision": False}
    sid = _ready(state, {**ONE, "requirements": req})
    params, checked = _checked(state, sid)
    assert params["requirements"] == req
    assert checked["definition"]["parameters"]["requirements"] == req, checked.get("problems")
    _, bad = _checked(state, sid, requirements={"difficulty": "impossible"})
    assert any(p["path"].endswith("requirements") for p in bad["problems"]), bad["problems"]


# "Use in a new task": the person chose their own workflow before planning. The planner is told so
# (a WORKFLOW CHOSEN turn); the plan keeps it as saved even when the planner proposes built-in
# workflows, and through an adjustment that does not ask about the workflow (the change carries
# it in CURRENT PLAN); only a change that asks for another workflow replaces it.
def test_a_workflow_chosen_for_the_task_stays_until_the_person_asks_for_another(world):
    from harness.workflow import custom_workflows

    state = world["state"]
    rec = custom_workflows.create(
        {"name": "Careful fix", "description": "Research first, two builders, review.",
         "stages": [{"workflow": "prepare", "purpose": "", "agents": {}},
                    {"workflow": "implement", "purpose": "", "agents": {}, "builders": 2},
                    {"workflow": "independent-review", "purpose": "", "agents": {}}],
         "settings": {"web_research": "default", "project_context": "default",
                      "approval": "required"}},
        config=state.config, config_path=state.config_path)
    root = Path(state.tickets_root)
    root.mkdir(parents=True, exist_ok=True)
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="Fix it.")
    spec_session.choose_workflow(s, rec.id, rec.name)
    spec_session.append(s, "human", "Fix it.")
    _accept(state, s, TICKET, ONE)
    sid = s.session_id
    s = spec_session.load(root, sid)
    told = [t.text for t in s.turns if t.who == "system"]
    assert told and told[0].startswith(spec_session.WORKFLOW_CHOSEN) and rec.id in told[0]
    assert s.recommendation["custom_workflow"]["id"] == rec.id, s.recommendation
    assert any("you chose" in n for n in s.recommendation["notes"])
    plan = {"stack": ["prepare", "implement", "independent-review"], "builders": 2,
            "custom_workflow": rec.id}
    _adjust(world, sid, "Keep it under 40 requests.", plan, {**ONE, "request_limit": 40})
    s = spec_session.load(root, sid)
    assert s.recommendation["custom_workflow"]["id"] == rec.id and s.preferred_workflow == rec.id
    change = [t.text for t in s.turns if t.text.startswith(spec_session.CHANGE_REQUESTED)][-1]
    assert f"workflow: {rec.id} (the person's own)" in change
    _adjust(world, sid, "Use the built-in workflows instead.", plan, ONE)
    s = spec_session.load(root, sid)
    assert "custom_workflow" not in s.recommendation and s.recommendation["stack"] == [
        "implement", "independent-review"] and s.preferred_workflow == ""
    assert state.setup(sid)["custom_workflow"] is None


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
