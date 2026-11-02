# tests/planning/test_planner_search.py
# Purpose: Checks the Task Planner's web search in its conversation, before any run.
# Used by: pytest (scripts/run_tests.py collects it); its home and apis fixtures are also imported
#   by tests/planning/test_planner_fetch_sources.py.
# A turn is decided by the same policy as a run's agents: the Settings switch, then the profile's
# Auto / On / Off, Auto read from the person's words by the conservative rules. Routing is a
# run's (the planner runtime's own search, else a subscription helper), never paid; one search
# limit per conversation; every search on the turn's own record, shown as one line in the
# conversation; and the pages the answer cited go into the task's notes for the run. The turns
# take the production path (spec.metered_run and spec.advance through the SDK and the egress
# proxy) against the OpenAI API stand-in; the search behind Haskap's web_search is a stand-in
# backend (routing is checked separately on the real resolver). Nothing reaches a provider.

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

import pytest

from harness.agents import spec as spec_mod
from harness.config import load_config
from harness.decide import spec_session, ticket_doc
from harness.research import planner_search as ps
from harness.research import routes
from harness.research import run as research_run
from harness.research.search import Hit, SearchResult
from harness.runtime import search_settings as ss
from tests.support import chain_world as cw
from tests.support import team_world as tw

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
GPT = {"route": "openai", "model": "openai/gpt-5.6-terra"}
LATEST = "Which is the latest version of httpx? Pin it in requirements.txt."
REFACTOR = "Refactor src/export.py: split export() into two smaller functions."
PYPI = "https://pypi.org/project/httpx/"
GITHUB = "https://github.com/encode/httpx/releases"
TICKET = {"id": "T-1", "problem": "requirements.txt pins httpx 0.27; pin the latest release.",
          "expected_files": ["requirements.txt"],
          "definition_of_done": "1. requirements.txt pins httpx==0.28.1.",
          "acceptance_criteria": ["requirements.txt pins httpx==0.28.1"],
          "new_files": [], "new_symbols": [], "external_names": []}
SETUP = {"stack": ["implement", "independent-review"], "builders": 1, "rounds": 1,
         "delegation": False, "verification": ["requirements.txt pins httpx==0.28.1"],
         "explanation": "A one-line pin."}
READY = {"message": "done", "ready": True, "reply": "The task is written.", "ticket": TICKET,
         "setup": SETUP, "notes": f"httpx 0.28.1 is the latest release ({PYPI})."}


# Provides tmp_path as the configuration home (XDG_CONFIG_HOME under it) with the search
# settings and searched-count environment variables unset.
@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.delenv(ss.ENV, raising=False)
    monkeypatch.delenv(ps.SEARCHED_ENV, raising=False)
    return tmp_path


# Provides the provider API stand-ins (tests.support.chain_world.Apis), closed after the test.
@pytest.fixture
def apis(monkeypatch):
    srv = cw.Apis(monkeypatch)
    yield srv
    srv.close()


# Returns: A new conversation with objective as the person's first message, planned on the
#   OpenAI API model with a $0.50 allowance.
def _session(objective: str, **kw) -> spec_session.Session:
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective=objective,
                             planner={"model": GPT["model"], "route": "openai", "chain": [GPT],
                                      "allowance_usd": 0.5}, **kw)
    spec_session.append(s, "human", objective)
    return s


# Stand-in search backend behind Haskap's web_search: records each query and lists two pages
# (PyPI and the GitHub releases page) at no cost.
class Backend:

    name = label = "stand-in"
    max_cost_usd = 0.0
    last = None

    # Starts with no queries recorded.
    def __init__(self):
        self.queries: list[str] = []

    # Records the query. Returns: A SearchResult with the two pages.
    def search(self, query, limit):
        self.queries.append(query)
        return SearchResult(query=query, backend="stand-in", cost_usd=0.0, hits=(
            Hit(title="httpx 0.28.1 · PyPI", url=PYPI, snippet="Released 2026"),
            Hit(title="Releases · encode/httpx", url=GITHUB)))


# Runs one conversation turn on the production path (spec.metered_run with spec.advance) in a
# fresh repository under tmp, with Haskap's search routed to the Backend stand-in.
# Returns: The reloaded session and the Backend (its queries show what was searched).
# Side effects: Writes the repository, tickets and runs under tmp; patches chain routing and
#   SearchPolicy.backend_for.
def _turn(tmp: Path, monkeypatch, session, *, run_id="spec-turn-1"):
    from harness.agents import chain as chain_mod
    from tests.support.planner_world import routes as planner_routes

    rts = planner_routes("openai")
    monkeypatch.setattr(chain_mod, "routes_now", lambda: rts)
    backend = Backend()
    monkeypatch.setattr(research_run.SearchPolicy, "backend_for",
                        lambda self, conn, **k: (backend, {"connection": "claude-code",
                                                           "via": "helper"}))
    repo = tmp / "repo"
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "export.py").write_text("def export(rows):\n    return rows\n")
    (repo / "requirements.txt").write_text("httpx==0.27.0\n")
    tickets = tmp / "tickets"
    session.repo_path = str(repo)
    spec_session.save(session, tickets)
    cfg = load_config(CONFIG).model_copy(update={"repo_path": repo, "runs_root": tmp / "runs"})

    # Advances the conversation by one turn with the metered run's tracer and ledger.
    async def drive(tracer, ledger):
        return await spec_mod.advance(session=session, config=cfg, config_path=CONFIG,
                                      tickets_root=tickets, tracer=tracer, ledger=ledger)

    asyncio.run(spec_mod.metered_run(session=session, run_id=run_id, config=cfg,
                                     config_path=CONFIG, tickets_root=tickets, drive=drive))
    return spec_session.load(tickets, session.session_id), backend


# Returns: For each OpenAI request the stand-in received, the set of tool names it offered.
def _offered(apis) -> list[set[str]]:
    out = []
    for p in apis.posts("openai"):
        tools = p["body"].get("tools") or []
        out.append({t.get("name") or (t.get("function") or {}).get("name") for t in tools})
    return out


# Returns: The first OpenAI request body, as JSON text.
def _message(apis) -> str:
    return json.dumps(apis.posts("openai")[0]["body"])


# ------------------------------------------------------------------ the decision

# The decision follows the global switch, then the profile's mode, then the request (Auto), and
# records its reason; paid search is never enabled and the scope is the conversation.
@pytest.mark.parametrize("mode,enabled,objective,searches,reason", [
    ("auto", True, LATEST, True, "auto_task"),
    ("auto", True, REFACTOR, False, "auto_not_needed"),
    ("auto", True, "Is requests still compatible with urllib3 now?", True, "auto_task"),
    ("on", True, REFACTOR, True, "profile_on"),
    ("off", True, LATEST, False, "profile_off"),
    ("on", False, LATEST, True, "profile_on"),
])
def test_each_turn_is_decided_by_the_switch_then_the_profile_then_the_request(
        home, mode, enabled, objective, searches, reason):
    ss.save({"enabled": enabled})
    ss.save_profile("spec", mode)
    rec = ps.decide(_session(objective))
    assert rec["agents"]["spec"]["search"] is searches
    assert rec["agents"]["spec"]["reason"] == reason
    assert rec["paid_enabled"] is False and rec["scope"] == "conversation"
    assert ps.allowed(rec) is searches


# The Task Planner's profile defaults to Auto, and Auto reads only the person's messages, not the
# planner's own replies.
@pytest.mark.usefixtures("web_search_on")
def test_the_task_planner_is_auto_by_default_and_reads_only_the_persons_words(home):
    assert ss.current().mode_of("spec") == "auto"
    s = _session(REFACTOR)
    # The planner's own reply mentioning "latest" is not the person's request.
    spec_session.append(s, "spec", "Should I also check the latest httpx docs?")
    assert ps.allowed(ps.decide(s)) is False
    spec_session.append(s, "human", "Yes: which is the latest httpx release?")
    assert ps.allowed(ps.decide(s)) is True


# ------------------------------------------------------------------ the turn

# Auto on a latest-version request offers web_search and fetch_url, records the search on the
# turn's record and as one conversation line, and keeps only the cited page in the task's notes.
@pytest.mark.usefixtures("web_search_on")
def test_auto_on_a_latest_version_request_searches_records_it_and_hands_the_cited_page_on(
        home, apis, tmp_path, monkeypatch):
    apis.replies["openai"] = [{"tool": "web_search", "args": {"query": "httpx latest version"}},
                              {"tool": "finish", "args": READY}]
    s, backend = _turn(tmp_path, monkeypatch, _session(LATEST))
    assert s.status == "ready", (s.status, s.problems)
    first = _offered(apis)[0]
    assert {"web_search", "fetch_url"} <= first, first
    assert "WEB SEARCH: you may search the web" in _message(apis)
    assert backend.queries == ["httpx latest version"]
    # The turn's own record, beside its trace.
    run_dir = tmp_path / "runs" / "spec-turn-1"
    rows = [json.loads(x) for x in (run_dir / "research.jsonl").read_text().splitlines()]
    [row] = [r for r in rows if r["kind"] == "search"]
    assert (row["agent"], row["role"], row["query"], row["result_count"]) == (
        "spec", "spec", "httpx latest version", 2)
    # One line in the conversation.
    assert ps.turn_lines(run_dir) == [{"query": "httpx latest version", "results": 2,
                                       "route": "claude-code", "ok": True, "reason": ""}]
    # The page the answer cited (not the one it did not) is kept with the
    # conversation and named in the task's notes as untrusted.
    assert [w["url"] for w in s.web_sources] == [PYPI]
    notes = ticket_doc.parse(Path(s.ticket_path).read_text())[0].notes
    assert PYPI in notes and GITHUB not in notes
    assert "untrusted pages from the web" in notes and "(searched: httpx latest version; page not read)" in notes


# Auto on a refactor request offers no web tools, mentions no web search, records nothing and
# adds no web sources.
def test_auto_on_a_refactor_request_gives_no_web_tools_and_records_nothing(
        home, apis, tmp_path, monkeypatch):
    apis.replies["openai"] = [{"tool": "finish", "args": {
        **READY, "notes": "", "ticket": {**TICKET, "problem": "Split export() in two.",
                                         "expected_files": ["src/export.py"]}}}]
    s, backend = _turn(tmp_path, monkeypatch, _session(REFACTOR))
    assert not ({"web_search", "fetch_url"} & _offered(apis)[0])
    assert "WEB SEARCH" not in _message(apis)
    assert backend.queries == [] and s.web_sources == []
    assert not (tmp_path / "runs" / "spec-turn-1" / "research.jsonl").exists()
    assert "Web sources" not in ticket_doc.parse(Path(s.ticket_path).read_text())[0].notes


# On offers the web tools; Off on the profile offers none. The legacy global value is ignored.
@pytest.mark.parametrize("mode,enabled,offered", [("on", True, True), ("off", True, False),
                                                   ("on", False, True)],
                         ids=["on", "off", "legacy-global-off"])
def test_on_off_and_the_global_switch_decide_what_the_turn_is_given(
        home, apis, tmp_path, monkeypatch, mode, enabled, offered):
    ss.save({"enabled": enabled})
    ss.save_profile("spec", mode)
    apis.replies["openai"] = [{"tool": "finish", "args": {"message": "q", "ready": False,
                                                          "reply": "Which file?"}}]
    _turn(tmp_path, monkeypatch, _session(REFACTOR if mode == "on" else LATEST))
    assert bool({"web_search", "fetch_url"} & _offered(apis)[0]) is offered


# ------------------------------------------------------------------ the limit

# The search limit covers the whole conversation counted from its earlier turns' records: at the
# limit Haskap's search is refused before a session opens, and in a sandboxed turn the
# supervisor's count is used.
@pytest.mark.usefixtures("web_search_on")
def test_one_limit_for_the_whole_conversation_counted_from_its_earlier_turns(
        home, tmp_path, monkeypatch):
    ss.save({"limit_per_run": 2})
    runs = tmp_path / "runs"
    for rid, n in (("spec-a", 1), ("spec-b", 1)):
        (runs / rid).mkdir(parents=True)
        (runs / rid / "research.jsonl").write_text("".join(
            json.dumps({"kind": "search", "agent": "spec", "query": f"q{i}", "results": []}) + "\n"
            for i in range(n)))
    s = _session(LATEST, run_ids=["spec-a", "spec-b", "spec-c"])
    assert ps.searched_before(runs, s, "spec-c") == 2
    r = ps.research_for(s, runs_root=runs, run_id="spec-c")
    assert (r.policy.counter.limit, r.policy.counter.used, r.policy.counter.left) == (2, 2, 0)
    # Its own runtime is granted nothing more, and Haskap's search is refused
    # before anything is sent (the helper's session is never opened).
    rts = tw.routes(monkeypatch, connected=("claude-code", "openai"))
    r.policy.rts = rts
    opened: list = []
    r.policy.session = lambda **k: opened.append(k)
    assert r.policy.own_grant("claude-code") is None
    from harness.research.tools import (
        HaskapWebSearchAction,
        WebSearchExecutor,
        _setup,
        uninstall,
    )

    handle, _ctx = r.install(web=research_run.WEB_TOOLS, label="spec", stage="spec",
                             role="spec", ledger=None)
    try:
        out = WebSearchExecutor(_setup(handle))(HaskapWebSearchAction(query="httpx latest"))
    finally:
        uninstall(handle)
    assert out.is_error and opened == []
    [fail] = [x for x in (runs / "spec-c" / "research.jsonl").read_text().splitlines()
              if '"failure"' in x]
    assert json.loads(fail)["failure"] == "limit"
    # Inside a sandboxed turn, the supervisor's count is the one used.
    monkeypatch.setenv(ps.SEARCHED_ENV, "1")
    assert ps.research_for(s, runs_root=runs, run_id="spec-c").policy.counter.used == 1


# ------------------------------------------------------------------ routing

# Routing is the planner runtime's own search, else a subscription helper, never paid; the turn's
# broker may grant only the planner's connections, and none with the profile Off.
@pytest.mark.usefixtures("web_search_on")
def test_routing_is_the_planners_own_search_else_a_subscription_helper_never_paid(
        home, monkeypatch):
    ss.save({"paid_enabled": True})
    rts = tw.routes(monkeypatch, connected=("claude-code", "openai", "kimi"))
    s = _session(LATEST)
    r = ps.research_for(s, runs_root=Path("/nonexistent"), run_id="x")
    r.policy.rts = rts
    own = r.policy.resolve("claude-code")
    assert own.ok and own.via == routes.OWN
    helper = r.policy.resolve("openai")
    assert helper.ok and helper.via == routes.HELPER and helper.route.connection == "claude-code"
    # Paid search is never offered before a run, whatever Settings say.
    assert r.policy.paid_approved is False and r.policy.selection.connection == ""
    # What the turn's broker may grant: the planner's connections, as a run's.
    params = {"agents": {"spec": {"profile": "spec", "parent": None,
                                  "chain": [{"route": "openai", "model": GPT["model"]}]}},
              **ps.parameters(ps.decide(s))}
    assert research_run.research_agents(params) == ["spec"]
    grants, helpers = routes.broker_grants(params, rts=rts)
    assert grants == {"claude-code"} and helpers
    ss.save_profile("spec", "off")
    off = {**params, **ps.parameters(ps.decide(s))}
    assert routes.broker_grants(off, rts=rts) == (set(), set())


# The conversation's search keeps Settings' Strict search limits as a run does: its record
# and policy say strict; GPT-5.5's own hosted search (best effort) is refused for a helper
# turn on a model that asks Haskap's hook; a Codex or Kimi Code session is opened strict
# (the hook start check). With strict limits off in Settings the hosted search is its own
# again. The runtimes' own behaviour: tests/subscriptions/test_search_strict.py.
@pytest.mark.usefixtures("web_search_on")
def test_the_conversations_search_keeps_strict_search_limits_as_settings_say(home, monkeypatch):
    from harness.research import tools as research_tools
    from harness.subscription import plan_role

    rts = tw.routes(monkeypatch, connected=("chatgpt", "kimi-code", "claude-code"))
    s = _session(LATEST)
    assert ps.decide(s)["strict"] is True
    r = ps.research_for(s, runs_root=home / "runs", run_id="x")
    r.policy.rts = rts
    assert r.policy.strict is True
    hosted = r.policy.resolve("chatgpt", "gpt-5.5")
    assert hosted.ok and hosted.via == routes.HELPER
    assert r.policy.own_grant("chatgpt", "gpt-5.5") is None
    handle, _ctx = r.install(web=research_run.WEB_TOOLS, label="spec", stage="spec",
                             role="spec", ledger=None)
    try:
        for conn, model in (("chatgpt", "gpt-5.6-terra"), ("kimi-code", "kimi-code/kimi-for-coding")):
            own, cap = research_tools.native_grant(handle, conn, model)
            assert cap and plan_role._search_args(own, conn).get("search_strict") is True, conn
    finally:
        research_tools.uninstall(handle)
    ss.save({"strict": False})
    loose = ps.research_for(s, runs_root=home / "runs", run_id="y")
    loose.policy.rts = rts
    assert loose.policy.strict is False
    assert loose.policy.resolve("chatgpt", "gpt-5.5").via == routes.OWN


# cli._planner_search hands the turn the search parameters, the settings and the conversation's
# earlier search count; with the profile Off it hands no parameters.
@pytest.mark.usefixtures("web_search_on")
def test_the_supervisor_hands_the_turn_the_settings_and_the_conversations_count(
        home, tmp_path, monkeypatch):
    from harness import cli

    tickets, runs = tmp_path / "tickets", tmp_path / "runs"
    (runs / "spec-a").mkdir(parents=True)
    (runs / "spec-a" / "research.jsonl").write_text(
        json.dumps({"kind": "search", "agent": "spec", "query": "q", "results": []}) + "\n")
    s = _session(LATEST, run_ids=["spec-a"])
    spec_session.save(s, tickets)
    cfg = load_config(CONFIG).model_copy(update={"runs_root": runs})
    args = argparse.Namespace(tickets_root=str(tickets), session_id=s.session_id, _config=cfg)
    params, env = cli._planner_search(args)
    assert params[ps.MARK] is True and params["search_policy"]["agents"]["spec"]["search"]
    assert env[ps.SEARCHED_ENV] == "1" and "enabled" not in json.loads(env[ss.ENV])
    ss.save_profile("spec", "off")
    params, env = cli._planner_search(args)
    assert params == {} and ss.ENV in env


# ------------------------------------------------------------------ the page

# Only the Task Planner (not the splitter or Designer) has the search control; saving its mode
# starts no search.
def test_the_task_planner_has_the_control_and_the_splitter_and_designer_do_not(
        home, monkeypatch):
    from harness.research import helper_search, search
    from harness.ui import search_settings_view as view

    started: list = []
    for mod in (search, helper_search):
        for name in dir(mod):
            cls = getattr(mod, name)
            if isinstance(cls, type) and cls.__module__ == mod.__name__ and "search" in vars(cls):
                monkeypatch.setattr(cls, "search", lambda *a, **k: started.append(a))
    capable = view.capable_profiles()
    assert "spec" in capable
    assert not {"planner", "designer"} & capable
    tw.routes(monkeypatch, connected=("claude-code",))
    code, _out = view.save_profile({"profile": "spec", "mode": "on"})
    assert code == 200 and ss.current().mode_of("spec") == "on"
    assert started == [], "saving starts no search"


# turn_lines turns the turn's research record into one line per planner search or failure
# (whitespace collapsed, other agents left out), and the page renders them.
def test_the_conversation_shows_each_search_as_one_line_from_the_turns_record(tmp_path):
    run_dir = tmp_path / "spec-1"
    run_dir.mkdir()
    rows = [{"kind": "search", "agent": "spec", "query": "httpx  latest\nversion",
             "result_count": 3, "connection": "chatgpt", "results": []},
            {"kind": "failure", "agent": "spec", "tool": "web_search", "target": "pydantic 3",
             "reason": "this run's search limit (2) is used up", "failure": "limit"},
            {"kind": "search", "agent": "research", "query": "not the planner's", "results": []}]
    (run_dir / "research.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert ps.turn_lines(run_dir) == [
        {"query": "httpx latest version", "results": 3, "route": "chatgpt", "ok": True,
         "reason": ""},
        {"query": "pydantic 3", "results": 0, "route": "", "ok": False,
         "reason": "this run's search limit (2) is used up"}]
    page = (ROOT / "harness/ui/index.html").read_text()
    assert "'Searched: ' + q.query" in page and "searches: a2.searches" in page


# The evidence block lists at most MAX_SOURCES pages and strips markup from listing titles; an
# empty list gives an empty block.
def test_the_evidence_block_is_bounded_and_strips_markup_from_page_titles():
    block = ps.evidence_block([{"url": f"https://e.org/{i}", "title": "<b>t</b> [x]`\n",
                                "query": "q"} for i in range(20)])
    lines = block.splitlines()
    assert len(lines) == 1 + ps.MAX_SOURCES
    assert lines[1] == "- https://e.org/0 — search listing title, not the page's: t x (searched: q; page not read)"
    assert ps.evidence_block([]) == ""


# ------------------------------------------------------------------ the supervisor

# Runs cli._enter_sandbox for one conversation turn on an OpenAI API model with the sandbox
# stubbed, optionally after an earlier turn that made prior searches.
# Returns: The environment the supervisor gave the sandboxed turn, the brokers it started (their
#   allowed and search grants) and the searched count it passed on.
# Side effects: Patches the plan broker, the sandbox and the credential secrets; writes tickets
#   and runs under tmp_path.
def _supervised(monkeypatch, tmp_path, objective, *, prior=0):
    from harness import cli
    from harness.runtime import credentials, sandbox
    from harness.subscription import broker as plan_broker

    tickets, repo = tmp_path / "tickets", tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    s = _session(objective)
    if prior:
        # An earlier turn of the conversation that searched.
        earlier = tmp_path / "runs" / "earlier"
        earlier.mkdir(parents=True)
        (earlier / "research.jsonl").write_text("".join(
            json.dumps({"kind": "search", "agent": "spec", "query": f"q{i}", "results": []})
            + "\n" for i in range(prior)))
        s.run_ids.append(earlier.name)
    spec_session.save(s, tickets)
    monkeypatch.setattr(credentials, "_SECRETS", {**credentials._SECRETS,
                                                  "OPENAI_API_KEY": "sk-openai-test"})
    got: dict = {"brokers": [], "env": {}}

    # Stand-in plan broker that records the grants it was started with.
    class Broker:
        # Records the allowed and search grants.
        def __init__(self, path, private_tmp, roots, **kw):
            got["brokers"].append({"allowed": set(kw["allowed"]), "search": set(kw["search"])})
            self.search_budget = None

        # Does nothing.
        def stop(self):
            pass

    real_start = plan_broker._supervise_chains

    # Wraps the real _supervise_chains so the searched count passed to the broker start is recorded.
    def chains(definition, settled=frozenset()):
        env, refusal, start = real_start(definition, settled)

        # Records the searched count, then starts the real broker.
        def counted(private_tmp, roots, *, searched=0):
            got["searched"] = searched
            return start(private_tmp, roots, searched=searched)

        return env, refusal, (counted if start else None)

    monkeypatch.setattr(plan_broker, "_supervise_chains", chains)
    monkeypatch.setattr(plan_broker, "Broker", Broker)
    monkeypatch.setattr(sandbox, "verify", lambda: ["not contained"])
    monkeypatch.setattr(sandbox, "available", lambda: (True, ""))

    # Stand-in for sandbox.run_supervised: records the environment, including what the turn's
    # services add, and stops the services. Returns: 0.
    def run_supervised(argv, binds, *, env_extra=None, services=None, **kw):
        import shutil
        import tempfile

        got["env"] = dict(env_extra or {})
        if services is not None:
            private = Path(tempfile.mkdtemp(prefix="pv-"))
            try:
                extra, stop = services(private)
                got["env"].update(extra)
                stop()
            finally:
                shutil.rmtree(private, ignore_errors=True)
        return 0

    monkeypatch.setattr(sandbox, "run_supervised", run_supervised)
    args = cli.build_parser().parse_args([
        "--config", str(CONFIG), "--tickets-root", str(tickets), "--repo", str(repo),
        "spec-turn", "--session-id", s.session_id, "--max-turns", "1"])
    # Where the conversation's turns are recorded (the supervisor reads them).
    args._config = load_config(CONFIG).model_copy(update={"runs_root": tmp_path / "runs"})
    assert cli._enter_sandbox(args, ["spec-turn"]) == 0
    return got


# A searching turn on an API model gets a broker for its helper search on the Claude subscription
# only, the conversation's earlier search count and its own API key; a non-searching turn gets
# no broker.
@pytest.mark.usefixtures("web_search_on")
@pytest.mark.toolchain
def test_a_searching_turn_on_an_api_model_gets_a_broker_for_its_helper_search_only(
        home, tmp_path, monkeypatch):
    from harness.subscription import broker as plan_broker

    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    tw.routes(monkeypatch, connected=("openai", "claude-code"))
    monkeypatch.setattr(plan_broker, "_route_refusal", lambda route: "")
    got = _supervised(monkeypatch, tmp_path, LATEST, prior=2)
    env = got["env"]
    assert env.get("HASKAP_PLAN_SOCKET") and json.loads(env[routes.GRANTS_ENV]) == ["claude-code"]
    assert json.loads(env[ss.ENV])["profiles"] == {}
    # The conversation's earlier searches: handed to the turn, and the
    # broker's shared budget starts from them.
    assert env[ps.SEARCHED_ENV] == "2" and got["searched"] == 2
    [b] = got["brokers"]
    # The broker may open the helper's search session on the Claude
    # subscription, and nothing else; the turn keeps its own API key.
    assert b["search"] == {"claude-code"} and b["allowed"] and all(
        p == "claude-code" for p, _m in b["allowed"])
    assert env.get("OPENAI_API_KEY") == "sk-openai-test"
    # A turn that does not search gets no broker.
    got = _supervised(monkeypatch, tmp_path / "refactor", REFACTOR)
    assert got["brokers"] == [] and "HASKAP_PLAN_SOCKET" not in got["env"]
