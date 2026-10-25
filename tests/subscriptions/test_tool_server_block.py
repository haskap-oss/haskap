# tests/subscriptions/test_tool_server_block.py
# Purpose: Checks that a tool call the path guard blocks is answered with the refusal on
#   the plan routes and traced.
# Used by: pytest (scripts/run_tests.py collects it).
# The plan runtimes (Codex, Claude Code, the Kimi Code CLI) call Haskap's tools through
# harness.subscription.tool_server. The refusal is the call's answer, so the runtime's
# turn does not wait for a timeout, and the trace records it the way the SDK's own agent
# loop records a hook's block.

from __future__ import annotations

from types import SimpleNamespace

from tests.support import testroot


# Checks that a call refused by the pre-tool-use hook returns an error answer carrying
# the blocking reason, is marked blocked in the server's calls, and is traced as a hook
# UserRejectObservation.
def test_a_blocked_call_is_answered_with_the_refusal_and_traced(tmp_path):
    from openhands.sdk import Conversation
    from openhands.sdk.event import UserRejectObservation
    from pydantic import BaseModel

    from harness.agents import roles
    from harness.config import ModelSpec
    from harness.models import Role
    from harness.subscription.plan_role import _placeholder_llm
    from harness.subscription.tool_server import ToolServer

    # Minimal response schema for the agent under test.
    class Out(BaseModel):
        answer: str

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "x.py").write_text("x = 1\n")
    agent = roles.build_agent(
        role=Role.SPEC, spec=ModelSpec(model="openai/gpt-5.6-terra", api_key_env="OPENAI_API_KEY"),
        response_schema=Out, usage_id="t", llm=_placeholder_llm(), sandbox_root=repo)
    conv = Conversation(agent=agent, workspace=str(repo), max_iteration_per_run=1,
                        stuck_detection=False)
    hooks = SimpleNamespace(
        run_pre_tool_use=lambda **_kw: (False, ["denied"]),
        get_blocking_reason=lambda _results: "path escapes the sandbox")
    seen: list = []
    server = ToolServer(conv, socket_path=testroot.tools_socket(), hooks=hooks,
                        on_event=seen.append)
    try:
        out = server.call("file_editor", {"command": "view", "path": "/etc/hostname"})
    finally:
        server.close()
    assert out["isError"] is True
    assert "path escapes the sandbox" in out["content"][0]["text"]
    assert server.calls[-1]["blocked"] == "path escapes the sandbox"
    rejected = [e for e in seen if isinstance(e, UserRejectObservation)]
    assert [(e.rejection_source, e.rejection_reason) for e in rejected] == [
        ("hook", "path escapes the sandbox")]
