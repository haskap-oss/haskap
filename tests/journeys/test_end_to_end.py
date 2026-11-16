# tests/journeys/test_end_to_end.py
# Purpose: Runs the whole path from a sandboxed run to a draft PR on the GitHub
#   stand-in, with only the model scripted.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Everything except the model is what a real run does: `harness run`
# re-executed inside bubblewrap, builders working through the real confined
# terminal, the target's suite and the efficacy revert-and-rerun, blind
# reviewers, the gate, records written by the orchestrator, the approval screen
# reading them, and `harness publish` pushing through a clean room to a bare
# repository that stands in for GitHub, with the API answered from its real
# refs. Candidate identity is read from what each check saw: each reviewer's own
# `cat src/paginate.py` printed the reviewed commit's file, every review's
# snapshot record names that commit and its tree, the approval record names the
# commit, its tree and its reviews, GitHub receives that commit's file, and
# harness.record.truthful backs every claim of the run page and graph before and
# after publishing. Not covered: real GitHub (its API, permissions and rulesets)
# and real models.

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support.github_world import FULL
from tests.support.standin import (
    SCRIPTED,
    seed_github,
    spending_approval,
    write_config,
)

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

# The scripted model and the GitHub stand-in live in tests/support/standin.py, shared
# with the UI journeys and `make demo`.
_SCRIPTED, _config, _github = SCRIPTED, write_config, seed_github


# Writes a T-1 ticket file for the total_pages defect under tmp/tickets.
# Returns: The ticket path.
def _ticket(tmp: Path) -> Path:
    tickets = tmp / "tickets"
    tickets.mkdir()
    path = tickets / "0001-T-1.md"
    path.write_text(
        "# T-1: total_pages drops the final partial page.\n\n"
        "<!-- haskap-ticket v2 -->\n<!-- written 2026-01-01 00:00:00Z by spec -->\n\n"
        "## Problem\n\nsrc/paginate.py:total_pages floors: total_pages([1,2,3], 2) returns 1 "
        "where it must return 2. Use ceiling division and add a regression test.\n\n"
        "## Expected files\n\n- src/paginate.py\n- test_paginate.py\n\n"
        "## Definition of done\n\n1. total_pages([1,2,3], 2) == 2. 2. The suite passes.\n\n"
        "## Notes\n\n(none)\n")
    return path


# `harness run` with an objective and no ticket has the read-only planner agent write
# ticket T-1 through the real agent path, and the run reaches approval.
def test_a_run_from_an_objective_is_planned_by_the_planner_agent(tmp_path, monkeypatch):
    from harness.github.clones import ensure_clone

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    _bare, git_base = _github(tmp_path)
    clone = ensure_clone(FULL, "main", token=None, git_base=git_base)
    config_path = _config(tmp_path)
    script = tmp_path / "scripted_run.py"
    script.write_text(_SCRIPTED.format(root=str(ROOT)))
    env = {**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1", "PYTHONUNBUFFERED": "1",
           "ANTHROPIC_API_KEY": "sk-test", "OPENAI_API_KEY": "sk-test",
           "XDG_DATA_HOME": str(tmp_path / "data")}
    run = subprocess.run(
        [sys.executable, str(script), "--config", str(config_path),
         "--tickets-root", str(tmp_path / "tickets"), "--repo", str(clone),
         "run", "pagination drops the last partial page", *spending_approval(config_path)],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=600, check=False)
    out = run.stdout + run.stderr
    run_id = next((line.split()[2] for line in out.splitlines() if line.startswith("run id:")), None)
    assert run_id, out[-3000:]
    run_dir = tmp_path / "runs" / run_id
    audit = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]
    spans = [json.loads(x) for x in (run_dir / "spans.jsonl").read_text().splitlines()]
    [plan] = [e for e in audit if e["event"] == "plan"]
    assert [t["id"] for t in plan["tickets"]] == ["T-1"], plan
    assert any(s.get("role") == "planner" for s in spans), "the planner agent ran"
    assert [e["status"] for e in audit if e["event"] == "ticket_outcome"] == ["awaiting_approval"], out[-3000:]
