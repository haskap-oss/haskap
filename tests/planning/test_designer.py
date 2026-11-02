# tests/planning/test_designer.py
# Purpose: Checks workflow creation in a conversation with Designer: every proposal passes Haskap's check before it is shown, Approve saves exactly the shown workflow, changes in chat make a new version, and each answer is one counted subscription request.
# Used by: pytest (scripts/run_tests.py collects it).
# harness.workflow.designer: the window judges Designer's pending proposal with
# custom_workflows.validate (check); only a proposal that passes becomes Designer's message
# with its record; approve saves that record. The unit cases build the conversation in this
# process; the end-to-end case runs the real UI server, the sandboxed `harness spec-turn`
# child and the pinned Codex runtime against the ChatGPT plan stand-in
# (tests/support/planner_world.py), whose Responses API answers as a scripted Designer.
# Nothing reaches a real provider and no run starts.

from __future__ import annotations

import json

import pytest

from harness.decide import spec_session
from harness.runtime import agent_profiles as ap
from harness.workflow import custom_workflows as cw
from harness.workflow import designer
from tests.support import team_world as tw

CHATGPT = {"route": "chatgpt", "model": "openai/gpt-5.6-terra"}


# Returns: One step of Designer's answer with every field present, as a strict structured
#   output gives it.
def step(sid: str, agent: str, **more) -> dict:
    return {"type": "agent", "id": sid, "agent": agent, "label": "", "do": "work",
            "assignment": "", "inputs": [], "outputs": [], "needs_images": False, "of": "",
            "revisions": 1, "with_step": "", "when": "", "repeat": None, "workflow": "",
            "purpose": "", "roles": [], **more}


# Returns: Designer's proposal (DesignProposal as data) of the steps given.
def proposal(*steps: dict, name: str = "Build and review") -> dict:
    return {"name": name, "description": "A builder, then a design review.",
            "steps": list(steps), "web_research": "default", "project_context": "default"}


GOOD = proposal(step("s1", "builder", label="Build it", assignment="Make the change."),
                step("s2", "reviewer-architecture", label="Review it", do="review", of="s1",
                     revisions=2))
# An agent that does not exist: Haskap's check refuses it.
BAD = proposal(step("s1", "Data Wizard", label="Build it"))


# Returns: A Designer conversation in this process with the person's message and a pending
#   proposal (the record of answer p), as the sandboxed turn leaves it.
def pending(s: spec_session.Session | None, p: dict, reply: str = "It builds, then reviews."):
    if s is None:
        s = spec_session.Session(session_id="dz-unit", objective="Build and review",
                                 designer={"started": True})
        spec_session.append(s, "human", "A builder, then a reviewer.")
    s.designer = {**s.designer, "pending": {"record": designer.to_record(p), "reply": reply,
                                            "route": CHATGPT["route"],
                                            "model": CHATGPT["model"]}}
    return s


# Returns: designer.check on s with this test's configuration.
def check(s) -> str:
    return designer.check(s, config=tw.config(), config_path=tw.CONFIG)


@pytest.fixture
def offline_designer_world(monkeypatch, tmp_path):
    """A local-only Designer check, with no owner data, runtime or provider calls."""
    from harness import paths
    from harness.runtime import search_settings

    paths.mark_scratch_root(tmp_path)
    monkeypatch.setenv("HASKAP_LAYOUT", "xdg")
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "data"))
    for key, directory in (("XDG_CONFIG_HOME", "config"), ("XDG_STATE_HOME", "state"),
                           ("XDG_DATA_HOME", "data"), ("XDG_CACHE_HOME", "cache")):
        monkeypatch.setenv(key, str(tmp_path / directory))
    monkeypatch.delenv(search_settings.ENV, raising=False)
    search_settings.save({"enabled": False})
    return tw.routes(monkeypatch)


def test_designer_catalogue_exposes_required_review_when_search_is_off(offline_designer_world):
    # The failure in the reported screenshot was independent review being omitted from
    # a whole-workflow proposal. Designer formerly hid that stage's id and roles behind
    # the "Haskap adds" text, so its correction had no usable catalogue entry.
    catalogue = designer.catalogue_text()
    review = next(line for line in catalogue.splitlines()
                  if line.startswith("- independent-review:"))
    assert "reviewer-security" in review and "reviewer-architecture" in review
    assert "MUST explicitly include independent-review" in catalogue
    assert "Designer has no web tools" in catalogue


def test_designer_whole_workflow_still_requires_review_without_search(offline_designer_world):
    build = step("", "", type="workflow", workflow="implement")
    review = step("", "", type="workflow", workflow="independent-review")
    # Disabling search must neither reject a valid design nor skip the genuine
    # independent-review requirement which produced the screenshot's error.
    rejected = pending(None, proposal(build))
    assert check(rejected) == "returned"
    assert any("Needs Review independently" in line
               for line in rejected.designer["last_problems"])
    accepted = pending(None, proposal(build, review))
    assert check(accepted) == "shown"
    shown = designer.view(accepted)["proposals"][0]
    assert shown["approvable"]
    assert [s["workflow"] for s in shown["record"]["stages"]] == [
        "implement", "independent-review"]
    assert shown["record"]["settings"]["approval"] == "required"


@pytest.mark.parametrize("global_off", [True, False])
def test_optional_search_off_is_a_warning_and_not_a_start_failure(offline_designer_world,
                                                                 global_off):
    from harness.research import routes, search_policy
    from harness.runtime import search_settings
    from harness.workflow import agents, v4

    rts = offline_designer_world
    tw.save_team(rts)
    search_settings.save({"enabled": not global_off})
    params = v4.build_parameters(tw.config())
    params.update(search_required=False, search_mode="profile" if global_off else "disable")
    params = search_policy.attach(params)
    # A repository workflow remains usable, without a tool grant or an implication that
    # external evidence was checked. Genuinely search-dependent work still needs consent.
    assert routes.start_refusal(params, rts=rts) == ""
    notes = agents._search_notes(params, rts)
    # The legacy global value is ignored; only Disable for this run produces the notice.
    assert len(notes) == (0 if global_off else 1)
    if not global_off:
        assert notes[0]["kind"] == "web_search_off"
        assert "repository and supplied material" in notes[0]["message"]
        assert "cannot check external sources" in notes[0]["message"]
    permissions = search_policy.for_run({"parameters": params})
    assert permissions is not None
    assert permissions.allows("web_search", agent="research") is global_off
    assert permissions.allows("fetch_url", agent="research") is global_off
    if not global_off:
        assert routes.broker_grants(params, rts=rts) == (set(), set())
    refusal = routes.start_refusal({**params, "search_required": True}, rts=rts)
    assert ("web search" in refusal) is (not global_off)


# ------------------------------------------------------------------ the check

# A proposal that fails Haskap's check never reaches the page: it goes back to Designer as
# Haskap's turn (the problem named, the unseen reply kept), the view lists no proposal and
# the next move is Designer's. One that passes becomes Designer's message with its record,
# approvable; the view never carries the pending proposal or the catalogue. Approval stays
# required whatever the answer.
def test_a_proposal_is_shown_only_after_it_passes_haskaps_check(monkeypatch):
    tw.routes(monkeypatch)
    s = pending(None, BAD)
    assert check(s) == "returned"
    v = designer.view(s)
    assert v["proposals"] == [] and v["returned"] == 1
    assert s.turns[-1].who == "system" and s.turns[-1].text.startswith(designer.FEEDBACK)
    assert "Data Wizard does not exist" in s.turns[-1].text
    assert "It builds, then reviews." in s.turns[-1].text and s.needs_agent
    assert "pending" not in s.designer

    s = pending(s, GOOD, reply="A builder makes the change; a design review checks it.")
    assert check(s) == "shown"
    v = designer.view(s)
    [p] = v["proposals"]
    assert p["approvable"] and p["state"] == "proposed" and p["n"] == 1
    assert s.turns[-1].who == "spec" and p["ts"] == s.turns[-1].ts and s.awaiting_human
    assert p["record"] == cw.normalized(designer.to_record(GOOD))
    assert p["record"]["settings"]["approval"] == "required"
    assert p["sha256"] == designer.digest(p["record"])
    assert "pending" not in json.dumps(v) and "catalogue" not in v
    assert check(s) == "none"


# Approve saves exactly the shown record (its sha256 must match; it is checked again). A
# newer proposal replaces the older one, which can no longer be approved. A conversation
# that changes a saved workflow saves the approved proposal as its next version, same id.
def test_approve_saves_exactly_the_shown_workflow_and_changes_make_a_new_version(monkeypatch):
    tw.routes(monkeypatch)
    cfg = tw.config()
    s = pending(None, GOOD)
    assert check(s) == "shown"
    first = designer.view(s)["proposals"][0]
    assert designer.approve(s, 1, "0" * 64, config=cfg, config_path=tw.CONFIG)[0] == 409
    code, out = designer.approve(s, 1, first["sha256"], config=cfg, config_path=tw.CONFIG)
    assert code == 200, out
    wid = out["workflow"]["id"]
    assert cw.get(wid).body() == first["record"]
    assert designer.view(s)["proposals"][0]["state"] == "approved"
    assert designer.state_of(s) == "saved"

    # Changed in chat: a new proposal; the approved one stays approved, the new one saves as
    # version 2 of the same workflow.
    spec_session.append(s, "human", "Let the review send it back three times.")
    changed = proposal(step("s1", "builder", label="Build it", assignment="Make the change."),
                       step("s2", "reviewer-architecture", label="Review it", do="review",
                            of="s1", revisions=3))
    s = pending(s, changed)
    assert check(s) == "shown"
    second = designer.view(s)["proposals"][1]
    code, out = designer.approve(s, 2, second["sha256"], config=cfg, config_path=tw.CONFIG)
    assert code == 200 and out["workflow"]["id"] == wid and out["workflow"]["version"] == 2
    assert cw.get(wid).stages[1].revisions == 3

    # Change in chat on a saved workflow: the conversation starts from it; an older proposal
    # is replaced by a newer one.
    base = designer.start_record(wid)
    assert base["base"]["id"] == wid and base["base"]["record"] == cw.get(wid).body()
    t = spec_session.Session(session_id="dz-change", objective="Fewer rounds", designer=base)
    spec_session.append(t, "human", "One round is enough.")
    t = pending(t, proposal(step("s1", "builder", label="Build it"),
                            step("s2", "reviewer-architecture", do="review", of="s1")))
    assert check(t) == "shown"
    spec_session.append(t, "human", "Call it Quick review.")
    t = pending(t, proposal(step("s1", "builder", label="Build it"),
                            step("s2", "reviewer-architecture", do="review", of="s1"),
                            name="Quick review"))
    assert check(t) == "shown"
    old, new = designer.view(t)["proposals"]
    assert old["state"] == "superseded" and not old["approvable"] and new["approvable"]
    assert designer.approve(t, 1, old["sha256"], config=cfg, config_path=tw.CONFIG)[0] == 409
    code, out = designer.approve(t, 2, new["sha256"], config=cfg, config_path=tw.CONFIG)
    assert code == 200 and out["workflow"]["id"] == wid and out["workflow"]["version"] == 3
    assert cw.get(wid).name == "Quick review" and cw.listing()["workflows"].keys() == {wid}


# Designer's chain holds only its subscription entries that may run now: an API entry is
# passed over with why (Designer never spends), and with none left there is no model.
def test_designers_chain_is_subscription_only(monkeypatch):
    rts = tw.routes(monkeypatch)
    assert designer.chain_for(routes=rts) == (None, [])
    ap.save(designer.PROFILE, tw.sel(tw.OPENAI_API, tw.GPT), [], rts=rts)
    chosen, tried = designer.chain_for(routes=rts)
    assert chosen is None and tried[0]["reason"] == "Designer never uses a paid API connection"
    assert "never uses a paid API" in designer.no_model_message(tried)
    ap.save(designer.PROFILE, tw.sel(tw.OPENAI_API, tw.GPT), [tw.sel(tw.CHATGPT, tw.GPT)],
            rts=rts)
    chosen, _ = designer.chain_for(routes=rts)
    assert chosen["chain"] == [tw.sel(tw.CHATGPT, tw.GPT)] and chosen["allowance_usd"] == 0.0
    assert chosen["paid_backups"] == [] and chosen["profile"] == "designer"


# A Designer turn counts the conversation's spend as a Task Planner turn does: everything its
# ledger counted, and apart from it the part held for a request answered with no usage report,
# kept on disk.
def test_a_designer_turn_keeps_what_is_held_for_unreported_usage(monkeypatch, tmp_path):
    import asyncio

    from harness.agents import sdk_stages
    from harness.models import Role
    from harness.record import prices
    from harness.record.budget import Ledger

    tw.routes(monkeypatch)
    terra = CHATGPT["model"]
    s = spec_session.Session(session_id="dz-spend", objective="Build and review",
                             designer={"started": True},
                             planner={**CHATGPT, "chain": [CHATGPT], "allowance_usd": 0.0})
    spec_session.append(s, "human", "A builder, then a reviewer.")
    held: list[float] = []

    # Designer's call: one request answered with its usage, one answered with none.
    async def ask(entry, index, *, ledger, **_):
        hold = ledger.admit(call_id="dz-1", stage="spec", role="synthesizer", model=terra)
        rate_in, rate_out = ledger.prices.price(terra).bound_rates(8_000)
        for rid in ("r1", "r2"):
            _limit, reserved, refusal, _ = ledger.reserve_request(
                call_id="dz-1", request_id=rid, input_usd=8_000 * rate_in, output_rate=rate_out,
                requested=prices.DEFAULT_OUTPUT_LIMIT, minimum=prices.MIN_OUTPUT)
            assert not refusal
        held.append(reserved)
        ledger.request_done("dz-1", "r1", 0.10)
        ledger.request_done("dz-1", "r2", None)
        sdk_stages._settle(ledger, None, hold, None, stage="spec", role=Role.SYNTHESIZER,
                           builder_id=None, model=terra, outcome="ok", unwinding=True)
        return designer.DesignerOut(reply="Which review do you want?")

    monkeypatch.setattr(designer, "_ask", ask)
    led = Ledger(run_usd_ceiling=36.0, envelope_usd=40.0, prices=prices.snapshot_for([terra]))
    asyncio.run(designer.advance(session=s, config=tw.config(), config_path=tw.CONFIG,
                                 tickets_root=tmp_path, ledger=led))
    again = spec_session.load(tmp_path, s.session_id)
    assert again.turns[-1].text == "Which review do you want?" and held[0] > 0
    assert again.spend_usd == pytest.approx(0.10 + held[0], abs=1e-6)
    assert again.spend_unreported_usd == pytest.approx(held[0], abs=1e-6)


# ------------------------------------------------------------------ end to end

# Marks a test slow and toolchain, skipped without a sandbox, Landlock ABI 6 or the pinned
# Codex runtime.
# Returns: The marked test.
def _live(test):
    from harness.runtime import confine, sandbox
    from tests.support.plan_standin import needs_codex

    can, why = sandbox.available()
    for mark in (pytest.mark.slow, pytest.mark.toolchain, needs_codex(),
                 pytest.mark.skipif(not can, reason=f"no sandbox here: {why}"),
                 pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")):
        test = mark(test)
    return test


# Provides `plan_ui_for(route)`, the real UI on that plan's stand-ins; stopped after.
@pytest.fixture
def plan_ui_for(tmp_path, monkeypatch):
    from tests.support.planner_world import plan_ui_factory

    yield from plan_ui_factory(tmp_path, monkeypatch)


# Returns: A stand-in Designer for the Responses API: each answer in turn, in the request's own
#   schema (a 400 for any other schema), recording each request it answered in seen.
def scripted(answers: list[dict], seen: list[dict]):
    from tests.support.plan_standin import fill
    from tests.support.standin_responses import text

    # The next scripted answer.
    def answer(body, n):
        schema = ((body.get("text") or {}).get("format") or {}).get("schema") or {}
        if "proposal" not in (schema.get("properties") or {}):
            return {"status": 400, "error": {"code": "unscripted", "message": "not Designer"}}
        seen.append(body)
        return text(json.dumps(fill(answers[len(seen) - 1], schema)))

    return answer


# The whole path on the ChatGPT plan: Create workflow's first message opens a conversation
# with Designer (no repository needed); a question comes back as Designer's message; the
# next message gets an invalid proposal, which the window's check sends back to Designer in
# the same turn, then a valid one, the only proposal shown. Each answer is one request of
# the conversation's own ledger, on the plan (nothing reaches an API). Approve saves the
# shown record; a change in chat makes version 2 of the same workflow. The workflow editor's
# and the description form's routes are gone.
@_live
def test_designer_conversation_end_to_end_on_a_plan(plan_ui_for):
    from harness.subscription import planning_requests
    from tests.support.planner_world import api, settle

    ui, plan = plan_ui_for("chatgpt")
    ap.save(designer.PROFILE, CHATGPT, [])
    seen: list[dict] = []
    plan.api.script = scripted([
        {"reply": "What should review the change, and how often may it go back?",
         "proposal": None},
        {"reply": "Builds then reviews.", "proposal": BAD},
        {"reply": "A builder makes the change and a design review checks it.",
         "proposal": GOOD},
        {"reply": "Now the review may send it back three times.",
         "proposal": proposal(step("s1", "builder", label="Build it"),
                              step("s2", "reviewer-architecture", label="Review it",
                                   do="review", of="s1", revisions=3))}], seen)
    ui["state"].target_override = None
    status, out = api(ui, "POST", "/api/session", {
        "objective": "A workflow that builds a change and has it reviewed.",
        "request_id": "req-dz-1", "designer": {"workflow": ""}})
    assert status == 202, out
    sid = out["session_id"]
    view = settle(ui, sid)
    assert view["turn"]["state"] == "completed", view["turn"]
    assert view["designer"]["proposals"] == [] and view["turns"][-1]["who"] == "spec"
    assert len(seen) == 1

    status, _ = api(ui, "POST", f"/api/session/{sid}/turn",
                    {"text": "The architecture reviewer, at most twice.", "request_id": "req-dz-2"})
    assert status == 202
    view = settle(ui, sid)
    assert view["turn"]["state"] == "completed", view["turn"]
    [shown] = view["designer"]["proposals"]
    assert shown["record"]["stages"][0]["agent"] == "builder" and shown["approvable"]
    whos = [t["who"] for t in view["turns"]]
    assert whos == ["human", "spec", "human", "system", "spec"], whos
    assert "Data Wizard does not exist" in view["turns"][3]["text"]
    assert "Builds then reviews." not in [t["text"] for t in view["turns"] if t["who"] == "spec"]
    # The returned proposal was sent back with Haskap's words; three answers, three requests,
    # all on the plan.
    assert len(seen) == 3 and "HASKAP CHECK: " + designer.FEEDBACK in json.dumps(seen[2])
    used = planning_requests.usage(ui["state"].tickets_root, sid)
    assert used["used"] == 3 and used["open"] == 0, used
    # No other model request: the plan's Responses API saw exactly Designer's three answers
    # (nothing here has an API key).
    assert len([r for r in plan.api.requests if r["path"].endswith("/responses")]) == 3
    assert not ui["state"].started

    status, got = api(ui, "POST", f"/api/session/{sid}/designer",
                      {"action": "approve", "proposal": 1, "sha256": shown["sha256"]})
    assert status == 200 and got["ok"], got
    wid = got["workflow"]["id"]
    assert cw.get(wid).body() == shown["record"]

    status, _ = api(ui, "POST", f"/api/session/{sid}/turn",
                    {"text": "Let it send the work back three times.", "request_id": "req-dz-3"})
    view = settle(ui, sid)
    second = view["designer"]["proposals"][1]
    status, got = api(ui, "POST", f"/api/session/{sid}/designer",
                      {"action": "approve", "proposal": 2, "sha256": second["sha256"]})
    assert status == 200 and got["workflow"] == {"id": wid, "name": "Build and review",
                                                 "version": 2, "enabled": True}
    assert cw.get(wid).stages[1].revisions == 3 and len(seen) == 4
    assert len([r for r in plan.api.requests if r["path"].endswith("/responses")]) == 4

    for method, path in (("POST", "/api/custom/workflows"), ("PUT", f"/api/custom/workflows/{wid}"),
                         ("POST", "/api/custom/workflows/validate"),
                         ("POST", "/api/custom/workflows/draft")):
        assert api(ui, method, path, {"record": shown["record"]})[0] == 404, (method, path)


# Without a subscription model for Designer, Create workflow's first message opens nothing:
# the answer says why each entry was passed over and where to choose one. Nothing is sent.
@_live
def test_no_model_for_designer_opens_nothing(plan_ui_for):
    from harness.workflow import agents
    from tests.support.planner_world import api

    ui, plan = plan_ui_for("chatgpt")
    # An API model chosen earlier (kept, as a person's choice is): Designer passes it over.
    ap.save(designer.PROFILE, {"route": "openai", "model": "openai/gpt-5.6-terra"}, [],
            rts=agents.static_routes())
    status, out = api(ui, "POST", "/api/session", {
        "objective": "A workflow.", "request_id": "req-dz-none", "designer": {}})
    assert status == 409 and out["kind"] == "no_model", out
    assert "never uses a paid API" in out["error"] and out["anchor"] == "#agent-profiles/designer"
    assert spec_session.listing(ui["state"].tickets_root) == []
    assert not [r for r in plan.api.requests if r["path"].endswith("/responses")]
