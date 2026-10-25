# tests/spending/test_mixed_billing_run.py
# Purpose: Checks a run billed two ways, through `harness run --ticket ...
#   --workflow-json ...`, to the end of its post-run validation.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The team: the builder and research on the ChatGPT plan (the pinned Codex
# runtime, its MCP bridge and Haskap's tool server, answered by a local OpenAI
# stand-in), the reviewers on Anthropic's API (the egress proxy forwarding to a
# local recorder, tests/support/model_recorder.py), each on its agent's chain, no
# paid backup behind the plan entries, and no OpenAI API key anywhere. Only the
# providers are substituted. Every post-run check must hold (stage ceilings and
# spans of plan calls, and guard records attributed to the builder's
# conversation), and the process must exit 0.

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support.claude_fixture import toolchains_root
from tests.support.plan_standin import needs_codex

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.toolchain, pytest.mark.slow,
              needs_codex(), pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# Returns the decoded lines of a run's audit.jsonl.
def _audit(run: Path) -> list[dict]:
    return [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]


# Returns the decoded lines of a JSON Lines file, or [] when it does not exist.
def _jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


# Provides, per test, the mixed-billing world: a signed-in plan stand-in, a model
# recorder, a seeded GitHub clone, a trial config and ticket, and the canonical
# definition for the team above.
# Returns: a dict with the tmp and work folders, the run argv, its environment, the
# world, the recorder and the argv before "run".
# Side effects: closes the recorder and the plan world afterwards.
@pytest.fixture
def mixed(tmp_path, monkeypatch):
    from harness.config import load_config
    from harness.decide import ticket_doc
    from harness.github.clones import ensure_clone
    from harness.models import Ticket
    from harness.runtime import agent_profiles as ap
    from harness.workflow import agents, v4
    from tests.support.github_world import FULL
    from tests.support.model_recorder import TICKET, WRAPPER, Recorder, Script
    from tests.support.plan_standin import PlanWorld
    from tests.support.standin import seed_github, write_config

    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "HASKAP_LOCAL_ONLY",
                 "HASKAP_PROVIDER_ENDPOINTS"):
        monkeypatch.delenv(name, raising=False)

    # The installed runtime, found before the data home moves.
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(toolchains_root()))
    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    world = PlanWorld(tmp_path / "switches")
    recorder = Recorder(Script("pass"))
    for k, v in world.env().items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    world.sign_in()
    _bare, git_base = seed_github(tmp_path)
    clone = ensure_clone(FULL, "main", token=None, git_base=git_base)
    # The run's own directory, and its working directory: the config, the
    # ticket, the runs and the wrapper, which the sandbox sees. The sign-in,
    # the runtime's home and the data stay outside it, where it must not.
    work = tmp_path / "work"
    work.mkdir()
    config_path = write_config(work, modes=True)
    (work / "tickets").mkdir()
    ticket = work / "tickets" / "0001-T-1.md"
    ticket.write_text(ticket_doc.render(Ticket(**TICKET), source="the test; no model call"))
    cfg = load_config(config_path, mode="trial", repo_path=clone)
    # The builder, Documentation (its work is in the candidate) and research
    # on the ChatGPT plan with no paid backup; the reviewers on the
    # configuration's chains (Anthropic's API).
    plan = {"route": "chatgpt", "model": "openai/gpt-5.6-terra"}
    chains = {**agents.config_chains(cfg), "builder": ap.Config("builder", plan, []),
              "documentation": ap.Config("documentation", plan, []),
              "research": ap.Config("research", plan, []),
              "coordinator": ap.Config("coordinator", {"route": "anthropic",
                                                       "model": "anthropic/claude-sonnet-5"}, [])}
    # Resolved where the command runs: the settings it binds are read there.
    with contextlib.chdir(work):
        params = v4.build_parameters(cfg, builders=1, saved=chains)
        params.update({"run_usd": 3.0, "max_rounds": 2, "allowance_approved": True})
        problems = v4.check_parameters(params, cfg, config_path)
        assert not problems, [(p.path, p.message) for p in problems]
        definition = v4.canonical(params, cfg, config_path)
    script = work / "recorded_harness.py"
    script.write_text(WRAPPER.format(root=str(ROOT)))
    env = {**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1", "PYTHONUNBUFFERED": "1",
           "ANTHROPIC_API_KEY": "sk-recorder-not-a-key", "HASKAP_TEST_PROVIDER": recorder.url,
           "HASKAP_PLAN_MAX_REQUESTS": "30", "HASKAP_PLAN_RETRIES": "0"}
    assert "OPENAI_API_KEY" not in env
    argv = [sys.executable, str(script), "--config", str(config_path), "--mode", "trial",
            "--tickets-root", str(work / "tickets"), "--repo", str(clone),
            "run", "--ticket", str(ticket), "--workflow-json", json.dumps(definition)]
    try:
        yield {"tmp": tmp_path, "work": work, "argv": argv, "env": env, "world": world,
               "recorder": recorder, "base": argv[:argv.index("run")]}
    finally:
        recorder.close()
        world.close()


# Checks a full mixed run: no post-run violation and exit 0; the builder and
# research billed on the plan and only the reviewers dispatched to Anthropic with no
# billing switch; each builder tool call has a guard record for this run and
# conversation; and publication is refused while the integrity result is pending.
def test_a_mixed_billing_run_passes_its_post_run_validation_and_exits_0(mixed):
    done = subprocess.run(mixed["argv"], cwd=mixed["work"], env=mixed["env"], capture_output=True,
                          text=True, timeout=900, check=False, stdin=subprocess.DEVNULL)
    out = done.stdout + done.stderr
    ids = [line.split()[2] for line in out.splitlines() if line.startswith("run id:")]
    assert ids, out[-3000:]
    run_id = ids[0]
    run = mixed["work"] / "runs" / run_id
    audit = _audit(run)
    failed = [v["invariant"] for e in audit if e["event"] == "postrun_failed" for v in e["violations"]]
    assert failed == [], (failed, out[-3000:])
    assert done.returncode == 0, out[-3000:]
    [result] = [e for e in audit if e["event"] == "postrun_result"]
    assert result["state"] == "passed" and result["failed"] == [], result
    [outcome] = [e for e in audit if e["event"] == "ticket_outcome"]
    assert outcome["status"] == "awaiting_approval"
    [gate] = [e for e in audit if e["event"] == "gate"][-1:]
    assert gate["failures"] == ["human_approval"], gate
    # Billed as set up: the plan for the builder and research, Anthropic's
    # API through the proxy for the reviewers, and no switch.
    plan = {e["role"]: e for e in audit if e["event"] == "plan_call"}
    assert set(plan) == {"builder", "rnd_compare"} and all(e["outcome"] == "ok" for e in plan.values())
    dispatched = [e for e in audit if e["event"] == "call_dispatched"]
    assert {e["role"] for e in dispatched} == {"security_reviewer", "architecture_reviewer"}
    assert all(e["model"].startswith("anthropic/") for e in dispatched)
    assert not [e for e in audit if e["event"] == "billing_transition"]
    [routes] = [e for e in audit if e["event"] == "billing_routes"]
    assert routes["policy"] == "chains" and routes["plan_roles"] == [
        ["builder", "openai/gpt-5.6-terra"], ["documentation", "openai/gpt-5.6-terra"],
        ["rnd_compare", "openai/gpt-5.6-terra"]]
    assert {(r["agent"], r["kind"]) for r in routes["chain_routes"]
            if r["agent"] in ("builder-a", "research")} == {("builder-a", "plan"), ("research", "plan")}
    proxy = _jsonl(run / "proxy.jsonl")
    assert proxy and all(r["route"].startswith("anthropic") or "messages" in r["route"] for r in proxy), proxy[:2]
    # The builder's tool calls: each with a guard record naming this run,
    # the builder and the conversation its span and its plan record carry.
    spans = _jsonl(run / "spans.jsonl")
    [build] = [s for s in spans if s["role"] == "builder" and not s.get("tool_name")]
    assert build["grant_id"] is None and build["attributes"]["harness.billing"] == "plan"
    assert build["attributes"]["harness.plan.call_id"] == plan["builder"]["call_id"]
    assert plan["builder"]["conversation_id"] == build["conversation_id"]
    calls = [s for s in spans if s.get("parent_span_id") == build["span_id"]
             and s.get("tool_name") not in (None, "message")]
    hooks = [h for h in _jsonl(run / "hooks.jsonl") if h["conversation_id"] == build["conversation_id"]]
    assert calls and len(hooks) == len(calls)
    assert {(h["run_id"], h["role"]) for h in hooks} == {(run_id, "builder")}
    # Approvable only once its post-run integrity validation passed: now it
    # has, and the same record before the result was written was pending,
    # which nothing may approve or publish.
    import shutil
    import time as _time
    from datetime import UTC, datetime

    from harness.decide import integrity
    from harness.github import publish as pub

    assert integrity.state(run)["state"] == "passed"
    pub.require_integrity(run)
    lines = (run / "audit.jsonl").read_text().splitlines()
    last = max(k for k, ln in enumerate(lines) if json.loads(ln)["event"] == "postrun_result")
    before = run.parent / (run.name + "-before-validation")
    shutil.copytree(run, before)
    (before / "audit.jsonl").write_text("".join(ln + "\n" for ln in lines[:last]))
    (before / "heartbeat.json").write_text(json.dumps(
        {"ts": datetime.fromtimestamp(_time.time(), UTC).isoformat(), "ended": True}))
    assert integrity.state(before)["state"] == "pending"
    with pytest.raises(pub.PublishRefused) as refused:
        pub.require_integrity(before)
    assert refused.value.kind == "integrity_pending"
    # The reviewers were the recorder's; the builder was the plan's.
    assert {r.role.value for r in mixed["recorder"].requests if r.role} == {
        "security_reviewer", "architecture_reviewer"}
    assert any("implemented" in json.dumps(r["body"].get("text") or {})
               for r in mixed["world"].api.requests if r["path"].endswith("/responses"))


# Runs the CLI with `argv` in the work folder.
# Returns: (combined output, exit code, run folder of the first "run id:" line).
# Errors: AssertionError when the output names no run id.
def _run(mixed, argv) -> tuple[str, int, Path]:
    done = subprocess.run(argv, cwd=mixed["work"], env=mixed["env"], capture_output=True,
                          text=True, timeout=900, check=False, stdin=subprocess.DEVNULL)
    out = done.stdout + done.stderr
    ids = [line.split()[2] for line in out.splitlines() if line.startswith("run id:")]
    assert ids, out[-3000:]
    return out, done.returncode, mixed["work"] / "runs" / ids[0]


# Checks that a plan-only builder chain at a confirmed usage limit pauses the run
# (plan to paused, no API call), keeps the chain in the saved definition, and that
# the resume after the reset continues on the plan, passes validation, never
# falls back to the API, and reaches review.
def test_a_plan_entry_without_a_paid_backup_pauses_at_its_limit_and_resumes_on_the_plan(mixed):
    from harness.record import checkpoints
    from harness.subscription import continuation
    from harness.workflow import definition as wf
    from tests.support.plan_standin import reset_in

    sw = mixed["world"].switches
    (sw / "plan-limit").write_text("builder")
    (sw / "plan-reset").write_text(str(reset_in(3600)))
    out, _code, run = _run(mixed, mixed["argv"])
    audit = _audit(run)
    [outcome] = [e for e in audit if e["event"] == "ticket_outcome"]
    assert outcome["status"] == "paused_limit", out[-3000:]
    moves = [(e["billed_from"], e["billed_to"], e["reason"]) for e in audit
             if e["event"] == "billing_transition"]
    assert moves == [("plan", "paused", "allowance_exhausted")], moves
    assert not [e for e in audit if e["event"] == "call_dispatched" and e["role"] == "builder"]
    assert not mixed["recorder"].requests, "no API request: the reviewers were not reached"
    plan_only = [{"route": "chatgpt", "model": "openai/gpt-5.6-terra"}]
    assert wf.load_saved(run)["parameters"]["agents"]["builder-a"]["chain"] == plan_only
    [routes] = [e for e in audit if e["event"] == "billing_routes"]
    assert [r["kind"] for r in routes["chain_routes"] if r["agent"] == "builder-a"] == ["plan"]
    failed = [v["invariant"] for e in audit if e["event"] == "postrun_failed" for v in e["violations"]]
    assert failed == [], failed
    # Continue on the plan at the reset, as the scheduler does: the plan's
    # recorded limit has ended (what the start check reads before a resume).
    (sw / "plan-limit").unlink()
    (sw / "plan-reset").unlink()
    from harness.subscription import store

    store.update("openai", limit=None)
    cp = continuation.checkpoint(run)
    assert cp["content"]["kind"] == "plan_limit"
    rec = checkpoints.continue_plan(run, checkpoint_id=cp["checkpoint_id"], checkpoint_sha=cp["sha256"],
                                    key="test-continue", by="you")
    assert rec["state"] == "approved"
    from harness.pipeline import new_run_id

    resumed_id = new_run_id()
    out2, code2, resumed = _run(mixed, [*mixed["base"], "resume", "--new-run-id", resumed_id,
                                        "--budget-approval", rec["approval_id"], "--", run.name])
    later = _audit(resumed)
    [outcome2] = [e for e in later if e["event"] == "ticket_outcome"]
    assert outcome2["status"] == "awaiting_approval", out2[-3000:]
    failed2 = [v["invariant"] for e in later if e["event"] == "postrun_failed" for v in e["violations"]]
    assert failed2 == [] and code2 == 0, (failed2, out2[-3000:])
    assert wf.load_saved(resumed)["parameters"]["agents"]["builder-a"]["chain"] == plan_only
    [routes2] = [e for e in later if e["event"] == "billing_routes"]
    assert routes2["policy"] == "chains" and routes2["chain_routes"] == routes["chain_routes"]
    assert not [e for e in later if e["event"] == "billing_transition" and e["billed_to"] == "api_fallback"]
    [build] = [e for e in later if e["event"] == "plan_call" and e["role"] == "builder"]
    assert build["outcome"] == "ok" and build["resumed"], build
    assert {e["role"] for e in later if e["event"] == "call_dispatched"} == {
        "security_reviewer", "architecture_reviewer"}
