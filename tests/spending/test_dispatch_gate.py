# tests/spending/test_dispatch_gate.py
# Purpose: Checks that no billable model request and no web search leaves Haskap
#   unless the one dispatch decision (harness.runtime.dispatch_gate) allows it.
# Used by: pytest (scripts/run_tests.py collects it); tests/spending/test_paid_approval_terminal.py
#   imports _post and the upstream fixture.
#
# It is measured where requests leave: a stand-in upstream records every request
# the egress proxy and the paid search send, and the runtime sessions' own search
# permission point (the real broker.Session admission and its search allowance,
# over a stand-in runtime that tries to search) is exercised with the runtimes'
# tool configuration. Each test walks a whole product of conditions and compares
# what was sent with an oracle written from the rules, not from the code:
# * a paid API (Anthropic, OpenAI, Kimi Platform) as primary or backup 1 to 5,
#   enabled and approved, enabled but unapproved, or turned off in Model providers;
#   a fresh run, a retry, a resume, and a change made while the run is going; in
#   this process and through a sandbox's supervisor;
# * web search: Settings on or off, the agent's profile Auto, On or Off, the run
#   level (profile, Enable, Disable), the lead or its helper, search required or
#   not, on the agent's own subscription, a subscription helper or the paid search,
#   whose connection is approved, unapproved, paid search off in Settings, or
#   switched off; at the same four moments.
# Nothing is sent beyond loopback stand-ins.

from __future__ import annotations

import itertools
import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness.providers import accounts
from harness.runtime import dispatch_gate
from harness.runtime import proxy as proxy_mod
from harness.runtime import search_settings as ss
from tests.support import team_world as tw

PAID_ROUTES = {"anthropic": ("/v1/messages", "ANTHROPIC_API_KEY", "claude-sonnet-5"),
               "openai": ("/chat/completions", "OPENAI_API_KEY", "gpt-5.6-terra"),
               "kimi": ("/chat/completions", "KIMI_API_KEY", "kimi-k3")}
STATES = ("approved", "unapproved", "off")
TIMINGS = ("fresh", "retry", "resume", "midrun")


# Stand-in provider upstream on loopback: records each POST path in `seen` (under
# a lock) and answers with a minimal message and chat completion.
class _Recorder(ThreadingHTTPServer):
    # Builds the request handler, binds a loopback port and starts serving in a daemon
    # thread.
    def __init__(self):
        self.seen: list[str] = []
        self.lock = threading.Lock()
        outer = self

        # Request handler that records and answers POSTs.
        class H(BaseHTTPRequestHandler):
            # Silences the request log.
            def log_message(self, *a):
                pass

            # Reads the body, records the path and answers 200 with a provider-shaped JSON
            # body.
            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(n)
                with outer.lock:
                    outer.seen.append(self.path)
                body = json.dumps({
                    "id": "x", "type": "message", "role": "assistant", "model": "m",
                    "content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn",
                    "usage": {"input_tokens": 1, "output_tokens": 1, "prompt_tokens": 1,
                              "completion_tokens": 1, "total_tokens": 2},
                    "choices": [{"index": 0, "finish_reason": "stop",
                                 "message": {"role": "assistant", "content": "ok"}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        super().__init__(("127.0.0.1", 0), H)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    # Returns the recorder's base URL.
    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"


# Provides, per test, a _Recorder with the proxy's upstreams for the three paid
# routes pointed at it and a test key held for each; shut down afterwards.
@pytest.fixture
def upstream(monkeypatch):
    from harness.runtime import credentials

    rec = _Recorder()
    for route, (_path, env, _model) in PAID_ROUTES.items():
        monkeypatch.setitem(proxy_mod.UPSTREAM, route,
                            rec.base + ("/v1" if route in ("openai", "kimi") else ""))
        monkeypatch.setitem(credentials._SECRETS, env, f"sk-test-{route}-0123456789")
    yield rec
    rec.shutdown()
    rec.server_close()


# Sends one minimal model request for `route` through the proxy with `token`.
# Returns: the HTTP status.
def _post(proxy, route: str, token: str) -> int:
    path, _env, model = PAID_ROUTES[route]
    body = json.dumps({"model": model, "max_tokens": 16,
                       "messages": [{"role": "user", "content": "hi"}]}).encode()
    req = urllib.request.Request(proxy.base_url + path, data=body, method="POST", headers={
        "Content-Type": "application/json", "x-api-key": token,
        "Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


# Runs one paid-request case through the egress proxy: the route's permission
# state, the backup position and approval, and the timing (fresh, retry, resume, or
# a change mid-run).
# Returns: (requests that reached the upstream, requests the rules allow).
def _model_case(tmp_path, upstream, route, state, position, timing, n) -> tuple[int, int]:
    approved = 0.0 if state == "unapproved" else 5.0
    auth = dispatch_gate.Authorization(position=position, approved_usd=approved)
    allowed = state != "off" and (position == 0 or approved > 0)
    before = len(upstream.seen)
    if timing == "fresh" or timing == "retry":
        accounts.set_permitted(route, state != "off")
    else:
        accounts.set_permitted(route, True)
    with proxy_mod.egress(runs_root=tmp_path, run_id=f"run-{n}") as proxy:
        token, _ = proxy.state.mint(role="builder", adapter=route, auth=auth)
        sends = 2 if timing == "retry" else 1
        if timing == "midrun":
            # Sent while the connection was on (a request already on its way is
            # not recalled), then the person's change; the next is decided now.
            _post(proxy, route, token)
            accounts.set_permitted(route, state != "off")
            expect_first = position == 0 or approved > 0
            before += 1 if expect_first else 0
        elif timing == "resume":
            # The run was set up while it was on; the person changed it while
            # it was paused; the resumed process mints its grant anew.
            accounts.set_permitted(route, state != "off")
            token, _ = proxy.state.mint(role="builder", adapter=route, auth=auth)
        for _ in range(sends):
            _post(proxy, route, token)
    sent = len(upstream.seen) - before
    return sent, (2 if timing == "retry" else 1) * allowed


# Proves, over every route, state, position 0 to 5 and timing, in process and
# through a sandbox supervisor's switchgate, that exactly the allowed requests
# reach the upstream: the connection must be on, and a backup needs an approved
# allowance.
@pytest.mark.parametrize("supervised", [False, True], ids=["in-process", "sandboxed"])
def test_no_paid_request_leaves_unless_the_connection_is_on_and_its_position_is_approved(
        tmp_path, upstream, monkeypatch, supervised):
    if supervised:
        # The run's process cannot read the switch or the settings: its
        # supervisor decides each request (switchgate.Service).
        from harness.runtime import sandbox, switchgate

        sock = tmp_path / "sw.sock"
        svc = switchgate.Service(sock, "k3y")
        monkeypatch.setenv(switchgate.SOCKET_ENV, str(sock))
        monkeypatch.setenv(switchgate.KEY_ENV, "k3y")
        monkeypatch.setenv(sandbox.MARKER, "1")
    wrong, total = [], 0
    try:
        for n, (route, state, position, timing) in enumerate(itertools.product(
                PAID_ROUTES, STATES, range(6), TIMINGS)):
            sent, allowed = _model_case(tmp_path, upstream, route, state, position, timing, n)
            total += sent
            if sent != allowed:
                wrong.append((route, state, position, timing, sent, allowed))
    finally:
        if supervised:
            svc.stop()
    assert wrong == [], f"dispatches differ from the rules: {wrong[:10]}"
    assert total >= 100, "the allowed requests were sent: the stand-in measures what leaves"


MODELS = {"anthropic": tw.CLAUDE, "openai": tw.GPT, "kimi": tw.KIMI, "claude-code": tw.CLAUDE,
          "chatgpt": tw.GPT, "glm-coding": tw.GLM_PLAN}


# Proves the entry choice (chain.evaluate and availability.spending_refusal) refuses
# exactly what dispatch refuses: in a run, a paid API without an approved allowance at any
# position, the primary included; in the conversation with Haskap, one behind the primary;
# never a subscription; and the GLM API is a paid API like the others.
def test_the_choice_of_an_entry_is_the_dispatch_decision_for_every_backup(monkeypatch):
    from harness.agents import chain as chain_mod
    from harness.providers import availability
    from harness.subscription import policy

    rts = tw.routes(monkeypatch, connected=tuple(MODELS))
    for route, position, approved in itertools.product(MODELS, range(6), (0.0, 5.0)):
        paid = dispatch_gate.billing_class(route) == "api"
        planner = dispatch_gate.decide(route, auth=dispatch_gate.Authorization(
            position=position, approved_usd=approved, where="planner", in_run=True),
            state="on")
        assert planner.ok is not (paid and position > 0 and approved <= 0), (route, position)
        assert bool(availability.spending_refusal(route, position, approved,
                                                  where="planner")) is not planner.ok
        d = dispatch_gate.decide(route, auth=dispatch_gate.Authorization(
            position=position, approved_usd=approved, where="run", in_run=True), state="on")
        assert d.ok is not (paid and approved <= 0), (route, position, approved)
        assert bool(availability.spending_refusal(route, position, approved)) is not d.ok
        c = chain_mod.AgentChain("builder-a", "builder", "builder", tuple(
            chain_mod.Entry(route, MODELS[route]) for _ in range(position + 1)))
        checks = chain_mod.evaluate(c, position, billing=policy.RunBilling(allowance_usd=approved),
                                    routes=rts, role="builder")
        assert checks["spending"].ok is d.ok, (route, position, approved)
        # A subscription's entry spends nothing: the check does not apply.
        assert checks["spending"].applies is (dispatch_gate.billing_class(route) == "api")
        # The GLM API (Z.ai, pay per use) is a paid API: sent only within an approval.
        glm = dispatch_gate.decide("glm", auth=dispatch_gate.Authorization(
            position=position, approved_usd=approved, where="run", in_run=True), state="on")
        assert dispatch_gate.billing_class("glm") == "api" and glm.ok is (approved > 0)


# Proves the allowance comes only from allowance_approved (true means the run budget, a
# number means that amount), never from usage.fallback_usd, and never from the team
# alone: an all-API team without an approval has none.
def test_only_the_persons_approval_is_an_allowance():
    from harness.agents import chain as chain_mod

    sub = {"route": "claude-code", "model": tw.CLAUDE}
    api = {"route": "anthropic", "model": tw.CLAUDE}
    for approval, mirror, chain in itertools.product(
            ("absent", False, True, 3.0, 0), ("absent", 2.0), ([sub, api], [api, api])):
        params = {"run_usd": 5.0, "agents": {"builder-a": {"profile": "builder", "chain": chain}}}
        if approval != "absent":
            params["allowance_approved"] = approval
        if mirror != "absent":
            params["usage"] = {"policy": "subscription_first", "fallback_usd": mirror}
        want = (5.0 if approval is True else float(approval) if approval not in (
            "absent", False, True) else 0.0)

        assert chain_mod.approved_allowance(params) == want, (approval, mirror, chain[0])


# ------------------------------------------------------------------ web search

# Stand-in plan runtime holding a search allowance built from its session's search
# cap and budget, as Claude Code, Codex and the Kimi Code CLI ask Haskap before
# each search.
class _Runtime:
    # Stores the session and the sent list and builds the session's search allowance.
    def __init__(self, session, sent: list):
        from harness.subscription import search_cap

        self.session, self.sent = session, sent
        self.allowance = search_cap.Allowance(session.search_cap if session.search else None,
                                              session.search_budget)

    # Does nothing.
    def close(self):
        pass


# Returns a broker.Session subclass that opens a _Runtime and, on each turn, builds
# Claude Code's real tool flags and records one search in `sent` when the session
# has the search tool and its allowance admits it.
def _fake_session_class(sent: list):
    from harness.subscription import broker

    # broker.Session over the stand-in runtime.
    class S(broker.Session):
        # Adopts a _Runtime as the server and reports a new thread.
        def _open(self, resume_thread):
            self._adopt(_Runtime(self, sent))
            self.thread_id = "thread"
            return {"thread_id": "thread", "resumed": False}

        # Checks the search tool is configured only when granted, records a search the
        # allowance admits, and returns a completed turn.
        def _turn(self, inputs, **kw):
            from harness.subscription import claude_runtime

            # Its tool configuration: the search tool only when granted.
            argv = claude_runtime.flags(
                model="m", instructions="", mcp=None, session="s", resume=False,
                output_schema=None, max_requests=None,
                search=claude_runtime.SEARCH_TOOL if self.search else "")
            has_tool = argv[argv.index("--tools") + 1] == claude_runtime.SEARCH_TOOL
            assert has_tool is self.search
            if has_tool and self.server.allowance.start(f"ws-{len(sent)}"):
                sent.append(self.route)
            return {"status": "completed", "requests": 1, "items": [], "text": ""}

    return S


# Returns research team parameters with a lead and helper on the agent's own
# subscription or a paid API, the run's search mode, approval and search
# connection, and search_required when asked.
def _team(route_kind: str, required: bool, run_mode: str, approved: bool) -> dict:
    lead = (tw.sel("claude-code", tw.CLAUDE) if route_kind == "own"
            else tw.sel("openai", tw.GPT))
    p = {"agents": {"research": {"profile": "research", "parent": None, "chain": [lead]},
                    "research-helper": {"profile": "researcher-helper", "parent": "research",
                                        "chain": [lead]}},
         "search_mode": run_mode, "run_usd": 5.0, "allowance_approved": approved,
         "search_connection": {"own": "", "helper": "claude-code", "paid": "kimi"}[route_kind]}
    if required:
        p["search_required"] = True
    return p


# Runs one web search case: Settings, profile and run level, lead or helper,
# required or not, connection state and route kind (own runtime, subscription
# helper or paid search), at a timing; changes are applied at the timing's moment.
# Returns: (searches sent natively or to the paid search, searches the rules
# allow).
# Errors: AssertionError when a required search is not refused at start despite a
# prohibition.
def _search_case(tmp_path, monkeypatch, web, sent, *, glob, profile, run_mode, agent,
                 required, state, route_kind, timing, n) -> tuple[int, int]:
    from harness.record.budget import Ledger
    from harness.research import routes, search_policy
    from harness.research import run as research_run
    from harness.research.search import KimiSearch
    from harness.research.tools import (
        _SETUPS,
        HaskapWebSearchAction,
        WebSearchExecutor,
        native_grant,
        uninstall,
    )

    conn = "kimi" if route_kind == "paid" else "claude-code"
    settings_now = {"enabled": glob, "paid_enabled": state != "toggle_off"}

    # Saves the case's Settings and sets the connection's permission.
    def apply_now():
        ss.save(settings_now)
        accounts.set_permitted(conn, state != "off")

    # The run's own facts: its profile settings, run level, approval, required.
    ss.save_profile("research", profile)
    ss.save_profile("researcher-helper", "on")
    if timing == "fresh" or timing == "retry":
        apply_now()
    else:
        ss.save({"enabled": True, "paid_enabled": True})
        accounts.set_permitted(conn, True)
    params = search_policy.attach(_team(route_kind, required, run_mode, state != "unapproved"),
                                  task_text="Find the latest release of libfoo and its current "
                                            "documentation.")
    definition = {"version": 4, "parameters": params}
    session_cls = _fake_session_class(sent)

    # Creates and opens a stand-in session.
    # Returns: (session, open result).
    def session(**kw):
        s = session_cls(**{k: v for k, v in kw.items() if k != "resume_thread"})
        return s, s.open()

    # Builds the run's research policy and tools for the case's agent with a $5
    # ledger.
    # Returns: (policy, installed handle and context, or None when nothing is
    # installed).
    def build():
        paid = KimiSearch("sk-kimi-search-0123456789", base_url=web.base + "/v1")
        policy = research_run.policy_for(definition, paid)
        policy.rts = tw.routes(monkeypatch, connected=("openai", "claude-code", "kimi"))
        policy.session = session
        rr = research_run.RunResearch(run_dir=tmp_path / f"run-{n}",
                                      roles={"rnd_compare": research_run.WEB_TOOLS},
                                      backend=paid, policy=policy)
        lead_web = rr.tools_for("rnd_compare", "research")
        web_tools = lead_web if agent == "research" else search_policy.helper_web(
            policy.permissions, lead_web, "research-helper")
        ledger = Ledger(run_usd_ceiling=5.0)
        inst = rr.install(web=frozenset(web_tools), label=agent, stage="compare",
                          role="rnd_compare", ledger=ledger)
        return policy, inst

    policy, inst = build()
    if timing == "resume":
        apply_now()
        if inst:
            uninstall(inst[0])
        policy, inst = build()
    before_paid = sum(1 for s in web.seen if s["path"].endswith("/tools/search"))
    before_native = len(sent)
    tries = 2 if timing == "retry" else 1
    if inst is not None:
        handle, ctx = inst
        ctx["call_id"] = f"call-{n}"
        setup = _SETUPS[handle]
        if route_kind == "own":
            # The agent's own runtime searches when the call is granted it.
            from harness.subscription.broker import PlanSessionError

            _h2, cap = native_grant(handle, "claude-code", tw.CLAUDE)
            try:
                s, _ = session(provider="claude-code", model="claude-sonnet-5", instructions="",
                               tools_socket=None, search=cap is not None,
                               search_cap=cap, search_budget=policy.counter if cap else None)
            except PlanSessionError:
                s = None        # refused where it opens: nothing started, nothing sent
            if timing == "midrun":
                apply_now()
            for _ in range(tries if s is not None else 0):
                s.turn(text="go", images=[], output_schema=None)
            if s is not None:
                s.close()
        else:
            setup.connection = "openai"
            if timing == "midrun":
                apply_now()
            for _ in range(tries):
                WebSearchExecutor(setup)(HaskapWebSearchAction(query="libfoo latest release"))
        uninstall(handle)
    elif timing == "midrun":
        apply_now()
    native = len(sent) - before_native
    paid = sum(1 for s in web.seen if s["path"].endswith("/tools/search")) - before_paid
    # The run disabled prohibits it (a helper never has more than its lead); the retired
    # global switch and the retired per-profile Web search (web search is on for every
    # agent, with no search limit) are ignored, and required never overrides a prohibition.
    permitted = run_mode != "disable"
    if route_kind == "paid":
        allowed = permitted and state == "approved"
    else:
        allowed = permitted and state != "off"
    if required and not permitted:
        # Stopped with the real reason before anything runs.
        why = routes.start_refusal(params, rts=tw.routes(
            monkeypatch, connected=("openai", "claude-code", "kimi")))
        assert why, ("required search ran past a prohibition", glob, profile, run_mode)
    return native + paid, tries * allowed


# Proves, over the whole search product at each timing, that searches are sent
# exactly where every permission allows them (Settings, run level, profile, and
# the connection's approval for paid search), and that Codex's configuration
# disables search for an ungranted session.
@pytest.mark.parametrize("timing", TIMINGS)
def test_no_web_search_leaves_unless_every_permission_allows_it(tmp_path, monkeypatch, timing):
    from harness.subscription import codex_runtime
    from tests.support import research_standin

    # Codex's configuration for a session not granted search has it disabled.
    over = codex_runtime.config_args(base_url="http://127.0.0.1:9", catalog=tmp_path / "c",
                                     mcp=None, search=False)
    assert 'web_search="disabled"' in over
    web = research_standin.start()
    web.search_mode = "results"
    sent: list = []
    wrong, total = [], 0
    try:
        for n, (glob, profile, run_mode, agent, required, state, route_kind) in enumerate(
                itertools.product((True, False), ("auto", "on", "off"),
                                  ("profile", "enable", "disable"),
                                  ("research", "research-helper"), (False, True),
                                  ("approved", "unapproved", "toggle_off", "off"),
                                  ("own", "helper", "paid"))):
            got, want = _search_case(tmp_path, monkeypatch, web, sent, glob=glob,
                                     profile=profile, run_mode=run_mode, agent=agent,
                                     required=required, state=state, route_kind=route_kind,
                                     timing=timing, n=n)
            total += got
            if got != want:
                wrong.append((glob, profile, run_mode, agent, required, state, route_kind,
                              got, want))
    finally:
        web.shutdown()
    assert wrong == [], f"{len(wrong)} search dispatch(es) differ from the rules: {wrong[:8]}"
    # Every allowed one was sent (native and paid alike): the measure is not empty.
    assert total >= 24 and len(sent) >= 12, (total, len(sent))
