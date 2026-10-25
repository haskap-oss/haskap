# tests/support/dependency_runs.py
# Purpose: Real `harness run` runs of the dependency scenarios, for the dependency policy and the gate's send-back.
# Used by: tests/review_gate/test_dependency_policy.py, tests/review_gate/test_gate_sent_back.py.
# The repository has a requirements.txt the change can add to, so the dependency check runs; the
# models are the recorder's scripted scenarios (tests/support/model_recorder.py); trial mode, two
# rounds; the real sandbox. Each scenario's ticket is the same one-page bug; `runs` returns, for
# each scenario, its audit, the requests the recorder saw for it, its run directory and the end of
# the command's output.

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness.config import load_config

ROOT = Path(__file__).resolve().parents[2]


# Why the real sandbox cannot run here (no sandbox, or a Landlock ABI below 6), or "".
def _sandbox() -> str:
    from harness.runtime import confine, sandbox

    can, why = sandbox.available()
    if not can:
        return f"no sandbox here: {why}"
    if confine.abi() < 6:
        return "no Landlock ABI 6"
    return ""


# A module fixture's body: runs each scenario in `scenarios` as a real sandboxed `harness run`.
# Returns: yields {scenario: {"audit", "requests", "run", "tail"}}; closes the recorder after.
# Errors: skips (or fails, with HASKAP_SANDBOX_TESTS=required) without the sandbox; AssertionError
#   when a scenario does not make exactly one run.
# Side effects: starts the recorder and runs subprocesses; writes under a temporary directory.
def runs(tmp_path_factory, name: str, scenarios: tuple[str, ...]):
    why = _sandbox()
    if why:
        if os.environ.get("HASKAP_SANDBOX_TESTS") == "required":
            pytest.fail(why)
        pytest.skip(why)
    from harness.github.clones import ensure_clone
    from tests.support.github_world import FULL, git
    from tests.support.model_recorder import TICKET, WRAPPER, Recorder, Script
    from tests.support.standin import seed_github, write_config

    tmp = tmp_path_factory.mktemp(name)
    recorder = Recorder(Script())
    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("XDG_DATA_HOME", str(tmp / "data"))
            mp.setenv("XDG_CONFIG_HOME", str(tmp / "config"))
            mp.setenv("XDG_STATE_HOME", str(tmp / "state"))
            _bare, git_base = seed_github(tmp)
            # A manifest the change can add to, so the dependency check runs.
            (tmp / "seed" / "requirements.txt").write_text("pytest\n")
            git(tmp / "seed", "add", "-A")
            git(tmp / "seed", "commit", "-qm", "requirements")
            git(tmp / "seed", "push", "-q", "origin", "main")
            clone = ensure_clone(FULL, "main", token=None, git_base=git_base)
        # Trial mode: two rounds.
        config_path = write_config(tmp, modes=True)
        (tmp / "tickets").mkdir()
        script = tmp / "recorded_harness.py"
        script.write_text(WRAPPER.format(root=str(ROOT)))
        env = {**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1", "PYTHONUNBUFFERED": "1",
               "ANTHROPIC_API_KEY": "sk-recorder-not-a-key",
               "OPENAI_API_KEY": "sk-recorder-not-a-key",
               "XDG_DATA_HOME": str(tmp / "data"), "XDG_CONFIG_HOME": str(tmp / "config"),
               "XDG_STATE_HOME": str(tmp / "state"), "HASKAP_TEST_PROVIDER": recorder.url}
        base = [sys.executable, str(script), "--config", str(config_path), "--mode", "trial",
                "--tickets-root", str(tmp / "tickets"), "--repo", str(clone)]
        out = {}
        for scenario in scenarios:
            ticket = tmp / f"T-{scenario}.md"
            ticket.write_text(
                "# T-1: total_pages drops the final partial page.\n\n"
                "<!-- haskap-ticket v2 -->\n<!-- written 2026-01-01 00:00:00Z by spec -->\n\n"
                f"## Problem\n\n{TICKET['problem']}\n\n"
                "## Expected files\n\n- src/paginate.py\n- test_paginate.py\n- requirements.txt\n\n"
                f"## Definition of done\n\n{TICKET['definition_of_done']}\n\n## Notes\n\n(none)\n")
            before = {p.name for p in (tmp / "runs").iterdir()} if (tmp / "runs").exists() else set()
            recorder.script.scenario = scenario
            start = len(recorder.requests)
            # The person's approval to spend on the team's paid API routes, at the
            # configuration's run budget (the budget alone is no approval).
            approve = ["--api-spending-limit",
                       str(load_config(config_path, mode="trial").budget.run_usd)]
            done = subprocess.run([*base, "run", "--ticket", str(ticket), *approve], cwd=tmp,
                                  env=env,
                                  capture_output=True, text=True, timeout=900, check=False,
                                  stdin=subprocess.DEVNULL)
            said = done.stdout + done.stderr
            (tmp / f"out-{scenario}.txt").write_text(said)
            made = [p for p in (tmp / "runs").iterdir()
                    if p.name not in before and (p / "audit.jsonl").exists()]
            assert len(made) == 1, (scenario, done.returncode, said[-3000:])
            run = made[0]
            out[scenario] = {
                "audit": [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()],
                "requests": recorder.requests[start:], "run": run, "tail": said[-3000:]}
        yield out
    finally:
        recorder.close()
