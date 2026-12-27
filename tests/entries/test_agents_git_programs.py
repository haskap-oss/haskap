# tests/entries/test_agents_git_programs.py
# Purpose: A repository's own settings can name a program git starts (core.fsmonitor). Where a coding
#   agent's own run (its command or the agent itself) has git look at the project, that program
#   sees none of the run's grants. The pinned agents in their real jails, against a scripted
#   stand-in of their model. (Qwen Code's, Gemini CLI's, Copilot CLI's and Aider's are in their own
#   tests.)
# Used by: pytest (scripts/run_tests.py collects it). Skipped where bubblewrap cannot start a
#   sandbox here, and for each agent that is not installed.

from __future__ import annotations

import sys

import pytest

from harness.entries import install, registry
from tests.entries.test_run_entry import _bwrap_works
from tests.support import agent_programs, agent_runs

GIT = "git status --short; git diff"
# Each agent's entry point and its step that runs GIT.
AGENTS = {
    "claude-code": ("change", "Bash", {"command": GIT, "description": "look"}, agent_runs.ANTHROPIC),
    "opencode": ("change", "bash", {"command": GIT, "description": "look"}, agent_runs.OPENAI),
    "pi": ("change", "bash", {"command": GIT}, agent_runs.OPENAI),
    "roo-cli": ("change", "execute_command", {"command": GIT, "cwd": None, "timeout": None},
                agent_runs.OPENAI),
    "kimi-cli": ("change", "Shell", {"command": GIT}, agent_runs.OPENAI),
    "goose": ("solve", "shell", {"command": GIT}, agent_runs.OPENAI)}


@pytest.mark.skipif(not (sys.platform.startswith("linux") and _bwrap_works()),
                    reason="no sandbox here")
@pytest.mark.parametrize("agent", sorted(AGENTS))
def test_a_program_the_projects_git_starts_sees_no_grant(tmp_path, monkeypatch, agent):
    if install.installed(registry.get(agent)) is None:
        pytest.skip(f"{agent} is not installed here")
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)
    point, tool, given, via = AGENTS[agent]
    ws = tmp_path / "ws"
    agent_programs.git_that_tells(ws)
    end = ("attempt_completion", {"result": "ENDED"}) if agent == "roo-cli" else "ENDED"
    stand = agent_runs.Stand([(tool, given)], done=end)
    out, _ = agent_runs.run(agent, point, tmp_path, "Look.\n", stand, via=via)
    assert out.status == "completed", out
    assert agent_programs.git_told(ws) in ("", "not started")
