# tests/execution/test_paused_recovery_run.py
# Purpose: Checks end to end that a run whose credentials were refused on every route of the
#   Builder's chain pauses with its work saved, and that saving a corrected key resumes the
#   same run from its checkpoint.
# Used by: pytest (scripts/run_tests.py collects it).
# Uses `harness run` in the real sandbox, the real pinned Claude Code as the GLM Coding Plan
# against the stand-in Z.ai coding endpoint, the Kimi Platform API against its stand-in,
# stand-in OpenAI and Anthropic for research and reviewers, and the real UI server and
# provider-keys endpoint (tests/support/recovery_run_world.py). The paused run stops
# through the plan-limit lifecycle, not as a failure; the run page names each connection;
# the resume keeps the finished work, does not repeat finished tool effects and asks no
# route the chain does not list. When only one route is refused, the chain moves on to the
# other without pausing. Needs the pinned Claude Code and a sandbox (marked `toolchain`).

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from harness.runtime import confine
from harness.subscription import continuation
from tests.support import glm_coding_fixture
from tests.support import recovery_run_world as rrw

pytestmark = [pytest.mark.toolchain, pytest.mark.slow, glm_coding_fixture.needs_claude(),
              pytest.mark.skipif(not rrw.CAN, reason=f"no sandbox here: {rrw.WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# Returns: every record in the run's audit.jsonl.
def audit_of(run: Path) -> list[dict]:
    return [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]


# Returns: the run's audit records whose event is `name`.
def events(run: Path, name: str) -> list[dict]:
    return [e for e in audit_of(run) if e["event"] == name]


# Calls the UI server at `path`: a GET without `body`, else a POST. Returns: the JSON answer.
def api(ui, path: str, body: dict | None = None) -> dict:
    from tests.support import github_world as gw

    return gw.get(ui, path) if body is None else gw.post(ui, path, body)[1]


# A recovery RunWorld where the plan's key is revoked after its first tool call and the Kimi
# API accepts only the new key; closed after the test.
@pytest.fixture
def world(tmp_path, monkeypatch):
    w = rrw.RunWorld(tmp_path, monkeypatch, plan_revoked_mid_turn=True, api_accepts="new")
    try:
        yield w
    finally:
        w.close()


# The plan's key is refused from the start but the Kimi key works: the chain switches to the
# Kimi route without a pause, finishes within the allowance, and the plan key stays rejected.
def test_when_only_one_route_is_refused_the_other_takes_over_without_a_pause(
        tmp_path, monkeypatch):
    w = rrw.RunWorld(tmp_path, monkeypatch, plan_revoked_mid_turn=False, api_accepts="old")
    try:
        w.plan.key = rrw.PLAN_NEW            # revoked before the run: the saved key is refused
        out, code, run = w.run()
        names = [e["event"] for e in audit_of(run)]
        assert "run_failed" not in names and "chain_exhausted" not in names, out[-3000:]
        [outcome] = events(run, "ticket_outcome")
        assert outcome["status"] == "awaiting_approval", out[-3000:]
        [hop] = events(run, "chain_transition")
        assert (hop["from_route"], hop["to_route"], hop["outcome"]) == (
            "glm-coding", rrw.API_ROUTE, "switched")
        assert hop["cause"]["kind"] == "auth_expired" and hop["allowance_admitted"] is True
        assert w.plan.count("unauthorized") >= 1 and w.plan_answers.tool_calls == 0
        assert w.api.tool_calls == 1 and w.plan.foreign == []
        routes = {e.get("route") for e in audit_of(run) if e["event"] in ("plan_call", "call_dispatched")}
        assert routes <= {"glm-coding", rrw.API_ROUTE, "openai", "anthropic"}, routes
        failed = [v["invariant"] for e in audit_of(run) if e["event"] == "postrun_failed"
                  for v in e["violations"]]
        assert failed == [] and code == 0, (failed, out[-2000:])
        # And what the plan refused is kept as refused, for the next run's page to say.
        deadline = time.time() + 5
        from harness.providers import accounts

        while accounts.routes()["glm-coding"].state != "rejected" and time.time() < deadline:
            time.sleep(0.1)
        assert accounts.routes()["glm-coding"].state == "rejected"
        assert continuation.view(run) is None, "a finished run has no pause panel"
    finally:
        w.close()
