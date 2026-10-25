# tests/journeys/test_search_required_journey.py
# Purpose: Checks the Task Planner's search decision end to end, from
#   SetupOut.search_required and search to the stored recommendation, the setup page's
#   parameters, the Start check, the launch gate and the run's own search policy.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Everything is the production path: the Task Planner's real turn
# (spec.advance through the SDK and the egress proxy) against the OpenAI API
# stand-in, the real UI state's setup and check, the supervisor's launch gate
# and the run's research setup. Only the provider is a stand-in; no search is
# sent.

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from harness.agents import spec as spec_mod
from harness.decide import spec_session
from harness.research import routes
from harness.research import run as research_run
from harness.research import search_policy as sp
from harness.runtime import agent_profiles as ap
from harness.runtime import search_settings as ss
from tests.support import chain_world as cw
from tests.support import team_world as tw

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"

TICKET = {"id": "T-1", "problem": "Choose a maintained CSV library for src/export.py and cite "
                                  "its latest release.",
          "expected_files": ["src/export.py"],
          "definition_of_done": "1. The choice cites the library's current release notes.",
          "acceptance_criteria": ["the choice cites the library's current release notes"],
          "new_files": [], "new_symbols": [], "external_names": []}
SETUP = {"stack": ["prepare", "implement", "independent-review"], "builders": 1, "rounds": 1,
         "delegation": False, "verification": ["the cited release notes are current"],
         "search_required": True,
         "search": {"use": True, "why": "It needs the library's current releases.",
                    "members": ["research"]},
         "explanation": "Current releases decide the choice."}
READY = {"message": "done", "ready": True, "reply": "The task is written.", "ticket": TICKET,
         "setup": SETUP}
OPUS = {"route": "claude-code", "model": "anthropic/claude-opus-5-5"}
GPT = {"route": "openai", "model": "openai/gpt-5.6-terra"}
SOL = {"route": "chatgpt", "model": "openai/gpt-5.6-sol"}


# Function-scoped fixture: the OpenAI and Anthropic API stand-ins (chain_world.Apis);
# closed afterwards.
@pytest.fixture
def apis(monkeypatch):
    srv = cw.Apis(monkeypatch)
    yield srv
    srv.close()


# Runs one metered Task Planner turn on the OpenAI API for a new conversation about a
# CSV library.
# Returns: The saved session after the turn.
# Errors: AssertionError when the turn is not ready.
def _planner_turn(state, tmp_path, monkeypatch):
    from harness.agents import chain as chain_mod
    from tests.support.planner_world import routes as planner_routes

    rts = planner_routes("openai")
    monkeypatch.setattr(chain_mod, "routes_now", lambda: rts)
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "export.py").write_text("def export(rows):\n    return rows\n")
    tickets = Path(state.tickets_root)
    s = spec_session.Session(
        session_id=spec_session.new_session_id(), objective="pick a csv library",
        repo_path=str(repo),
        planner={"model": GPT["model"], "route": "openai", "chain": [GPT], "allowance_usd": 0.5})
    spec_session.append(s, "human", "pick a csv library")
    spec_session.save(s, tickets)
    cfg = state.config.model_copy(update={"repo_path": repo, "runs_root": tmp_path / "spec-runs"})

    # Advances the conversation once with the given tracer and ledger.
    # Returns: The result of spec.advance.
    async def drive(tracer, ledger):
        return await spec_mod.advance(session=s, config=cfg, config_path=CONFIG,
                                      tickets_root=tickets, tracer=tracer, ledger=ledger)

    done = asyncio.run(spec_mod.metered_run(session=s, run_id="spec-turn-1", config=cfg,
                                            config_path=CONFIG, tickets_root=tickets, drive=drive))
    assert done.status == "ready", (done.status, done.problems)
    return spec_session.load(tickets, done.session_id)


# Clears every profile, then saves the makers on maker (default Claude Opus on the
# subscription), the reviewers on reviewer (default GPT Sol on ChatGPT) and research on
# research.
def _team(rts, research, *, maker=None, reviewer=None):
    for d in ap.PROFILES:
        ap.clear(d.id)
    for pid in ("spec", "builder", "coordinator", "dependency-check", "escalation",
                "documentation", "test-engineer"):
        ap.save(pid, maker or OPUS, [], rts=rts)
    for pid in ("reviewer-security", "reviewer-architecture"):
        ap.save(pid, reviewer or SOL, [], rts=rts)
    ap.save("research", research, [], rts=rts)


# The planner's required search for research reaches the recommendation, setup
# parameters, Start and the run's policy; turning research's profile Off or putting
# research on an API key that cannot search is refused at Start and by the launch gate.
@pytest.mark.usefixtures("web_search_on")
def test_the_planners_search_decision_reaches_start_launch_and_the_run(
        journey, apis, monkeypatch, tmp_path):
    state = journey["state"]
    apis.replies["openai"] = [{"tool": "finish", "args": READY}]
    session = _planner_turn(state, tmp_path, monkeypatch)
    # 1. The recommendation the setup starts from.
    rec = session.recommendation
    assert rec["search_required"] is True
    assert rec["search"] == {"use": True, "why": "It needs the library's current releases.",
                             "members": ["research"]}
    # The connections now: the Claude subscription (it searches itself) and an
    # OpenAI key (it does not).
    rts = tw.routes(monkeypatch, connected=("claude-code", "openai", "chatgpt", "anthropic"))
    _team(rts, OPUS)
    # 2. The setup page's parameters: required, the planner's Auto decision,
    # and the permissions kept for the run.
    setup = state.setup(session.session_id)
    assert setup["ok"], setup
    params = setup["parameters"]
    assert params["search_required"] is True
    assert params["search_task"] == {"search": True, "by": "planner", "members": ["research"],
                                     "why": "It needs the library's current releases."}
    pol = params["search_policy"]
    assert pol["required"] is True and pol["agents"]["research"]["search"] is True
    assert pol["agents"]["research"]["reason"] == sp.AUTO_TASK
    # 3. The Start check: it can search (its own subscription), nothing blocks.
    params["allowance_approved"] = True
    checked = state.workflow_check(parameters=params, version=4)
    assert not [p for p in checked.get("problems", []) if p.get("code") == "search_required_no_route"]
    definition = checked["definition"]
    assert definition["parameters"]["search_required"] is True
    assert definition["parameters"]["search_policy"] == pol
    # 4. The run reads the same: its search policy says the search is required
    # (what a research call's refused or missing search pauses on), and the
    # call's web tools are what the kept record allows.
    run_policy = research_run.policy_for(definition, None)
    assert run_policy.selection.required is True
    kept = sp.for_run(definition)
    assert kept.web_for({"web_search", "fetch_url"}, agent="research") == {"web_search",
                                                                            "fetch_url"}
    # 5. Research's profile turned Off: Start says why, with the code's fix.
    ss.save_profile("research", "off")
    checked = state.workflow_check(parameters=params, version=4)
    req = [p for p in checked["problems"] if p.get("code") == "search_required_no_route"]
    assert len(req) == 1 and "web search Off in its profile" in req[0]["message"]
    assert req[0]["anchor"] == sp.RUN_AT
    # ... and the launch gate refuses the definition reviewed before the change
    # only if its own permissions rule search out: here they allowed it, and a
    # later profile change does not reach a reviewed definition.
    assert sp.for_run(definition).allows("web_search", "research") is True
    # 6. Research on an API key that cannot search, and no search connection:
    # refused at Start and again at launch, never repository-only.
    ss.save_profile("research", "auto")
    # (The team on API keys alone, and no subscription connected that could
    # search for it instead: the supervisor's launch gate reads no sign-in.)
    rts = tw.routes(monkeypatch, connected=("openai", "anthropic"))
    _team(rts, GPT, maker=GPT, reviewer={"route": "anthropic",
                                         "model": "anthropic/claude-sonnet-5"})
    setup = state.setup(session.session_id)
    params = {**setup["parameters"], "allowance_approved": True}
    checked = state.workflow_check(parameters=params, version=4)
    req = [p for p in checked["problems"] if p.get("code") == "search_required_no_route"]
    assert len(req) == 1 and req[0]["message"].startswith("This task needs web search")
    u = sp.required_unavailable(checked["definition"]["parameters"], rts=rts)
    assert u is not None and u.code == sp.UNSUPPORTED and u.route
    assert routes.start_refusal(checked["definition"]["parameters"], rts=rts)
    from harness.subscription import broker

    _env, refusal, _start = broker.supervise(checked["definition"], state.config, CONFIG)
    assert refusal.startswith("this task needs web search"), refusal
