# tests/planning/test_task_planner.py
# Purpose: Checks that a Task Planner conversation runs on the model recorded when it opened,
#   falls through its saved chain only on limits and refusals, and recommends a setup held to
#   the catalogue.
# Used by: pytest (scripts/run_tests.py collects it); its SETUP and TICKET are also imported by
#   tests/planning/test_planning_requests.py.
# The recorded-model test runs a turn through the production path (`spec.metered_run` and
# `advance`, the SDK, litellm, the egress proxy) to a Kimi stand-in in its documented shape
# (tests/support/kimi_standin.py), on the Kimi Code subscription and on the Kimi Platform API,
# where the turn is priced per token. A conversation recorded on the GLM API, which Haskap does not
# support, stops at its next turn with that reason, and nothing is sent to the Z.ai stand-in. The
# saved-chain tests replace `run_traced_role` with a scripted answer per model.

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from harness.agents import spec as spec_mod
from harness.agents.schemas import SetupOut
from harness.decide import spec_session
from harness.runtime import credentials
from harness.runtime import proxy as proxy_mod
from tests.support import kimi_standin

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/providers-policy.md).
from tests.support.policy_lift import lift_kimi_key  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
TICKET = {"id": "T-1", "problem": "total() adds one to the sum of its arguments.",
          "expected_files": ["app.py"], "definition_of_done": "total([1, 2]) returns 3.",
          "acceptance_criteria": ["total([1, 2]) returns 3"],
          "new_files": [], "new_symbols": [], "external_names": []}
# The proposed plan: out of order, with a workflow listed twice and one that
# does not exist (harness.workflow.blueprints.repair).
SETUP = {"stack": ["implement", "prepare", "test-design", "independent-review", "not-a-workflow",
                   "independent-review"],
         "builders": 3, "delegation": False, "delegation_why": "one small change",
         "verification": ["a regression test for total([1, 2])"], "needs": ["vision", "magic"],
         "rounds": 9, "allowance_usd": 999.0, "continuation": "wait",
         "explanation": "A one-line fix with a regression test."}


# The two ways a planner reaches Kimi: the Kimi Code subscription and the Kimi
# Platform API. Same conversation, same recommendation; only the billing differs.
ROUTES = {
    "kimi-code": {"model": "kimi-code/kimi-for-coding", "sent": "kimi-for-coding",
                  "upstream": "/coding/v1", "key": ("KIMI_CODE_API_KEY", kimi_standin.CODE_KEY),
                  "billing": "subscription"},
    "kimi": {"model": "kimi/kimi-k3", "sent": "kimi-k3", "upstream": "/v1",
             "key": ("KIMI_API_KEY", kimi_standin.PLATFORM_KEY), "billing": "api"},
}


# Provides a running Kimi stand-in as the planner's upstream, once per route in ROUTES (kimi,
# kimi-code): the route is connected and ready, the proxy points at the stand-in and holds the
# route's key; `srv.route` names the route. Shuts the stand-in down after.
@pytest.fixture(params=sorted(ROUTES))
def kimi(request, monkeypatch):
    from tests.support.planner_world import connected

    route = request.param
    r = ROUTES[route]
    connected(monkeypatch, route)
    srv = kimi_standin.start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, route, srv.base + r["upstream"])
    monkeypatch.setitem(credentials._SECRETS, *r["key"])
    srv.route = route
    yield srv
    srv.shutdown()


# Creates and saves a spec session for "total() is off by one" whose planner is the given model
# and route, with an allowance of 0.5 USD.
# Returns: (the session, the tickets folder).
def _session(tmp_path: Path, route: str = "kimi-code",
             model: str = "kimi-code/kimi-for-coding") -> tuple[spec_session.Session, Path]:
    tickets = tmp_path / "tickets"
    s = spec_session.Session(session_id=spec_session.new_session_id(),
                             objective="total() is off by one",
                             planner={"model": model, "route": route, "allowance_usd": 0.5})
    spec_session.append(s, "human", "total() is off by one")
    spec_session.save(s, tickets)
    return s, tickets


# Runs one Task Planner turn for the session through `spec.metered_run` and `advance` as run
# "run-planner".
# Returns: The session after the turn.
def _planner_turn(session, tickets, config):
    # Advances the session by one planner turn under the metered run.
    async def drive(tracer, ledger):
        return await spec_mod.advance(session=session, config=config,
                                      config_path=ROOT / "config/pipeline.yaml",
                                      tickets_root=tickets, tracer=tracer, ledger=ledger)

    return asyncio.run(spec_mod.metered_run(
        session=session, run_id="run-planner", config=config,
        config_path=ROOT / "config/pipeline.yaml", tickets_root=tickets, drive=drive))


# On both Kimi routes the turn is sent with the recorded model and the workflow menu. SETUP is
# stored repaired (order, repeats, unknown entries) and held to its bounds, each change noted once;
# the proxy log bills the call as a subscription or, priced per token, as API use.
def test_a_turn_runs_on_the_recorded_model_and_keeps_a_held_recommendation(kimi, tmp_path, config):
    r = ROUTES[kimi.route]
    (tmp_path / "app.py").write_text("def total(xs):\n    return sum(xs) + 1\n")
    config = config.model_copy(update={"runs_root": tmp_path / "runs"})
    kimi.replies = [{"tool_call": ("finish", {"message": "ready", "ready": True,
                                              "reply": "A one-line fix.", "ticket": TICKET,
                                              "setup": SETUP})}]
    session, tickets = _session(tmp_path, kimi.route, r["model"])
    done = _planner_turn(session, tickets, config)
    assert done.status == "ready"
    sent = [s for s in kimi.seen if s["method"] == "POST"]
    assert sent and sent[0]["body"]["model"] == r["sent"]
    system = json.dumps(sent[0]["body"]["messages"][:2])
    # The workflow menu reached the model: every workflow, by id, with where it runs and its
    # options.
    assert "Task Planner" in system and "- implement [change]:" in json.dumps(sent[0]["body"])
    rec = spec_session.load(tickets, session.session_id).recommendation
    # The stack, repaired: in the order it runs, each component once, the
    # unknown one left out. Never optional roles.
    assert rec["stack"] == ["prepare", "test-design", "implement", "independent-review"]
    assert "specialists" not in rec
    assert rec["builders"] == 2, "held to the implementation's range"
    assert rec["rounds"] == 4 and rec["needs"] == ["vision"]
    assert rec["allowance_usd"] <= config.budget.run_usd
    # What was held back or changed, each said once: the allowance (to the
    # ceiling), the unknown component, the repeat and the order.
    notes = rec["notes"]
    assert len(notes) == 4, notes
    for said in ("ceiling", "not-a-workflow", "twice", "order their work depends on"):
        assert sum(said in n for n in notes) == 1, (said, notes)
    rows = [json.loads(ln) for ln in (tmp_path / "runs/run-planner/proxy.jsonl").read_text().splitlines()]
    # A conversation on an API route is billed per token to the provider's
    # balance: priced at the run's pinned table and held to the allowance.
    assert [row["billing"] for row in rows] == [r["billing"]]
    if r["billing"] == "api":
        assert rows[0]["provider"] == "kimi" and rows[0]["calculated_usd"] > 0


# A conversation recorded on a GLM model (here the GLM API) is refused at its next turn: the
# Task Planner needs a model that can see images, and the sentence says where to choose one; the
# Z.ai stand-in sees no request, nothing is charged and no recommendation is stored.
def test_a_conversation_recorded_on_the_glm_api_stops_with_the_reason_and_sends_nothing(
        glm_api, tmp_path, config):
    config = config.model_copy(update={"runs_root": tmp_path / "runs"})
    glm_api.replies = [{"tool_call": ("finish", {"message": "ready", "ready": True,
                                                 "reply": "A one-line fix.", "ticket": TICKET,
                                                 "setup": SETUP})}]
    session, tickets = _session(tmp_path, "glm", "glm/glm-5.3")
    with pytest.raises(spec_mod.SpecError) as stop:
        _planner_turn(session, tickets, config)
    assert str(stop.value) == spec_mod.NO_VISION
    assert glm_api.posts == [] and glm_api.requests == [], "nothing reached Z.ai"
    proxy_log = tmp_path / "runs/run-planner/proxy.jsonl"
    rows = [json.loads(ln) for ln in proxy_log.read_text().splitlines()] if proxy_log.exists() else []
    assert not any(r.get("calculated_usd") for r in rows), rows
    assert spec_session.load(tickets, session.session_id).recommendation in (None, {})




# An answer naming a template, or stack entries that are not workflows, gets the default stack
# with a note for each entry left out; the workflow menu and SetupOut's schema offer no templates
# or optional roles, and the menu does not list Haskap's own gates.
def test_an_answer_naming_a_template_or_the_retired_components_gets_the_usual_stack(config):
    from harness.workflow import stack

    rec = spec_mod.recommendation_from(
        SetupOut.model_validate({"template": "test-backed-implementation"}), config)
    assert rec["stack"] == stack.DEFAULT and rec["notes"] == [
        "no stack was proposed; the usual one is"]
    rec = spec_mod.recommendation_from(
        SetupOut(stack=["visual-inspection", "implementation", "report"]), config)
    assert rec["stack"] == stack.DEFAULT
    assert [n for n in rec["notes"] if "does not exist and was left out" in n] == [
        f"the workflow {x!r} does not exist and was left out"
        for x in ("visual-inspection", "implementation", "report")], rec["notes"]
    menu = spec_mod.workflows_section()
    assert menu.startswith("WORKFLOWS") and "- implement [change]:" in menu
    # An option's part is said with its workflow, never offered as a workflow; Haskap adds the
    # independent reviews (blueprints.PARTS, OPTIONS).
    assert "Write the tests first (add test-design to setup.stack)" in menu
    assert "Use helpers (put lead-builder in setup.leads for builder)" in menu
    assert not [x for x in ("test-design", "implement-delegated", "prepare-delegated",
                            "browser-screenshots", "independent-review", "visual-review",
                            "user-journey") if f"- {x} [" in menu], menu
    # Haskap's own gates are never offered as something to choose.
    assert "- final-checks" not in menu and "- report" not in menu
    assert "test-backed-implementation" not in menu and "Can add" not in menu
    from harness.agents.schemas import SetupOut as S

    assert not {"specialists", "template"} & set(S.model_json_schema()["properties"])


# A stack the compiler would refuse is repaired with one note per change (a conflicting component
# left out, a needed one added); a report gets nothing that builds; a proposed lead makes its
# stage the delegated blueprint, and a delegated blueprint proposed alone gets its lead.
def test_a_proposal_that_cannot_run_is_repaired_and_every_change_said(config):
    from harness.workflow import stack

    rec = spec_mod.recommendation_from(
        SetupOut(stack=["browser-validation", "implement", "user-journey"]), config)
    assert stack.compile_stack(rec["stack"]).ok
    assert rec["stack"] == ["implement", "browser-validation", "independent-review"]
    assert any("haskap no longer has the simulated user journey workflow" in n.lower()
               for n in rec["notes"]), rec["notes"]
    assert sum("was added" in n for n in rec["notes"]) == 1, rec["notes"]
    # A report: nothing that builds is added to it.
    rec = spec_mod.recommendation_from(SetupOut(stack=["browser-validation"]), config)
    assert rec["stack"] == ["browser-validation"] and stack.compile_stack(rec["stack"]).ok
    # A Lead Builder proposed for the builder makes the implementation the
    # delegated one; a Lead Researcher makes research the delegated one.
    from harness.agents.schemas import LeadOut

    rec = spec_mod.recommendation_from(SetupOut(stack=stack.DEFAULT, leads=[
        LeadOut(role="builder", lead="lead-builder"),
        LeadOut(role="research", lead="lead-researcher")]), config)
    assert rec["stack"] == ["prepare-delegated", "implement-delegated", "independent-review"]
    assert rec["variants"] == {"builder": "lead-builder", "research": "lead-researcher"}
    # And a delegated blueprint proposed without its lead gets it.
    rec = spec_mod.recommendation_from(SetupOut(stack=["implement-delegated",
                                                       "independent-review"]), config)
    assert rec["variants"] == {"builder": "lead-builder"} and rec["delegation"] is True


# A format-3 session file is refused as an unsupported development version's, never read
# with invented empty fields.
def test_a_conversation_of_an_earlier_format_is_refused(tmp_path):
    import pytest

    head = {"v": 3, "session_id": "spec-old000000001", "objective": "x", "status": "awaiting_human",
            "ticket_path": "", "repo_path": "", "refusals": [], "problems": [], "spend_usd": 0.0,
            "run_ids": [], "created": "", "updated": "", "mode": "balanced", "request_id": "",
            "test_command": "", "operation": None, "excluded_references": []}
    with pytest.raises(spec_session.UnsupportedSession):
        spec_session.parse(json.dumps(head) + "\n")


# The conversation's model chain is what it recorded: an entry without its connection (route)
# is not run on, and no connection is inferred from the model's name.
def test_the_planner_chain_takes_only_entries_that_name_their_connection():
    from types import SimpleNamespace

    kimi = {"route": "kimi-code", "model": "kimi-code/k3-256k"}
    chained = SimpleNamespace(planner={"model": kimi["model"], "route": kimi["route"],
                                       "chain": [kimi, {"model": "anthropic/claude-haiku-5-5"}]})
    assert spec_mod.planner_chain(chained) == [kimi]
    assert spec_mod.planner_chain(SimpleNamespace(planner={"model": kimi["model"]})) == []
    assert spec_mod.planner_chain(SimpleNamespace(planner=kimi)) == [kimi]


# ------------------------------------------------------------------ the hierarchy it proposes

# A proposed hierarchy is held to the catalogue: duplicate or invalid leads and helpers are
# dropped and the limits clamped, each change noted once; no model appears in it or in
# SpecOut's schema.
def test_the_proposed_hierarchy_is_held_to_the_catalogue_and_names_no_model(config):
    from harness.agents.schemas import DelegationLimitsOut, LeadOut

    setup = SetupOut(
        stack=["prepare", "implement", "independent-review"], delegation=False,
        leads=[LeadOut(role="builder", lead="lead-builder",
                       children=["builder-helper", "reviewer-helper", "nope"], why="two modules"),
               LeadOut(role="builder", lead="lead-builder"),
               LeadOut(role="coordinator", lead="lead-reviewer"),
               LeadOut(role="reviewer-security", lead="lead-builder")],
        delegation_limits=DelegationLimitsOut(max_depth=9, max_children=0, concurrency=3))
    rec = spec_mod.recommendation_from(setup, config)
    assert rec["hierarchy"]["leads"] == [{"role": "builder", "lead": "lead-builder",
                                          "children": ["builder-helper"], "why": "two modules"}]
    assert rec["variants"] == {"builder": "lead-builder"} and rec["delegation"] is True
    assert rec["hierarchy"]["limits"] == {"max_depth": 3, "max_children": 1, "concurrency": 3}
    # Each thing held back is said once, naming what it was about: the second builder lead,
    # the lead for a role not in the team, the lead that cannot lead the security reviewer,
    # the helpers it cannot have, and the two limits held to their bounds.
    notes = rec["notes"]
    assert len(notes) == 6, notes
    for named in ("'builder'", "'coordinator'", "'reviewer-security'", "max depth", "max children"):
        assert sum(named in n for n in notes) == 1, (named, notes)
    # Structure only: no model is proposed anywhere, nor can the schema carry one.
    assert "model" not in json.dumps(rec).replace("models", "")
    from harness.agents.schemas import SpecOut

    # Yields every property name in a JSON schema, at any depth.
    def names(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "properties" and isinstance(v, dict):
                    yield from v
                yield from names(v)
        elif isinstance(node, list):
            for v in node:
                yield from names(v)

    fields = set(names(SpecOut.model_json_schema()))
    assert "leads" in fields and "delegation_limits" in fields
    assert not fields & {"model", "models", "provider", "route", "connection", "profile"}


# The Task Planner's prompt lists the kinds of lead and helper, tells it never to name a model
# (the one saved for the role in Agent profiles is used), and names `leads` and `delegation_limits`.
def test_the_conversation_is_told_the_kinds_of_lead_and_never_asked_for_a_model():
    section = spec_mod.leads_section()
    assert "lead-builder" in section and "builder-helper" in section
    assert "lead-reviewer" in section and "reviewer-helper" in section
    from harness.agents.prompts import system_prompt
    from harness.models import Role

    text = " ".join(system_prompt(Role.SPEC).split())
    assert "Never name a model" in text and "saved for that role in Agent profiles" in text
    assert "`leads`" in text and "`delegation_limits`" in text


# ------------------------------------------------------------------ the saved chain

# Raised by the scripted planner as a provider's rate limit (status 429) that stayed through the
# client's retries.
class _Limit(Exception):

    status_code = 429


# Raised by the scripted planner as a provider refusal (status 401).
class _Rejected(Exception):
    status_code = 401


# Runs one Task Planner turn through `spec.advance` on the given saved chain (paid backups
# allowed), with `sdk_stages.run_traced_role` answering from `script` (model -> an exception to
# raise, or the answer).
# Returns: (the session after the turn, the models asked in order, the audit events recorded).
# Side effects: replaces `run_traced_role` and sets `image_inspection.AUDIT` for the turn,
#   restoring both afterwards.
def _turn(tmp_path, config, chain, script):
    asked: list[str] = []
    events = []

    # Collects the audit events the turn records.
    class Audit:
        # Appends one audit event.
        def record(self, e):
            events.append(e)

    # Stands in for `run_traced_role`: records the model asked, then answers or raises from the
    # script.
    async def fake(**kw):
        asked.append(kw["spec"].model)
        out = script[kw["spec"].model]
        if isinstance(out, BaseException):
            raise out
        return out, object()

    import harness.agents.sdk_stages as stages
    from harness.decide import image_inspection

    session = spec_session.Session(
        session_id=spec_session.new_session_id(), objective="fix total",
        # The person allowed the conversation's paid backups (its Allow).
        planner={"model": chain[0]["model"], "route": chain[0]["route"], "chain": chain,
                 "allowance_usd": 0.5, "paid_backups_approved_usd": 0.5})
    spec_session.append(session, "human", "fix total")
    tickets = tmp_path / "tickets"
    spec_session.save(session, tickets)
    token = image_inspection.AUDIT.set(Audit())
    old = stages.run_traced_role
    stages.run_traced_role = fake
    try:
        done = asyncio.run(spec_mod.advance(
            session=session, config=config.model_copy(update={"runs_root": tmp_path / "runs"}),
            config_path=ROOT / "config/pipeline.yaml", tickets_root=tickets))
    finally:
        stages.run_traced_role = old
        image_inspection.AUDIT.reset(token)
    return done, asked, events


# Returns: A planner answer that is not ready and asks the person a question.
def _ask(reply="Which file?"):
    from harness.agents.schemas import SpecOut

    return SpecOut(ready=False, reply=reply)


CHAIN = [{"route": "anthropic", "model": "anthropic/claude-opus-5"},
         {"route": "openai", "model": "openai/gpt-5.6-sol"},
         {"route": "kimi", "model": "kimi/kimi-k3"}]


# A primary model that answers is the only one asked, and no chain transition is recorded.
def test_a_turn_stays_on_the_primary_while_it_works(tmp_path, config):
    done, asked, events = _turn(tmp_path, config, CHAIN, {CHAIN[0]["model"]: _ask()})
    assert asked == [CHAIN[0]["model"]] and events == []
    assert done.turns[-1].text == "Which file?"


# A rate limit, then a refusal, move the turn along the saved chain in order, each model tried
# once, with a `chain_transition` event (cause "limit", then "unavailable") for each move.
def test_a_turn_moves_to_the_next_saved_model_when_the_one_in_use_hits_a_limit_or_is_refused(
        tmp_path, config):
    done, asked, events = _turn(tmp_path, config, CHAIN, {
        CHAIN[0]["model"]: _Limit("429"), CHAIN[1]["model"]: _Rejected("401"),
        CHAIN[2]["model"]: _ask("Answered on the last backup.")})
    assert asked == [c["model"] for c in CHAIN], "in the saved order, each tried once"
    assert done.turns[-1].text == "Answered on the last backup."
    moves = [(e.from_model, e.to_model, e.cause["class"]) for e in events
             if e.EVENT == "chain_transition"]
    assert moves == [(CHAIN[0]["model"], CHAIN[1]["model"], "limit"),
                     (CHAIN[1]["model"], CHAIN[2]["model"], "unavailable")]


# A wrong answer, a tool failure, a SpecError or BudgetExceeded from the primary is raised, not
# answered by moving to a backup.
def test_a_task_failure_is_never_a_reason_to_change_model(tmp_path, config):
    for failure in (ValueError("the model answered nonsense"), RuntimeError("tool refused"),
                    spec_mod.SpecError("no structured result")):
        with pytest.raises(type(failure)):
            _turn(tmp_path, config, CHAIN, {CHAIN[0]["model"]: failure})
    from harness.record.budget import BudgetExceeded

    with pytest.raises(BudgetExceeded):
        _turn(tmp_path, config, CHAIN, {CHAIN[0]["model"]: BudgetExceeded("spec", 1.0, 0.5, "usd")})


# When every model in the chain hits a limit or is refused, the turn fails with a SpecError naming
# each model and Agent profiles, and no model outside the chain is tried.
def test_an_exhausted_chain_stops_the_turn_naming_each_model_and_tries_no_other(tmp_path, config):
    with pytest.raises(spec_mod.SpecError) as err:
        _turn(tmp_path, config, CHAIN[:2], {CHAIN[0]["model"]: _Limit("429"),
                                            CHAIN[1]["model"]: _Rejected("401"),
                                            CHAIN[2]["model"]: _ask()})
    said = str(err.value)
    assert CHAIN[0]["model"] in said and CHAIN[1]["model"] in said and "Agent profiles" in said
    assert CHAIN[2]["model"] not in said


# A backup the catalogue records without tool calls cannot be the Task Planner (it reads the
# repository through a tool): it is skipped without a request, and the next entry answers.
def test_a_backup_that_cannot_do_the_planners_work_is_skipped_and_said(tmp_path, config, monkeypatch):
    from tests.support.catalogue import without_caps

    without_caps(monkeypatch, "openai/gpt-6-astra")
    chain = [CHAIN[0], {"route": "openai", "model": "openai/gpt-6-astra"}, CHAIN[2]]
    done, asked, _events = _turn(tmp_path, config, chain, {
        chain[0]["model"]: _Limit("429"), chain[2]["model"]: _ask("On the third.")})
    assert asked == [chain[0]["model"], chain[2]["model"]], "the model without tool calls was not asked"
    assert done.turns[-1].text == "On the third."


# The Task Planner's `search_required` is carried into the stored recommendation, from which the
# setup page sets `parameters.search_required` (Start waits for a search route); absent otherwise.
def test_the_planners_search_required_reaches_the_recommendation_the_run_starts_from(config):
    rec = spec_mod.recommendation_from(SetupOut(stack=["prepare", "implement"],
                                                search_required=True), config)
    assert rec["search_required"] is True
    rec = spec_mod.recommendation_from(SetupOut(stack=["prepare", "implement"]), config)
    assert "search_required" not in rec
