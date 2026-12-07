# tests/subscriptions/test_kimi_runtime.py
# Purpose: Checks model calls on Kimi sign-in: a role's turn through the Kimi Code CLI
#   in ACP mode with Haskap's tools only, its instructions as the system prompt, its
#   usage from the CLI's own record and its failures classified; model availability; and
#   the run's records holding such a call to its own evidence.
# Used by: pytest (scripts/run_tests.py collects it); its Tools stand-in and helpers are
#   imported by six other modules in tests/subscriptions/.
# The stand-in CLI and account (tests/support/kimi_cli_standin.py,
# tests/support/kimi_world.py) run everywhere; the tests marked toolchain repeat the
# boundary checks against the pinned CLI itself, pointed at the same stand-in account.
# Nothing leaves 127.0.0.1.

from __future__ import annotations

import json
import os
import socket
import threading
from pathlib import Path

import pytest

from harness.subscription import broker, classify, kimi_runtime
from harness.subscription import kimi_server as ks
from harness.subscription import kimi_signin as si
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


# Returns the run's audit events with the given name.
def _events(run_dir: Path, name: str) -> list[dict]:
    return [json.loads(ln) for ln in (run_dir / "audit.jsonl").read_text().splitlines()
            if json.loads(ln).get("event") == name]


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
