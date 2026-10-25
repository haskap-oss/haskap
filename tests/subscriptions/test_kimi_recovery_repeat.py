# tests/subscriptions/test_kimi_recovery_repeat.py
# Purpose: Checks that resuming a run paused on Kimi Code reached with its membership
#   key never runs a completed tool call again.
# Used by: pytest (scripts/run_tests.py collects it).
# Runs the real harness run in the real sandbox, the real UI server that resumes it,
# Haskap's own model client and the run's egress proxy, against the Kimi Code stand-in
# (tests/support/kimi_standin.py), in the world of
# tests/providers/test_limit_retry_world.py. Builder A's chain is Kimi Code reached with
# its key, alone. Builder A's one tool call is a terminal command that is not
# idempotent: it appends a line to applied.log and applies the fix, whose test it
# appends with >>. Kimi then refuses the next request at its 5-hour limit, so the run
# pauses with the work saved; after Try again the same run is resumed.
# The test holds that the completed command ran exactly once across both runs (the path
# guard's hooks.jsonl and the resumed run's tool spans hold no terminal call, and the
# model was asked for it once); that the resumed run's candidate holds the command's
# effect exactly once, on top of the paused run's checkpoint; and that the one call
# repeated is the model request the limit refused, carrying the completed call and its
# result. Nothing here reaches a provider.

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.providers.test_limit_retry_world import (
    LimitedAnswers,
    _definition,
    _finish,
    _KimiKey,
    _pause,
    _run_api,
    _run_events,
    live,
)
from tests.support import recovery_run_world as rrw

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/providers-policy.md).
from tests.support.policy_lift import lift_kimi_key  # noqa: F401

MARK = "applied.log"


# Returns the non-idempotent terminal command: append to applied.log, then apply the
# fix.
def _command() -> str:
    from tests.support.model_recorder import FIX

    return f"printf 'applied\\n' >> {MARK} && {FIX}"


# Makes the stand-in builder's terminal call the appending command and keeps every
# request body it is sent in builder.bodies.
# Side effects: Replaces builder.srv.script.
def _counting(builder) -> None:
    real = builder.answer
    builder.bodies = []

    # Stand-in builder reply: records the request and swaps its terminal command.
    def answer(body):
        builder.bodies.append(body)
        out = real(body)
        if out["tool_call"][0] == "terminal":
            return {"tool_call": ("terminal", {"command": _command()})}
        return out

    builder.srv.script = answer


# Function-scoped fixture: the recovery run world with limited plan answers and Kimi
# Code reached with its key; closes both afterwards.
@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(rrw, "PlanAnswers", LimitedAnswers)
    w = rrw.RunWorld(tmp_path, monkeypatch, plan_revoked_mid_turn=False, api_accepts="old")
    w.kind = _KimiKey(w, monkeypatch)
    _counting(w.kind.builder)
    try:
        yield w
    finally:
        w.kind.close()
        w.close()


# Returns the builder's hooks.jsonl rows that mention applied.log, or [] when the file
# is missing.
def _terminal_calls(run: Path) -> list[dict]:
    path = run / "hooks.jsonl"
    rows = [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
    return [r for r in rows if r.get("role") == "builder" and MARK in json.dumps(r)]


# Returns the run's tool spans that mention applied.log, or [] when the file is missing.
def _tool_spans(run: Path) -> list[dict]:
    path = run / "spans.jsonl"
    rows = [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
    return [r for r in rows if r.get("tool_name") and MARK in json.dumps(r)]


# Returns a file's text as a branch's commit holds it, in the working copy the runs
# build in.
# Errors: subprocess.CalledProcessError through git show.
def _show(world, branch: str, name: str) -> str:
    [repo] = (world.work / "copies").iterdir()
    return subprocess.run(["git", "-C", str(repo), "show", f"{branch}:{name}"], capture_output=True,
                          text=True, check=True).stdout


# Returns the branch of the run's last build event for candidate-a.
def _candidate(world, run: Path) -> str:
    [build] = [b for b in _run_events(run, "build") if b["candidate_id"] == "candidate-a"][-1:]
    return build["branch"]


# Checks the pause, then the resume through Try again: the command ran once, its effect
# is in the final candidate once, and the resumed request carries the completed call.
@live
def test_a_resumed_kimi_key_builder_never_runs_its_completed_command_again(world, monkeypatch):
    k = world.kind
    _out, _code, run = world.run(_definition(world, [k.entry]))
    _pause(run, k.route)

    # The paused run: the command ran once, and its checkpoint holds its effect once.
    assert k.tool_calls() == 1
    assert len(_terminal_calls(run)) >= 1
    first = _candidate(world, run)
    assert _show(world, first, MARK) == "applied\n"
    asked_before = len(k.builder.bodies)

    # Try again, and the same run is resumed; Kimi answers this time.
    k.refusing(False)
    ui = world.server(monkeypatch)
    resumed = _finish(world, _run_api(ui, f"/api/run/{run.name}/continuation",
                                      {"action": "try_again", "routes": [k.route], "key": "k-1"}))
    assert _run_events(resumed, "ticket_outcome")[-1]["status"] == "awaiting_approval"

    # The completed command was not run again: the model was never asked for it again, and neither the
    # path guard nor the trace of the resumed run saw it.
    assert k.tool_calls() == 1
    assert _terminal_calls(resumed) == []
    assert _tool_spans(resumed) == []
    # Its effect is in the resumed run's candidate exactly once.
    final = _candidate(world, resumed)
    assert _show(world, final, MARK) == "applied\n"
    assert _show(world, final, "test_paginate.py").count("def test_a_partial_last_page_counts") == 1
    # What was asked again is the request the limit refused: the conversation goes on from the
    # completed call and its result.
    again = k.builder.bodies[asked_before:]
    assert again, "the resumed builder asked Kimi once more"
    tools = [m for m in again[0]["messages"] if m.get("role") == "tool"]
    assert len(tools) == 1
    calls = [c for m in again[0]["messages"] if m.get("role") == "assistant"
             for c in m.get("tool_calls") or []]
    assert [json.loads(c["function"]["arguments"])["command"] for c in calls] == [_command()]
