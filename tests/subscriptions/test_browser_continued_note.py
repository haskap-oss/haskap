# tests/subscriptions/test_browser_continued_note.py
# Purpose: Checks that a browser role's plan call that continues after a pause is told
#   its browser session is new.
# Used by: pytest (scripts/run_tests.py collects it).
# The runner's note (browser["continued_note"],
# harness.specialists.runners.continued_note) follows the resumption words, only when
# the call continues, and never reaches the browser tool's settings. Runs browser
# acceptance on the GLM Coding Plan through the pinned Claude Code against the stand-in
# Z.ai coding endpoint (tests/support/zai_coding_world.py); nothing leaves 127.0.0.1.
# The model never uses the browser here, so no browser session starts.

from __future__ import annotations

import pytest

from harness.agents.roles import CONTINUED_NOTE
from harness.agents.schemas import BrowserAcceptanceOut
from harness.models import Role
from harness.subscription import plan_role
from tests.support import glm_coding_fixture as fixture
from tests.support.claude_standin import answer_schema, minimal, text_of
from tests.support.glm_coding_fixture import needs_claude

pytestmark = [pytest.mark.toolchain, needs_claude()]
glm = fixture.glm
NOTE = "\n\nYOUR BROWSER SESSION IS NEW (stand-in note 7f3a)."


# Function-scoped fixture: gives plan_role empty concurrency gates and throttle counts,
# so no state left by earlier tests limits the calls.
@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(plan_role, "_gates", {})
    monkeypatch.setattr(plan_role, "_throttled", {})


# Stand-in model reply: calls a tool that does not exist (one request each) until the
# message says the requests ran out, then answers with a minimal schema-valid object.
def _acceptance(body: dict, n: int):
    if "used all the model requests" in text_of(body):
        return {"structured": minimal(answer_schema(body))}
    return {"tool": "mcp__haskap__nothing_here", "input": {"n": n}}


# Checks that the first call does not carry the note and that the continued call carries
# it after the resumption words.
def test_the_continued_call_is_told_its_browser_session_is_new(glm, quick, monkeypatch, tmp_path):
    monkeypatch.setenv("HASKAP_PLAN_MAX_REQUESTS", "2")
    glm.world.reply = _acceptance
    ws = glm.tmp / "ws"
    ws.mkdir()
    browser = {"app_dir": str(tmp_path / "app"), "artifacts": str(tmp_path / "art"), "app": None,
               "seconds": 60, "viewport": [1280, 800], CONTINUED_NOTE: NOTE}
    first = glm.tmp / "store-1"
    with pytest.raises(plan_role.RequestBoundReached):
        glm.role(role=Role.BROWSER_ACCEPTANCE, response_schema=BrowserAcceptanceOut, workspace=ws,
                 store=first, browser=browser)
    before = len(glm.world.messages)
    # Not told before it continues: a first call is the task as written.
    assert not any("stand-in note 7f3a" in text_of(m["body"]) for m in glm.world.messages)

    monkeypatch.setenv("HASKAP_PLAN_MAX_REQUESTS", "4")
    out, conv = glm.role(role=Role.BROWSER_ACCEPTANCE, response_schema=BrowserAcceptanceOut,
                         workspace=ws, store=glm.tmp / "store-2", replay_from=first,
                         browser=browser)
    assert out is not None and conv.resumed
    resumed = text_of(glm.world.messages[before]["body"])
    assert "used all the model requests" in resumed and "stand-in note 7f3a" in resumed
    assert resumed.index("used all the model requests") < resumed.index("stand-in note 7f3a")
