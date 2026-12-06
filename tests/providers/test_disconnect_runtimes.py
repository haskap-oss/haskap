# tests/providers/test_disconnect_runtimes.py
# Purpose: Checks disconnecting a subscription while its real pinned runtime is
#   working.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The production execution paths against the stand-ins, with isolated
# credentials and state: the pinned Claude Code on the GLM Coding Plan
# (tests/support/zai_coding_world.py) and on the Claude subscription
# (tests/support/claude_standin.py), the pinned Codex on the ChatGPT plan
# (tests/support/standin_openai_auth.py, tests/support/standin_responses.py)
# and the pinned Kimi Code CLI (tests/support/kimi_world.py). The person
# disconnects (removes the GLM Coding Plan's key, or signs out with the
# runtime's own sign-out) while a request is on its way. Before the Disconnect
# returns the runtime is gone and what it held is dropped; nothing reaches the
# provider after it; the call ends on the disconnected refusal and goes on
# with the agent's saved backup (an API that stays connected: Kimi Platform
# behind the GLM Coding Plan, the Anthropic API behind the Claude
# subscription), told what was done; the command it ran is done once. The
# runtime's own sign-out runs after it has ended, so no live runtime can write
# a renewed sign-in back. Connecting again sends nothing. Needs the pinned
# runtimes (./setup.sh install claude-code codex kimi-code); marked toolchain.

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from harness.agents import chain
from harness.providers import accounts
from harness.runtime import confine
from harness.runtime import provider_keys as pk
from tests.providers import test_connection_switch as _switch
from tests.subscriptions import test_kimi_runtime as _kimi
from tests.subscriptions import test_subscription_codex as _codex
from tests.support import chain_world as cw
from tests.support import glm_coding_fixture, kimi_standin, procs, zai_standin
from tests.support.chain_world import agent, definition, entry
from tests.support.claude_standin import acted, answer_schema, minimal
from tests.support.kimi_fixture import needs_real_cli
from tests.support.plan_standin import needs_codex

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/models/providers-policy.md).
from tests.support.policy_lift import lift_kimi_key  # noqa: F401

glm = glm_coding_fixture.glm
apis = _switch.apis            # the API stand-ins
kimi_api = _switch.kimi_api    # the Kimi Platform stand-in
plan = _codex.plan             # the ChatGPT sign-in and Responses stand-ins
world = _codex.world           # Codex's repository and run directory
tools = _kimi.tools            # a role's tool server for the Kimi Code CLI
pytestmark = [pytest.mark.toolchain]

PLAN, API = "glm-coding/glm-5.3", _switch.KIMI
SONNET = "anthropic/claude-sonnet-5"


# Wraps cls.purge to record, right after each purge, the credential, token and
# gate the runtime still held and when; returns that list.
def _purges(monkeypatch, cls) -> list[dict]:
    seen: list[dict] = []
    real = cls.purge

    # Runs the real purge, then records what the runtime still holds.
    def purge(self):
        real(self)
        seen.append({"credential": getattr(self, "_credential", None),
                     "token": getattr(self, "_token", None), "gate": getattr(self, "gate", None),
                     "at": time.monotonic()})

    monkeypatch.setattr(cls, "purge", purge)
    return seen


# Returns Claude Code's scripted stand-in reply: answers schema-only requests,
# asks for one shell command through Haskap's tools, then on the next request
# starts `disconnect` in a thread and answers 4 s later.
def _builder_reply(ack: dict, disconnect):
    # The scripted reply for request `n` with body `body`.
    def reply(body, n):
        schema = answer_schema(body)
        if "implemented" not in set(schema.get("properties") or {}):
            return {"structured": minimal(schema)}
        if not acted(body):
            return {"tool": "mcp__haskap__terminal",
                    "input": {"command": "echo once >> effects.txt"}}
        ack["thread"] = threading.Thread(target=disconnect)
        ack["thread"].start()
        return {"sleep": 4, "structured": minimal(schema, value={
            "implemented": True, "what_changed": "too late", "test_added": "none"})}

    return reply


# Removing the GLM Coding Plan key mid-turn: Claude Code has ended and dropped
# the key before the Disconnect returns, nothing reaches the plan after it,
# Kimi Platform finishes told of the command (which ran once), and saving the
# key again makes the plan usable without sending anything or changing the
# run's chain.
@glm_coding_fixture.needs_claude()
def test_the_glm_coding_plan_key_removed_mid_turn_ends_claude_code_before_the_answer(
        glm, kimi_api, tmp_path, config, monkeypatch):
    from harness.agents.schemas import BuilderOut
    from harness.models import Role
    from harness.subscription import claude_runtime
    from tests.providers.test_connection_switch import _worktree
    from tests.support.claude_fixture import running

    pk.save("kimi", kimi_standin.PLATFORM_KEY)
    purged = _purges(monkeypatch, claude_runtime.ClaudeRuntime)
    wt = _worktree(tmp_path)
    w = cw.ChainWorld(tmp_path, config, definition(
        {"builder-a": agent("builder", entry("glm-coding", PLAN), entry("kimi", API))},
        allowance=True), monkeypatch)
    frozen = json.dumps(w.definition, sort_keys=True)
    ack: dict = {}

    # Disconnects the GLM Coding Plan, timing it and recording which Claude Code
    # processes are still running.
    def disconnect():
        ack["t0"] = time.monotonic()
        ack["out"] = accounts.disconnect("glm-coding")
        ack["t1"] = time.monotonic()
        ack["claude_left"] = sorted(running())

    glm.world.reply = _builder_reply(ack, disconnect)
    kimi_api.replies = [_switch.kimi_finish({"message": "done", "implemented": True,
                                             "what_changed": "finished the notes"})]

    out, _ = w.call("builder-a", role=Role.BUILDER, schema=BuilderOut, stage="build",
                    message="Add notes.", workspace=wt.path)

    ack["thread"].join(10)
    assert out is not None and out.implemented
    assert ack["out"]["removed"] and ack["out"]["applied"]["unconfirmed"] == []
    assert ack["claude_left"] == [], "Claude Code had ended before the Disconnect returned"
    assert purged and purged[0]["credential"] == "" and purged[0]["gate"] is None
    assert purged[0]["at"] < ack["t1"], "the key it held was dropped before the answer"
    reqs = glm.world.messages_requests()
    assert len(reqs) == 2 and all(r["mono"] < ack["t1"] for r in reqs)
    time.sleep(1.0)
    assert len(glm.world.messages_requests()) == 2, "nothing reached the plan after it"
    assert (wt.path / "effects.txt").read_text().splitlines() == ["once"], "done once, kept"
    [hop] = w.transitions()
    assert (hop["from_route"], hop["to_route"]) == ("glm-coding", "kimi")
    assert hop["cause"]["code"] == chain.DISCONNECTED
    first = json.dumps(_switch.kimi_posts(kimi_api)[0]["body"])
    assert "echo once >> effects.txt" in first and "Add notes." in first
    rts = accounts.routes()
    assert rts["glm-coding"].disconnected and not rts["kimi"].disconnected and rts["kimi"].usable
    # Connected again: eligible again, nothing sent, the run's chain as recorded.
    pk.save("glm-coding", zai_standin.CODING_KEY)
    time.sleep(0.5)
    assert accounts.routes()["glm-coding"].usable
    assert len(glm.world.messages_requests()) == 2 and len(_switch.kimi_posts(kimi_api)) == 1
    assert json.dumps(w.definition, sort_keys=True) == frozen
    print(f"\nglm_coding_disconnect_real_runtime: ack_latency_ms="
          f"{round((ack['t1'] - ack['t0']) * 1000, 1)} "
          f"last_arrival_before_ack_ms={round((ack['t1'] - reqs[-1]['mono']) * 1000, 1)}")


# Signing out of the Claude subscription mid-turn: Claude Code's turn has ended
# before the sign-out runs, its sign-in file is removed, nothing reaches the
# subscription after it, and the Anthropic API finishes told of the command,
# while staying usable.
@glm_coding_fixture.needs_claude()
def test_signing_out_of_the_claude_subscription_mid_turn_ends_claude_code_first(
        claude, apis, tmp_path, config, monkeypatch):
    from harness.agents.schemas import BuilderOut
    from harness.models import Role
    from harness.subscription import claude_code as cc
    from harness.subscription import claude_signin
    from tests.providers.test_connection_switch import _worktree
    from tests.support import provider_standin
    from tests.support.claude_fixture import running

    claude.sign_in()
    assert claude_signin.account() is not None
    pk.save("anthropic", provider_standin.GOOD["anthropic"])
    wt = _worktree(tmp_path)
    w = cw.ChainWorld(tmp_path, config, definition(
        {"builder-a": agent("builder", entry("claude-code", SONNET), entry("anthropic", SONNET))},
        allowance=True), monkeypatch)
    ack: dict = {}
    real_logout = claude_signin.disconnect

    # Wraps the sign-out to record which Claude Code processes are running when it
    # starts.
    def logout():
        # The sign-out runs once Claude Code's turn has been ended.
        ack["running_at_logout"] = sorted(running())
        return real_logout()

    monkeypatch.setattr(claude_signin, "disconnect", logout)

    # Disconnects the Claude subscription, timing it and recording which Claude Code
    # processes are still running.
    def disconnect():
        ack["t0"] = time.monotonic()
        ack["out"] = accounts.disconnect("claude-code")
        ack["t1"] = time.monotonic()
        ack["claude_left"] = sorted(running())

    claude.world.reply = _builder_reply(ack, disconnect)
    apis.srv.script = lambda provider, body, n: {"tool": "finish", "args": {
        "message": "done", "implemented": True, "what_changed": "finished the notes"}}

    out, _ = w.call("builder-a", role=Role.BUILDER, schema=BuilderOut, stage="build",
                    message="Add notes.", workspace=wt.path)

    ack["thread"].join(30)
    assert out is not None and out.implemented
    assert ack["out"]["removed"], ack["out"]
    assert ack["running_at_logout"] == [], "the turn's Claude Code had ended before sign-out"
    assert ack["claude_left"] == []
    assert claude_signin.account() is None
    assert not (cc.config_dir() / ".credentials.json").exists(), "Claude Code's sign-in removed"

    # Returns the POST /v1/messages requests the Claude stand-in received.
    def messages():
        return [r for r in claude.world.requests
                if r["method"] == "POST" and r["path"].split("?")[0] == "/v1/messages"]

    assert len(messages()) == 2 and all(r["mono"] < ack["t1"] for r in messages())
    time.sleep(1.0)
    assert len(messages()) == 2, "nothing reached the subscription after it"
    assert (wt.path / "effects.txt").read_text().splitlines() == ["once"]
    [hop] = w.transitions()
    assert (hop["from_route"], hop["to_route"]) == ("claude-code", "anthropic")
    assert hop["cause"]["code"] == chain.DISCONNECTED
    assert len(apis.posts("anthropic")) == 1
    assert "echo once >> effects.txt" in json.dumps(apis.posts("anthropic")[0]["body"])
    rts = accounts.routes()
    assert rts["claude-code"].disconnected and rts["anthropic"].usable, "the API is its own"


# Signing out of the ChatGPT plan mid-turn: the call raises PlanRefused
# (disconnected), no Codex process outlives the Disconnect, its token is
# dropped before it returns and its session directory is gone, nothing reaches
# the provider after it, the command ran once, and the sign-in is gone while
# the OpenAI API stays connected.
@needs_codex()
@pytest.mark.skipif(confine.abi() < 1, reason="no Landlock on this kernel")
def test_signing_out_of_the_chatgpt_plan_mid_turn_ends_codex_and_drops_its_token(
        plan, world, config, monkeypatch):
    from harness.paths import codex_home
    from harness.subscription import codex_runtime, openai_signin, plan_role, store
    from tests.subscriptions.test_subscription_codex import NS, _run, call, text

    purged = _purges(monkeypatch, codex_runtime.AppServer)
    ack: dict = {}

    # Returns the pids of running Codex descendants of this process.
    def codex_left() -> list[int]:
        cmds = procs.commands()
        return sorted(p for p in procs.descendants()
                      if any("codex" in Path(a).name for a in cmds.get(p, [])[:4]))

    # Disconnects the ChatGPT plan, timing it and recording Codex processes left.
    def disconnect():
        ack["out"] = accounts.disconnect("chatgpt")
        ack["t1"] = time.monotonic()
        ack["left"] = codex_left()

    # Scripted Responses answer: first a terminal command, then starts the
    # disconnect in a thread and answers 3 s later.
    def slow(body, n):
        if n == 0:
            return call("terminal", {"command": "echo once >> once.txt && echo ok"}, namespace=NS)
        ack["before"] = codex_left()
        ack["thread"] = threading.Thread(target=disconnect)
        ack["thread"].start()
        time.sleep(3)
        return text('{"answer": "late", "note": null}')

    plan["script"] = slow
    with pytest.raises(plan_role.PlanRefused) as refused:
        _run(world, config)
    ack["thread"].join(30)
    assert refused.value.failure.code == chain.DISCONNECTED
    assert ack["before"] and ack["left"] == [], "no Codex process outlived the Disconnect"
    assert purged and purged[0]["token"] == "" and purged[0]["at"] < ack["t1"]
    work = codex_home() / "openai" / "work"
    assert not work.exists() or not any(work.iterdir()), "its session directory is gone"
    sent = plan["api"].responses()
    assert len(sent) == 2 and all(r["mono"] < ack["t1"] for r in sent)
    time.sleep(1.0)
    assert len(plan["api"].responses()) == 2, "nothing reached the provider after it"
    assert (world["wt"] / "once.txt").read_text() == "once\n"
    assert store.public("openai").get("connected") is not True
    with pytest.raises(openai_signin.AuthExpired):
        openai_signin.access_token()
    rts = accounts.routes()
    assert rts["chatgpt"].disconnected and not rts["openai"].disconnected


# Signing out of Kimi Code mid-turn: the CLI's ACP process has ended before the
# sign-out runs and before the Disconnect returns, the turn and the next one
# end disconnected, nothing reaches Kimi after it, the tool ran once, and the
# Kimi Platform connection is untouched.
@needs_real_cli()
def test_signing_out_of_kimi_code_mid_turn_ends_the_cli_first(kimi, tools, monkeypatch):
    from harness.subscription import kimi_runtime
    from harness.subscription import kimi_signin as si
    from tests.support.kimi_world import reply_call, reply_text

    kimi.real()
    purged = _purges(monkeypatch, kimi_runtime.AcpRuntime)
    ack: dict = {}

    # Returns the pids of running Kimi Code ACP processes that descend from this
    # process.
    def kimi_left() -> list[int]:
        cmds = procs.commands()
        acp = {p for p, a in cmds.items() if "acp" in a and any("kimi" in x for x in a)}
        return sorted(acp & procs.descendants())

    real_logout = si.disconnect

    # Wraps the sign-out to record which Kimi Code ACP processes are running when
    # it starts.
    def logout():
        ack["running_at_logout"] = kimi_left()
        return real_logout()

    monkeypatch.setattr(si, "disconnect", logout)

    # Disconnects Kimi Code, timing it and recording ACP processes left.
    def disconnect():
        ack["out"] = accounts.disconnect("kimi-code")
        ack["t1"] = time.monotonic()
        ack["left"] = kimi_left()

    # Scripted Kimi answer: first a tool call, then starts the disconnect in a
    # thread and answers 3 s later.
    def script(body, n):
        if not any(m.get("role") == "tool" for m in body.get("messages") or []):
            return reply_call("mcp__haskap__check", {"note": "once"})
        ack["before"] = kimi_left()
        ack["thread"] = threading.Thread(target=disconnect)
        ack["thread"].start()
        time.sleep(3)
        return reply_text('{"answer": "late"}')

    kimi.world.script = script
    kimi.sign_in()
    s, _ = _kimi._session(tools)
    try:
        s.open()
        out = _kimi._turn(s)
        again = _kimi._turn(s, text="Go on.")
    finally:
        s.close()
    ack["thread"].join(30)
    assert ack["out"]["removed"], ack["out"]
    assert ack["before"] and ack["running_at_logout"] == [] and ack["left"] == []
    assert purged and purged[0]["at"] < ack["t1"]
    assert out["failure"]["code"] == chain.DISCONNECTED and out["turned_off"]["disconnected"]
    assert again["failure"]["code"] == chain.DISCONNECTED
    sent = kimi.world.chat_requests()
    assert len(sent) == 2 and all(r["mono"] < ack["t1"] for r in sent)
    time.sleep(1.0)
    assert len(kimi.world.chat_requests()) == 2, "nothing reached Kimi after it"
    assert tools.calls == [{"name": "check", "arguments": {"note": "once"}}]
    assert si.account() is None
    rts = accounts.routes()
    assert rts["kimi-code"].disconnected and not rts["kimi"].disconnected
