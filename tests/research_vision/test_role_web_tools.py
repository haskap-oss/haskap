# tests/research_vision/test_role_web_tools.py
# Purpose: Checks web search for every role: each agent gets web search and the page
#   reader exactly when the run's kept permissions allow, within the one run limit and
#   on the record with its role.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/review_gate/test_dependency_check.py and
#   tests/research_vision/test_search_fail_closed.py import it.
#
# A builder, Documentation, a reviewer and the other agents of a run get web
# search through the same routes; a reviewer's searches never reach a builder; a
# query Haskap sends carries only what a search needs; fetch_url never stands in
# for a search. The calls go through the real sdk_stages.run_traced_role with
# the model call stubbed (_chained_call). Stand-ins only: nothing is sent and no
# search runs.

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from harness import catalog as cat_mod
from harness import delegation as dlg
from harness.agents import chain as chain_mod
from harness.agents import sdk_stages
from harness.agents.schemas import CompareOut
from harness.catalog import enforcement
from harness.models import Role
from harness.research import evidence, routes
from harness.research import run as research_run
from harness.research import search_policy as sp
from harness.research import tools as research_tools
from harness.research.records import ResearchLog
from harness.research.search import Hit, SearchResult, UnavailableSearch
from harness.runtime import search_settings as ss
from harness.workflow import v4
from tests.support import team_world as tw
from tests.support.team_world import CHATGPT, CLAUDE, CLAUDE2, CLAUDE_SUB, GPT2, sel

LOCAL = "Refactor the parser into two modules and rename its helpers."
SEARCH = {"search": {"use": True, "why": "Current compatibility information.",
                     "members": ["builder", "documentation"]}}
NOT_NEEDED = {"search": {"use": False, "why": "Repository work only.", "members": []}}
STACK = ["prepare", "implement", "independent-review"]


# Function-scoped fixture: scratch XDG directories, stand-in routes and a saved team
# with research and the builder on the Claude subscription and Documentation on ChatGPT.
# Returns: The routes, the configuration and the scratch directory.
@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv(ss.ENV, raising=False)
    rts = tw.routes(monkeypatch)
    monkeypatch.setattr("harness.providers.chain.routes_now", lambda: rts)
    tw.save_team(rts, research=[sel(CLAUDE_SUB, CLAUDE)], builder=[sel(CLAUDE_SUB, CLAUDE2)],
                 documentation=[sel(CHATGPT, GPT2)])
    return {"rts": rts, "cfg": tw.config(), "tmp": tmp_path}


# Returns: A version 4 definition from the team (optionally with STACK) with the search
#   policy attached for text and the planner's decision.
def _definition(world, *, planner=None, text=LOCAL, stack=False, **extra):
    p = (v4.build_parameters(world["cfg"], list(STACK)) if stack
         else v4.build_parameters(world["cfg"]))
    return {"version": 4, "parameters": sp.attach({**p, **extra}, task_text=text,
                                                  planner=planner)}


# Returns: The run's research (RunResearch) for definition, with no search backend,
#   under run_dir.
def _research(world, definition, run_dir=None):
    run_dir = Path(run_dir or world["tmp"] / "run")
    run_dir.mkdir(parents=True, exist_ok=True)
    pol = research_run.policy_for(definition, UnavailableSearch("none"))
    pol.rts = world["rts"]
    return research_run.RunResearch(run_dir=run_dir,
                                    roles=research_run.web_tools_by_role(definition),
                                    backend=UnavailableSearch("none"), policy=pol)


# Stand-in conversation record returned by the stubbed call.
class _Conv:
    agent = None


# Runs one role call through run_traced_role with the model call stubbed.
# Returns: What it was given (its web tools and research handle) and what during
#   recorded while it ran.
def _call(research, role, *, agent=None, inherited=None, extra=None, during=None):
    seen: dict = {}

    # Stubbed model call: records the web tools and handle, runs during, and returns an
    #   empty answer.
    async def call(**kwargs):
        handle = kwargs.get("research")
        seen["web"] = set(research_tools._setup(handle).web) if handle else set()
        seen["handle"] = handle
        if during is not None:
            during(handle, seen)
        return CompareOut(approaches=[]), _Conv()

    # Runs the call with the run's research and the current agent set.
    async def go():
        tok = research_run.RESEARCH.set(research)
        atok = chain_mod.CURRENT_AGENT.set(agent) if agent else None
        try:
            kw = {"_web": inherited} if inherited is not None else {}
            return await sdk_stages.run_traced_role(stage="build", tracer=None, ledger=None,
                                                   role=role, message="m", **kw,
                                                   **(extra or {}))
        finally:
            if atok is not None:
                chain_mod.CURRENT_AGENT.reset(atok)
            research_run.RESEARCH.reset(tok)

    sdk_stages._chained_call, real = call, sdk_stages._chained_call
    try:
        asyncio.run(go())
    finally:
        sdk_stages._chained_call = real
    return seen


# Returns: The runtime's own search a call holding handle is granted on connection (its
#   searches left), or None; the derived handle is released.
def _cap(handle, connection):
    derived, cap = research_tools.native_grant(handle, connection)
    if derived and derived != handle:
        research_tools.uninstall(derived)
    return cap


# Records one own-runtime search with one hit in log.
def _search(log: ResearchLog, query: str, url: str) -> None:
    log.add_search(SearchResult(query=query, backend="stand-in",
                                hits=(Hit(title=query, url=url),), cost_usd=0.0),
                   connection="claude-code", via="own")


# ------------------------------------------------------------------ the catalogue

# Every run role's profile can be given web search and says so (the planner never, the
# Task Planner never paid), no profile gains other tools, and the reviewer's says its
# searches are never handed to builders.
def test_every_run_role_can_be_given_web_search_and_says_so():
    cat = cat_mod.catalog()
    for p in cat.profiles.values():
        web = p.describe()["web"]
        if p.role == "planner":
            assert p.exec.web_when_allowed is False and web.startswith("None")
            continue
        if p.role == "spec":
            # The Task Planner searches in its conversation when its setting
            # lets a turn search, never paid (harness.research.planner_search).
            assert p.exec.web_when_allowed and "Never paid search" in web, web
            continue
        if p.role == "risk_checker":
            assert not p.exec.web_when_allowed and "web_search" not in p.tools, p.id
            continue
        assert "web_search" in p.tools or p.exec.web_when_allowed, p.id
        assert "Web search" in web, (p.id, web)
        # Nothing else is added: the profile's own tools are what they were.
        assert not set(p.tools) & enforcement.WEB_WHEN_ALLOWED or p.role == "rnd_compare"
    reviewer = cat.profiles["reviewer-security"].describe()
    assert "never handed to the builders" in reviewer["web"]
    assert any("never handed to a builder" in r["what"] for r in reviewer["restrictions"])


# ------------------------------------------------------------------ builder

# A builder on Auto, named by the planner's search decision, gets both web tools, its
# runtime's own search within the run limit, and a broker grant, also when found by its
# slot.
@pytest.mark.usefixtures("web_search_on")
def test_a_builder_on_auto_searches_when_the_planner_says_the_task_needs_it(world):
    d = _definition(world, planner=SEARCH)
    entry = d["parameters"]["search_policy"]["agents"]["builder-a"]
    assert (entry["search"], entry["reason"], entry["capable"]) == (True, sp.AUTO_TASK, True)
    r = _research(world, d)
    got = _call(r, Role.BUILDER, agent="builder-a")
    assert got["web"] == {"web_search", "fetch_url"}
    # Its own runtime's search: Claude Code's WebSearch and Codex's search
    # are granted, within the run's searches left.
    assert _call(r, Role.BUILDER, agent="builder-a",
                 during=lambda h, s: s.update(claude=_cap(h, "claude-code"),
                                              codex=_cap(h, "chatgpt")))["claude"] == 20
    # The run's broker grants its runtime search for it.
    assert routes.CLAUDE in {routes.CONNECTION_OF[p] for p in
                             routes.broker_grants(d["parameters"], rts=world["rts"])[0]}
    # Found by its slot, as the pipeline's build stage names none.
    cfg = world["cfg"]
    slot = _call(r, Role.BUILDER, extra={"builder_id": cfg.builders[0].id, "config": cfg})
    assert slot["web"] == {"web_search", "fetch_url"}


# A builder on Auto for a task that needs no search, or Off, gets no web tool and no
# broker grant; run-level Disable and Settings off override a builder's On.
@pytest.mark.usefixtures("web_search_on")
def test_a_builder_off_or_auto_not_needed_gets_no_web_tool_at_all(world):
    # Auto, and the task does not need search: nothing, not even fetch_url.
    r = _research(world, _definition(world, planner=NOT_NEEDED))
    got = _call(r, Role.BUILDER, agent="builder-a")
    assert got["web"] == set() and got["handle"] is None
    # Off: nothing, even when the planner says the task needs search.
    ss.save_profile("builder", "off")
    # (The Dependency check's Auto searches when it judges a dependency: Off
    # here, so no agent of the run may search.)
    ss.save_profile("dependency-check", "off")
    # (Nor Documentation, whom the planner names too.)
    ss.save_profile("documentation", "off")
    d = _definition(world, planner=SEARCH)
    assert d["parameters"]["search_policy"]["agents"]["builder-a"]["reason"] == sp.PROFILE_OFF
    got = _call(_research(world, d), Role.BUILDER, agent="builder-a")
    assert got["web"] == set() and got["handle"] is None
    # And the broker grants no runtime search for it (research is not
    # searching either: auto_not_needed for a decision naming others).
    assert routes.broker_grants(d["parameters"], rts=world["rts"]) == (set(), set())
    # Run Disable wins over a builder's On; the legacy global value has no effect.
    ss.save_profile("builder", "on")
    assert _call(_research(world, _definition(world, search_mode="disable")),
                 Role.BUILDER, agent="builder-a")["web"] == set()
    d = _definition(world)
    assert _call(_research(world, d), Role.BUILDER, agent="builder-a")["web"] == {
        "web_search", "fetch_url"}
    ss.save({"enabled": False})
    assert _call(_research(world, d), Role.BUILDER, agent="builder-a")["web"] == {
        "web_search", "fetch_url"}


# Without the run's kept permissions a builder gets no web tool.
def test_a_builder_never_searches_without_the_runs_kept_permissions(world):
    d = _definition(world, planner=SEARCH)
    r = _research(world, d)
    r.policy.permissions = None
    assert _call(r, Role.BUILDER, agent="builder-a")["web"] == set()


# ------------------------------------------------------------------ documentation

# Documentation gets web tools when named and needed, and none when not needed or Off.
@pytest.mark.usefixtures("web_search_on")
def test_documentation_follows_the_same_rule(world):
    d = _definition(world, planner=SEARCH, stack=True)
    assert d["parameters"]["search_policy"]["agents"]["documentation"]["search"] is True
    got = _call(_research(world, d), Role.DOCUMENTATION, agent="documentation")
    assert got["web"] == {"web_search", "fetch_url"}
    d = _definition(world, planner=NOT_NEEDED, stack=True)
    assert _call(_research(world, d), Role.DOCUMENTATION, agent="documentation")["web"] == set()
    ss.save_profile("documentation", "off")
    d = _definition(world, planner=SEARCH, stack=True)
    assert _call(_research(world, d), Role.DOCUMENTATION, agent="documentation")["web"] == set()


# A rules decision with no research agent applies to the builder, not a reviewer on
# Auto; a role decision without a task reaches no one but research.
def test_auto_naming_no_one_in_a_team_without_research_is_the_teams_not_a_reviewers(world):
    from harness.agents import chain as c

    agents = {"builder-a": {"profile": "builder", "role": "builder"},
              "security-reviewer": {"profile": "reviewer-security",
                                    "role": "security_reviewer"}}
    got = sp.decide(agents, enabled=True, mode=sp.PROFILE,
                    settings={"builder": "auto", "reviewer-security": "auto"}, overrides=(),
                    task=sp.TaskDecision(True, "x", by="rules"))
    assert got["builder-a"].search and not got["security-reviewer"].search
    # With no task to read, only research would search.
    got = sp.decide(agents, enabled=True, mode=sp.PROFILE,
                    settings={"builder": "auto"}, overrides=(),
                    task=sp.TaskDecision(True, "x", by="role"))
    assert not got["builder-a"].search
    assert c.ROLE_AGENTS["documentation"] == "documentation"


# ------------------------------------------------------------------ reviewers

# A reviewer is Off by default; turned On it searches, its search is recorded as
# independent, and only the builder's search is handed on to later agents.
@pytest.mark.usefixtures("web_search_on")
def test_a_reviewer_is_off_by_default_and_on_is_honoured_without_reaching_the_builder(world):
    d = _definition(world, planner=SEARCH)
    entry = d["parameters"]["search_policy"]["agents"]["security-reviewer"]
    assert (entry["search"], entry["fetch"], entry["reason"]) == (False, False, sp.PROFILE_OFF)
    assert _call(_research(world, d), Role.SECURITY_REVIEWER,
                 agent="security-reviewer")["web"] == set()

    ss.save_profile("reviewer-security", "on")
    d = _definition(world, planner=SEARCH)
    run_dir = world["tmp"] / "reviewed"
    r = _research(world, d, run_dir)

    # Records the search named in s in the handle's log.
    def searches(h, s):
        _search(research_tools._setup(h).log, s["query"], s["url"])

    got = _call(r, Role.SECURITY_REVIEWER, agent="security-reviewer",
                during=lambda h, s: (s.update(query="CVE in left-pad 1.3",
                                              url="https://example.org/cve"), searches(h, s)))
    assert got["web"] == {"web_search", "fetch_url"}
    _call(r, Role.BUILDER, agent="builder-a",
          during=lambda h, s: (s.update(query="httpx latest release",
                                        url="https://example.org/httpx"), searches(h, s)))
    rows = [x for x in ResearchLog(run_dir).entries() if x.get("kind") == "search"]
    # Both on the record, each with its role; the reviewer's marked as its own.
    assert {(x["role"], bool(x.get("independent"))) for x in rows} == {
        ("security_reviewer", True), ("builder", False)}
    # What later agents and phases are handed (the loops' hand-off, a resumed
    # builder's evidence): the builder's search, never the reviewer's.
    handed = evidence.searches(run_dir)
    assert [s["query"] for s in handed] == ["httpx latest release"]
    block = "\n".join(evidence.untrusted_block(handed, origin="run"))
    assert "left-pad" not in block and "example.org/cve" not in block
    assert "https://example.org/cve" not in evidence.addresses(run_dir)


# A reviewer's helper, and a helper's helper under a reviewer, searches as an
# independent review; a builder's helper does not.
@pytest.mark.usefixtures("web_search_on")
def test_a_reviewers_helper_searches_as_the_reviewer_does(world):
    ss.save_profile("reviewer-security", "on")
    d = _definition(world, planner=SEARCH)
    r = _research(world, d)
    node = dlg.Node("h1", "", "security-reviewer", "", 1, "security_reviewer", "reader", "t",
                    "", [], "", "k", serves="reviewer")
    tok = dlg.HELPER_NODE.set((None, node))
    try:
        got = _call(r, Role.HELPER, inherited={"web_search", "fetch_url"},
                    during=lambda h, s: s.update(own=research_tools._setup(h).log.independent))
    finally:
        dlg.HELPER_NODE.reset(tok)
    assert got["web"] == {"web_search", "fetch_url"} and got["own"] is True
    # A helper's helper under a reviewer is still a review's (``serves``).
    node = dlg.Node("h3", "", "h1", "h1", 2, "helper", "reader", "t", "", [], "", "k",
                    serves="reviewer")
    tok = dlg.HELPER_NODE.set((None, node))
    try:
        assert sdk_stages._independent(Role.HELPER) is True
    finally:
        dlg.HELPER_NODE.reset(tok)
    # A builder's helper is not.
    node = dlg.Node("h2", "", "builder-a", "", 1, "builder", "builder", "t", "", [], "", "k",
                    serves="builder")
    tok = dlg.HELPER_NODE.set((None, node))
    try:
        assert sdk_stages._independent(Role.HELPER) is False
    finally:
        dlg.HELPER_NODE.reset(tok)


# ------------------------------------------------------------------ the run's limit

# Research and the builder draw on one search counter, so the builder's grant shrinks as
# research searches and is not given once none are left.
@pytest.mark.usefixtures("web_search_on")
def test_every_roles_searches_count_against_the_one_run_limit(world):
    d = _definition(world, planner=SEARCH, search_limit=3)
    r = _research(world, d)
    seen: dict = {}

    # Returns: A during callback that records the call's Claude Code grant and search
    #   budget under name.
    def grab(name):
        return lambda h, s: seen.update({name: (_cap(h, "claude-code"),
                                                research_tools.search_budget(h))})

    _call(r, Role.BUILDER, agent="builder-a", during=grab("builder"))
    ss_ = _definition(world, planner={"search": {"use": True, "why": "x",
                                                 "members": ["research", "builder"]}},
                      search_limit=3)
    r2 = _research(world, ss_)
    _call(r2, Role.RND_COMPARE, agent="research", during=grab("research"))
    _call(r2, Role.BUILDER, agent="builder-a", during=grab("builder2"))
    assert seen["builder"][0] == 3
    # Research and the builder of one run draw on one counter.
    assert seen["research"][1] is seen["builder2"][1] is r2.policy.counter
    counter = r2.policy.counter
    assert counter.take() and counter.take()          # two searches, research's
    _call(r2, Role.BUILDER, agent="builder-a", during=grab("after"))
    assert seen["after"][0] == 1                      # the builder has one left
    assert counter.take() and not counter.take()
    _call(r2, Role.BUILDER, agent="builder-a", during=grab("spent"))
    assert seen["spent"][0] is None                   # none left: not granted


# ------------------------------------------------------------------ what a query carries

# Stand-in search backend that records each query sent and returns one hit.
class _Backend:
    name = label = "stand-in"
    max_cost_usd = 0.0

    # Starts with no queries sent.
    def __init__(self):
        self.sent: list[str] = []

    # Records query and returns one stand-in hit.
    def search(self, query, limit=5):
        self.sent.append(query)
        return SearchResult(query=query, backend=self.name,
                            hits=(Hit(title="t", url="https://example.org/t"),), cost_usd=0.0)


# Queries that paste code, carry a credential or exceed the length limit are refused
# unsent and recorded with the credential redacted; a plain query is sent.
def test_a_builders_query_carries_only_what_a_search_needs(tmp_path):
    backend = _Backend()
    log = ResearchLog(tmp_path, agent="builder-a", role="builder")
    setup = research_tools.ResearchSetup(log=log, charge=lambda u, d: None,
                                         permit=lambda t, u: None, backend=backend,
                                         web=frozenset({"web_search", "fetch_url"}))
    run = research_tools.WebSearchExecutor(setup)
    pasted = ("def load(path): import json; return json.loads(open(path).read()) "
              "class Config: token = 1")
    secret = "why does sk-proj-abcdefghijklmnopqrstuvwxyz0123456789ABCD fail"
    for q in (pasted, secret, "x" * 301):
        out = run(research_tools.HaskapWebSearchAction(query=q))
        assert out.is_error and "web_search was not run" in out.text
    assert backend.sent == [], "a refused query is never sent"
    ok = run(research_tools.HaskapWebSearchAction(query="httpx 0.28 compatible with python 3.13"))
    assert not ok.is_error and backend.sent == ["httpx 0.28 compatible with python 3.13"]
    rows = log.entries()
    refused = [x for x in rows if x["kind"] == "failure"]
    # Each refused query is on the record, with the role; a credential redacted.
    assert len(refused) == 3 and all(x["refused"] and x["role"] == "builder" for x in refused)
    assert "sk-proj-abcdefghijklmnopqrstuvwxyz0123456789ABCD" not in str(refused)
    [done] = [x for x in rows if x["kind"] == "search"]
    assert done["query"] == "httpx 0.28 compatible with python 3.13"


# ------------------------------------------------------------------ fetch is not search

# An agent with fetch_url but no web search cannot read a search engine's result page
# (refused and recorded) but reads a known page; an agent with web search may read one.
@pytest.mark.usefixtures("web_search_on")
def test_fetch_url_refuses_a_search_engines_results_to_an_agent_without_web_search(
        world, monkeypatch):
    fetched: list[str] = []

    # Records the URL and fails the fetch.
    def fake_fetch(url, **kw):
        fetched.append(url)
        raise research_tools.FetchError(url, "stand-in: nothing is fetched")

    monkeypatch.setattr(research_tools, "fetch", fake_fetch)
    serp = "https://www.google.com/search?q=httpx+latest+release"
    # Research on Auto for a local task: fetch_url, no web search.
    r = _research(world, _definition(world, planner=NOT_NEEDED))
    got = _call(r, Role.RND_COMPARE, agent="research", during=lambda h, s: s.update(
        serp=research_tools.FetchUrlExecutor(research_tools._setup(h))(
            research_tools.HaskapFetchUrlAction(url=serp)),
        page=research_tools.FetchUrlExecutor(research_tools._setup(h))(
            research_tools.HaskapFetchUrlAction(url="https://example.org/docs"))))
    assert got["web"] == {"fetch_url"}
    assert got["serp"].is_error and "search engine's results are a web search" in got["serp"].text
    # A known page is read as before; the result page never reached fetch.
    assert fetched == ["https://example.org/docs"]
    [row] = [x for x in ResearchLog(r.run_dir).entries() if x.get("kind") == "failure"
             and x.get("target") == serp]
    assert row["refused"] is True and row["tool"] == "fetch_url"
    # An agent with web search may read one.
    fetched.clear()
    r = _research(world, _definition(world, planner=SEARCH))
    _call(r, Role.BUILDER, agent="builder-a", during=lambda h, s: research_tools.FetchUrlExecutor(
        research_tools._setup(h))(research_tools.HaskapFetchUrlAction(url=serp)))
    assert fetched == [serp]


# ------------------------------------------------------------------ the agent's tools

# Giving a role a research handle adds exactly the two web tools to its agent.
@pytest.mark.parametrize("role", [Role.BUILDER, Role.BROWSER_ACCEPTANCE, Role.VISUAL_INSPECTOR,
                                  Role.SYNTHESIZER, Role.SECURITY_REVIEWER])
def test_a_role_given_web_search_holds_it_and_nothing_else_new(tmp_path, role):
    from pydantic import BaseModel

    from harness.agents import roles
    from harness.config import ModelSpec
    from harness.subscription.plan_role import _placeholder_llm

    # Minimal answer schema for building the agent.
    class Out(BaseModel):
        answer: str

    kw = {"browser": {"app_dir": str(tmp_path), "artifacts": str(tmp_path)}}
    kw["views"] = {"tiles": [], "artifacts": str(tmp_path), "limit": 1}

    # Returns: The tool names of the role's agent built with research.
    def tools(research):
        a = roles.build_agent(role=role, spec=ModelSpec(model=CLAUDE, api_key_env="X_KEY"),
                              response_schema=Out, usage_id="u", llm=_placeholder_llm(),
                              sandbox_root=tmp_path, research=research, **kw)
        return {t.name for t in a.tools}

    handle = research_tools.install(research_tools.ResearchSetup(
        log=ResearchLog(tmp_path, agent="a"), charge=lambda u, d: None,
        permit=lambda t, u: None, web=frozenset({"web_search", "fetch_url"})))
    try:
        without, given = tools(None), tools(handle)
    finally:
        research_tools.uninstall(handle)
    web = {research_tools.WEB_SEARCH_TOOL, research_tools.FETCH_URL_TOOL}
    assert not without & web
    assert given - without == web


# A required search with research Off names research as the restricted agent; profile
# mode asks for research's allowance alone, Enable also names the reviewers.
@pytest.mark.usefixtures("web_search_on")
def test_a_required_search_names_the_teams_own_off_agent_never_a_default_off_reviewer(world):
    ss.save_profile("research", "off")
    d = _definition(world, search_required=True)
    why = sp.required_unavailable(d["parameters"], rts=world["rts"])
    assert why is not None and why.code == sp.PROFILE_RESTRICTED and why.agent == "research"
    # The allowance asked for in profile mode is Research's alone; under
    # Enable the reviewers are named too, for the person to allow or not.
    assert [a["agent"] for a in sp.affected(d["parameters"])] == ["research"]
    on = _definition(world, search_required=True, search_mode="enable")
    assert [a["agent"] for a in sp.affected(on["parameters"])] == [
        "research", "security-reviewer", "design-reviewer"]
