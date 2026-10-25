# tests/research_vision/test_search_route.py
# Purpose: Checks web search routing and limits: one run limit shared by every agent and
#   route, counted once and never omitted; paid search only when selected, approved and
#   capped; provider refusals per sign-in and runtime version; Codex's cached and live
#   search; the run's kept permissions where search is granted.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The run limit holds across helpers, paid search, composed loops, resumes and
# retries. Stand-ins only (sessions in this process, a local paid-search
# endpoint): nothing leaves the machine. The pinned runtimes are tested in
# tests/subscriptions/test_search_runtime_results.py.

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from harness.research import evidence, refusals, routes, search_usage
from harness.research import helper_search as hs
from harness.research import run as research_run
from harness.research.tools import (
    HaskapWebSearchAction,
    WebSearchExecutor,
    install,
    note_native,
    uninstall,
)
from harness.subscription import search_cap
from tests.research_vision.test_search_routes import (
    ITEM,
    _rows,
    _setup,
    rts_of,
    session_factory,
)

ANSWER = {"status": "completed", "usage": {"inputTokens": 50, "outputTokens": 9},
          "requests": 2, "text": "1. Haskap https://example.org/haskap"}


# ------------------------------------------------------------------ one run limit, shared

# 32 searches started at once from eight sessions take exactly the run's five, and every
# stopped session says it was the run's limit.
def test_agents_searching_at_once_never_pass_the_runs_limit_together():
    counter = hs.SearchCounter(limit=5)
    sessions = [search_cap.Allowance(None, counter) for _ in range(8)]
    go = threading.Barrier(8 * 4)
    got: list[bool] = []
    lock = threading.Lock()

    # Waits at the barrier, then starts one search and records whether it was allowed.
    def search(a, i):
        go.wait()
        ok = a.start(f"call-{id(a)}-{i}")
        with lock:
            got.append(ok)

    threads = [threading.Thread(target=search, args=(a, i)) for a in sessions for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert got.count(True) == 5 and counter.used == 5 and counter.left == 0
    # Each refusal says it was the run's searches, not the session's own cap.
    stopped = [a for a in sessions if a.stopped]
    assert stopped and all(a.why == "run" for a in stopped)
    assert sum(len(a.taken) for a in sessions) == 5


# A native search taken from the run's counter as it started is not counted again when
# noted, while one a broker took from its own counter is counted here.
def test_a_search_taken_from_the_runs_counter_is_counted_once(monkeypatch, tmp_path):
    rts = rts_of(monkeypatch)
    setup, policy = _setup(tmp_path, rts, {"search_limit": 4}, connection="claude-code")
    handle = install(setup)
    try:
        allowance = search_cap.Allowance(4, policy.counter)
        assert allowance.start(ITEM["id"])
        mine = allowance.stamp(dict(ITEM))
        assert mine["budget"] == policy.counter.token and policy.counter.used == 1
        note_native(handle, mine, "claude-code")
        assert policy.counter.used == 1, "taken as it started; not counted again"
        # One a sandboxed run's broker took from its own counter: counted here.
        other = {**ITEM, "id": "ws2", "budget": "brokers-token"}
        note_native(handle, other, "claude-code")
        assert policy.counter.used == 2
    finally:
        uninstall(handle)
    rows = [r for r in _rows(tmp_path) if r["kind"] == "search"]
    assert len(rows) == 2 and all(r["usage"]["searches"] == 1 for r in rows)
    assert search_usage.of_run(tmp_path)["used"] == 2


# A helper session that could not open, or a helper turn that ran no search, counts
# nothing; one that searched counts once.
@pytest.mark.usefixtures("web_search_on")
def test_a_helper_search_that_sent_nothing_is_not_one_of_the_runs_searches(monkeypatch, tmp_path):
    from harness.subscription import classify
    from harness.subscription.broker import PlanSessionError

    rts = rts_of(monkeypatch)
    # The helper session could not open: nothing was sent.
    session, _ = session_factory(raises=PlanSessionError(classify.Failure(
        classify.AUTH, "the Claude sign-in has ended")))
    setup, policy = _setup(tmp_path, rts, {"search_connection": "claude-code", "search_limit": 2},
                           session)
    out = WebSearchExecutor(setup)(HaskapWebSearchAction(query="haskap"))
    assert out.is_error and policy.counter.used == 0
    # The helper turn ran no search at all: none counted either.
    session, _ = session_factory(items=[], result=ANSWER)
    setup.policy.session = session
    out = WebSearchExecutor(setup)(HaskapWebSearchAction(query="haskap"))
    assert out.is_error and "ran no search" in out.text and policy.counter.used == 0
    # One that searched is counted, once.
    session, _ = session_factory(items=[ITEM], result=ANSWER)
    setup.policy.session = session
    assert not WebSearchExecutor(setup)(HaskapWebSearchAction(query="haskap")).is_error
    assert policy.counter.used == 1
    assert search_usage.of_run(tmp_path)["used"] == 1


# A search that failed after sending is counted, one refused before sending is not, and
# one stopped as sent is recorded as possibly sent.
def test_a_search_that_used_quota_and_then_failed_is_counted_and_one_never_sent_is_not(
        monkeypatch, tmp_path):
    rts = rts_of(monkeypatch)
    setup, policy = _setup(tmp_path, rts, {"search_limit": 9}, connection="claude-code")
    handle = install(setup)
    try:
        failed = {**ITEM, "id": "f1", "status": "failed", "text": "",
                  "error": {"message": "Anthropic's web search failed: unavailable"}}
        note_native(handle, failed, "claude-code")
        refused_first = search_cap.limit_item({"id": "l1", "query": "q"}, 1, asked=True)
        stopped_as_sent = search_cap.limit_item({"id": "l2", "query": "q"}, 1)
        note_native(handle, refused_first, "claude-code")
        note_native(handle, stopped_as_sent, "claude-code")
    finally:
        uninstall(handle)
    assert policy.counter.used == 1
    t = search_usage.of_run(tmp_path)
    assert (t["used"], t["failed_after_sending"], t["not_sent"], t["possibly_sent"]) == (1, 1, 1, 1)
    assert t["plan_units"] == "unknown"
    rows = _rows(tmp_path)
    assert [r["usage"].get("sent") for r in rows if r.get("failure") == "limit"] == [
        False, "unknown"]


# Creates a run directory with a run_start record and research rows.
# Returns: Its path.
def _run(root: Path, rid: str, rows: list[dict], resumed_from: str = "") -> Path:
    d = root / rid
    d.mkdir(parents=True)
    (d / "audit.jsonl").write_text(json.dumps({"event": "run_start",
                                               "resumed_from": resumed_from}) + "\n")
    (d / "research.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return d


# Returns: A confirmed one-search research row on connection conn for agent.
def _search_row(conn: str, agent: str = "research", **usage) -> dict:
    return {"kind": "search", "agent": agent, "query": "q", "connection": conn, "results": [],
            "usage": {"searches": 1, "confirmed": True, **usage}}


# A composed run has one search total across its loops; a resume starts with its
# lineage's searches used, so only what is left of the limit is sent.
@pytest.mark.usefixtures("web_search_on")
def test_a_resumed_run_starts_with_what_its_earlier_runs_used_and_a_composed_run_has_one_total(
        monkeypatch, tmp_path):
    root = tmp_path / "runs"
    # The first run: two loops (research, then a builder's research), one
    # search that failed after it was sent, one refused before sending.
    _run(root, "run-a", [
        _search_row("claude-code"), _search_row("claude-code", agent="builder-a of c1"),
        {"kind": "failure", "tool": "web_search", "target": "q", "failure": "failed",
         "connection": "chatgpt", "usage": {"searches": 1, "confirmed": True}},
        {"kind": "failure", "tool": "web_search", "target": "q", "failure": "limit",
         "usage": {"searches": 0, "sent": False}}])
    _run(root, "run-b", [_search_row("glm-coding")], resumed_from="run-a")
    assert search_usage.of_run(root / "run-a")["used"] == 3
    assert search_usage.of_run(root / "run-a")["by_connection"] == {"claude-code": 2,
                                                                     "chatgpt": 1}
    assert search_usage.of_lineage(root / "run-b")["used"] == 4
    assert search_usage.before(root, "run-b") == 4 and search_usage.before(root, "") == 0
    # A resume of run-b, limit 5: one search left, whatever its agents do.
    rts = rts_of(monkeypatch)
    policy = research_run.policy_for(
        {"parameters": {"search_connection": "claude-code", "search_limit": 5}},
        None, prior=search_usage.before(root, "run-b"))
    assert policy.counter.used == 4 and policy.counter.left == 1
    session, opened = session_factory(items=[ITEM], result=ANSWER)
    policy.rts, policy.session = rts, session
    from harness.research.records import ResearchLog
    from harness.research.tools import ResearchSetup

    setup = ResearchSetup(log=ResearchLog(tmp_path / "run-c", agent="research"),
                          charge=lambda u, d: None, permit=lambda t, u: None,
                          web=frozenset({"web_search"}), policy=policy, connection="kimi")
    assert not WebSearchExecutor(setup)(HaskapWebSearchAction(query="one")).is_error
    out = WebSearchExecutor(setup)(HaskapWebSearchAction(query="two"))
    assert out.is_error and "limit (5) is used up" in out.text
    assert len(opened) == 1, "the search past the limit was never sent"


# ------------------------------------------------------------------ paid search (stand-in)

# Function-scoped fixture: Kimi Platform search on a local stand-in with paid search
# enabled in Settings.
# Returns: (make, the stand-in), where make(params) sets up a research call as a run
#   does and returns its setup, policy and ledger; the stand-in is shut down afterwards.
@pytest.fixture
def paid(monkeypatch, tmp_path):
    from harness.record.budget import Ledger
    from harness.research.search import KimiSearch
    from harness.runtime import search_settings
    from tests.support import research_standin

    web = research_standin.start()
    web.search_mode = "results"
    rts = rts_of(monkeypatch)
    # Paid search may be chosen for a run (Settings → Web search); each run
    # below still needs its own selection, approval and cap.
    search_settings.save({"paid_enabled": True})

    # Sets up one research call with a Kimi Platform researcher, the paid backend, the
    # given run parameters and a ledger (carrying prior_usd when set).
    # Returns: (the research setup, the policy, the ledger).
    def make(params: dict, *, ledger=None, prior_usd: float = 0.0):
        backend = KimiSearch(research_standin.KEY, base_url=web.base + "/v1")
        policy = research_run.policy_for({"parameters": {
            "agents": {"research": {"profile": "research", "chain": [
                {"route": "kimi", "model": "kimi/kimi-k3"}]}}, **params}}, backend)
        policy.rts = rts
        ledger = ledger or Ledger(run_usd_ceiling=float(params.get("run_usd") or 0))
        if prior_usd:
            ledger.carry({"usd": prior_usd})
        rr = research_run.RunResearch(run_dir=tmp_path / "run", roles={}, backend=backend,
                                      policy=policy)
        handle, ctx = rr.install(web=frozenset({"web_search"}), label="research",
                                 stage="compare", role="rnd_compare", ledger=ledger)
        ctx["call_id"] = "call-1"
        from harness.research.tools import _SETUPS

        setup = _SETUPS[handle]
        setup.connection = "kimi"
        return setup, policy, ledger

    yield make, web
    web.shutdown()


# Returns: How many paid search requests the stand-in received.
def _paid_sent(web) -> int:
    return sum(1 for s in web.seen if s["path"].endswith("/tools/search"))


# When the selected subscription search is turned off, or nothing is selected, paid
# search is not used in its place even when approved and capped.
def test_paid_search_is_never_a_fallback_for_a_subscription_that_cannot_search(paid, monkeypatch):
    make, web = paid
    from harness import providers
    from harness.providers import accounts

    # Claude selected, but turned off: refused; the paid search is approved,
    # capped and its key works, and is still not used in its place.
    setup, policy, _ = make({"search_connection": "claude-code", "allowance_approved": True,
                             "run_usd": 5.0})
    policy.rts = rts_of(monkeypatch, **{"claude-code": accounts._off(
        providers.adapter("claude-code"))})
    out = WebSearchExecutor(setup)(HaskapWebSearchAction(query="haskap"))
    assert out.is_error and "turned off" in out.text and _paid_sent(web) == 0
    # Not selected at all: a Kimi Platform researcher is not put on it either.
    setup, _, _ = make({"allowance_approved": True, "run_usd": 5.0})
    assert WebSearchExecutor(setup)(HaskapWebSearchAction(query="haskap")).is_error
    assert _paid_sent(web) == 0


# Paid search is refused without approval; selected, approved and capped it runs once,
# is charged $0.002 and is recorded as paid.
@pytest.mark.usefixtures("web_search_on")
def test_paid_search_runs_only_selected_approved_and_capped_and_counts_once(paid, tmp_path):
    make, web = paid
    for params in ({"search_connection": "kimi"},                                 # no approval
                   {"search_connection": "kimi", "allowance_approved": 0, "run_usd": 5.0}):
        setup, _, _ = make(params)
        assert WebSearchExecutor(setup)(HaskapWebSearchAction(query="haskap")).is_error
    assert _paid_sent(web) == 0
    setup, policy, ledger = make({"search_connection": "kimi", "allowance_approved": True,
                                  "run_usd": 5.0})
    out = WebSearchExecutor(setup)(HaskapWebSearchAction(query="haskap"))
    assert not out.is_error, out.text
    assert _paid_sent(web) == 1 and policy.counter.used == 1
    assert ledger.usd == pytest.approx(0.002)
    [row] = [r for r in _rows(tmp_path / "run") if r["kind"] == "search"]
    assert (row["via"], row["billing"], row["executes"]) == ("paid", "api", "haskap")
    t = search_usage.of_run(tmp_path / "run")
    assert t["used"] == 1 and t["paid_usd"] == pytest.approx(0.002)


# A retry past the approved cap and a resume carrying what was spent are refused before
# sending, and kept permissions with paid search off never pay.
@pytest.mark.usefixtures("web_search_on")
def test_retries_and_resumes_cannot_spend_past_the_approved_cap(paid):
    make, web = paid
    # A cap that holds one search: the retry after it is refused before it is sent.
    setup, policy, _ledger = make({"search_connection": "kimi", "allowance_approved": True,
                                   "run_usd": 0.003})
    assert not WebSearchExecutor(setup)(HaskapWebSearchAction(query="one")).is_error
    out = WebSearchExecutor(setup)(HaskapWebSearchAction(query="one"))
    assert out.is_error and "left" in out.text and _paid_sent(web) == 1
    # The run limit is not spent by a search that was refused before it was sent.
    assert policy.counter.used == 1
    # A resume carries what the run spent: nothing left, nothing sent.
    setup, _, _ = make({"search_connection": "kimi", "allowance_approved": True,
                        "run_usd": 0.003}, prior_usd=0.002)
    assert WebSearchExecutor(setup)(HaskapWebSearchAction(query="two")).is_error
    assert _paid_sent(web) == 1
    # A run whose kept permissions do not turn paid search on: never paid,
    # whatever its approval says.
    setup, policy, _ = make({"search_connection": "kimi", "allowance_approved": True,
                             "run_usd": 5.0, "search_policy": {
                                 "version": 1, "global": True, "paid_enabled": False,
                                 "agents": {"research": {"search": True, "fetch": True}}}})
    assert policy.paid_approved is False
    assert WebSearchExecutor(setup)(HaskapWebSearchAction(query="three")).is_error
    assert _paid_sent(web) == 1


# ------------------------------------------------------------------ provider refusals

# A refusal applies to the sign-in and runtime version it was recorded for; another
# account or a new version is available, and a confirmed search is confirmed for that
# sign-in only.
def test_a_refusal_is_kept_for_its_sign_in_and_runtime_version_only(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    who = {"id": "account-one"}
    monkeypatch.setattr(refusals, "signin_of", lambda c: who["id"])
    rts = rts_of(monkeypatch)
    assert routes.route_for("chatgpt", rts).status == routes.AVAILABLE
    # Offered by its runtime, never confirmed: not said to work.
    assert routes.route_for("chatgpt", rts).view()["confirmed"] is False
    refusals.record("chatgpt", "http 401 Unauthorized: not authorized for the requested operation")
    r = routes.route_for("chatgpt", rts)
    assert r.status == routes.REFUSED and "not authorized" in r.reason and r.view()["check_again"]
    # Another account, or the same one signed in again under another plan:
    # the refusal was for the earlier authorization only.
    who["id"] = "account-two"
    assert routes.route_for("chatgpt", rts).status == routes.AVAILABLE
    who["id"] = "account-one"
    assert routes.route_for("chatgpt", rts).status == routes.REFUSED
    # A new pinned runtime version: not assumed either.
    monkeypatch.setattr(refusals, "runtime_of", lambda c: ("Codex", "0.161.0"))
    assert routes.route_for("chatgpt", rts).status == routes.AVAILABLE
    # A search that went through: confirmed for this sign-in and version.
    refusals.confirm("chatgpt")
    assert routes.route_for("chatgpt", rts).view()["confirmed"] is True
    who["id"] = "account-three"
    assert routes.route_for("chatgpt", rts).view()["confirmed"] is False


# signin_of gives a 16-character identity that changes with the plan, and nothing when
# not connected.
def test_signin_of_names_the_account_and_plan_and_never_a_secret(monkeypatch):
    from harness.subscription import store

    monkeypatch.setattr(store, "public", lambda p: {
        "connected": True, "email": "a@example.org", "plan": "plus", "connected_at": 1.0})
    one = refusals.signin_of("chatgpt")
    monkeypatch.setattr(store, "public", lambda p: {
        "connected": True, "email": "a@example.org", "plan": "pro", "connected_at": 1.0})
    two = refusals.signin_of("chatgpt")
    assert one and two and one != two and len(one) == 16
    monkeypatch.setattr(store, "public", lambda p: {"connected": False})
    assert refusals.signin_of("chatgpt") == ""


# ------------------------------------------------------------------ cached and live (Codex)

# Codex's search mode is cached by default and live for a required search; the record,
# the handed-on evidence and Activity say which.
@pytest.mark.usefixtures("web_search_on")
def test_codex_searches_live_pages_only_where_the_run_needs_current_evidence(monkeypatch, tmp_path):
    rts = rts_of(monkeypatch)
    from harness.subscription import codex_runtime

    cached = codex_runtime.config_args(base_url="http://127.0.0.1:9", catalog=Path("c"), mcp=None,
                                       search=True)
    live = codex_runtime.config_args(base_url="http://127.0.0.1:9", catalog=Path("c"), mcp=None,
                                     search=True, search_mode="live")
    off = codex_runtime.config_args(base_url="http://127.0.0.1:9", catalog=Path("c"), mcp=None,
                                    search=False, search_mode="live")
    assert 'web_search="cached"' in cached and 'web_search="live"' in live
    assert 'web_search="disabled"' in off
    # The record says which: a required search's helper turn on Codex is live.
    for required, mode in ((False, "cached"), (True, "live")):
        session, opened = session_factory(
            items=[{"type": "webSearch", "id": "w", "query": "q", "status": "completed",
                    "action": {"type": "search", "query": "q"},
                    "results": [{"title": "T", "url": "https://example.org/t"}]}],
            result=ANSWER)
        d = tmp_path / mode
        setup, _ = _setup(d, rts, {"search_connection": "chatgpt", "search_required": required},
                          session)
        assert not WebSearchExecutor(setup)(HaskapWebSearchAction(query="q")).is_error
        assert opened[0].get("search_mode", "cached") == mode
        [row] = _rows(d)
        assert row["mode"] == mode and row["connection"] == "chatgpt"
        [found] = evidence.searches(d)
        assert found["freshness"] == routes.FRESHNESS_WORDS[mode]
        assert routes.FRESHNESS_WORDS[mode] in "\n".join(evidence.untrusted_block([found]))
        from harness.ui import search_activity

        [line] = search_activity.lines(d)
        assert ("(cached index)" if mode == "cached" else "(live)") in line["text"]


# ------------------------------------------------------------------ provenance

# A helper search's record names the connection, the runtime with its version, and the
# model that ran it.
@pytest.mark.usefixtures("web_search_on")
def test_a_helper_searchs_record_names_the_connection_runtime_and_model_that_ran_it(
        monkeypatch, tmp_path):
    rts = rts_of(monkeypatch)
    session, _ = session_factory(items=[ITEM], result=ANSWER)
    setup, _ = _setup(tmp_path, rts, {"search_connection": "claude-code"}, session)
    assert not WebSearchExecutor(setup)(HaskapWebSearchAction(query="haskap")).is_error
    [row] = _rows(tmp_path)
    assert (row["connection"], row["via"], row["runtime"]) == ("claude-code", "helper",
                                                               "Claude Code")
    assert row["runtime_version"] and row["model"] == "anthropic/claude-haiku-5-5"


# ------------------------------------------------------------------ the run's permissions

# Returns: A kept search policy record with each named agent's search On or Off.
def _kept(**agents) -> dict:
    return {"version": 1, "global": True, "mode": "profile", "paid_enabled": False, "limit": 7,
            "agents": {a: {"search": on, "fetch": True, "profile": "research",
                           "reason": "profile_on" if on else "profile_off"}
                       for a, on in agents.items()}}


# The kept permissions decide the broker's grants, the run's limit and the run's
# research tools.
@pytest.mark.usefixtures("web_search_on")
def test_the_kept_permissions_decide_who_is_granted_search(monkeypatch):
    from tests.support import team_world as tw

    rts = rts_of(monkeypatch)
    params = {"agents": {"research": {"profile": "research",
                                      "chain": [tw.sel("claude-code", tw.CLAUDE)]}},
              "search_policy": _kept(research=True)}
    assert routes.broker_grants(params, rts=rts)[0] == {"claude-code"}
    assert routes.search_limit(params) == 7
    denied = {**params, "search_policy": _kept(research=False)}
    assert routes.broker_grants(denied, rts=rts) == (set(), set())
    # The run's research tools follow them too.
    rr = research_run.RunResearch(run_dir=Path("."), roles={"rnd_compare": frozenset(
        {"web_search", "fetch_url"})}, backend=None,
        policy=research_run.policy_for({"parameters": denied}, None))
    assert rr.tools_for("rnd_compare") == frozenset({"fetch_url"})


# Turning web search off in Settings removes the run's grants, refuses a session's
# search where it runs, and fails the policy's resolution.
def test_turning_web_search_off_in_settings_stops_a_running_runs_grants(monkeypatch):
    from harness.research import search_policy
    from harness.runtime import search_settings
    from harness.subscription import broker
    from tests.support import team_world as tw

    rts = rts_of(monkeypatch)
    params = {"agents": {"research": {"profile": "research",
                                      "chain": [tw.sel("claude-code", tw.CLAUDE)]}},
              "search_policy": _kept(research=True)}
    search_settings.save({"enabled": False})
    assert routes.broker_grants(params, rts=rts) == (set(), set())
    # A session the run was granted search on is refused it now, where it runs.
    session = broker.Session(provider="claude-code", model="claude-sonnet-5", instructions="",
                             tools_socket=None, search=True)
    assert session.search_refusal() == search_policy.UNAVAILABLE[search_policy.USER_DISABLED]
    policy = research_run.policy_for({"parameters": params}, None)
    assert not policy.resolve("claude-code").ok


# ------------------------------------------------------------------ Automatic routing

# Automatic routing uses the agent's own subscription search, else a saved fallback,
# else (with none saved) the first subscription that can search (skipping refused or
# turned-off ones), and never paid search.
def test_automatic_uses_the_agents_own_search_then_a_subscription_and_never_paid(monkeypatch):
    from harness import providers
    from harness.providers import accounts

    rts = rts_of(monkeypatch)
    # Its own subscription searches: no helper turn for it.
    r = routes.resolve("glm-coding", rts=rts)
    assert (r.via, r.route.connection) == (routes.OWN, "glm-coding")
    # An API model: the first subscription that can search now serves it.
    r = routes.resolve("openai", paid_approved=True, cap_usd=9.0, rts=rts)
    assert (r.via, r.route.connection, r.route.billing) == (routes.HELPER, "chatgpt", "included")
    # One refused or turned off is passed over.
    refusals.record("chatgpt", "http 401 Unauthorized: not authorized")
    off = {**rts, "claude-code": accounts._off(providers.adapter("claude-code"))}
    r = routes.resolve("openai", rts=off)
    assert (r.via, r.route.connection) == (routes.HELPER, "kimi-code")
    # A saved fallback is used instead, and only for an agent that cannot search.
    r = routes.resolve("openai", rts=rts, default="glm-coding")
    assert r.route.connection == "glm-coding"
    # None left: refused, never the paid search, approved or not.
    bare = rts_of(monkeypatch, connected=("openai", "kimi"))
    r = routes.resolve("openai", paid_approved=True, cap_usd=9.0, rts=bare)
    assert not r.ok and r.route is None


# fetch_url refuses a search engine's result page to an agent without web search, and
# records the refusal.
def test_fetch_url_cannot_stand_in_for_a_search_the_agent_was_not_given(tmp_path):
    from harness.research.records import ResearchLog
    from harness.research.tools import (
        FetchUrlExecutor,
        HaskapFetchUrlAction,
        ResearchSetup,
    )

    setup = ResearchSetup(log=ResearchLog(tmp_path, agent="builder"), charge=lambda u, d: None,
                          permit=lambda t, u: None, web=frozenset({"fetch_url"}))
    out = FetchUrlExecutor(setup)(HaskapFetchUrlAction(url="https://www.google.com/search?q=x"))
    assert out.is_error and "web search, which this agent was not given" in out.text
    [row] = _rows(tmp_path)
    assert row["tool"] == "fetch_url" and row["refused"] is True


# Start refuses a required search the kept permissions forbid, in the policy's own
# words.
def test_a_required_search_the_permissions_forbid_is_refused_in_their_words(monkeypatch):
    from harness.research import search_policy
    from tests.support import team_world as tw

    rts = rts_of(monkeypatch)
    p = {"agents": {"research": {"profile": "research",
                                 "chain": [tw.sel("claude-code", tw.CLAUDE)]}},
         "search_required": True, "search_policy": _kept(research=False)}
    why = routes.start_refusal(p, rts=rts)
    got = search_policy.required_unavailable(p, rts=rts)
    assert got is not None and why == got.message


# A Claude Code WebSearch that did not ask Haskap first is marked as breaking the
# session's boundary.
def test_a_claude_code_search_haskap_was_not_asked_about_is_outside_the_sessions_limits():
    from harness.subscription import claude_runtime as cr
    from harness.subscription.codex_runtime import TurnResult

    rt = cr.ClaudeRuntime(instructions="i", search=True, search_cap=2)
    st, out = cr._Turn(), TurnResult(turn_id="t", status="inProgress")
    rt._event({"type": "system", "subtype": "init", "tools": ["WebSearch"],
               "apiKeySource": "none", "mcp_servers": []}, st, out)
    rt._event({"type": "assistant", "message": {"id": "m1", "model": "x", "content": [
        {"type": "tool_use", "id": "tu1", "name": "WebSearch", "input": {"query": "q"}}]}},
        st, out)
    rt._event({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "tu1", "content": ITEM["text"]}]}}, st, out)
    assert st.boundary_broken and "without asking Haskap" in st.boundary_detail
