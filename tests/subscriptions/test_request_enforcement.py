# tests/subscriptions/test_request_enforcement.py
# Purpose: Checks how each plan runtime is held to a turn's request grant, and how the
#   run's request limit holds on hard and best-effort routes.
# Used by: pytest (scripts/run_tests.py collects it).
# None of the plan runtimes' model requests pass a hop Haskap controls: the Kimi Code
# CLI and Claude Code call their providers themselves, with credentials Haskap never
# holds, and the Codex app-server calls OpenAI's Responses API directly
# (harness.subscription.request_enforcement). So the grant is enforced where each
# runtime offers a limit of its own. Kimi Code is hard on every turn: the grant is the
# CLI's own step limit, which it checks before each request; the CLI is started again
# with each turn's grant and the session loaded in it, with its tools
# (tests/subscriptions/test_kimi_reload.py), and Haskap's hold at each tool's permission
# stays behind it. Claude Code is hard: --max-turns per turn. Codex is best effort:
# stopped with the app-server's interrupt once the bound is reached, a request may
# already be on its way, so each Codex turn is reserved its grant plus that margin in
# the run's ledger and a run whose limit has only the margin left pauses instead.
# Stand-ins for the accounts; the pinned runtimes where marked toolchain.

from __future__ import annotations

import pytest

from harness.subscription import broker, request_enforcement, request_limit
from tests.support.kimi_fixture import needs_real_cli
from tests.support.kimi_world import reply_call

MODEL = "kimi-code/kimi-for-coding"
CLIS = ["standin", pytest.param("pinned", marks=[pytest.mark.toolchain, needs_real_cli()])]


# Autouse fixture: resets the request limit before and after each test.
@pytest.fixture(autouse=True)
def _fresh_limit():
    request_limit.reset()
    yield
    request_limit.reset()


# ------------------------------------------------------------------ Kimi Code

# Checks that with tools that return at once each Kimi turn sends exactly its grant, the
# CLI's own step limit, with no margin reserved.
@pytest.mark.parametrize("cli", CLIS)
def test_no_kimi_turn_sends_a_request_past_its_grant(kimi, cli):
    if cli == "pinned":
        kimi.real()
    kimi.world.script = lambda body, n: reply_call("terminal", {"command": f"echo {n}"})
    kimi.sign_in()
    s = broker.Session(provider=broker.KIMI, model=MODEL, instructions="Work.",
                       tools_socket=None, max_steps=10)
    s.open()
    margin = request_enforcement.overshoot(broker.KIMI)
    assert (request_enforcement.overshoot(broker.KIMI, fresh=True), margin) == (0, 0)
    try:
        first = s.turn(text="TASK", images=[], output_schema={"type": "object"}, max_requests=3)
        assert first["failure"]["code"] == "haskapRequestBound"
        assert len(kimi.world.chat_requests()) == first["requests"] == 3
        assert s.server.steps == 3, "the CLI ran with the turn's grant as its step limit"
        for grant in (1, 2):
            before = len(kimi.world.chat_requests())
            out = s.turn(text="MORE", images=[], output_schema={"type": "object"},
                         max_requests=grant)
            sent = len(kimi.world.chat_requests()) - before
            assert out["failure"]["code"] == "haskapRequestBound"
            assert sent == out["requests"] == grant, (grant, sent, out["requests"])
            assert s.server.steps == grant
    finally:
        s.close()


# Checks that later Kimi turns on a restarted CLI send exactly their grant and the
# Haskap tool call past the grant never runs.
@pytest.mark.parametrize("cli", CLIS)
def test_a_later_kimi_turn_is_held_where_haskap_answers_each_tools_permission(kimi, cli,
                                                                              tmp_path):
    from tests.subscriptions.test_kimi_runtime import Tools
    from tests.support.kimi_world import reply_text

    if cli == "pinned":
        kimi.real()
    tools = Tools(tmp_path)
    kimi.sign_in()
    s = broker.Session(provider=broker.KIMI, model=MODEL, instructions="Work.",
                       tools_socket=tools.path, max_steps=10)
    s.open()
    try:
        kimi.world.script = lambda body, n: reply_text("ok")
        first = s.turn(text="TASK", images=[], output_schema=None, max_requests=10)
        assert first["status"] == "completed" and first["requests"] == 1
        pid = s.server.proc.pid
        kimi.world.script = lambda body, n: reply_call("mcp__haskap__check", {"note": str(n)})
        for grant, ran in ((3, 2), (1, 0), (2, 1)):
            before, calls = len(kimi.world.chat_requests()), len(tools.calls)
            out = s.turn(text="MORE", images=[], output_schema=None, max_requests=grant)
            assert out["failure"]["code"] == "haskapRequestBound", out["failure"]
            assert len(kimi.world.chat_requests()) - before == grant == out["requests"]
            assert len(tools.calls) - calls == ran, "the tool past the grant never ran"
        assert s.server.proc.pid != pid, "started again: the loaded session kept its tools"
    finally:
        s.close()
        tools.close()


# ------------------------------------------------------------------ Codex

# Function-scoped fixture: the stand-in ChatGPT plan of test_subscription_codex (its
# plan fixture, unwrapped); skips when the pinned Codex is not installed.
@pytest.fixture
def codex(tmp_path, monkeypatch):
    from tests.subscriptions.test_subscription_codex import plan as _plan
    from tests.support.plan_standin import needs_codex

    if needs_codex().args and needs_codex().args[0]:
        pytest.skip("the pinned Codex runtime is not installed")
    yield from _plan.__wrapped__(tmp_path, monkeypatch)


# Returns the marks for a test that needs the pinned Codex and Landlock.
def _codex_marks():
    from harness.runtime import confine
    from tests.support.plan_standin import needs_codex

    return [pytest.mark.toolchain, needs_codex(),
            pytest.mark.skipif(confine.abi() < 1, reason="no Landlock on this kernel")]


# Stand-in Responses reply: a call to a tool the app-server does not have, which it
# answers itself at once, with no tool item for Haskap to stop at.
def _unknown_tool(body, n):
    # A tool the app-server does not have: it answers the call itself, with
    # no tool item for Haskap to stop at, at once.
    from tests.support.standin_responses import call

    return call("nosuch", {"n": n}, namespace="mcp__haskap")


# Checks that a Codex turn sends at least its grant and at most the documented margin
# (2) past it, each request counted.
@pytest.mark.parametrize("_", [pytest.param(0, marks=_codex_marks())])
def test_a_codex_turn_goes_past_its_grant_by_no_more_than_the_margin_it_reserves(codex, _):
    margin = request_enforcement.overshoot("openai")
    assert request_enforcement.of("openai").kind == request_enforcement.BEST_EFFORT and margin == 2
    codex["script"] = _unknown_tool
    s = broker.Session(provider="openai", model="gpt-5.6-terra", instructions="Work.",
                       tools_socket=None)
    s.open()
    try:
        for grant in (3, 1, 2):
            before = len(codex["api"].responses())
            out = s.turn(text="TASK", images=[], output_schema=None, max_requests=grant)
            sent = len(codex["api"].responses()) - before
            assert out["failure"]["code"] == "haskapRequestBound"
            assert grant <= sent <= grant + margin and out["requests"] == sent, (grant, sent)
    finally:
        s.close()


# Runs the test_subscription_codex role call in world.
def _codex_role(world, config):
    from tests.subscriptions.test_subscription_codex import _run

    return _run(world, config)


# Checks that with a run limit of 6 the Codex turn is reserved 6 with a margin of 2, the
# provider receives at most 6, and the next turn pauses before sending.
@pytest.mark.parametrize("_", [pytest.param(0, marks=_codex_marks())])
def test_on_codex_the_runs_limit_holds_because_the_margin_is_reserved(
        codex, tmp_path, monkeypatch, config, _):
    from harness.subscription import request_ledger
    from tests.subscriptions.test_subscription_codex import world as _world

    run_dir = tmp_path / "ledger-run"
    run_dir.mkdir()
    request_limit.configure(limit=6, run_dir=run_dir)
    monkeypatch.setenv("HASKAP_PLAN_MAX_REQUESTS", "20")
    monkeypatch.setenv("HASKAP_PLAN_RETRIES", "0")
    codex["script"] = _unknown_tool
    w = _world.__wrapped__(tmp_path)
    with pytest.raises(request_limit.ScopePaused) as stop:
        _codex_role(w, config)
    assert stop.value.reason == "limit"
    sent = len(codex["api"].responses())
    assert 4 <= sent <= 6, sent
    assert request_limit.used() == sent <= 6
    lines = [json_line for json_line in _ledger(run_dir) if json_line["op"] == "reserve"]
    assert [(r["n"], r.get("margin")) for r in lines] == [(6, 2)]
    assert request_ledger.consumed(run_dir)["requests"] == sent
    # Nothing is left beyond the margin: the next turn pauses before sending.
    with pytest.raises(request_limit.ScopePaused) as again:
        request_limit.reserve(5, margin=2)
    assert "held back" in again.value.detail and len(codex["api"].responses()) == sent


# Returns every row of the run's request ledger.
def _ledger(run_dir):
    import json

    from harness.subscription import request_ledger

    return [json.loads(ln) for ln in (run_dir / request_ledger.FILE).read_text().splitlines()]


# ------------------------------------------------------------- the run's limit

# Checks through the production path that with a run limit of 4 a Kimi turn is given and
# sends exactly 4, the run pauses, the recorded session resumes, and the record says the
# enforcement is hard.
@pytest.mark.parametrize("cli", CLIS)
def test_on_kimi_code_the_runs_limit_is_exact_and_nothing_is_held_back(kimi, cli, tmp_path,
                                                                       config):
    from tests.subscriptions.test_kimi_runtime import _run_role

    if cli == "pinned":
        kimi.real()
    kimi.world.script = lambda body, n: reply_call("terminal", {"command": f"echo {n}"})
    kimi.sign_in()
    run_dir = tmp_path / "ledger-run"
    run_dir.mkdir()
    request_limit.configure(limit=4, run_dir=run_dir)
    with pytest.raises(request_limit.ScopePaused) as stop:
        _run_role(tmp_path, config.model_copy(update={"max_iterations_per_agent": 10}))
    assert stop.value.reason == "limit"
    assert len(kimi.world.chat_requests()) == 4 and request_limit.used() == 4
    assert [(r["n"], r.get("margin")) for r in _ledger(run_dir) if r["op"] == "reserve"] == \
        [(4, None)]
    # The CLI was started again with 4 as its step limit before the first
    # turn, in a new session (the first was never prompted, so the CLI kept
    # nothing of it): the session on the record is that one, and resumes.
    from tests.subscriptions.test_kimi_runtime import _events

    call = _events(tmp_path / "runs" / "run-kimi", "plan_call")[-1]
    s = broker.Session(provider=broker.KIMI, model=MODEL, instructions="Work.", tools_socket=None)
    try:
        opened = s.open(resume_thread=call["thread_id"])
    finally:
        s.close()
    assert opened["resumed"] and opened["thread_id"] == call["thread_id"]
    # The call's record says how the limit was held.
    assert call["runtime"]["request_enforcement"] == request_enforcement.view("kimi-code-signin")
    assert call["runtime"]["request_enforcement"]["kind"] == "hard"


# Checks the enforcement label of each route: Claude Code, GLM, Kimi Code and API keys
# hard.
def test_each_route_is_labelled_hard_or_best_effort():
    e = request_enforcement.of("claude-code")
    assert e.kind == request_enforcement.HARD and e.overshoot == 0 and "--max-turns" in e.by
    assert request_enforcement.of("glm-coding") == e
    assert request_enforcement.of("kimi-code-signin").kind == request_enforcement.HARD
    later = request_enforcement.of("kimi-code-signin", fresh=False)
    assert (later.kind, later.overshoot) == (request_enforcement.HARD, 0)
    assert request_enforcement.view("kimi-code-signin", fresh=False)["kind"] == "hard"
    assert request_enforcement.of("kimi/kimi-k3").kind == request_enforcement.HARD, "API: the proxy"


# ------------------------------------------------------------------ the unit

# Checks request_limit directly: a margin lowers the grant, an unreported turn counts
# all it held, and the margin left over is held back from best-effort routes only.
def test_a_best_effort_turn_reserves_its_margin_and_an_unreported_one_counts_it(tmp_path):
    run_dir = tmp_path / "r"
    run_dir.mkdir()
    request_limit.configure(limit=10, run_dir=run_dir)
    g, lowered = request_limit.reserve(20, margin=2)
    assert (int(g), lowered, request_limit.left()) == (8, True, 0)
    request_limit.settle(g, None)          # raised: counted as all it held
    assert request_limit.used() == 10
    (tmp_path / "s").mkdir()
    request_limit.configure(limit=10, run_dir=tmp_path / "s")
    g, _ = request_limit.reserve(5, margin=2)
    request_limit.settle(g, 7)             # 2 past its grant: within what it held
    assert request_limit.used() == 7 and request_limit.left() == 3
    with pytest.raises(request_limit.ScopePaused) as stop:
        request_limit.reserve(1, margin=3)
    assert ("what was left of this run's request limit of 10 model requests was held back: "
            "on this connection a turn can send up to 3 past its bound") in stop.value.detail
    g, _ = request_limit.reserve(1)        # a hard route may still use them
    assert int(g) == 1


# Checks that the request budget line names only the best-effort routes the run's
# definition may use, or all of them when unknown.
def test_the_budget_line_names_only_the_best_effort_routes_a_run_may_use():
    from harness.subscription import request_budget

    words = request_enforcement.note(["openai", "claude-code"])
    assert "ChatGPT (Codex)" in words and "best effort" in words and "2 requests" in words
    assert request_enforcement.note(["claude-code", "glm-coding", "api"]) == ""
    kimi = request_enforcement.note(["kimi-code-signin"])
    assert kimi == "", "Kimi Code is hard on every turn"
    line = request_budget.line({"limit": 40, "basis": "b", "enforcement": words})
    assert line.startswith("Request limit: 40 (default: b; change it with --request-limit).")
    assert line.endswith(words)
    assert request_budget.line({"limit": 40, "basis": "b", "enforcement": ""}) == \
        "Request limit: 40 (default: b; change it with --request-limit)"
    defn = {"parameters": {"agents": {"builder": {"chain": [
        {"route": "kimi-code", "model": "kimi-code/kimi-for-coding"}]}}}}
    assert request_enforcement.providers_of(defn) == ["kimi-code-signin"]
    assert request_budget._enforcement(defn) == kimi
    defn["parameters"]["agents"]["builder"]["chain"].append(
        {"route": "chatgpt", "model": "openai/gpt-5.6-terra"})
    assert request_enforcement.providers_of(defn) == ["kimi-code-signin", "openai"]
    assert request_budget._enforcement(defn) == request_enforcement.note(["openai"])
    assert request_budget._enforcement(None) == request_enforcement.note(None)
    assert "Kimi Code" not in request_enforcement.note(None) and "Codex" in \
        request_enforcement.note(None), "routes not known: every best-effort one is named"
