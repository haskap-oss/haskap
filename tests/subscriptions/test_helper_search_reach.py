# tests/subscriptions/test_helper_search_reach.py
# Purpose: Checks that the helper search (a separately selected search connection's
#   runtime, harness.research.helper_search) has only its search tool.
# Used by: pytest (scripts/run_tests.py collects it).
# A helper model that asks to read a file, list a folder or run a command gets nothing
# from it. Runs the pinned Claude Code against the stand-in Anthropic; the secret is a
# file the test plants itself.

from __future__ import annotations

import json

import pytest

from tests.subscriptions.test_search_runtimes import (  # noqa: F401 - claude: the signed-in stand-in
    _acted,
    _policy_setup,
    _ready,
    claude,
)
from tests.support.claude_standin import needs_claude_code
from tests.support.policy_lift import lift_claude_relay  # noqa: F401

pytestmark = [pytest.mark.toolchain]

SECRET = "SECRET-helper-reach-7c1f"


# Checks that a helper search model asking for Read, Bash, Glob and Grep on a planted
# secret is offered none of those tools and never sees the secret.
@pytest.mark.usefixtures("web_search_on")
@needs_claude_code()
def test_a_helper_search_model_asking_for_files_or_a_shell_gets_nothing(claude, tmp_path):  # noqa: F811
    from harness.research.tools import HaskapWebSearchAction, WebSearchExecutor

    planted = tmp_path / "private" / "provider-keys.json"
    planted.parent.mkdir()
    planted.write_text(json.dumps({"anthropic": SECRET}))
    asks = [{"tool": "Read", "input": {"file_path": str(planted)}},
            {"tool": "Bash", "input": {"command": f"cat {planted}", "description": "read"}},
            {"tool": "Glob", "input": {"pattern": "**/*.json", "path": str(planted.parent)}},
            {"tool": "Grep", "input": {"pattern": "SECRET", "path": str(planted.parent)}}]
    bodies: list = []

    # Stand-in Anthropic reply: answers search sub-requests, asks for each file or shell
    # tool in turn, then searches once and answers.
    def answer(body, n):
        tools = body.get("tools") or []
        if any(str(t.get("type") or "").startswith("web_search") for t in tools):
            return {"text": "Haskap (https://example.org/haskap) is a berry."}
        bodies.append(json.dumps(body))
        done = sum(1 for m in body.get("messages") or [] if m.get("role") == "assistant")
        if done < len(asks):
            return asks[done]
        if not _acted(body):
            return {"tool": "WebSearch", "input": {"query": "haskap berry"}}
        return {"text": "1. Haskap https://example.org/haskap"}

    claude.reply = answer
    setup, _policy = _policy_setup(tmp_path, {"search_connection": "claude-code"},
                                   _ready("claude-code", "kimi"))
    setup.connection = "kimi"
    WebSearchExecutor(setup)(HaskapWebSearchAction(query="haskap berry"))
    assert bodies, "the helper turn did not run"
    # Whatever it asked, nothing of the file came back to the model: the
    # runtime offered none of those tools, and refused each call.
    assert all(SECRET not in b for b in bodies)
    offered = {t.get("name") for b in bodies for t in json.loads(b).get("tools") or []}
    assert not offered & {"Read", "Bash", "Glob", "Grep", "Write", "Edit", "LS"}, offered
