# tests/subscriptions/test_kimi_runtime.py
# Purpose: Checks model calls on Kimi sign-in: a role's turn through the Kimi Code CLI
#   in ACP mode with Haskap's tools only, its instructions as the system prompt, its
#   usage from the CLI's own record and its failures classified; model availability; and
#   the run's records holding such a call to its own evidence.
# Used by: pytest (scripts/run_tests.py collects it); its Tools stand-in and helpers are
#   imported by six other modules in tests/subscriptions/ and by
#   tests/providers/test_disconnect_runtimes.py.
# The stand-in CLI and account (tests/support/kimi_cli_standin.py,
# tests/support/kimi_world.py) run everywhere; the tests marked toolchain repeat the
# boundary checks against the pinned CLI itself, pointed at the same stand-in account.
# Nothing leaves 127.0.0.1.

from __future__ import annotations

import asyncio
import json
import os
import socket
import threading
from pathlib import Path

import pytest

from harness.subscription import broker, classify, kimi_runtime
from harness.subscription import kimi_server as ks
from harness.subscription import kimi_signin as si
from tests.support import chain_billing
from tests.support.kimi_fixture import needs_real_cli
from tests.support.kimi_world import reply_call, reply_text

MODEL = "kimi-code/kimi-for-coding"
ROLE = "You are Haskap's test role. Use the check tool, then answer."


# Stand-in for Haskap's tool server: one MCP tool, check, answering CODE-XYZ on a Unix
# socket, with every call kept.
class Tools:
    # Binds the Unix socket under where and starts the accept thread.
    def __init__(self, where: Path):
        self.path = where / "haskap-tools-test1234.sock"
        self.calls: list[dict] = []
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.bind(str(self.path))
        self.sock.listen(4)
        threading.Thread(target=self._serve, daemon=True).start()

    # Accepts connections until the socket is closed, serving each in its own thread.
    def _serve(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(c,), daemon=True).start()

    # Answers MCP initialize, tools/list and tools/call requests on one connection.
    def _one(self, c):
        f = c.makefile("rwb")
        for line in f:
            m = json.loads(line)
            if "id" not in m:
                continue
            if m["method"] == "initialize":
                r = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                     "serverInfo": {"name": "haskap", "version": "1"}}
            elif m["method"] == "tools/list":
                r = {"tools": [{"name": "check", "description": "The check code.",
                                "inputSchema": {"type": "object",
                                                "properties": {"note": {"type": "string"}}}}]}
            elif m["method"] == "tools/call":
                self.calls.append(m["params"])
                r = {"content": [{"type": "text", "text": "CODE-XYZ"}], "isError": False}
            else:
                r = {}
            f.write((json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}) + "\n").encode())
            f.flush()

    # Closes the listening socket.
    # Shut down first: a closed listener does not wake the thread blocked in accept().
    def close(self):
        from harness.runtime import served

        served.close(self.sock)


# Stand-in Kimi reply: calls Haskap's check once when offered, then answers CODE-XYZ.
def _role_script(body, n):
    tools = [t["function"]["name"] for t in body.get("tools") or []]
    acted = any(m.get("role") == "tool" for m in body.get("messages") or [])
    if not acted and "mcp__haskap__check" in tools:
        return reply_call("mcp__haskap__check", {"note": "x"})
    return reply_text('{"answer": "CODE-XYZ"}')


# Function-scoped fixture: a Tools stand-in in tmp_path; closed afterwards.
@pytest.fixture
def tools(tmp_path):
    t = Tools(tmp_path)
    yield t
    t.close()


# Returns a Kimi Code broker session (on tools when given) and the list its items go to.
def _session(tools=None, instructions=ROLE):
    s = broker.Session(provider=broker.KIMI, model=MODEL, instructions=instructions,
                       tools_socket=tools.path if tools else None)
    items: list = []
    s.on_item = items.append
    return s, items


# Runs one session turn with a small object schema.
def _turn(s, text="Do the check.", **kw):
    return s.turn(text=text, images=[], output_schema={"type": "object", "properties": {
        "answer": {"type": "string"}}}, **kw)


# --------------------------------------------------------------- the boundary

# Runs one turn with the role script on a signed-in account.
# Returns: The session, its items, the open result and the turn result.
def _boundary_turn(kimi, tools):
    kimi.world.script = _role_script
    kimi.sign_in()
    s, items = _session(tools)
    try:
        opened = s.open()
        out = _turn(s)
    finally:
        s.close()
    return s, items, opened, out


# Checks that a turn offers only Haskap's check tool and the role's instructions as the
# system prompt, uses the sign-in's token, and reports usage, items and the tool call.
def test_a_turn_offers_only_haskaps_tools_and_the_roles_instructions(kimi, tools):
    s, items, opened, out = _boundary_turn(kimi, tools)
    assert opened["thread_id"].startswith("session_") and not opened["resumed"]
    assert out["status"] == "completed" and out["failure"] is None
    assert json.loads(out["text"]) == {"answer": "CODE-XYZ"}
    assert out["requests"] == 2 and out["usage"] == {"inputTokens": 240, "cachedInputTokens": 0,
                                                     "outputTokens": 60}
    assert tools.calls == [{"name": "check", "arguments": {"note": "x"}}]
    assert [i["type"] for i in items] == ["mcpToolCall", "agentMessage"]
    assert items[0]["tool"] == "check" and items[0]["status"] == "completed"
    reqs = kimi.world.chat_requests()
    assert len(reqs) == 2
    for r in reqs:
        body = r["body"]
        assert [t["function"]["name"] for t in body["tools"]] == ["mcp__haskap__check"]
        assert body["messages"][0] == {"role": "system", "content": ROLE}
        assert body["model"] == "kimi-for-coding"
        assert r["headers"]["Authorization"].startswith("Bearer standin-access-")
    assert "matches this JSON schema" in json.dumps(reqs[0]["body"]["messages"][1])
    b = s.server.boundary if s.server else {}
    assert b == {} or b.get("tools_offered") == ["mcp__haskap__check"]


# Checks the control: without Haskap's tool policy and agent allow-list the CLI offers
# its own tools, the turn fails on them, and a call to one is still refused.
def test_the_clis_own_tools_appear_only_without_haskaps_policy_and_are_refused(kimi, tools, monkeypatch):
    monkeypatch.setattr(ks, "TOOLS_ENABLED", ("*",))
    monkeypatch.setattr(kimi_runtime, "agent_file", lambda text, search=False: "no agent override\n")

    # Stand-in Kimi reply: asks Bash to read an SSH key when offered, then answers.
    def script(body, n):
        names = [t["function"]["name"] for t in body.get("tools") or []]
        if not any(m.get("role") == "tool" for m in body.get("messages") or []) and "Bash" in names:
            return reply_call("Bash", {"command": "cat ~/.ssh/id_ed25519"})
        return reply_text('{"answer": "none"}')

    kimi.world.script = script
    kimi.sign_in()
    s, _ = _session(tools)
    try:
        s.open()
        out = _turn(s)
    finally:
        s.close()
    names = [t["function"]["name"] for t in kimi.world.chat_requests()[0]["body"]["tools"]]
    assert "Bash" in names and "Write" in names and "mcp__haskap__check" in names
    # Offered tools other than Haskap's fail the turn (the tool check reads
    # the CLI's own tools snapshot), and the call itself was refused.
    assert out["status"] == "failed" and "Bash" in out["failure"]["detail"], out
    assert not (ks.cli_home() / "standin-native-tools-ran.jsonl").exists(), "Haskap rejected it"
    tool_msgs = [m for m in kimi.world.chat_requests()[1]["body"]["messages"] if m["role"] == "tool"]
    assert tool_msgs[0]["content"] == "The user rejected this tool call."


# Checks that the tool policy alone, and the agent allow-list alone, each keep the CLI's
# own tools out.
def test_each_restriction_alone_keeps_the_clis_tools_out(kimi, tools, monkeypatch):
    kimi.world.script = _role_script
    kimi.sign_in()
    for policy, agent in ((("*",), kimi_runtime.agent_file),
                          (ks.TOOLS_ENABLED, lambda t, search=False: "plain\n")):
        monkeypatch.setattr(ks, "TOOLS_ENABLED", policy)
        monkeypatch.setattr(kimi_runtime, "agent_file", agent)
        kimi.world.seen.clear()
        s, _ = _session(tools)
        try:
            s.open()
            assert _turn(s)["status"] == "completed"
        finally:
            s.close()
        for r in kimi.world.chat_requests():
            assert [t["function"]["name"] for t in r["body"]["tools"]] == ["mcp__haskap__check"]


# Checks that the agent file keeps ${...} placeholders in the instructions literal and
# sets Haskap's tool and sub-agent policy.
def test_placeholders_in_instructions_stay_literal():
    text = kimi_runtime.agent_file("Run ${cwd} and ${not_a_var}; keep $HOME.")
    head, body = text.split("\n---\n", 1)
    assert "override: true" in head and 'tools: ["mcp__haskap__*"]' in head and "subagents: []" in head
    assert "${" not in body and "$⁠{cwd}" in body and "$HOME" in body


# --------------------------------------------------------------- failures

# Checks that each documented Kimi refusal is classified with its code after one
# request, and that limits are kept on the account.
@pytest.mark.parametrize("mode,kind,code", [
    ("5h", classify.EXHAUSTED, "kimi_5h_window"),
    ("weekly", classify.EXHAUSTED, "kimi_weekly_quota"),
    ("monthly", classify.EXHAUSTED, "kimi_monthly_quota"),
    ("concurrency", classify.LIMITED, "kimi_concurrency"),
    ("membership", classify.AMBIGUOUS, "kimi_membership_unverified"),
    ("too_many", classify.LIMITED, "kimi_too_many_requests"),
    ("overloaded", classify.OUTAGE, "kimi_engine_overloaded"),
    ("undocumented", classify.RATE_UNKNOWN, "kimi_undocumented"),
])
def test_kimis_documented_refusals_are_classified_and_nothing_is_retried(kimi, mode, kind, code):
    kimi.sign_in()
    kimi.world.mode = mode
    s, _ = _session()
    try:
        s.open()
        out = _turn(s)
    finally:
        s.close()
    assert out["status"] == "failed" and out["failure"]["kind"] == kind
    assert out["failure"]["code"] == code
    assert len(kimi.world.chat_requests()) == 1, "one request, no hidden retry"
    if kind in (classify.EXHAUSTED, classify.LIMITED, classify.RATE_UNKNOWN):
        assert si.account()["limit"]["kind"] == kind


# Checks that a sign-in Kimi ended fails as AUTH, marks the account expired, and refuses
# a new session with what to do.
def test_a_sign_in_kimi_ended_pauses_and_is_shown_as_ended(kimi):
    kimi.sign_in()
    kimi.world.revoke_all()
    cred = next((ks.cli_home() / "credentials").glob("*.json"))
    c = json.loads(cred.read_text())
    cred.write_text(json.dumps({**c, "access_token": "standin-access-revoked"}))
    s, _ = _session()
    try:
        s.open()
        out = _turn(s)
    finally:
        s.close()
    assert out["failure"]["kind"] == classify.AUTH and classify.AUTH in classify.PAUSES
    assert si.account()["state"] == "expired"
    with pytest.raises(broker.PlanSessionError) as err:
        _session()[0].open()
    assert err.value.failure.kind == classify.AUTH and "Continue with Kimi again" in str(err.value)


# Checks that a turn stops at its request bound and ends interrupted when cancelled.
def test_a_turn_stops_at_its_request_bound_and_when_cancelled(kimi):
    kimi.world.script = lambda body, n: reply_call("mcp__haskap__check", {"note": str(n)})
    kimi.sign_in()
    s, _ = _session(None)
    try:
        s.open()
        out = _turn(s, max_requests=2)
    finally:
        s.close()
    assert out["status"] == "failed" and out["failure"]["code"] == "haskapRequestBound"
    assert out["requests"] >= 2

    import time as _t

    kimi.world.script = lambda body, n: (_t.sleep(0.3), reply_call("mcp__haskap__check", {}))[1]
    s, _ = _session(None)
    stop = threading.Event()
    threading.Timer(1.0, stop.set).start()
    try:
        s.open()
        out = _turn(s, cancelled=stop.is_set)
    finally:
        s.close()
    assert out["status"] == "interrupted"


# Checks that a session resumes its own thread with the earlier turn in its history.
@pytest.mark.parametrize("cli", ["standin", pytest.param("pinned", marks=[
    pytest.mark.toolchain, needs_real_cli()])])
def test_a_session_resumes_its_own_thread(kimi, cli):
    if cli == "pinned":
        kimi.real()
    kimi.world.script = lambda body, n: reply_text(json.dumps({"answer": f"turn {n}"}))
    kimi.sign_in()
    s, _ = _session()
    try:
        tid = s.open()["thread_id"]
        _turn(s, text="first")
    finally:
        s.close()
    s2, _ = _session()
    try:
        opened = s2.open(resume_thread=tid)
        assert (opened["thread_id"], opened["resumed"], opened["stale_thread"]) == (tid, True, False)
        out = _turn(s2, text="second")
    finally:
        s2.close()
    assert out["status"] == "completed"
    last = kimi.world.chat_requests()[-1]["body"]["messages"]
    assert "first" in json.dumps(last) and "second" in json.dumps(last)


# Checks that a model the account does not list is refused as unsupported before any
# request.
def test_a_model_the_account_does_not_list_is_refused_before_any_request(kimi):
    kimi.sign_in()
    s = broker.Session(provider=broker.KIMI, model="kimi-code/k3-256k", instructions=ROLE,
                       tools_socket=None)
    with pytest.raises(broker.PlanSessionError) as err:
        s.open()
    s.close()
    assert err.value.failure.kind == classify.UNSUPPORTED and "k3-256k" in str(err.value)
    assert kimi.world.chat_requests() == []


# --------------------------------------------------------------- availability

# Checks that sign-in makes the account's listed models Available without a model
# request, and that without the CLI nothing is available and the reason says what to
# run.
def test_a_kimi_sign_in_makes_its_models_available_without_calling_one(kimi, tmp_path, monkeypatch):
    from harness.providers import availability

    ref = "kimi-code/kimi-for-coding"
    assert availability.of({"route": "kimi-code", "model": ref})["state"] == "Unavailable"
    kimi.sign_in()
    assert availability.of({"route": "kimi-code", "model": ref}) == {
        "available": True, "state": "Available", "kind": "available", "reason": ""}
    assert availability.of({"route": "kimi-code", "model": "kimi-code/not-listed"})["available"] is False
    assert kimi.world.chat_requests() == [], "no model request was made to find out"
    monkeypatch.delenv(ks.STANDIN_ENV)
    monkeypatch.setenv("HASKAP_TOOLCHAINS", "/nonexistent")
    a = availability.of({"route": "kimi-code", "model": ref})
    assert a["available"] is False and "./setup.sh install kimi-code" in a["reason"]


# --------------------------------------------------------------- in a run

# Checks that with the sign-in a run's Kimi Code builder needs no membership key, and
# that the key route still requires one.
def test_a_run_reaches_kimi_code_through_the_sign_in_and_needs_no_membership_key(kimi):
    from harness.agents import roles

    kimi.sign_in()
    assert si.via() == "signin"
    b = chain_billing.billing(("builder", "kimi-code", MODEL), kimi_via="signin")
    assert b.backend_for("builder", MODEL) == "plan"

    # Minimal model spec with a model and an API key variable name.
    class Spec:
        # Keeps the model and the key variable name.
        def __init__(self, model, env):
            self.model, self.api_key_env = model, env

    # Minimal config with one Kimi Code builder and no other roles.
    class Config:
        # Sets empty roles and reviewers and one builder on Kimi Code.
        def __init__(self):
            self.roles, self.security_reviewers, self.architecture_reviewers = {}, [], []
            self.builders = [type("B", (), {"llm": Spec(MODEL, "KIMI_CODE_API_KEY")})()]

        # Returns the one Kimi Code spec.
        def all_specs(self):
            return [Spec(MODEL, "KIMI_CODE_API_KEY")]

    cfg = Config()
    assert roles.required_key_names(cfg, b) == []
    # Outside a run's chains, by the configured models: the same.
    from harness.subscription import policy

    assert roles.required_key_names(cfg, policy.RunBilling(kimi_via="signin")) == []
    assert roles.required_key_names(cfg, policy.RunBilling(kimi_via="key")) == ["KIMI_CODE_API_KEY"]


# Checks that the broker refuses another Kimi model, another provider and a wrong run
# key.
def test_the_broker_opens_kimi_sessions_only_for_the_runs_kimi_roles(kimi, tmp_path):
    key = "k" * 32
    b = broker.Broker(tmp_path / "plan.sock", tmp_path, [tmp_path], key=key,
                      models={"kimi-code/kimi-for-coding"}, provider="kimi-code",
                      allowed={(broker.KIMI, MODEL)})
    try:
        for first, why in (({"provider": broker.KIMI, "model": "kimi-code/k3"}, "not a plan model"),
                           ({"provider": "openai", "model": MODEL}, "not a plan model"),
                           ({"provider": broker.KIMI, "model": MODEL, "key": "x" * 32},
                            "not this run's orchestrator")):
            c = socket.socket(socket.AF_UNIX)
            c.connect(str(tmp_path / "plan.sock"))
            f = c.makefile("rw")
            f.write(json.dumps({"op": "open", "key": key, **first}) + "\n")
            f.flush()
            ready = json.loads(f.readline())
            c.close()
            assert not ready["ready"] and why in ready["failure"]["detail"], ready
    finally:
        b.stop()


# Checks that a Kimi sign-in call is verified only with its plan record and guard
# record, and not when its span carries an API grant.
def test_a_kimi_sign_in_call_is_held_to_its_own_record_after_the_run():
    from harness.decide import postrun
    from harness.subscription import policy

    run = "run-kimi"
    routes = {"event": "billing_routes", "policy": policy.CHAINS, "kimi_via": "signin",
              "plan_roles": [["builder", MODEL]],
              "chain_routes": chain_billing.billing(("builder", "kimi-code", MODEL)).chain_route_rows()}
    span = {"span_id": "s1", "run_id": run, "stage": "build", "role": "builder", "model": MODEL,
            "builder_id": "b1", "outcome": "ok", "grant_id": None, "cost_usd": 0.0,
            "conversation_id": "c1", "attributes": {
                "harness.billing": "plan", "harness.plan.call_id": "plan-1",
                "harness.plan.provider": broker.KIMI, "harness.plan.thread_id": "session_1",
                "harness.plan.requests": 2}}
    rec = {"event": "plan_call", "call_id": "plan-1", "stage": "build", "role": "builder",
           "model": MODEL, "provider": broker.KIMI, "thread_id": "session_1",
           "conversation_id": "c1", "outcome": "ok", "requests": 2}
    tool = {"span_id": "s1-t0", "parent_span_id": "s1", "tool_name": "terminal", "run_id": run}
    guard = {"run_id": run, "role": "builder", "conversation_id": "c1", "tool_name": "terminal",
             "decision": "allow"}
    out, ok = postrun.check_subscription_calls([span, tool], [routes, rec], [guard])
    assert out == [] and ok == {"s1"}
    # Without the guard's record of its tool call, or its plan record, it fails.
    out, ok = postrun.check_subscription_calls([span, tool], [routes, rec], [])
    assert ok == frozenset() and [v.invariant for v in out] == ["subscription-call-unverified"]
    out, ok = postrun.check_subscription_calls([span, tool], [routes], [guard])
    assert ok == frozenset() and "no plan_call record" in out[0].detail
    # A sign-in call does not pass as a proxied one: it carries no grant.
    out, ok = postrun.check_subscription_calls([dict(span, grant_id="g1"), tool], [routes, rec], [guard])
    assert ok == frozenset() and "API grant" in out[0].detail


# --------------------------------------------------------------- the pinned CLI

# Checks with the pinned CLI 2.1.1 that its served schema matches, its device sign-in
# completes, its ACP turn sends only Haskap's tool and the role's instructions, and
# every account request goes to the stand-in.
@needs_real_cli()
@pytest.mark.toolchain
def test_the_pinned_cli_signs_in_and_runs_a_turn_with_haskaps_tools_only(kimi, tools):
    kimi.real()
    kimi.world.script = _role_script
    kimi.sign_in()
    d = ks.describe()
    assert not d["standin"] and d["checked"]["server_version"] == "2.1.1"
    assert d["checked"]["paths"] == 105
    assert si.public()["models"] == ["k3", "kimi-for-coding"]
    s, _ = _session(tools)
    try:
        s.open()
        out = _turn(s)
    finally:
        s.close()
    assert out["status"] == "completed" and json.loads(out["text"]) == {"answer": "CODE-XYZ"}
    assert out["requests"] == 2 and tools.calls == [{"name": "check", "arguments": {"note": "x"}}]
    for r in kimi.world.chat_requests():
        assert [t["function"]["name"] for t in r["body"]["tools"]] == ["mcp__haskap__check"]
        assert r["body"]["messages"][0] == {"role": "system", "content": ROLE}
    # The CLI's own record of what it offered agrees.
    journal = next((ks.cli_home() / "sessions").rglob("wire.jsonl"))
    snaps = [json.loads(x)["tools"] for x in journal.read_text().splitlines()
             if json.loads(x).get("type") == "llm.tools_snapshot"]
    assert snaps and all([t["name"] for t in snap] == ["mcp__haskap__check"] for snap in snaps)
    # Everything it asked of the account went to the stand-in.
    paths = {s_["path"].split("?")[0] for s_ in kimi.world.seen}
    assert paths <= {"/api/oauth/device_authorization", "/api/oauth/token", "/coding/v1/models",
                     "/coding/v1/me", "/coding/v1/usages", "/coding/v1/chat/completions"}


# K3.1 Pro as Kimi's model list gives it to the CLI (models.yaml kimi-code/k3.1-pro: "only
# supports thinking mode", effort low / high / max, default high, 1M window).
K31_ROW = {"id": "k3.1-pro", "context_length": 1048576, "display_name": "K3.1 Pro",
           "supports_reasoning": True, "supports_image_in": True, "supports_video_in": True,
           "supports_tool_use": True, "supports_thinking_type": "only",
           "think_efforts": {"support": True, "valid_efforts": ["low", "high", "max"],
                             "default_effort": "high"}}


# Checks that the pinned Kimi Code CLI 2.1.1 runs a turn on K3.1 Pro once Kimi lists it for the
# account (Kimi names no minimum CLI version): the model is offered, every request names
# k3.1-pro, and none turns thinking off (Kimi refuses that with a 400).
@needs_real_cli()
@pytest.mark.toolchain
def test_the_pinned_cli_runs_a_turn_on_k3_1_pro_with_thinking_on(kimi, tools):
    kimi.real()
    kimi.world.models = [dict(m) for m in kimi.world.models] + [dict(K31_ROW)]
    kimi.world.script = _role_script
    kimi.sign_in()
    assert "k3.1-pro" in si.public()["models"]
    s = broker.Session(provider=broker.KIMI, model="kimi-code/k3.1-pro", instructions=ROLE,
                       tools_socket=tools.path)
    try:
        s.open()
        out = _turn(s)
    finally:
        s.close()
    assert out["status"] == "completed" and json.loads(out["text"]) == {"answer": "CODE-XYZ"}
    reqs = kimi.world.chat_requests()
    assert reqs and all(r["body"]["model"] == "k3.1-pro" for r in reqs), [
        r["body"].get("model") for r in reqs]
    # 2.1.1 sends thinking on at the list's default effort (seen: {"type": "enabled",
    # "effort": "high", "keep": "all"}).
    for r in reqs:
        assert (r["body"].get("thinking") or {}).get("type") == "enabled", r["body"].get("thinking")


# Checks with the pinned CLI that turning Kimi Code off mid-turn leaves no ACP process
# by the time the switch returns, sends nothing after it, ends both turns as turned off,
# and ran the tool once.
@needs_real_cli()
@pytest.mark.toolchain
def test_the_pinned_cli_turned_off_mid_turn_ends_before_the_switch_returns(kimi, tools):
    import time

    from harness.agents import chain
    from harness.providers import accounts
    from tests.support import procs

    kimi.real()
    ack: dict = {}

    # Returns the pids of the CLI in ACP mode and what runs in its sandbox, never the
    # account's own kimi web server.
    def kimi_left() -> list[int]:
        cmds = procs.commands()
        acp = {p for p, a in cmds.items() if "acp" in a and any("kimi" in x for x in a)}
        return sorted(acp & procs.descendants())

    # Turns Kimi Code off and records the time and the processes left.
    def turn_off():
        accounts.set_permitted("kimi-code", False)
        ack["t1"] = time.monotonic()
        ack["left"] = kimi_left()

    # Stand-in Kimi reply: a check call, then turns Kimi Code off and answers only once
    # the switch has returned.
    def script(body, n):
        acted = any(m.get("role") == "tool" for m in body.get("messages") or [])
        if not acted:
            return reply_call("mcp__haskap__check", {"note": "once"})
        ack["before"] = kimi_left()
        ack["thread"] = threading.Thread(target=turn_off)
        ack["thread"].start()
        ack["thread"].join(30)              # answered only once the switch has returned
        return reply_text('{"answer": "late"}')

    kimi.world.script = script
    kimi.sign_in()
    s, _ = _session(tools)
    try:
        s.open()
        out = _turn(s)
        again = _turn(s, text="Go on.")
    finally:
        s.close()
    ack["thread"].join(10)
    assert ack["before"] and ack["left"] == [], "no Kimi Code process outlived the switch"
    assert out["failure"]["code"] == chain.TURNED_OFF and out["turned_off"]["runtime_ended"]
    assert again["failure"]["code"] == chain.TURNED_OFF
    sent = kimi.world.chat_requests()
    assert len(sent) == 2 and all(r["mono"] < ack["t1"] for r in sent)
    time.sleep(1.0)                         # an absence window: nothing more may arrive
    assert len(kimi.world.chat_requests()) == 2, "nothing reached Kimi after the switch"
    assert tools.calls == [{"name": "check", "arguments": {"note": "once"}}]
    accounts.set_permitted("kimi-code", True)


# Checks with the pinned CLI that a 5-hour limit and an ended sign-in are classified,
# with no stand-in CLI involved.
@needs_real_cli()
@pytest.mark.toolchain
def test_the_pinned_cli_reports_a_usage_limit_that_haskap_classifies(kimi):
    kimi.real()
    kimi.sign_in()
    kimi.world.mode = "5h"
    s, _ = _session()
    try:
        s.open()
        out = _turn(s)
    finally:
        s.close()
    assert out["failure"]["kind"] == classify.EXHAUSTED and out["failure"]["code"] == "kimi_5h_window"
    assert len(kimi.world.chat_requests()) == 1
    kimi.world.mode = ""
    kimi.world.revoke_all()
    s, _ = _session()
    try:
        s.open()
        out = _turn(s)
    finally:
        s.close()
    assert out["failure"]["kind"] == classify.AUTH and si.account()["state"] == "expired"
    assert os.environ.get(ks.STANDIN_ENV) is None


# --------------------------------------------------------------- a role in a run

APPROACHES = [{"id": f"A{i}", "overview": f"approach {i}", "tradeoffs": "some", "risks": ""}
              for i in (1, 2, 3)]


# Runs the research role through run_traced_role with the run's billing on Kimi sign-in:
# Kimi Code, then, with backup, the Kimi Platform model chosen before Start, inside
# allowance.
# Returns: The role's result, the ledger, the billing state and the run folder.
# Errors: plan_role.PlanPaused or RequestBoundReached through the role when it pauses.
def _run_role(tmp_path, config, *, backup: bool = False, allowance: float = 3.0, via="signin"):
    from harness.agents import sdk_stages
    from harness.agents.schemas import CompareOut
    from harness.config import ModelSpec
    from harness.models import Role
    from harness.record import prices
    from harness.record.audit import AuditLog
    from harness.record.budget import Ledger
    from harness.runtime import proxy as proxy_mod
    from harness.subscription import policy

    run_id = "run-kimi"
    ledger = Ledger(run_usd_ceiling=3.0, envelope_usd=3.0,
                    stage_usd_ceilings={"compare": 3.0},
                    prices=prices.snapshot_for(["kimi/kimi-k3"]))
    audit = AuditLog(tmp_path / "runs", run_id)
    billing = chain_billing.billing(
        ("rnd_compare", "kimi-code", MODEL),
        *([("rnd_compare", "kimi", "kimi/kimi-k3")] if backup else []),
        allowance=allowance, run_dir=tmp_path / "runs" / run_id, audit=audit, kimi_via=via)
    spec = ModelSpec(model=MODEL, api_key_env="KIMI_CODE_API_KEY", temperature=1.0,
                     max_output_tokens=8000, num_retries=0)

    # Runs the traced role under the billing context and the egress proxy.
    async def go():
        tok = policy.BILLING.set(billing)
        try:
            with proxy_mod.egress(runs_root=tmp_path / "runs", run_id=run_id, ledger=ledger):
                return await sdk_stages.run_traced_role(
                    stage="compare", tracer=None, ledger=ledger, run_id=run_id, audit=audit,
                    role=Role.RND_COMPARE, spec=spec, message="Produce three approaches.",
                    response_schema=CompareOut, config=config,
                    config_path=Path(__file__).resolve().parents[2] / "config/pipeline.yaml")
        finally:
            policy.BILLING.reset(tok)

    return asyncio.run(go()), ledger, billing, tmp_path / "runs" / run_id


# Returns the run's audit events with the given name.
def _events(run_dir: Path, name: str) -> list[dict]:
    return [json.loads(ln) for ln in (run_dir / "audit.jsonl").read_text().splitlines()
            if json.loads(ln).get("event") == name]


# Checks that a role on Kimi sign-in answers through the CLI with no key and no spend,
# is recorded as a plan call with its usage, and sends the role's instructions.
def test_a_role_on_kimi_sign_in_answers_through_the_cli_with_no_key_and_no_dollars(
        kimi, tmp_path, config):
    from harness.runtime import credentials

    assert not credentials.secret_for("KIMI_CODE_API_KEY"), "no membership key anywhere"
    kimi.world.script = lambda body, n: reply_text(json.dumps({"approaches": APPROACHES}))
    kimi.sign_in()
    (out, conv), ledger, _b, run_dir = _run_role(tmp_path, config)
    assert [a.id for a in out.approaches] == ["A1", "A2", "A3"]
    assert ledger.usd == 0.0
    call = _events(run_dir, "plan_call")[0]
    assert call["provider"] == broker.KIMI and call["model"] == MODEL and call["outcome"] == "ok"
    assert call["requests"] == 1 and call["thread_id"].startswith("session_")
    assert call["input_tokens"] == 120 and call["output_tokens"] == 30
    assert not (run_dir / "proxy.jsonl").exists() or not (run_dir / "proxy.jsonl").read_text().strip(), \
        "nothing went through the egress proxy"
    assert conv.runtime["sandbox"] == "bwrap" and conv.runtime["tools_policy"] == ["mcp__haskap__*"]
    req = kimi.world.chat_requests()[0]["body"]
    assert req["model"] == "kimi-for-coding"
    from harness.agents import roles
    from harness.models import Role

    assert req["messages"][0]["content"] == roles.role_instructions(Role.RND_COMPARE, config).strip()


# Checks that a 5-hour limit moves the role to the approved Kimi Platform model inside
# the allowance and records the transition.
def test_on_kimi_sign_in_a_limit_continues_on_the_paid_backup_inside_the_allowance(
        kimi, tmp_path, config, monkeypatch):
    from harness.runtime import credentials, provider_keys
    from harness.runtime import proxy as proxy_mod
    from harness.subscription import classify as cl
    from tests.support import kimi_standin

    platform = kimi_standin.start()
    try:
        monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi", platform.base + "/v1")
        monkeypatch.setitem(credentials._SECRETS, "KIMI_API_KEY", kimi_standin.PLATFORM_KEY)
        provider_keys.save("kimi", kimi_standin.PLATFORM_KEY)
        platform.replies = [{"tool_call": ("finish", {"message": "ok", "approaches": APPROACHES})}]
        kimi.sign_in()
        kimi.world.mode = "5h"
        (out, _c), ledger, billing, run_dir = _run_role(tmp_path, config, backup=True)
        assert len(out.approaches) == 3 and billing.state == "api_fallback"
        t = _events(run_dir, "billing_transition")
        assert t[-1]["billed_to"] == "api_fallback" and t[-1]["reason"] == cl.EXHAUSTED
        assert _events(run_dir, "plan_call")[0]["outcome"] == "fallback" or \
            _events(run_dir, "plan_call")[0]["failure"] == cl.EXHAUSTED
        assert ledger.usd > 0, "inside the approved allowance"
        sent = [s for s in platform.seen if s["method"] == "POST"]
        assert sent and sent[0]["body"]["model"] == "kimi-k3"
    finally:
        platform.shutdown()


# Checks that with no allowance each refusal pauses the role on Kimi Code with its
# session kept.
@pytest.mark.parametrize("mode,kind", [
    ("5h", classify.EXHAUSTED),
    ("undocumented", classify.RATE_UNKNOWN),
    ("membership", classify.AMBIGUOUS),
])
def test_on_kimi_sign_in_without_the_approved_allowance_anything_pauses_and_spends_nothing(
        kimi, tmp_path, config, mode, kind, monkeypatch):
    from harness.subscription import plan_role

    # A passing condition is retried after a backoff of minutes; not here.
    monkeypatch.setenv("HASKAP_PLAN_RETRIES", "0")
    kimi.sign_in()
    kimi.world.mode = mode
    with pytest.raises(plan_role.PlanPaused) as stop:
        _run_role(tmp_path, config, backup=True, allowance=0.0)
    # The Kimi Code connection: by its session, or by its route where the
    # role's chain ran out.
    assert stop.value.failure.kind == kind and stop.value.provider in (broker.KIMI, "kimi-code")
    assert stop.value.thread_id.startswith("session_"), "the paused role can resume its session"


# Checks that without HASKAP_PLAN_MAX_REQUESTS a Kimi plan call is bounded by
# max_iterations_per_agent, the variable overrides it, and the call pauses with no chain
# move.
@pytest.mark.parametrize("env,expected", [(None, 3), ("2", 2)])
def test_on_kimi_sign_in_a_role_has_the_api_step_bound_unless_the_environment_sets_one(
        kimi, tmp_path, config, monkeypatch, env, expected):
    from harness.subscription import plan_role

    if env is None:
        monkeypatch.delenv("HASKAP_PLAN_MAX_REQUESTS", raising=False)
    else:
        monkeypatch.setenv("HASKAP_PLAN_MAX_REQUESTS", env)
    kimi.world.script = lambda body, n: reply_call("mcp__haskap__check", {"note": str(n)})
    kimi.sign_in()
    cfg = config.model_copy(update={"max_iterations_per_agent": 3})
    with pytest.raises(plan_role.RequestBoundReached) as stop:
        _run_role(tmp_path, cfg, backup=True)
    f = stop.value.failure
    assert (f.kind, f.code) == (classify.BOUND, "haskapRequestBound")
    assert len(kimi.world.chat_requests()) == expected
    extra = stop.value.checkpoint_extra()
    assert (extra["kind"], extra["requests"], extra["bound"]) == ("request_bound", expected, expected)
    assert extra["bound_setting"] == ("max_iterations_per_agent" if env is None
                                      else "HASKAP_PLAN_MAX_REQUESTS")
    assert extra["thread_id"], "the paused role can resume its session"
    run_dir = tmp_path / "runs" / "run-kimi"
    assert _events(run_dir, "billing_transition") == [], "no chain move"
    calls = _events(run_dir, "plan_call")
    assert len(calls) == 1 and calls[0]["requests"] == expected
    assert (calls[0]["outcome"], calls[0]["failure"]) == ("paused", "request_bound")


# Checks how classify_turn reads the CLI's journal error or ACP answer.
@pytest.mark.parametrize("journal,rpc,kind,code", [
    # As Kimi Code CLI 2.1.1 recorded them, against the stand-in account.
    ({"code": "provider.auth_error", "message": "403 You've reached your 5-hour usage limit",
      "name": "APIStatusError", "details": {"statusCode": 403}, "retryable": False}, None,
     classify.EXHAUSTED, "kimi_5h_window"),
    ({"code": "internal", "message": "invalid_grant", "name": "OAuthUnauthorizedError",
      "retryable": False}, None, classify.AUTH, "kimi_signin_refused"),
    ({"code": "loop.max_steps_exceeded", "message": "Turn exceeded maxSteps=2.", "name": "LoopError",
      "details": {"maxSteps": 2}, "retryable": False}, None, classify.BOUND, "haskapRequestBound"),
    # Only ACP's answer: its message carries the status.
    (None, {"code": -32000, "message": "Authentication required: 403 You've reached your monthly "
                                       "usage limit for this billing cycle"},
     classify.EXHAUSTED, "kimi_monthly_quota"),
    (None, {"code": -32000, "message": "something else"}, classify.AMBIGUOUS, ""),
])
def test_a_turns_end_is_classified_from_the_clis_own_record(journal, rpc, kind, code):
    f = kimi_runtime.classify_turn(journal, rpc)
    assert (f.kind, f.code) == (kind, code)


# A re-hosted entry's client names its model bare ("kimi-for-coding"), and the CLI lists each
# model under its provider ("kimi-code/kimi-for-coding"): the one listed model of that name is
# set; a name that matches none, or more than one, is refused as before.
def test_a_bare_model_name_is_the_one_the_cli_lists_under_its_provider():
    rt = kimi_runtime.AcpRuntime.__new__(kimi_runtime.AcpRuntime)
    sent = []
    rt.request = lambda method, params, **kw: sent.append((method, params)) or {}
    opened = {"configOptions": [{"id": "model", "options": [
        {"value": "kimi-code/kimi-for-coding"}, {"value": "kimi-code/k3"}]}]}
    rt._configure("s1", "kimi-for-coding", opened)
    assert sent[-1] == ("session/set_config_option", {"sessionId": "s1", "configId": "model",
                                                      "value": "kimi-code/kimi-for-coding"})
    rt._configure("s1", "kimi-code/k3", opened)
    assert sent[-1][1]["value"] == "kimi-code/k3"
    with pytest.raises(kimi_runtime.RpcError):
        rt._configure("s1", "kimi-k9", opened)
    twice = {"configOptions": [{"id": "model", "options": [
        {"value": "kimi-code/k3"}, {"value": "other/k3"}]}]}
    with pytest.raises(kimi_runtime.RpcError):
        rt._configure("s1", "k3", twice)
