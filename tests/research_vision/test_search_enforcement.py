# tests/research_vision/test_search_enforcement.py
# Purpose: Checks who may search, enforced in the run from the permissions it kept, and
#   that a required search is held to its evidence while an optional one is disclosed
#   when it fails.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/research_vision/test_lineage_evidence.py imports its world fixture and
#   helpers.
#
# The call's web tools (native search, helper search, fetch_url) are checked for
# a top-level agent, a helper, a backup model, a retry or resume and a composed
# plan. A search the task needs is held to its evidence (never repository-only
# research). The calls go through the real sdk_stages.run_traced_role with the
# model call stubbed (_chained_call). Stand-ins only; nothing is sent and no
# search runs.

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from harness.agents import chain as chain_mod
from harness.agents import roles, sdk_stages
from harness.agents.schemas import CompareOut
from harness.models import Role
from harness.research import evidence_gate
from harness.research import run as research_run
from harness.research import search_policy as sp
from harness.research import tools as research_tools
from harness.research.records import ResearchLog
from harness.research.search import UnavailableSearch
from harness.runtime import search_settings as ss
from harness.subscription import plan_role
from harness.ui import search_activity
from harness.workflow import v4
from tests.support import team_world as tw
from tests.support.team_world import CHATGPT, CLAUDE, CLAUDE_SUB, GPT2, sel

SEARCHY = "Research the latest release notes of the requests library and compare libraries."
LOCAL = "Refactor the parser into two modules and rename its helpers."


# Function-scoped fixture: scratch XDG directories and stand-in routes for the team.
# Returns: The routes, the configuration and the scratch directory.
@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv(ss.ENV, raising=False)
    rts = tw.routes(monkeypatch)
    monkeypatch.setattr(chain_mod, "routes_now", lambda: rts)
    return {"rts": rts, "cfg": tw.config(), "tmp": tmp_path}


# A team whose research is led (the stack's delegated preparation).
LED = ["prepare-delegated", "implement", "independent-review"]


# Saves a team with research on the Claude subscription then ChatGPT (and, with
# variants, a Lead Researcher and helper), and builds its version 4 definition with the
# search policy attached for text.
# Returns: The definition.
def _definition(world, text=SEARCHY, stack=None, variants=None, **extra):
    tw.save_team(world["rts"], research=[sel(CLAUDE_SUB, CLAUDE), sel(CHATGPT, GPT2)])
    if variants:
        tw.save("lead-researcher", sel(CLAUDE_SUB, CLAUDE), rts=world["rts"])
        tw.save("research-helper", sel(CLAUDE_SUB, CLAUDE), rts=world["rts"])
    p = v4.build_parameters(world["cfg"], stack, variants=variants or {})
    return {"version": 4, "parameters": sp.attach({**p, **extra}, task_text=text)}


# Returns: The run's research (RunResearch) for definition, with no search backend,
#   under run_dir.
def _research(world, definition, run_dir=None):
    run_dir = Path(run_dir or world["tmp"] / "run")
    run_dir.mkdir(parents=True, exist_ok=True)
    pol = research_run.policy_for(definition, UnavailableSearch("none"))
    pol.rts = world["rts"]
    return research_run.RunResearch(run_dir=run_dir, roles=research_run.web_tools_by_role(definition),
                                    backend=UnavailableSearch("none"), policy=pol)


# Stand-in conversation record returned by the stubbed call.
class _Conv:
    agent = None


# Runs one role call through run_traced_role with the model call stubbed; behave may act
# during the call.
# Returns: What the call was given (web tools, handle, followup) and its result, or the
#   exception it raised under "error".
def _call(research, role=Role.RND_COMPARE, *, agent=None, inherited=None, behave=None,
          extra=None):
    seen: dict = {}

    # Stubbed model call: records what it was given, runs behave, and returns an empty
    #   answer.
    async def call(**kwargs):
        handle = kwargs.get("research")
        seen["web"] = set(research_tools._setup(handle).web) if handle else set()
        seen["handle"] = handle
        seen["followup"] = kwargs.get("followup")
        answer = CompareOut(approaches=[])
        if behave:
            behave(kwargs, answer, seen)
        return answer, _Conv()

    # Runs the call with the run's research and the current agent set.
    async def go():
        tok = research_run.RESEARCH.set(research)
        atok = chain_mod.CURRENT_AGENT.set(agent) if agent else None
        try:
            kw = {"_web": inherited} if inherited is not None else {}
            return await sdk_stages.run_traced_role(stage="compare", tracer=None, ledger=None,
                                                   role=role, message="m", **kw, **(extra or {}))
        finally:
            if atok is not None:
                chain_mod.CURRENT_AGENT.reset(atok)
            research_run.RESEARCH.reset(tok)

    sdk_stages._chained_call, real = call, sdk_stages._chained_call
    try:
        seen["result"] = asyncio.run(go())
    except Exception as exc:  # noqa: BLE001 - what the call ended with is the point
        seen["error"] = exc
    finally:
        sdk_stages._chained_call = real
    return seen


# ------------------------------------------------------------------ the call's tools

# Research allowed to search gets web_search and fetch_url.
@pytest.mark.usefixtures("web_search_on")
def test_allowed_research_gets_search_and_fetch(world):
    r = _research(world, _definition(world))
    assert _call(r)["web"] == {"web_search", "fetch_url"}


# With research and the dependency check Off, the call gets no web tool, no native
# search grant and no broker grant.
@pytest.mark.usefixtures("web_search_on")
def test_profile_off_blocks_native_and_helper_search_and_fetch_url(world):
    ss.save_profile("research", "off")
    # The Dependency check, whose Auto searches when it judges a dependency,
    # Off too: no agent of the run may search.
    ss.save_profile("dependency-check", "off")
    d = _definition(world)
    assert d["parameters"]["search_policy"]["agents"]["research"]["reason"] == sp.PROFILE_OFF
    r = _research(world, d)
    got = _call(r)
    # No web tool at all: no Haskap web_search (so no helper search), no
    # fetch_url, and nothing for the runtime's own search to be granted on.
    assert got["web"] == set() and got["handle"] is None
    assert research_tools.native_grant(got["handle"], "claude-code") == (None, None)
    # Nor does the run's broker grant the runtimes search for it.
    from harness.research import routes

    assert routes.broker_grants(d["parameters"], rts=world["rts"]) == (set(), set())


# On Auto for a task that needs no search, research keeps fetch_url but its runtime gets
# no search.
@pytest.mark.usefixtures("web_search_on")
def test_auto_not_needed_keeps_fetch_url_but_no_search(world):
    r = _research(world, _definition(world, text=LOCAL))
    got = _call(r)
    assert got["web"] == {"fetch_url"}
    # The runtime's own search is not granted to a call without web_search.
    _handle, cap = research_tools.native_grant(got["handle"], "claude-code")
    assert cap is None


# Run-level Disable, and turning web search off in Settings after the run started, give
# no web tool.
def test_run_disable_and_global_off_block_everything(world):
    assert _call(_research(world, _definition(world, search_mode="disable")))["web"] == set()
    d = _definition(world)
    ss.save({"enabled": False})       # after the run started: absolute
    assert _call(_research(world, d))["web"] == set()


# The permission is the agent's on every chain entry: an allowed agent gets native
# search on its primary's and its backup's runtime, a denied one gets nothing.
@pytest.mark.usefixtures("web_search_on")
def test_a_backup_model_keeps_the_agents_permission(world):
    ok = _research(world, _definition(world))
    handle = _call(ok, behave=lambda kw, a, seen: seen.update(
        grants=[research_tools.native_grant(kw["research"], c)[1] is not None
                for c in ("claude-code", "chatgpt")]))
    assert handle["grants"] == [True, True]
    ss.save_profile("research", "off")
    denied = _call(_research(world, _definition(world)))
    assert denied["handle"] is None


# A resume or retry reads the run's kept permissions, so a later profile change does not
# widen them.
def test_a_resume_or_retry_never_widens_what_the_run_kept(world):
    ss.save_profile("research", "off")
    d = _definition(world)
    # Saved defaults change after the run started; its resume reads its own record.
    ss.save_profile("research", "on")
    assert _call(_research(world, d))["web"] == set()
    again = json.loads(json.dumps(d))     # the definition as a resume loads it
    assert _call(_research(world, again))["web"] == set()


# A helper gets its lead's tools unless its own profile is Off, and a helper the team
# does not name never gets more than its lead's.
@pytest.mark.usefixtures("web_search_on")
def test_a_helper_has_its_leads_tools_held_to_its_own_permission(world):
    d = _definition(world, stack=LED, variants={"research": "lead-researcher"})
    agents = d["parameters"]["agents"]
    [kid] = [k for k, v in agents.items() if v.get("parent") == "research"]
    r = _research(world, d)
    lead = _call(r)["web"]
    assert lead == {"web_search", "fetch_url"}
    assert _call(r, Role.HELPER, agent=kid, inherited=lead)["web"] == lead
    # The helper's profile Off: its lead's tools are not its.
    ss.save_profile("research-helper", "off")
    d = _definition(world, stack=LED, variants={"research": "lead-researcher"})
    r = _research(world, d)
    assert _call(r, Role.HELPER, agent=kid, inherited=lead)["web"] == set()
    # A helper the kept record does not name gets no web tool, not even its lead's.
    assert _call(r, Role.HELPER, agent="someone-else", inherited={"fetch_url"})["web"] == set()


# In a composed plan, research has both web tools, and with its profile Off no phase
# searches or fetches.
@pytest.mark.usefixtures("web_search_on")
def test_a_composed_plan_holds_every_phase_to_the_same_record(world):
    from harness.workflow import blueprints

    tw.save_team(world["rts"], research=[sel(CLAUDE_SUB, CLAUDE)])
    for pid in ("evaluator", "test-engineer", "lead-researcher", "research-helper"):
        tw.save(pid, sel(CHATGPT, GPT2), rts=world["rts"])
    compiled = blueprints.compose(["evidence-research", "computational-research"])
    assert compiled.ok, compiled
    p = v4.build_parameters(world["cfg"], compiled.components)
    d = {"version": 4, "parameters": sp.attach(p, task_text=SEARCHY)}
    research = d["parameters"]["agents"]["research"]["profile"]
    assert _research(world, d).tools_for("rnd_compare") == {"web_search", "fetch_url"}
    # Its research agent's profile Off: no phase of the plan searches or fetches.
    ss.save_profile(research, "off")
    d = {"version": 4, "parameters": sp.attach(p, task_text=SEARCHY)}
    r = _research(world, d)
    assert r.roles
    for role in r.roles:
        assert not ({"web_search", "fetch_url"} & set(r.tools_for(role))), role


# ------------------------------------------------------------------ required search

# Records a search with n results for agent in run_dir.
def _search_row(run_dir, agent="rnd_compare", n=2):
    ResearchLog(run_dir, agent=agent)._write("search", {
        "query": "requests release notes", "connection": "claude-code", "via": "own",
        "result_count": n, "results": [{"url": f"https://example.org/{i}"} for i in range(n)]})


# A required search with no result is asked for once, then the call raises SearchPaused
# with code no_result, and Activity says so.
@pytest.mark.usefixtures("web_search_on")
def test_a_required_search_with_no_result_asks_once_then_pauses_the_run(world):
    d = _definition(world, search_required=True)
    r = _research(world, d)

    # Answers twice without searching, recording each follow-up question.
    def answers_without_searching(kw, answer, seen):
        seen["asked"] = roles.ask_followup(kw["followup"], answer, None)
        seen["asked_again"] = roles.ask_followup(kw["followup"], answer, None)

    got = _call(r, behave=answers_without_searching)
    assert got["asked"] == evidence_gate.NOTE and got["asked_again"] is None
    err = got["error"]
    assert isinstance(err, plan_role.SearchPaused), err
    extra = err.checkpoint_extra()
    assert extra["reason"] == "search" and extra["search"]["code"] == "no_result"
    assert "never" not in extra["search"]["reason"] and "no search result" in extra["search"]["reason"]
    # Said on Activity.
    lines = search_activity.lines(r.run_dir)
    assert [x["failure"] for x in lines] == ["no_result"]
    assert lines[0]["text"].startswith("Rnd compare has no web search result to rest on")


# A required search made after the reminder lets the call complete.
def test_a_required_search_answered_after_the_reminder_completes(world):
    d = _definition(world, search_required=True)
    r = _research(world, d)

    # Records a search when the follow-up asks for one.
    def searches_when_asked(kw, answer, seen):
        if roles.ask_followup(kw["followup"], answer, None):
            _search_row(r.run_dir)

    got = _call(r, behave=searches_when_asked)
    assert "error" not in got, got.get("error")


# A required search that failed on quota pauses with the allowance-exhausted code.
@pytest.mark.usefixtures("web_search_on")
def test_a_required_search_that_failed_pauses_with_the_failures_code(world):
    d = _definition(world, search_required=True)
    r = _research(world, d)

    # Records a quota failure, then answers the follow-up.
    def quota(kw, answer, seen):
        ResearchLog(r.run_dir, agent="rnd_compare").add_failure(
            tool="web_search", target="q", reason="429", refused=False, failure="quota")
        roles.ask_followup(kw["followup"], answer, None)

    err = _call(r, behave=quota)["error"]
    assert err.checkpoint_extra()["search"]["code"] == sp.ALLOWANCE_EXHAUSTED


# A resumed call counts the search results of the run it resumes; without that origin
# the required search pauses.
def test_a_resumed_call_counts_its_origins_search_results(world, tmp_path):
    origin = tmp_path / "runs" / "origin"
    (origin / "conversations").mkdir(parents=True)
    _search_row(origin)
    here = tmp_path / "runs" / "resumed"
    here.mkdir(parents=True)
    check = evidence_gate.wrap(None, run_dir=here, agent="rnd_compare",
                               origin=evidence_gate.origin_dir(origin / "conversations"))
    assert check(CompareOut(approaches=[]), None) is None
    evidence_gate.gate(run_dir=here, agent="rnd_compare", origin=origin, required=True,
                       granted=True, model="anthropic/claude-opus-5", role="rnd_compare")
    with pytest.raises(plan_role.SearchPaused):
        evidence_gate.gate(run_dir=here, agent="rnd_compare", origin=None, required=True,
                           granted=True, model="anthropic/claude-opus-5", role="rnd_compare")


# An optional search the provider refused does not stop the call and is disclosed in
# Activity and the research report.
def test_an_optional_search_that_failed_goes_on_and_is_disclosed(world, tmp_path):
    from harness.specialists import engine

    r = _research(world, _definition(world))

    # Records a provider refusal of web search.
    def refused(kw, answer, seen):
        ResearchLog(r.run_dir, agent="rnd_compare").add_failure(
            tool="web_search", target="q", reason="401", refused=True, failure="refused")

    got = _call(r, behave=refused)
    assert "error" not in got and got["followup"] is None
    rows = [x for x in search_activity.lines(r.run_dir) if x["failure"] == sp.PROVIDER_REFUSED]
    assert len(rows) == 1 and "refused web search" in rows[0]["text"]
    report = engine._research_section([], r.run_dir)
    assert "Limitation: The provider refused web search" in report
