# tests/execution/test_target_venv_first.py
# Purpose: Checks that a command run in a project gets the project's own .venv/bin first on
#   PATH (harness.runtime.run_env.subprocess_env), and that a project without one still resolves.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import sys

# A virtual environment's programs: bin, or Scripts on Windows.
BIN = "Scripts" if sys.platform == "win32" else "bin"


# Checks that subprocess_env puts the target's own .venv/bin first on PATH, and that a
#   target without one still resolves.
def test_the_target_environment_wins_over_the_harnesss(tmp_path):
    from harness.runtime.run_env import subprocess_env

    target = tmp_path / "proj"
    (target / ".venv" / BIN).mkdir(parents=True)
    first = subprocess_env(cwd=target)["PATH"].split(os.pathsep)[0]
    assert first == str(target / ".venv" / BIN), first

    # And a tree without one still resolves, which is what makes a fresh copy
    # or a non-Python target work at all.
    bare = tmp_path / "bare"
    bare.mkdir()
    assert subprocess_env(cwd=bare)["PATH"].split(os.pathsep)[0] != str(bare / ".venv" / BIN)
