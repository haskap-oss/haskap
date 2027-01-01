# tests/entries/test_closing.py
# Purpose: Checks that each host agent's closing message is read from its own stream of events
#   (adapters/_shared/closing.py and the runners of Claude Code, Codex, Gemini CLI, Kimi CLI, OpenCode
#   and pi): the words after its last tool call, whole however long, and none for one that failed.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import importlib
import json
from types import SimpleNamespace

import pytest

LONG = "Built the page. " * 200
STREAMS = {
    "claude_code": ("STREAM", [{"type": "assistant"}, {"type": "result", "result": LONG, "num_turns": 3}]),
    "opencode": ("EVENTS", [
        {"type": "text", "part": {"type": "text", "text": "Looking first."}}, {"type": "tool_use", "part": {}},
        {"type": "text", "part": {"type": "text", "text": LONG}}, {"type": "step_finish", "part": {}}]),
    "gemini_cli": ("EVENTS", [
        {"type": "message", "role": "user", "content": "Do it"},
        {"type": "message", "role": "assistant", "content": "Looking first.", "delta": True},
        {"type": "tool_use"}, {"type": "message", "role": "assistant", "content": LONG[:40], "delta": True},
        {"type": "message", "role": "assistant", "content": LONG[40:], "delta": True},
        {"type": "result", "status": "success"}]),
    "kimi_cli": ("EVENTS", [
        {"role": "assistant", "content": "Looking first.", "tool_calls": [{}]}, {"role": "tool", "content": "ok"},
        {"role": "assistant", "content": [{"type": "think", "think": "hm"}, {"type": "text", "text": LONG}]}]),
    "pi": ("EVENTS", [
        {"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": LONG}]}},
        {"type": "agent_end"}]),
}


@pytest.mark.parametrize("agent", [*STREAMS, "codex"])
def test_each_agents_closing_message_is_read_whole(agent, tmp_path):
    runner = importlib.import_module(f"adapters.{agent}_adapter.runner")
    ctx = SimpleNamespace(scratch=tmp_path, outputs_dir=tmp_path, capabilities=None, inputs={}, workspace=tmp_path,
                          entry_point=SimpleNamespace(id="change"), skills=(), pack=None, connection="api_key",
                          entry=SimpleNamespace(id=agent.replace("_", "-")), risk_socket="")
    if agent == "codex":
        (tmp_path / "last_message.md").write_text(LONG)
    else:
        name, rows = STREAMS[agent]
        (tmp_path / getattr(runner, name)).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / getattr(runner, name)).write_text("".join(json.dumps(r) + "\n" for r in rows))
    done = runner.RUNNER.interpret(ctx, 0, (), ())
    assert done.status == "completed" and done.said == LONG.strip(), done
    assert runner.RUNNER.interpret(ctx, 1, (), ()).said == ""
    if agent == "kimi_cli":
        with open(tmp_path / runner.EVENTS, "a") as f:
            f.write("".join(f"it broke {n}\n" for n in range(5)))
        assert runner.RUNNER.interpret(ctx, 1, (), ()).detail.endswith("status 1 (2 steps): it broke 2 it broke 3 it broke 4")
