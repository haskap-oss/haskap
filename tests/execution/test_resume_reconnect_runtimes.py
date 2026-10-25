# tests/execution/test_resume_reconnect_runtimes.py
# Purpose: Checks that a plan call stopped by a Disconnect mid-turn resumes, after a new
#   sign-in or key, on the new credential only, in a new runtime thread, without running its
#   finished command again; and that an ended sign-in pauses for credentials, not a limit.
# Used by: pytest (scripts/run_tests.py collects it).
# Runs the real pinned runtimes against stand-ins: Claude Code on the Claude subscription
# (tests/support/claude_standin.py) and on the GLM Coding Plan
# (tests/support/glm_coding_fixture.py), and Codex on the ChatGPT plan
# (tests/support/standin_openai_auth.py, tests/support/standin_responses.py), each as an
# agent's single connection. The resumed call goes on from its origin's records the way a
# resumed run makes it: the session and thread from before the Disconnect are not
# reattached, and a new thread is handed what was done (`plan_role.handoff_text`). The whole
# run, page and command, is covered by tests/execution/test_resume_reconnect_run.py. Needs the
# pinned runtimes (marked `toolchain`).

from __future__ import annotations

import hashlib
import json
import threading
import time

import pytest

from harness.providers import accounts
from harness.runtime import confine
from tests.subscriptions import test_subscription_codex as _codex
from tests.support import chain_world as cw
from tests.support import glm_coding_fixture
from tests.support.chain_world import agent, definition, entry
from tests.support.claude_standin import acted, answer_schema, minimal, text_of
from tests.support.plan_standin import needs_codex

plan = _codex.plan             # the ChatGPT sign-in and Responses stand-ins
world = _codex.world           # Codex's repository and run directory
pytestmark = [pytest.mark.toolchain]

SONNET = "anthropic/claude-sonnet-5"


# Returns: every plan.json record under the conversations directory `store`.
def _records(store) -> list[dict]:
    return [json.loads(p.read_text()) for p in store.glob("*/plan.json")]


# The GLM Coding Plan's key after a Disconnect: a new key (Z.ai's format).
GLM_NEW_KEY = "fedcba9876543210fedcba9876543210.PlanKeyIssuedAfterwards"


# The Claude subscription route for the parametrized test: signed in at start, out
# (Disconnect) mid-turn, then in again with new tokens.
class _Claude:
    route, model = "claude-code", SONNET

    # Signs in through the `claude` fixture and remembers the first sign-in's tokens.
    def __init__(self, request):
        self.fx = request.getfixturevalue("claude")
        self.world = self.fx.world
        self.fx.sign_in()
        self.before = set(self.world.access)          # the tokens of the first sign-in

    # Returns: the requests the stand-in received.
    def sent(self) -> list[dict]:
        return self.world.messages

    # Signs in again; the route's connection generation becomes 1.
    def connect_again(self) -> None:
        self.fx.sign_in()
        assert accounts.generation(self.route) == 1

    # Returns: True when every request in `after` carried a token from the new sign-in.
    def only_new(self, after: list[dict]) -> bool:
        return all(m["token"] and m["token"] not in self.before for m in after)


# The GLM Coding Plan route for the parametrized test (the same pinned Claude Code): its
# saved key removed by Disconnect, then GLM_NEW_KEY saved, the only key the endpoint then
# accepts.
class _Glm:
    route, model = "glm-coding", glm_coding_fixture.SPEC_MODEL

    # Takes the `glm` fixture and remembers the key it started with.
    def __init__(self, request):
        self.fx = request.getfixturevalue("glm")
        self.world = self.fx.world
        self.old = self.world.key

    # Returns: the messages requests the stand-in endpoint received.
    def sent(self) -> list[dict]:
        return self.world.messages_requests()

    # Makes the endpoint accept only GLM_NEW_KEY and saves that key as the route's.
    def connect_again(self) -> None:
        from harness.runtime import provider_keys

        self.world.key = GLM_NEW_KEY
        provider_keys.save(self.route, GLM_NEW_KEY)
        assert accounts.routes()[self.route].usable

    # Returns: True when every request in `after` carried the new key and none was refused.
    def only_new(self, after: list[dict]) -> bool:
        return all(r["key"] == GLM_NEW_KEY[:6] and r["key_ok"] for r in after) and \
            self.world.count("unauthorized") == 0


# The GLM Coding Plan fixture, made available here so _Glm can request it by name.
glm = glm_coding_fixture.glm


# On the Claude subscription (new sign-in) and the GLM Coding Plan (new key), a builder call
# paused by a Disconnect mid-turn resumes on the new credential only, in a new thread with
# a handoff, without running its command again.
@glm_coding_fixture.needs_claude()
@pytest.mark.parametrize("plan_of", [_Claude, _Glm], ids=["claude-code", "glm-coding"])
def test_a_claude_code_plan_disconnected_mid_turn_resumes_on_the_new_credential_in_a_new_thread(
        plan_of, request, tmp_path, config, monkeypatch):
    from harness.agents.schemas import BuilderOut
    from harness.models import Role
    from harness.subscription import plan_role
    from tests.providers.test_connection_switch import _worktree

    p = plan_of(request)
    wt = _worktree(tmp_path)
    team = definition({"builder-a": agent("builder", entry(p.route, p.model))}, allowance=True)
    ack: dict = {}
    seen = {"tool_calls": 0, "handoffs": 0}
    done = {"implemented": True, "what_changed": "notes added", "test_added": "none"}

    # Disconnects the route, as the page does, and notes when it returned.
    def disconnect():
        ack["out"] = accounts.disconnect(p.route)
        ack["t1"] = time.monotonic()

    # Stand-in Claude Code answers: non-builder schemas get a minimal answer; a handoff
    # prompt is counted and finished; the first turn runs the command; the turn after it
    # starts the Disconnect (once) and finishes after a 4 s delay.
    def reply(body, n):
        schema = answer_schema(body)
        if "implemented" not in set(schema.get("properties") or {}):
            return {"structured": minimal(schema)}
        if "HANDOFF." in text_of(body):
            seen["handoffs"] += 1
            seen["handoff_text"] = text_of(body)
            return {"structured": minimal(schema, value=done)}
        if not acted(body):
            seen["tool_calls"] += 1
            return {"tool": "mcp__haskap__terminal", "input": {"command": "echo once >> effects.txt"}}
        if not ack:
            ack["thread"] = threading.Thread(target=disconnect)
            ack["thread"].start()
            return {"sleep": 4, "structured": minimal(schema, value=done)}
        return {"structured": minimal(schema, value=done)}

    p.world.reply = reply
    w1 = cw.ChainWorld(tmp_path, config, team, monkeypatch, run_id="run-paused")
    first = w1.run_dir / "conversations"
    with pytest.raises(plan_role.PlanPaused) as paused:
        w1.call("builder-a", role=Role.BUILDER, schema=BuilderOut, stage="build",
                message="Add notes.", workspace=wt.path, resume_dir=first)
    ack["thread"].join(30)
    assert paused.value.reason == "credentials"
    assert ack["out"]["removed"] and accounts.routes()[p.route].disconnected
    assert ack["out"]["applied"]["unconfirmed"] == []
    [origin] = _records(first)
    assert origin["thread_id"] and origin["generation"] == 0

    # Connecting again (a new sign-in, a new key): nothing is resumed or sent by that alone.
    n = len(p.sent())
    p.connect_again()
    assert len(p.sent()) == n
    w2 = cw.ChainWorld(tmp_path, config, team, monkeypatch, run_id="run-resumed")
    second = w2.run_dir / "conversations"
    out, _ = w2.call("builder-a", role=Role.BUILDER, schema=BuilderOut, stage="build",
                        message="Add notes.", workspace=wt.path, resume_dir=second,
                        replay_from=first)
    assert out is not None and out.implemented
    after = p.sent()[n:]
    assert after and p.only_new(after), "only the new credential"
    assert seen["tool_calls"] == 1 and seen["handoffs"] >= 1
    assert "connected again" in seen["handoff_text"] and "terminal" in seen["handoff_text"]
    assert (wt.path / "effects.txt").read_text().splitlines() == ["once"], "not run again"
    [mine] = _records(second)
    assert (mine["generation"], mine["stale_thread"], mine["handoff"], mine["resumed"]) == (
        1, True, True, False)
    assert mine["thread_id"] != origin["thread_id"], "the earlier thread was not reattached"


# On the ChatGPT plan (Codex), a call refused after a sign-out mid-turn resumes after a new
# sign-in on the new tokens only, in a new thread with a handoff, without repeating its command.
@needs_codex()
@pytest.mark.skipif(confine.abi() < 1, reason="no Landlock on this kernel")
def test_the_chatgpt_plan_signed_out_mid_turn_resumes_on_the_new_sign_in_in_a_new_thread(
        plan, world, config):
    import urllib.request

    from harness.subscription import openai_signin, plan_role, store
    from tests.subscriptions.test_subscription_codex import NS, _run, call, text

    # Returns: the sha256 of the bearer header for `token`, as the stand-in records it.
    def digest(token: str) -> str:
        return hashlib.sha256(f"Bearer {token}".encode()).hexdigest()

    old = digest(store.load("openai")["access_token"])
    ack: dict = {}
    seen = {"tool_calls": 0, "handoffs": 0}

    # Disconnects the ChatGPT route, as the page does.
    def disconnect():
        ack["out"] = accounts.disconnect("chatgpt")

    # Stand-in Responses answers: a handoff prompt is counted and finished; the first turn runs
    # the command; the turn after it starts the Disconnect (once) and answers late.
    def script(body, n):
        if "HANDOFF." in json.dumps(body.get("input")):
            seen["handoffs"] += 1
            return text('{"answer": "finished", "note": null}')
        if not any(it.get("type") == "function_call_output" for it in body.get("input") or []):
            seen["tool_calls"] += 1
            return call("terminal", {"command": "echo once >> once.txt && echo ok"}, namespace=NS)
        if not ack:
            ack["thread"] = threading.Thread(target=disconnect)
            ack["thread"].start()
            time.sleep(3)
        return text('{"answer": "late", "note": null}')

    plan["script"] = script
    first, second = world["tmp"] / "conv-1", world["tmp"] / "conv-2"
    with pytest.raises(plan_role.PlanRefused):
        _run(world, config, resume_dir=first)
    ack["thread"].join(30)
    assert ack["out"]["removed"] and accounts.routes()["chatgpt"].disconnected
    [origin] = _records(first)
    assert origin["thread_id"] and origin["generation"] == 0

    # Signing in again (a new sign-in on OpenAI's page): new tokens.
    n = len(plan["api"].responses())
    a = openai_signin.Attempt()
    urllib.request.urlopen(a.authorize_url, timeout=10).read()
    assert a.status == "done", a.message
    new = digest(store.load("openai")["access_token"])
    assert new != old and accounts.generation("chatgpt") == 1
    assert len(plan["api"].responses()) == n, "signing in again sent nothing"
    result, conv = _run(world, config, resume_dir=second, replay_from=first)
    assert result.answer == "finished"
    assert conv.handoff and not conv.resumed and conv.thread_id != origin["thread_id"]
    after = plan["api"].responses()[n:]
    assert after and {r["auth_sha256"] for r in after} == {new}, "only the new sign-in"
    assert seen["tool_calls"] == 1 and seen["handoffs"] >= 1
    assert (world["wt"] / "once.txt").read_text() == "once\n", "not run again"
    [mine] = _records(second)
    assert (mine["generation"], mine["stale_thread"]) == (1, True)


# A Claude sign-in that expires mid-run with renewal refused pauses the call for credentials:
# the billing record, the chain_exhausted record, the checkpoint and the billing view all
# say credentials, not a subscription limit, and the command's work is kept.
@glm_coding_fixture.needs_claude()
def test_a_claude_sign_in_that_ends_mid_run_pauses_for_its_credentials_never_for_a_limit(
        claude, tmp_path, config, monkeypatch):
    from harness.agents.schemas import BuilderOut
    from harness.models import Role
    from harness.subscription import classify, plan_role
    from harness.ui import reader
    from tests.providers.test_connection_switch import _worktree

    monkeypatch.setattr(classify, "BACKOFF_SECONDS", (0.2,))
    claude.sign_in()
    wt = _worktree(tmp_path)
    team = definition({"builder-a": agent("builder", entry("claude-code", SONNET))}, allowance=True)
    done = {"implemented": True, "what_changed": "notes added", "test_added": "none"}

    # Stand-in Claude Code answers: the first builder turn runs the command and expires the
    # sign-in; the next finishes.
    def reply(body, n):
        schema = answer_schema(body)
        if "implemented" not in set(schema.get("properties") or {}):
            return {"structured": minimal(schema)}
        if not acted(body):
            # The command, then the sign-in ends before the next request.
            claude.world.expire(refusable=True)
            return {"tool": "mcp__haskap__terminal", "input": {"command": "echo once >> effects.txt"}}
        return {"structured": minimal(schema, value=done)}

    claude.world.reply = reply
    w = cw.ChainWorld(tmp_path, config, team, monkeypatch, run_id="run-signed-out")
    with pytest.raises(plan_role.PlanPaused) as paused:
        w.call("builder-a", role=Role.BUILDER, schema=BuilderOut, stage="build",
               message="Add notes.", workspace=wt.path, resume_dir=w.run_dir / "conversations")
    stop = paused.value
    assert stop.failure.kind == classify.AUTH and stop.reason == "credentials"
    assert stop.checkpoint_extra()["reason"] == "credentials"
    assert (wt.path / "effects.txt").read_text().splitlines() == ["once"], "its work is kept"
    pauses = [r for r in w.billing_rows() if r.get("to") == "paused"]
    assert pauses and {r["reason"] for r in pauses} == {"credentials_refused"}, pauses
    [ran_out] = [r for r in w.billing_rows() if r.get("kind") == "chain_exhausted"]
    assert (ran_out["action"], ran_out["reason"]) == ("paused", "credentials")
    # The page reads the run's chains from its saved definition, as a run saves it.
    (w.run_dir / "workflow.json").write_text(json.dumps(team))
    view = reader.billing_view(w.run_dir)
    assert view["state"] == "paused" and view["transitions"][-1]["reason"] == "credentials_refused"
    assert view["now"] != "Paused at a subscription limit"


# On every subscription route, a pause on a refused sign-in or key is checkpointed and
# recorded as credentials, while a usage-limit pause keeps its own kind.
@pytest.mark.parametrize("provider", ["claude-code", "chatgpt", "kimi-code", "glm-coding"])
def test_on_every_subscription_route_an_ended_sign_in_pauses_for_credentials(provider):
    from harness.agents import sdk_stages
    from harness.subscription import classify, plan_role

    ended = classify.Failure(classify.AUTH, "the sign-in ended", 401, "")
    limit = classify.Failure(classify.EXHAUSTED, "usage limit", 429, "", time.time() + 600)
    for failure, reason, recorded in ((ended, "credentials", "credentials_refused"),
                                      (limit, None, classify.EXHAUSTED)):
        stop = plan_role.PlanPaused(failure, provider=provider, model="m", role="builder",
                                    thread_id="", stage="build")
        assert stop.checkpoint_extra().get("reason") == reason
        assert sdk_stages._pause_reason(failure) == recorded
