# tests/entries/test_project_mcp_start.py
# Purpose: Claude Code's project MCP step (adapters/_shared/injail/claude_project_mcp.py), which
#   a hosted Claude Code's wrapper runs before the agent, starts the agent with its arguments
#   exactly as given (an empty one, as `--setting-sources ""` is, and one with spaces, as a
#   --settings JSON is) and gives back its status. On Windows, which has no exec, os.execv would
#   join the arguments unquoted (the empty one lost) and end at once: the agent is started and
#   waited for there.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STEP = ROOT / "adapters" / "_shared" / "injail" / "claude_project_mcp.py"


def test_the_agent_gets_its_arguments_as_given_and_its_status_comes_back(tmp_path):
    agent = [sys.executable, "-I", "-c",
             "import json, sys; print(json.dumps(sys.argv[1:])); sys.exit(3)"]
    spec = {"all": False, "enabled": [], "disabled": []}
    got = subprocess.run([sys.executable, "-I", str(STEP), json.dumps(spec), "--", *agent,
                          "--setting-sources", "", "--settings", '{"a": "b c"}',
                          "--haskap-project-mcp", "-p", "Do it."],
                         cwd=tmp_path, capture_output=True, text=True, timeout=120, check=False)
    assert got.returncode == 3, got.stderr
    assert json.loads(got.stdout.strip().splitlines()[-1]) == [
        "--setting-sources", "", "--settings", '{"a": "b c"}', "-p", "Do it."]
