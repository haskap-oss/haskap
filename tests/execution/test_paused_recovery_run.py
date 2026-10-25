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

from harness.record import checkpoints
from harness.runtime import confine, provider_keys
from harness.subscription import continuation
from tests.support import glm_coding_fixture
from tests.support import recovery_run_world as rrw
from tests.support.shots import shots_dir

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


# Both routes refuse their keys: the run pauses with reason `credentials` and its work
# checkpointed, Resume stays disabled until a corrected plan key is saved, and the resumed
# run finishes on that route without repeating the builder's tool call.
def test_refused_keys_pause_the_run_and_a_corrected_key_resumes_it_from_its_checkpoint(
        world, monkeypatch):
    out, _code, run = world.run()

    # ---- the pause: not a failure, work saved, a reason of its own per route
    names = [e["event"] for e in audit_of(run)]
    assert "run_failed" not in names, out[-3000:]
    [outcome] = events(run, "ticket_outcome")
    assert outcome["status"] == "paused_limit", out[-3000:]
    [stop] = events(run, "chain_exhausted")
    assert stop["action"] == "paused" and stop["reason"] == "credentials" and stop["reset_at"] is None
    assert [(e["route"], e["problem"]) for e in stop["entries"]] == [
        ("glm-coding", "key_rejected"), (rrw.API_ROUTE, "key_rejected")]
    [cp] = events(run, "budget_checkpoint")
    body = json.loads((run / cp["path"]).read_text())
    assert body["kind"] == "plan_limit" and body["reason"] == "credentials"
    failed = [v["invariant"] for e in events(run, "postrun_failed") for v in e["violations"]]
    assert failed == [], failed
    # The plan did its tool call before Z.ai refused the key, and that effect is the run's: a
    # candidate committed as it was, never lost with the pause.
    assert world.plan_answers.tool_calls == 1
    builds = events(run, "build")
    assert builds and builds[-1]["snapshot"] == "checkpoint", "the builder's work is kept"
    # Both stand-ins refused the key the run held; nothing else was asked of either.
    assert world.plan.count("unauthorized") >= 1 and world.api.wrong_keys, "the API refused the old key"
    assert world.plan.foreign == []
    api_before = len(world.api.posts)
    assert world.api.tool_calls == 0

    # ---- the supervisor kept the refused API key as refused, so no page offers it
    assert provider_keys.status(rrw.API_ROUTE)["state"] == "rejected"

    # ---- the page's own view: no connection is usable, so Resume is not offered
    ui = world.server(monkeypatch)
    live = api(ui, f"/api/run/{run.name}/live")
    rec = live["continuation"]["recovery"]
    assert rec["agent_name"] == "Builder" and rec["reason"] == "credentials"
    assert [(r["connection"], r["state"]) for r in rec["routes"]] == [
        ("GLM Coding Plan", "key_rejected"), (rrw.API_CONNECTION, "key_rejected")]
    assert rec["actions"]["retry"]["enabled"] is False
    refused = api(ui, f"/api/run/{run.name}/continuation", {"action": "retry", "key": "e2e-1"})
    assert refused["ok"] is False and not world.state.started and checkpoints.records(run) == []

    # ---- the corrected key, through the real provider-keys endpoint
    saved = api(ui, "/api/providers/glm-coding/key", {"key": rrw.PLAN_NEW})
    assert saved["ok"] is True, saved
    rec = api(ui, f"/api/run/{run.name}/live")["continuation"]["recovery"]
    assert [(r["connection"], r["state"]) for r in rec["routes"]] == [
        ("GLM Coding Plan", "available"), (rrw.API_CONNECTION, "key_rejected")]
    assert rec["actions"]["retry"]["enabled"] is True and rec["actions"]["retry"]["uses"] == [
        "GLM Coding Plan"], "the chain resumes on the only route that works, never on another"

    # ---- Resume, through the real server endpoint: the same run, from its checkpoint
    done = api(ui, f"/api/run/{run.name}/continuation", {"action": "retry", "key": "e2e-2"})
    assert done["ok"] is True and done["resumed_from"] == run.name, done
    new_id = done["run_id"]
    child = world.state.started[new_id].process
    code = child.wait(timeout=600)
    resumed = world.runs / new_id
    later = audit_of(resumed) if (resumed / "audit.jsonl").exists() else []
    assert code == 0, (code, world.children_log.read_text()[-2500:],
                       [(e["event"], e.get("detail") or e.get("status")) for e in later][-14:])
    [final] = [e for e in later if e["event"] == "ticket_outcome"]
    assert final["status"] == "awaiting_approval", [e["event"] for e in later][-12:]
    failed = [v["invariant"] for e in later if e["event"] == "postrun_failed" for v in e["violations"]]
    assert failed == [], failed
    # One decision, applied once, by this run.
    approvals = checkpoints.records(run)
    assert [r["state"] for r in approvals] == ["approved", "applied"]
    assert approvals[-1]["new_run_id"] == new_id and approvals[0]["how"] == "plan"
    assert approvals[0]["amount_usd"] == 0.0, "no new spending was approved"

    # ---- finished work retained, finished effects not repeated, nothing unlisted asked
    assert world.plan_answers.tool_calls == 1, "the builder's tool call was not made again"
    assert len(world.api.posts) == api_before, "the refused API route was not asked again"
    assert world.plan.foreign == []
    plan_calls = [e for e in later if e["event"] == "plan_call" and e["role"] == "builder"]
    assert plan_calls and plan_calls[-1]["outcome"] == "ok" and plan_calls[-1]["route"] == "glm-coding"
    assert plan_calls[-1].get("resumed"), "the plan's own session continued where it stopped"
    routes = {e.get("route") for e in later if e["event"] in ("plan_call", "call_dispatched")}
    assert routes <= {"glm-coding", "openai", "anthropic"}, routes
    assert not [e for e in later if e["event"] == "chain_transition" and e["to_route"] == rrw.API_ROUTE]
    # The candidate is the fixed code the first run's tool call wrote.
    [build] = [e for e in later if e["event"] == "build"][-1:]
    assert build["tests_passed"] is True and "src/paginate.py" in build["files"]
    assert {r.role.value for r in world.recorder.requests if r.role} >= {
        "security_reviewer", "architecture_reviewer"}, "independent reviews ran on this resume"
    shoot(ui, run.name, new_id, world.work)


# Screenshots the paused (now resumed) run and the run that continued it, at desktop and
# phone widths, when HASKAP_TEST_SHOTS names a directory and headless Chrome is available.
# Errors: AssertionError if a page reports errors.
def shoot(ui, paused_id: str, resumed_id: str, work: Path) -> None:
    out = shots_dir("paused-recovery-run")
    if not out:
        return
    from tests.support import signin
    from tests.support.browser import CHROME, Page

    if CHROME is None:
        return
    Path(out).mkdir(parents=True, exist_ok=True)
    for size, (w, h) in {"desktop": (1280, 900), "phone": (390, 844)}.items():
        page = Page(work / f"chrome-{size}", width=w, height=h)
        try:
            signin.open_signed_in(page, ui, f"/#run/{paused_id}")
            page.js("await until(() => document.getElementById('continuation')"
                    " && /Resumed as a later run/.test(document.getElementById('continuation').innerText),"
                    " 60000); return 1", timeout=90)
            page.shot(Path(out) / f"recovery-resumed-original-{size}.png")
            signin.open_signed_in(page, ui, f"/#run/{resumed_id}")
            page.js("await until(() => /Ready for (your )?review|Change ready/.test(document.body.innerText), 90000);"
                    " return 1", timeout=120)
            page.shot(Path(out) / f"recovery-resumed-finished-{size}.png")
            assert page.errors == []
        finally:
            page.close()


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
