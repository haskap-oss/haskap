# tests/security/test_risk_run_model.py
# Purpose: Checks the safety model a run with no saved-profile caller (a host run, a live
#   entry test) gives its risky-command check: a small model on the run's own connection,
#   asked through the run's proxy on a grant of its own, its requests on the run's budget and
#   in the proxy's records, and its decision (with which model made it) in the run's
#   risk-check record. Fails closed exactly as before when no model is there or it errors;
#   a command the deterministic first pass finds nothing in never reaches the model.
# Used by: pytest. Offline: the plan's own client is a scripted session, the API provider a
#   scripted answer; nothing is sent anywhere.

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from harness.entries import rehost
from harness.entries import step as entry_step
from harness.record import jsonl
from harness.runtime import proxy as proxy_mod
from harness.runtime import risk_checker as rc
from harness.runtime import risk_model as rm


# An escalated but harmless command: a heredoc writing notes that name a site (the first
# pass escalates any command naming a host not yet seen on this installation; an allowed
# one is then remembered, so each test names a host of its own).
def heredoc() -> str:
    import secrets

    return ("cat > NOTES.md <<'EOF'\n# Notes\nThe json module: "
            f"https://docs-{secrets.token_hex(4)}.example/3/library/json.html\nEOF")


# A risky form the safety model decides; a download fed to a shell is refused by rule.
FETCHED = "pip install https://example.com/tool.whl"
PASS = '{"verdict": "pass", "reasoning": "It writes a notes file in the workspace."}'
BLOCK = '{"verdict": "block", "reasoning": "It runs a script fetched from the network."}'


def run(awaitable):
    return asyncio.run(awaitable)


# A plan session that answers each turn with the next of ``answers`` (a text, or ("fail",
# kind)), keeping what it was given.
class Session:
    def __init__(self, answers, seen):
        self.answers, self.seen = answers, seen
        self.closed = False

    def turn(self, **kw):
        self.seen.append(kw["text"])
        a = self.answers.pop(0)
        if isinstance(a, tuple):
            return {"status": "failed", "failure": {"kind": a[1], "detail": "scripted"}}
        return {"status": "completed", "text": a, "usage": {"inputTokens": 120,
                                                           "outputTokens": 20}}

    def close(self):
        self.closed = True


# A real proxy whose plan conversations are the scripted Session and whose connection is
# on; yields (proxy, what each session was given: instructions, turns).
@pytest.fixture
def plan_proxy(monkeypatch):
    from harness.runtime import dispatch_gate

    monkeypatch.setattr(dispatch_gate, "decide",
                        lambda *a, **k: SimpleNamespace(ok=True, billing="subscription"))
    answers: list = []
    opened: list[dict] = []
    turns: list[str] = []

    def conversation(self, grant, req):
        convs = self.rehosted.setdefault(grant.grant_id, {})
        if req.key not in convs:
            def opener(**kw):
                opened.append(kw)
                return Session(answers, turns), {}
            convs[req.key] = rehost.Conversation(grant.rehost, req.model, open_session=opener)
        return convs[req.key]

    monkeypatch.setattr(proxy_mod.ProxyState, "conversation", conversation)
    with proxy_mod.Proxy({}, generations={}) as p:
        yield SimpleNamespace(proxy=p, answers=answers, opened=opened, turns=turns)


def _checker(tmp_path, p, *, model="claude-code/claude-haiku-5-5", call_id="entry-x-1",
             route="claude-code"):
    caller = rm.RunConnectionCaller(state=p.state, base_url=p.base_url, route=route,
                                    model=model, call_id=call_id, agent="claude-code")
    return rc.RiskChecker(tmp_path, model_caller=caller)


def _rows(tmp_path):
    return jsonl.read_jsonl(tmp_path / rc.RECORD_FILE)


def test_the_run_connections_small_model_is_chosen_from_the_light_tier():
    assert rm.small_model("claude-code", "claude-code/claude-opus-5-5") == \
        "claude-code/claude-haiku-5-5"
    assert rm.small_model("chatgpt", "chatgpt/gpt-6.1-sol") == "chatgpt/gpt-6-luna"
    assert rm.small_model("anthropic", "anthropic/claude-opus-5-5") == \
        "anthropic/claude-haiku-5-5"
    # A connection serving none of them: the run's own model.
    assert rm.small_model("no-such-route", "no-such-route/m") == "no-such-route/m"


def test_an_escalated_harmless_command_is_allowed_by_the_model_and_recorded(
        tmp_path, plan_proxy):
    p = plan_proxy.proxy
    plan_proxy.answers.append(PASS)
    HEREDOC = heredoc()
    # The first pass escalates it.
    assert rc.classify(rc._mark_first_seen(rc.ActionMetadata(command=HEREDOC))).risky
    decision = run(_checker(tmp_path, p).check({"command": HEREDOC}, goal="Write notes",
                                               agent="claude-code"))
    assert decision.allowed and decision.source == "model"
    assert decision.reason == "It writes a notes file in the workspace."
    # The plan's own client answered it, with Haskap's instructions and only the packet.
    [opened] = plan_proxy.opened
    assert opened["provider"] == "claude-code" and opened["model"] == "claude-haiku-5-5"
    assert opened["tools_socket"] is None
    assert "risky-action checker" in opened["instructions"]
    assert '"verdict"' in opened["instructions"]
    assert "NOTES.md" in plan_proxy.turns[0] and "NOTES.md" not in opened["instructions"]
    # On the proxy's record, under its own role and grant, on the step's call; revoked.
    [call] = [c for c in p.state.calls if c.role == rm.RUN_ROLE]
    assert call.provider == "claude-code" and call.billing == "subscription"
    assert call.call_id == "entry-x-1" and call.status == 200
    assert call.model == "anthropic/claude-haiku-5-5" and call.tokens == 140
    assert all(g.revoked for g in p.state._grants.values())
    # In the run's risk-check record: what it allowed, why, and which model said so.
    [row] = _rows(tmp_path)
    assert row["decision"] == "allow" and row["source"] == "model" and row["model_request"]
    assert row["action"]["command"] == HEREDOC
    assert row["checked_by"] == {
        "connection": "claude-code", "model": "claude-code/claude-haiku-5-5",
        "answered_model": "claude-haiku-5-5", "grant_id": call.grant_id,
        "request_id": call.request_id, "billing": "subscription"}


def test_a_command_the_model_refuses_is_refused_with_its_reason(tmp_path, plan_proxy):
    plan_proxy.answers.append("```json\n" + BLOCK + "\n```")
    decision = run(_checker(tmp_path, plan_proxy.proxy).check({"command": FETCHED}))
    assert not decision.allowed and decision.source == "model"
    assert decision.reason == ("Blocked by the Safety checker: It runs a script fetched from "
                               "the network.")
    [row] = _rows(tmp_path)
    assert row["decision"] == "block" and row["checked_by"]["model"] == \
        "claude-code/claude-haiku-5-5"


def test_a_command_the_first_pass_clears_never_reaches_the_model(tmp_path, plan_proxy):
    decision = run(_checker(tmp_path, plan_proxy.proxy).check(
        {"command": "printf 'hello\\n' > hello.txt"}))
    assert decision.allowed and decision.source == "deterministic"
    assert not plan_proxy.opened and not plan_proxy.proxy.state.calls
    assert "checked_by" not in _rows(tmp_path)[0]


def test_a_run_past_its_safety_request_limit_is_refused_without_asking(tmp_path, plan_proxy):
    checker = _checker(tmp_path, plan_proxy.proxy)
    checker.max_requests = 0
    decision = run(checker.check({"command": heredoc()}))
    assert not decision.allowed and decision.source == "fail_safe"
    assert "request limit reached" in decision.reason
    assert not plan_proxy.opened and not plan_proxy.proxy.state.calls


def test_no_model_still_refuses_every_escalated_command(tmp_path):
    decision = run(rc.RiskChecker(tmp_path).check({"command": heredoc()}))
    assert not decision.allowed and decision.source == "fail_safe"
    assert decision.reason == "Blocked by the Safety checker: Safety checker is unavailable."


@pytest.mark.parametrize("answer", [
    ("fail", "rate_limited"),            # the plan's turn failed (a limit)
    ("fail", "unknown"),                 # the plan's turn failed
    "I think this is fine.",             # not a verdict
    '{"verdict": "allow"}',              # no reasoning, unknown verdict word
    '{"verdict": "pass", "reasoning": "ok"} and more',
])
def test_a_model_error_or_malformed_answer_refuses(tmp_path, plan_proxy, answer):
    plan_proxy.answers.append(answer)
    decision = run(_checker(tmp_path, plan_proxy.proxy).check({"command": heredoc()}))
    assert not decision.allowed and decision.source == "fail_safe"
    assert decision.reason == ("Blocked by the Safety checker: Safety checker failed or "
                               "returned a malformed decision.")
    assert all(g.revoked for g in plan_proxy.proxy.state._grants.values())


def test_a_disconnected_connection_refuses(tmp_path, monkeypatch):
    from harness.runtime import dispatch_gate

    monkeypatch.setattr(dispatch_gate, "decide", lambda *a, **k: SimpleNamespace(
        ok=False, billing="subscription", state="off", code="off", reason="turned off"))
    with proxy_mod.Proxy({}, generations={}) as p:
        decision = run(_checker(tmp_path, p).check({"command": heredoc()}))
    assert not decision.allowed and decision.source == "fail_safe"


def test_an_answer_from_another_model_refuses(tmp_path):
    state = proxy_mod.ProxyState({}, generations={})

    def post(url, token, body, timeout):
        grant = state.grant_for(token)
        state.record(proxy_mod.CallRecord(
            grant_id=grant.grant_id, role=grant.role, builder_id=None, provider="anthropic",
            route="/v1/messages", status=200, answered_model="claude-opus-5-5"))
        return 200, {"content": [{"type": "text", "text": PASS}]}

    caller = rm.RunConnectionCaller(state=state, base_url="http://127.0.0.1:1",
                                    route="anthropic", model="anthropic/claude-haiku-5-5",
                                    post=post)
    decision = run(rc.RiskChecker(tmp_path, model_caller=caller).check({"command": heredoc()}))
    assert not decision.allowed and decision.source == "fail_safe"


# On an API key, the request is the step's call's like the entry's own: reserved and charged
# on the run's budget ledger by the proxy.
def test_an_api_requests_spend_is_charged_to_the_steps_call(tmp_path, monkeypatch):
    from harness.record.budget import Ledger
    from harness.runtime import dispatch_gate

    monkeypatch.setattr(dispatch_gate, "decide",
                        lambda *a, **k: SimpleNamespace(ok=True, billing="api"))
    sent = []

    def forward(self, provider, key, body, stream=False, auth=None, purpose=None):
        sent.append((provider, key, json.loads(body)))
        return 200, json.dumps({
            "id": "msg_1", "type": "message", "role": "assistant",
            "model": "claude-haiku-5-5", "content": [{"type": "text", "text": PASS}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 400, "output_tokens": 30}}).encode(), {}

    monkeypatch.setattr(proxy_mod._Handler, "_forward", forward)
    ledger = Ledger(run_usd_ceiling=1.0)
    ledger.admit(call_id="entry-x-1", stage="build", role="builder",
                 model="anthropic/claude-haiku-5-5")
    key_env = proxy_mod.KEY_ENV["anthropic"]
    with proxy_mod.Proxy({key_env: "sk-test"}, generations={}, ledger=ledger) as p:
        decision = run(_checker(tmp_path, p, model="anthropic/claude-haiku-5-5",
                                route="anthropic").check({"command": heredoc()}))
        [call] = [c for c in p.state.calls if c.role == rm.RUN_ROLE]
    assert decision.allowed and decision.source == "model"
    [(provider, key, body)] = sent
    assert provider == "anthropic" and key == "sk-test"
    assert body["model"] == "claude-haiku-5-5" and not body.get("tools")
    assert call.billing == "api" and call.call_id == "entry-x-1"
    assert call.calculated_usd and call.calculated_usd > 0
    assert ledger.outstanding.get("entry-x-1", 0.0) == pytest.approx(call.calculated_usd)
    assert _rows(tmp_path)[0]["checked_by"]["billing"] == "api"


# A host run's entry step (no saved-profile caller, config None) gives its checker the
# safety model on the run's connection, on the step's admitted call.
def test_a_host_runs_entry_step_gives_its_checker_the_run_connections_model(
        tmp_path, monkeypatch):
    from harness.entries import broker
    from harness.entries import run as entry_run
    from harness.entries.contract import Outcome

    seen = {}

    def run_entry(*a, **kw):
        seen.update(kw)
        return Outcome(status="completed")

    class Ledger:
        def admit(self, **kw):
            seen["admitted"] = kw["call_id"]

        def settle(self, call_id, **kw):
            pass

    monkeypatch.setattr(entry_run, "run_entry", run_entry)
    monkeypatch.setenv(broker.SOCKET_ENV, "/tmp/x.sock")
    fake = SimpleNamespace(state=SimpleNamespace(ledger=Ledger()),
                           base_url="http://127.0.0.1:4321")
    token = proxy_mod._PROXY.set(fake)
    try:
        entry_step.run_in(
            run_dir=tmp_path, folder=tmp_path / "f", entry="claude-code",
            entry_point="change", workspace=tmp_path, task_text="t", route="claude-code",
            model="claude-code/claude-opus-5-5", config=None, ticket_id="T", state="s",
            record=lambda e: None)
    finally:
        proxy_mod._PROXY.reset(token)
    caller = seen["checker"].model_caller
    assert isinstance(caller, rm.RunConnectionCaller)
    assert caller.route == "claude-code" and caller.model == "claude-code/claude-haiku-5-5"
    assert caller.call_id == seen["call_id"] == seen["admitted"]
    assert caller.state is fake.state and caller.base_url == "http://127.0.0.1:4321"


def test_a_checker_that_has_a_model_or_a_step_with_no_connection_is_left_alone(tmp_path):
    proxy = SimpleNamespace(state=object(), base_url="http://127.0.0.1:1")
    own = rc.RiskChecker(tmp_path, model_caller=lambda packet: None)
    before = own.model_caller
    entry_step._on_run_connection(own, proxy, "claude-code", "claude-code/m", "c", "e")
    assert own.model_caller is before
    bare = rc.RiskChecker(tmp_path)
    entry_step._on_run_connection(bare, proxy, "", "", "c", "e")
    assert bare.model_caller is None
    stand_in = object()
    entry_step._on_run_connection(stand_in, proxy, "claude-code", "claude-code/m", "c", "e")


# On a local server, whose model may think before it answers (Qwen3.5 spends a 400-token
# verdict thinking and never writes it), the check asks for no reasoning ("none": llama.cpp,
# Ollama and vLLM turn thinking off); a server that refuses that effort (vLLM's gpt-oss takes
# low, medium or high only: 400) is asked again with "low", on a grant of its own.
@pytest.mark.parametrize("refuses_none", [False, True])
def test_a_local_models_check_asks_it_not_to_think(tmp_path, refuses_none):
    state = proxy_mod.ProxyState({}, generations={})
    sent = []

    def post(url, token, body, timeout):
        grant = state.grant_for(token)
        sent.append((grant.grant_id, body))
        refused = refuses_none and body.get("reasoning_effort") == "none"
        state.record(proxy_mod.CallRecord(
            grant_id=grant.grant_id, role=grant.role, builder_id=None, provider="local",
            route="/chat/completions", status=400 if refused else 200,
            answered_model="qwen3.5-4b"))
        if refused:
            return 400, None
        return 200, {"choices": [{"message": {"role": "assistant", "content": PASS}}]}

    caller = rm.RunConnectionCaller(state=state, base_url="http://127.0.0.1:1", route="local",
                                    model="local/qwen3.5-4b", post=post)
    decision = run(rc.RiskChecker(tmp_path, model_caller=caller).check({"command": heredoc()}))
    assert decision.allowed and decision.source == "model"
    assert [b["reasoning_effort"] for _, b in sent] == (["none", "low"] if refuses_none
                                                         else ["none"])
    assert len({g for g, _ in sent}) == len(sent)


# A hosted API's check carries no effort of Haskap's choosing.
def test_a_hosted_apis_check_names_no_reasoning_effort():
    for route in ("openai", "glm", "kimi", "anthropic"):
        _path, body = rm._request(route, "m", "{}", False, "")
        assert "reasoning_effort" not in body
