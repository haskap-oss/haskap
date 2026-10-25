# tests/installation/test_sandbox_config.py
# Purpose: Checks that a sandboxed agent command can read a config file outside its
#   working directory.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Every agent command runs itself again inside bubblewrap and loads its config
# there, so a `--config` path outside the working directory must be visible inside
# the sandbox.

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from harness.runtime import sandbox

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()


# Checks that `harness.cli spec-turn` with a config copied to another directory
# gets past config loading (no FileNotFoundError) and fails only on the unknown
# session (exit 4). Skipped where no sandbox is available.
@pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
def test_a_sandboxed_command_reads_a_config_outside_its_working_directory(tmp_path):
    cfg = tmp_path / "elsewhere" / "config"
    shutil.copytree(ROOT / "config", cfg)
    text = (cfg / "pipeline.yaml").read_text()
    (cfg / "pipeline.yaml").write_text(text + "\n".join([
        f'runs_root: "{tmp_path / "runs"}"', f'archive_root: "{tmp_path / "archive"}"',
        f'copy_root: "{tmp_path / "copies"}"', f'snapshot_root: "{tmp_path / "snapshots"}"',
        f'project_root: "{tmp_path / "projects"}"']) + "\n")
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    out = subprocess.run(
        [sys.executable, "-m", "harness.cli", "--config", str(cfg / "pipeline.yaml"),
         "--tickets-root", str(tmp_path / "tickets"), "--repo", str(repo),
         "spec-turn", "--session-id", "spec-000000000000"],
        cwd=ROOT, capture_output=True, text=True, timeout=120, check=False,
        env={**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1"})
    assert "FileNotFoundError" not in out.stderr, out.stderr[-1500:]
    assert out.returncode == 4 and "no such session" in out.stderr, (out.returncode, out.stderr[-1500:])
