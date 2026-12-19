# tests/installation/test_start_folder.py
# Purpose: Checks that `harness ui` started from a folder its configuration cannot use (the
#   filesystem root, or a folder that holds the temporary folder) says what is wrong and how to
#   start it instead, in plain words, with no Python traceback.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The command runs as a child process with the suite's own isolated settings folders; it stops
# before it serves anything.

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


# `harness ui` from `where`, with TMPDIR `tmp`. Returns: the finished process.
def _ui(where: Path, tmp: Path):
    env = {**os.environ, "TMPDIR": str(tmp), "PYTHONPATH": str(ROOT)}
    return subprocess.run([sys.executable, "-m", "harness.cli", "ui", "--port", "0"], cwd=where, env=env,
                          capture_output=True, text=True, timeout=60, check=False)


# From the root folder, and from a folder holding the temporary folder: refused with a sentence
# that names the folder and the fix, never a traceback or the validator's internals.
@pytest.mark.parametrize("where", ["root", "holds-tmp"])
def test_ui_from_a_folder_it_cannot_use_says_why(tmp_path, where):
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    folder = Path(Path.cwd().anchor) if where == "root" else tmp_path      # (on Windows the drive's: C:\)
    got = _ui(folder, tmp)
    said = got.stdout + got.stderr
    assert got.returncode == 2, said
    assert "Traceback" not in said and "pydantic" not in said and "validation error" not in said, said
    assert f"Haskap cannot start in {folder}" in said and "Start Haskap from another folder" in said, said
