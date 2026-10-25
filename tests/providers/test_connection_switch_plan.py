# tests/providers/test_connection_switch_plan.py
# Purpose: Checks turning a running subscription's "Use this connection" switch
#   off while its request is on its way, with the real pinned Claude Code.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Claude Code runs on the GLM Coding Plan against tests/support/zai_coding_world.py
# and on the Claude subscription against tests/support/claude_standin.py. It is
# ended before the switch returns; no request reaches the plan after that; the
# call goes on with the next entry of the agent's saved chain (an API: Kimi
# Platform behind the GLM Coding Plan, the Anthropic API behind the Claude
# subscription), told what was done; and the plan is not marked as refused or
# limited. Turning it on again makes it the first choice again; nothing resumes
# by itself. Needs the pinned Claude Code (./setup.sh install claude-code);
# marked toolchain.

from __future__ import annotations

import json

import pytest

from harness.agents import chain
from harness.providers import accounts
from harness.runtime import provider_keys
from tests.providers import test_connection_switch as _switch
from tests.support import chain_world as cw
from tests.support import glm_coding_fixture, kimi_standin
from tests.support.chain_world import agent, definition, entry
from tests.support.claude_standin import answer_schema, minimal

glm = glm_coding_fixture.glm
apis = _switch.apis           # the API stand-ins
kimi_api = _switch.kimi_api   # the Kimi Platform stand-in
kimi_posts, kimi_finish = _switch.kimi_posts, _switch.kimi_finish
pytestmark = [pytest.mark.toolchain, glm_coding_fixture.needs_claude()]

PLAN, API = "glm-coding/glm-5.3", _switch.KIMI


# The GLM Coding Plan turned off during research's request: the plan gets no
# further request, Kimi Platform finishes the call, one chain transition
# records "turned off", and turning the plan on again shows it usable with no
# limit and sends nothing.
def test_a_plan_turned_off_mid_request_is_interrupted_and_the_backup_takes_over(
        glm, kimi_api, tmp_path, config, monkeypatch):
    provider_keys.save("kimi", kimi_standin.PLATFORM_KEY)
    w = cw.ChainWorld(tmp_path, config, definition(
        {"research": agent("research", entry("glm-coding", PLAN), entry("kimi", API))},
        allowance=True), monkeypatch)

    # Scripted plan reply: turns the plan off, then answers after 6 s (too late to
    # be used).
    def reply(body, n):
        # The person turns the plan off while this request is on its way; its
        # answer comes too late to be used.
        accounts.set_permitted("glm-coding", False)
        return {"sleep": 6, "structured": minimal(answer_schema(body), value=cw.FINISH_RESEARCH)}

    glm.world.reply = reply
    kimi_api.replies = [kimi_finish(cw.FINISH_RESEARCH)]

    out, _ = w.call("research")

    assert out is not None and len(out.approaches) == 3
    assert len(glm.world.messages_requests()) == 1, "nothing more was sent to the plan"
    assert len(kimi_posts(kimi_api)) == 1
    [hop] = w.transitions()
    assert (hop["from_route"], hop["to_route"]) == ("glm-coding", "kimi")
    assert hop["cause"]["code"] == chain.TURNED_OFF
    # Turning off is the person's choice: the plan is not recorded as refused or limited.
    accounts.set_permitted("glm-coding", True)
    r = accounts.routes()["glm-coding"]
    assert r.usable and r.limit is None
    assert len(glm.world.messages_requests()) == 1, "turning it on sent nothing"


# A builder on the GLM Coding Plan has run one shell command through Haskap's
# tools and its next request is waiting when the plan is turned off from
# elsewhere (set_permitted, as the page does): Claude Code is gone before the
# switch returns, no request reaches the plan then or later, Kimi Platform
# continues told of the command (which ran once), and turning the plan on again
# sends nothing.
def test_turned_off_mid_turn_the_runtime_ends_before_the_answer_and_its_work_stays_once(
        glm, kimi_api, tmp_path, config, monkeypatch):
    import threading
    import time

    from harness.agents.schemas import BuilderOut
    from harness.models import Role
    from tests.providers.test_connection_switch import _worktree
    from tests.support.claude_fixture import running
    from tests.support.claude_standin import acted

    provider_keys.save("kimi", kimi_standin.PLATFORM_KEY)
    wt = _worktree(tmp_path)
    w = cw.ChainWorld(tmp_path, config, definition(
        {"builder-a": agent("builder", entry("glm-coding", PLAN), entry("kimi", API))},
        allowance=True), monkeypatch)
    ack: dict = {}

    # Turns the GLM Coding Plan off, timing the switch and recording which Claude
    # Code processes are still running when it returns.
    def turn_off():
        ack["t0"] = time.monotonic()
        accounts.set_permitted("glm-coding", False)
        ack["t1"] = time.monotonic()
        ack["claude_left"] = sorted(running())

    # Scripted plan reply: answers schema-only requests, asks for one terminal
    # command, then on the request after its result turns the plan off in a thread
    # and answers 4 s later.
    def reply(body, n):
        schema = answer_schema(body)
        if "implemented" not in set(schema.get("properties") or {}):
            return {"structured": minimal(schema)}
        if not acted(body):
            return {"tool": "mcp__haskap__terminal",
                    "input": {"command": "echo once >> effects.txt"}}
        # The request after the command's result, answered too late: the
        # person turns the plan off while it waits.
        ack["thread"] = threading.Thread(target=turn_off)
        ack["thread"].start()
        return {"sleep": 4, "structured": minimal(schema, value={
            "implemented": True, "what_changed": "too late", "test_added": "none"})}

    glm.world.reply = reply
    kimi_api.replies = [kimi_finish({"message": "done", "implemented": True,
                                     "what_changed": "finished the notes"})]

    out, _ = w.call("builder-a", role=Role.BUILDER, schema=BuilderOut, stage="build",
                    message="Add notes.", workspace=wt.path)

    ack["thread"].join(10)
    assert out is not None and out.implemented
    assert ack["claude_left"] == [], "Claude Code had ended before the switch returned"
    reqs = glm.world.messages_requests()
    assert len(reqs) == 2 and all(r["mono"] < ack["t1"] for r in reqs)
    time.sleep(1.0)
    assert len(glm.world.messages_requests()) == 2, "nothing reached the plan after the switch"
    assert (wt.path / "effects.txt").read_text().splitlines() == ["once"], "done once, kept"
    [hop] = w.transitions()
    assert (hop["from_route"], hop["to_route"]) == ("glm-coding", "kimi")
    assert hop["cause"]["code"] == chain.TURNED_OFF
    # Kimi Platform was told what the plan's session did (its record of the
    # command), not asked to do it again.
    first = json.dumps(kimi_posts(kimi_api)[0]["body"])
    assert "echo once >> effects.txt" in first and "Add notes." in first
    accounts.set_permitted("glm-coding", True)
    time.sleep(0.5)
    assert len(glm.world.messages_requests()) == 2 and len(kimi_posts(kimi_api)) == 1, \
        "turning it on again sends nothing"
    print(f"\nglm_coding_real_runtime: ack_latency_ms={round((ack['t1'] - ack['t0']) * 1000, 1)} "
          f"last_arrival_before_ack_ms={round((ack['t1'] - reqs[-1]['mono']) * 1000, 1)}")


# The same on the Claude subscription with the Anthropic API as backup: Claude
# Code is gone before the switch returns, nothing reaches the subscription
# after it, the API finishes the work it was told about, the command ran once,
# and the API's own switch never moved.
def test_the_claude_subscription_turned_off_mid_turn_ends_before_the_answer(
        claude, apis, tmp_path, config, monkeypatch):
    import threading
    import time

    from harness.agents.schemas import BuilderOut
    from harness.models import Role
    from tests.providers.test_connection_switch import _worktree
    from tests.support import provider_standin
    from tests.support.claude_fixture import running
    from tests.support.claude_standin import acted

    claude.sign_in()
    provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
    sonnet = "anthropic/claude-sonnet-5"
    wt = _worktree(tmp_path)
    w = cw.ChainWorld(tmp_path, config, definition(
        {"builder-a": agent("builder", entry("claude-code", sonnet), entry("anthropic", sonnet))},
        allowance=True), monkeypatch)
    ack: dict = {}

    # Turns the Claude subscription off, timing the switch and recording which
    # Claude Code processes are still running when it returns.
    def turn_off():
        ack["t0"] = time.monotonic()
        accounts.set_permitted("claude-code", False)
        ack["t1"] = time.monotonic()
        ack["claude_left"] = sorted(running())

    # Scripted subscription reply: as in the GLM test, turning the subscription off
    # on the request after the command's result.
    def reply(body, n):
        schema = answer_schema(body)
        if "implemented" not in set(schema.get("properties") or {}):
            return {"structured": minimal(schema)}
        if not acted(body):
            return {"tool": "mcp__haskap__terminal",
                    "input": {"command": "echo once >> effects.txt"}}
        ack["thread"] = threading.Thread(target=turn_off)
        ack["thread"].start()
        return {"sleep": 4, "structured": minimal(schema, value={
            "implemented": True, "what_changed": "too late", "test_added": "none"})}

    claude.world.reply = reply
    apis.srv.script = lambda provider, body, n: {"tool": "finish", "args": {
        "message": "done", "implemented": True, "what_changed": "finished the notes"}}

    out, _ = w.call("builder-a", role=Role.BUILDER, schema=BuilderOut, stage="build",
                    message="Add notes.", workspace=wt.path)

    ack["thread"].join(10)
    assert out is not None and out.implemented
    assert ack["claude_left"] == [], "Claude Code had ended before the switch returned"

    # Returns the POST /v1/messages requests the Claude stand-in received.
    def messages():
        return [r for r in claude.world.requests
                if r["method"] == "POST" and r["path"].split("?")[0] == "/v1/messages"]

    assert len(messages()) == 2 and all(r["mono"] < ack["t1"] for r in messages())
    time.sleep(1.0)
    assert len(messages()) == 2, "nothing reached the subscription after the switch"
    assert (wt.path / "effects.txt").read_text().splitlines() == ["once"]
    [hop] = w.transitions()
    assert (hop["from_route"], hop["to_route"]) == ("claude-code", "anthropic")
    assert hop["cause"]["code"] == chain.TURNED_OFF
    assert len(apis.posts("anthropic")) == 1
    assert "echo once >> effects.txt" in json.dumps(apis.posts("anthropic")[0]["body"])
    assert accounts.routes()["anthropic"].switch is True


# Without the approved allowance, the plan's only backup (a paid API) is
# skipped for "spending": the call raises PlanPaused with its work saved,
# nothing is sent to the API or spent, and turning the plan on again starts
# nothing.
def test_without_the_approved_allowance_a_plan_turned_off_mid_turn_pauses_and_spends_nothing(
        glm, kimi_api, tmp_path, config, monkeypatch):
    import threading
    import time

    from harness.subscription import plan_role

    provider_keys.save("kimi", kimi_standin.PLATFORM_KEY)
    w = cw.ChainWorld(tmp_path, config, definition(
        {"research": agent("research", entry("glm-coding", PLAN), entry("kimi", API))},
        allowance=False), monkeypatch)
    started: list[threading.Thread] = []

    # Scripted plan reply: turns the plan off in a thread and answers 4 s later.
    def reply(body, n):
        t = threading.Thread(target=accounts.set_permitted, args=("glm-coding", False))
        t.start()
        started.append(t)
        return {"sleep": 4, "structured": minimal(answer_schema(body), value=cw.FINISH_RESEARCH)}

    glm.world.reply = reply
    with pytest.raises(plan_role.PlanPaused) as paused:
        w.call("research")
    started[0].join(10)
    stop = paused.value
    assert kimi_posts(kimi_api) == [] and w.ledger.usd == 0, "nothing was sent to the paid API"
    assert [e["outcome"] for e in stop.chain["entries"]] == ["failed", "skipped"]
    assert stop.chain["entries"][1]["failed_checks"] == ["spending"]
    assert len(glm.world.messages_requests()) == 1
    accounts.set_permitted("glm-coding", True)
    time.sleep(0.5)
    assert len(glm.world.messages_requests()) == 1 and kimi_posts(kimi_api) == []
