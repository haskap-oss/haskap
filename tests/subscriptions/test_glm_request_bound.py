# tests/subscriptions/test_glm_request_bound.py
# Purpose: Checks that a role on the GLM Coding Plan that reaches its request bound
#   pauses, and that a resume with a higher bound continues in the same Claude Code
#   session without repeating tool calls.
# Used by: pytest (scripts/run_tests.py collects it).
# The test engineer runs through the pinned Claude Code, which reports the bound as
# "Reached maximum number of turns". The resumed call is told why it resumed. Runs
# against the stand-in Z.ai coding endpoint (tests/support/zai_coding_world.py); nothing
# leaves 127.0.0.1.

from __future__ import annotations

import json

import pytest

from harness.agents import chain
from harness.agents.schemas import AcceptanceTestsOut
from harness.models import Role
from harness.subscription import classify, plan_role
from tests.support import glm_coding_fixture as fixture
from tests.support.claude_standin import answer_schema, minimal, text_of
from tests.support.glm_coding_fixture import needs_claude

pytestmark = [pytest.mark.toolchain, needs_claude()]
glm = fixture.glm
NS = "mcp__haskap__"


# Function-scoped fixture: gives plan_role empty concurrency gates and throttle counts,
# so no state left by earlier tests limits the calls.
@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(plan_role, "_gates", {})
    monkeypatch.setattr(plan_role, "_throttled", {})


# Stand-in model reply: appends one line to steps.log through Haskap's terminal tool per
# request until the message says the requests ran out, then answers with a minimal
# schema-valid object.
def _engineer(body: dict, n: int):
    if "used all the model requests" in text_of(body):
        return {"structured": minimal(answer_schema(body))}
    # A fresh confined terminal's first command can take past the terminal's
    # 30 s "no new output" window on a loaded machine, and the terminal then
    # refuses the next command as "still running"; an agent may wait for it.
    return {"tool": NS + "terminal",
            "input": {"command": f"echo try {n} >> steps.log", "timeout": 120}}


# Checks the pause at the bound (failure, record, request count, what the task told the
# model) and that the resume continues the same session, is told why, and reruns no tool
# call.
def test_the_bound_pauses_the_role_and_a_resume_goes_on_in_its_session(glm, quick, monkeypatch):
    monkeypatch.setenv("HASKAP_PLAN_MAX_REQUESTS", "3")
    glm.world.reply = _engineer
    ws = glm.tmp / "ws"
    ws.mkdir()
    first = glm.tmp / "store-1"
    with pytest.raises(plan_role.RequestBoundReached) as stop:
        glm.role(role=Role.TEST_ENGINEER, response_schema=AcceptanceTestsOut, workspace=ws,
                 store=first)
    s = stop.value
    assert (s.failure.kind, s.failure.code) == (classify.BOUND, "haskapRequestBound")
    assert chain.cause_of(s.failure) is None, "no backup is a remedy for it"
    assert (s.requests, s.bound) == (3, 3) and s.thread_id
    assert s.checkpoint_extra()["bound_setting"] == "HASKAP_PLAN_MAX_REQUESTS"
    rec = json.loads(next(first.rglob("plan.json")).read_text())
    assert rec["status"] == "paused" and rec["failure"]["kind"] == "request_bound"
    ran = (ws / "steps.log").read_text().splitlines()
    sent_before = len(glm.world.messages)
    assert sent_before == 3 and len(ran) >= 2
    # What it was told: the answer goes to Claude Code's StructuredOutput tool
    # (there is no `finish` here), its budget, and where its tools work.
    first_body = glm.world.messages[0]["body"]
    task = text_of({"messages": [m for m in first_body["messages"] if m.get("role") == "user"]})
    assert "calling the `StructuredOutput` tool" in task and "no `finish` tool" in task
    assert "at most 3 model requests" in task and f"your tools work in {ws}" in task

    # The user raises the bound and resumes.
    monkeypatch.setenv("HASKAP_PLAN_MAX_REQUESTS", "6")
    out, conv = glm.role(role=Role.TEST_ENGINEER, response_schema=AcceptanceTestsOut,
                         workspace=ws, store=glm.tmp / "store-2", replay_from=first)
    assert out is not None and conv.resumed and conv.thread_id == s.thread_id
    resumed = glm.world.messages[sent_before]["body"]
    assert "used all the model requests" in text_of(resumed), "told why it resumed"
    assert not any("used all the model requests" in text_of(m["body"])
                   for m in glm.world.messages[:sent_before])
    assert "echo try" in json.dumps(resumed["messages"]), "with its earlier tool calls"
    # Its session still holds the earlier tool results; none was run again.
    assert (ws / "steps.log").read_text().splitlines() == ran
    assert len(glm.world.messages) - sent_before == 1
