# tests/providers/test_disconnect_planner.py
# Purpose: Checks disconnecting the Task Planner's connection while it is
#   answering, end to end on the product path.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server, the sandboxed `harness spec-turn` it starts, that turn's
# supervisor and plan broker, and the real pinned Claude Code on the Claude
# subscription; only Anthropic is a stand-in (tests/support/planner_world.py), and
# no API key exists anywhere. The person disconnects the Claude subscription on the
# page while the Task Planner's request is on its way. (The GLM Coding Plan runs
# the same Claude Code but never plans: the Task Planner needs image input.)

from __future__ import annotations

import hashlib
import threading
import time

import pytest

from harness.providers import accounts
from harness.runtime import agent_profiles as ap
from tests.planning import test_task_planner_plans as _tp
from tests.support.claude_standin import needs_claude_code
from tests.support.planner_world import QUESTION, api, open_conversation, retry, settle

plan_ui_for = _tp.plan_ui_for


# Returns the sha256 of the saved agent profiles file, or "" when it does not
# exist.
def _digest() -> str:
    p = ap._path()
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else ""


# Returns: The Messages requests (model calls) the stand-in Anthropic received, in order.
def _messages(plan) -> list[dict]:
    return [r for r in plan.world.requests if r["host"] == "api.anthropic.com"
            and r["method"] == "POST" and r["path"].split("?", 1)[0] == "/v1/messages"]


# Disconnecting the Claude subscription during the first answer: the page's answer
# reports the runtime ended and nothing unconfirmed, no request reaches the plan
# after it, the turn fails with the message kept and nothing spent, the saved
# Task Planner profile is unchanged, connecting again sends nothing by itself,
# and retrying the saved message is answered.
@_tp.live
@needs_claude_code()
def test_the_task_planner_s_plan_disconnected_mid_turn_receives_nothing_after_the_answer(
        plan_ui_for):
    ui, plan = plan_ui_for("claude-code")
    _tp._no_api_anywhere(ui)
    saved = _digest()
    answer = plan.world.reply
    ack: dict = {}

    # Posts the disconnect for claude-code and records the answer and its timing.
    def disconnect():
        ack["t0"] = time.monotonic()
        ack["status"], ack["body"] = api(ui, "POST", "/api/providers/claude-code/disconnect", {})
        ack["t1"] = time.monotonic()

    # Scripted plan reply: on the first request starts the disconnect in a thread
    # and holds the answer for 4 s; later requests answer as scripted.
    def reply(body, n):
        step = answer(body, n)
        if n == 0:
            ack["thread"] = threading.Thread(target=disconnect)
            ack["thread"].start()
            return {**step, "sleep": 4}
        return step

    plan.world.reply = reply
    sid = open_conversation(ui)
    stopped = settle(ui, sid)
    ack["thread"].join(30)
    assert ack["status"] == 200 and ack["body"]["ok"], ack["body"]
    applied = ack["body"]["applied"]
    assert applied["state"] == "disconnected" and applied["unconfirmed"] == []
    assert applied["processes"] >= 2 and applied["runtimes_ended"] == 1, applied
    reqs = _messages(plan)
    assert len(reqs) == 1 and reqs[0]["mono"] < ack["t1"]
    time.sleep(1.0)
    assert len(_messages(plan)) == 1, "nothing reached the plan after the answer"
    t = stopped["turn"]
    assert t["state"] == "failed", t
    assert stopped["turns"][0]["who"] == "human" and len(stopped["turns"]) == 1, "message kept"
    assert stopped["spend_usd"] == 0
    assert _digest() == saved, "the saved Task Planner profile is unchanged"
    r = accounts.routes()["claude-code"]
    assert r.disconnected and not r.usable
    _tp._no_api_anywhere(ui)
    # Connected again: nothing is sent by itself; retrying the saved message is answered.
    plan.connect()
    time.sleep(1.0)
    assert len(_messages(plan)) == 1
    plan.world.reply = answer
    answered = retry(ui, sid, "req-after-reconnect")
    assert answered["turn"]["state"] == "completed" and QUESTION[:30] in answered["turns"][-1]["text"]
    assert _digest() == saved
    print(f"\ntask_planner_disconnect: ack_latency_ms={round((ack['t1'] - ack['t0']) * 1000, 1)} "
          f"arrivals_after_ack=0 failure={t.get('failure')!r} applied={applied}")


pytestmark = [pytest.mark.toolchain]
