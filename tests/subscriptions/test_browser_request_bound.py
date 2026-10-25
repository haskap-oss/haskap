# tests/subscriptions/test_browser_request_bound.py
# Purpose: Checks the browser roles' own request bound per call, on the plan path, the
#   API path, resumes and the run page.
# Used by: pytest (scripts/run_tests.py collects it).
# Each browser action is one model request, so browser acceptance and visual inspection
# have their own bound (120 by default, a profile's
# limits.requests_per_call when set, never above 400) while other roles keep the general
# bound (40). Requests a person adds to a resumed run go on top of each role's own
# bound; the bound a call ran under is recorded on its plan_call and shown in the
# graph's agent details. Stand-ins only: the GLM Coding Plan through the pinned Claude
# Code against the stand-in Z.ai endpoint for the plan path; fakes for the rest.

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.models import Role
from harness.subscription import plan_role, request_bounds

ROOT = Path(__file__).resolve().parents[2]


# Autouse fixture: removes HASKAP_PLAN_MAX_REQUESTS and sets no added requests before
# and after each test.
@pytest.fixture(autouse=True)
def _nothing_added(monkeypatch):
    monkeypatch.delenv("HASKAP_PLAN_MAX_REQUESTS", raising=False)
    request_bounds.set_added(0)
    yield
    request_bounds.set_added(0)


# Returns the shipped pipeline config.
def _config():
    from harness.config import load_config

    return load_config(ROOT / "config/pipeline.yaml")


# Checks that each browser role gets 120 while other roles, and a call naming no role,
# keep 40.
@pytest.mark.parametrize("role", [Role.BROWSER_ACCEPTANCE, Role.VISUAL_INSPECTOR])
def test_a_browser_role_has_its_own_bound_and_other_roles_keep_theirs(role):
    cfg = _config()
    assert cfg.max_iterations_per_agent == 40
    assert request_bounds.for_role(cfg, role) == request_bounds.BROWSER_REQUESTS_DEFAULT == 120
    assert plan_role.request_bound(cfg, role)[:2] == (120, 1)
    for other in (Role.BUILDER, Role.TEST_ENGINEER, Role.SECURITY_REVIEWER, Role.SYNTHESIZER):
        assert request_bounds.for_role(cfg, other) == 40
        assert plan_role.request_bound(cfg, other)[:2] == (40, 1)
    assert plan_role.request_bound(cfg)[:2] == (40, 1), "a call that names no role: unchanged"


# Checks that a profile's bound is used, is capped, and that a Limits value above 400 is
# refused.
def test_a_profile_sets_its_own_and_it_stays_bounded(monkeypatch):
    cfg = _config()
    monkeypatch.setattr(request_bounds, "_profile_bound", lambda role: 200)
    assert request_bounds.for_role(cfg, Role.BROWSER_ACCEPTANCE) == 200
    monkeypatch.setattr(request_bounds, "_profile_bound", lambda role: 10_000)
    assert request_bounds.for_role(cfg, Role.BROWSER_ACCEPTANCE) == request_bounds.BROWSER_REQUESTS_CAP
    from harness.catalog import Limits

    with pytest.raises(ValueError):
        Limits(stage="acceptance", requests_per_call=401)


# Checks that requests added to a resume raise each role's own bound by the same amount,
# and that HASKAP_PLAN_MAX_REQUESTS stays exact for every role.
def test_more_requests_go_on_top_of_each_roles_own_bound(monkeypatch):
    from harness import cli

    cfg = _config()
    args = SimpleNamespace(request_bound={"was": 40, "extra": 20, "bound": 60, "by": "the run page"})
    raised = cli._with_request_bound(args, cfg)
    assert raised.max_iterations_per_agent == 60
    assert request_bounds.for_role(raised, Role.BUILDER) == 60
    assert request_bounds.for_role(raised, Role.BROWSER_ACCEPTANCE) == 140
    assert plan_role.request_bound(raised, Role.BROWSER_ACCEPTANCE)[0] == 140
    # The test knob stays exact for every role.
    monkeypatch.setenv("HASKAP_PLAN_MAX_REQUESTS", "7")
    assert plan_role.request_bound(raised, Role.BROWSER_ACCEPTANCE)[0] == 7


# Checks that the API path's step count is the role's own bound.
def test_the_api_path_steps_are_the_roles_own_bound():
    from harness.agents import roles

    cfg = _config()
    assert roles._steps_for(cfg, Role.BROWSER_ACCEPTANCE) == 120
    assert roles._steps_for(cfg, Role.BUILDER) == 40


# Checks that the plan_call record carries the bound the call ran under.
def test_the_plan_call_records_the_bound_it_ran_under(monkeypatch, tmp_path):
    from harness.agents import sdk_stages
    from harness.agents.schemas import BrowserAcceptanceOut

    recorded: list = []
    conv = SimpleNamespace(id=SimpleNamespace(hex="c0ffee"), usage={"requests": 37}, bound=120,
                           thread_id="t-1", tool_calls=[], resumed=False, handoff=False,
                           turn_evidence=[])

    # Stand-in for plan_role.run_role_on_plan: returns an empty answer and the fixed
    # conversation.
    async def fake(**kw):
        return BrowserAcceptanceOut(checks=[]), conv

    monkeypatch.setattr(plan_role, "run_role_on_plan", fake)
    asyncio.run(sdk_stages._run_plan_traced(
        stage="acceptance", tracer=None, ticket_id="T-1", candidate_id="candidate-a",
        builder_id=None, round=1, span_ids=[], run_id="run-x", replayed_sink=None,
        audit=SimpleNamespace(record=recorded.append), tool_sink=None,
        billing=SimpleNamespace(),
        plan_provider="claude-code", role=Role.BROWSER_ACCEPTANCE,
        spec=SimpleNamespace(model="anthropic/claude-sonnet-5"), config=_config(), message="x"))
    [call] = [e for e in recorded if e.EVENT == "plan_call"]
    assert call.request_bound == 120 and call.requests == 37


# Checks that the graph's agent nodes get their bound and browser flag, and a run's
# graph takes the bound its calls recorded.
def test_the_graph_says_each_agents_bound():
    graph = {"nodes": [{"id": "agent:ba", "kind": "agent", "role": "browser_acceptance"},
                       {"id": "agent:b", "kind": "agent", "role": "builder"},
                       {"id": "check", "kind": "check", "role": ""}]}
    request_bounds.annotate(graph, _config())
    by = {n["id"]: n for n in graph["nodes"]}
    assert (by["agent:ba"]["requests_per_call"], by["agent:ba"]["requests_per_call_browser"]) == (120, True)
    assert (by["agent:b"]["requests_per_call"], by["agent:b"]["requests_per_call_browser"]) == (40, False)
    assert "requests_per_call" not in by["check"]
    # A run's graph: as its calls recorded it.
    request_bounds.annotate(graph, recorded={"browser_acceptance": 160})
    assert by["agent:ba"]["requests_per_call"] == 160


# ------------------------------------------------------------------ the plan path, for real

from tests.support import glm_coding_fixture as fixture
from tests.support.claude_standin import answer_schema, minimal

glm = fixture.glm


# Checks with the pinned Claude Code on the GLM Coding Plan that browser acceptance runs
# under 120 (--max-turns) and a builder under 40.
@pytest.mark.toolchain
@fixture.needs_claude()
def test_a_browser_plan_call_gets_its_own_bound_on_the_runtime(glm, monkeypatch, tmp_path):
    from harness.agents.roles import (
        CONTINUED_NOTE,  # noqa: F401 - the browser settings' shape
    )
    from harness.agents.schemas import BrowserAcceptanceOut

    monkeypatch.setattr(plan_role, "_gates", {})
    monkeypatch.setattr(plan_role, "_throttled", {})
    glm.world.reply = lambda body, n: {"structured": minimal(answer_schema(body))}
    browser = {"app_dir": str(tmp_path / "app"), "artifacts": str(tmp_path / "art"), "app": None,
               "seconds": 60, "viewport": [1280, 800]}
    _out, conv = glm.role(role=Role.BROWSER_ACCEPTANCE, response_schema=BrowserAcceptanceOut,
                          browser=browser, store=glm.tmp / "s1")
    assert conv.bound == 120
    _out, conv2 = glm.role(role=Role.BUILDER, store=glm.tmp / "s2")
    assert conv2.bound == 40


# Checks that on API keys a browser role's conversation is given 120 steps and a
# builder's 40.
def test_an_api_browser_call_runs_under_its_own_step_bound(monkeypatch, tmp_path):
    from harness.agents import roles
    from harness.agents.schemas import BrowserAcceptanceOut, BuilderOut
    from harness.config import ModelSpec

    seen: dict = {}

    # Raised by the stand-in Conversation to end the call once its arguments are seen.
    class Stop(Exception):
        pass

    # Stand-in for roles.Conversation: keeps max_iteration_per_run and raises Stop.
    def conversation(**kw):
        seen["steps"] = kw.get("max_iteration_per_run")
        raise Stop

    monkeypatch.setattr(roles, "Conversation", conversation)
    monkeypatch.setenv("WFIX_STANDIN_KEY", "sk-standin-0000000000000000")
    spec = ModelSpec(model="openai/gpt-6-sol", api_key_env="WFIX_STANDIN_KEY")
    browser = {"app_dir": str(tmp_path / "app"), "artifacts": str(tmp_path / "art"), "app": None,
               "seconds": 60, "viewport": [1280, 800]}
    for role, schema, kw, want in ((Role.BROWSER_ACCEPTANCE, BrowserAcceptanceOut, {"browser": browser}, 120),
                                   (Role.BUILDER, BuilderOut, {}, 40)):
        with pytest.raises(Stop):
            asyncio.run(roles.run_role(role=role, spec=spec, message="x", response_schema=schema,
                                       config=_config(), config_path=ROOT / "config/pipeline.yaml",
                                       workspace=tmp_path, **kw))
        assert seen["steps"] == want, (role, seen)


# Writes a minimal run folder paused at its request bound for role, with its checkpoint.
# Returns: The run folder.
def _paused_at_bound(tmp_path, role: str, bound: int) -> Path:
    from harness.record import checkpoints

    run = tmp_path / f"run-paused-{role}"
    run.mkdir()
    cp = checkpoints.write(run, {"kind": "request_bound", "role": role, "agent": role, "bound": bound,
                                 "requests": bound, "resumable_session": False, "envelope_usd": 0.0})
    rows = [{"event": "run_start", "resumed_from": ""},
            {"event": "budget_checkpoint", "checkpoint_id": cp["checkpoint_id"], "sha256": cp["sha256"],
             "path": cp["path"], "envelope_usd": 0.0},
            {"event": "ticket_outcome", "status": "escalated_request_bound"}]
    (run / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return run


# Checks that a browser role paused at 40 is offered a resume at its own 120, and a
# builder paused at 40 with no saved session is not offered the same 40.
def test_a_browser_role_paused_at_the_old_bound_is_offered_its_own(tmp_path):
    from harness.ui import reader

    ba = reader.request_bound_view(_paused_at_bound(tmp_path, "browser_acceptance", 40),
                                   "escalated_request_bound")
    assert (ba["bound"], ba["resume_bound"], ba["same_limit_ok"]) == (40, 120, True), ba
    assert reader.same_limit_refusal(tmp_path / "run-paused-browser_acceptance") == ""
    b = reader.request_bound_view(_paused_at_bound(tmp_path, "builder", 40), "escalated_request_bound")
    assert (b["bound"], b["resume_bound"], b["same_limit_ok"]) == (40, 40, False), b
    assert reader.same_limit_refusal(tmp_path / "run-paused-builder") != ""


# Checks that with HASKAP_PLAN_MAX_REQUESTS set the resume offer is that exact number.
def test_the_exact_override_is_what_a_plain_resume_offers(tmp_path, monkeypatch):
    from harness.ui import reader

    monkeypatch.setenv("HASKAP_PLAN_MAX_REQUESTS", "60")
    assert plan_role.request_bound(_config(), Role.BROWSER_ACCEPTANCE)[0] == 60
    ba = reader.request_bound_view(_paused_at_bound(tmp_path, "browser_acceptance", 40),
                                   "escalated_request_bound")
    assert (ba["bound"], ba["resume_bound"], ba["same_limit_ok"]) == (40, 60, True), ba


# Builds a whole paused run (tests/support/fix_world) whose agent of role paused at
# bound requests with no saved session.
# Returns: The run folder.
def _paused_run_at_bound(root: Path, run_id: str, role: str, bound: int) -> Path:
    from harness.record import checkpoints, events
    from harness.record.audit import AuditLog
    from tests.support import fix_world as fw

    run = fw.paused_run(root, run_id, "escalated_request_bound")
    cp = checkpoints.write(run, {"kind": "request_bound", "role": role, "agent": role,
                                 "agent_name": "Browser acceptance" if role == "browser_acceptance"
                                 else "Builder", "bound": bound, "requests": bound,
                                 "resumable_session": False, "envelope_usd": 0.0})
    AuditLog(root, run_id).record(events.BudgetCheckpoint(
        ticket_id="T-1", round=1, stage=None, detail="request bound", recorded_usd=0.0,
        envelope_usd=0.0, working_usd=0.0, **cp))
    return run


# Checks on the real run page that a browser role paused at 40 is offered "Resume at 120
# requests per call" with more requests counted from 120, and a builder at 40 is not
# offered 40.
@pytest.mark.browser
def test_the_run_page_offers_a_browser_role_its_own_bound(tmp_path):
    import threading
    import time

    from harness.config import load_config
    from harness.ui import server
    from tests.support import signin
    from tests.support.browser import CHROME, Page

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    root = tmp_path / "ui" / "runs"
    _paused_run_at_bound(root, "run-bound-browser", "browser_acceptance", 40)
    _paused_run_at_bound(root, "run-bound-builder", "builder", 40)
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=tmp_path / "ui" / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=1440, height=1000)
    seen = {}
    try:
        signin.open_signed_in(page, base, "/#run/run-bound-browser", session=signin.owner_session(base))
        for rid in ("run-bound-browser", "run-bound-builder"):
            page.js(f"location.hash = '#run/{rid}'; await until(() => document.querySelector("
                    "'[data-part=request-limit-used]'), 20000); await new Promise(r => setTimeout(r, 400)); return 1")
            seen[rid] = page.js("""const q = s => document.querySelector(s);
                const same = q('[data-part=resume-same]');
                return {same: same && same.isConnected ? same.textContent : null,
                        after: same && same.nextElementSibling ? same.nextElementSibling.textContent : '',
                        why: (q('[data-part=resume-same-why]') || {}).textContent || '',
                        scope: (q('[data-part=resume-more-scope]') || {}).textContent || '',
                        used: q('[data-part=request-limit-used]').textContent}""")
        assert page.errors == [], page.errors
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    ba, b = seen["run-bound-browser"], seen["run-bound-builder"]
    assert ba["same"] == "Resume at 120 requests per call", ba
    assert "used 40 of 40" in ba["used"] and "120 + 20" in ba["scope"], ba
    assert "starts this step again with a new limit of 120" in ba["after"], ba
    assert b["same"] is None and "Resuming at 40 requests is not offered" in b["why"], b
    assert "40 + 20" in b["scope"], b
