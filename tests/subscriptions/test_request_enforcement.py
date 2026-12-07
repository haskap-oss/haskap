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

from harness.subscription import broker
from tests.support.kimi_fixture import needs_real_cli
from tests.support.kimi_world import reply_call

MODEL = "kimi-code/kimi-for-coding"
CLIS = ["standin", pytest.param("pinned", marks=[pytest.mark.toolchain, needs_real_cli()])]


# ------------------------------------------------------------------ Kimi Code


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


# ------------------------------------------------------------- the run's limit


# ------------------------------------------------------------------ the unit


