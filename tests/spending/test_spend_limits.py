# tests/spending/test_spend_limits.py
# Purpose: Checks that spend ceilings hold where the money is spent.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/spending/test_spending_admission.py imports _resume.
#
# Each test drives the real code that decides whether another paid call is made
# (the SDK's own agent loop with only the network call scripted, the config merge,
# the review stage's allowance, resume) and counts the calls or reads the
# resulting ceiling.

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from pydantic import BaseModel

from harness.agents import roles as roles_mod
from harness.config import ModelSpec, available_modes, load_config
from harness.models import Role
from tests.support import scripted_model
from tests.support.reviews import GATE_PASSED, substantive

ROOT = Path(__file__).resolve().parents[2]


# Minimal structured answer schema for the scripted role runs.
class _Out(BaseModel):
    answer: str


# Provides a scripted model per test: replaces the SDK's litellm completion calls
# with answers popped from state["script"] and counts calls in state["calls"].
# Errors: the stand-in raises AssertionError when called past the end of its
# script.
@pytest.fixture
def model(monkeypatch):
    import openhands.sdk.llm.llm as llm_mod

    state = {"script": [], "calls": 0}

    # Returns the next scripted answer as a finish call, a tool call or text.
    def fake(**kw):
        state["calls"] += 1
        if not state["script"]:
            raise AssertionError("the model was called past the end of the script")
        kind, value = state["script"].pop(0)
        if kind == "finish":
            return scripted_model.tool_call("finish", value, model=kw.get("model", "m"))
        if kind == "tool":
            return scripted_model.tool_call(value[0], value[1], model=kw.get("model", "m"))
        return scripted_model.text(value)

    # Async form of fake().
    async def afake(**kw):
        return fake(**kw)

    monkeypatch.setattr(llm_mod, "litellm_completion", fake)
    monkeypatch.setattr(llm_mod, "litellm_acompletion", afake)
    monkeypatch.setenv("AK", "test-key")
    return state


# Runs one role through roles.run_role with a Sonnet spec in a fresh workspace.
# Returns: run_role's (result, conversation).
def _run(tmp_path, config, role, **kw):
    workspace = tmp_path / "ws"
    workspace.mkdir(exist_ok=True)
    return asyncio.run(roles_mod.run_role(
        role=role, spec=ModelSpec(model="anthropic/claude-sonnet-4-6", api_key_env="AK"),
        message="do the thing", response_schema=_Out, config=config,
        config_path=ROOT / "config/pipeline.yaml", workspace=workspace,
        hook_log=tmp_path / "hooks.jsonl", **kw))


# Checks that a prose answer that ends the loop is nudged once and the finish
# answer is used (two calls).
def test_a_prose_answer_is_nudged_once(model, tmp_path, config):
    model["script"] = [("text", "the answer is 4"),
                       ("finish", {"message": "done", "answer": "4"})]
    result, _ = _run(tmp_path, config, Role.SYNTHESIZER)
    assert result is not None and result.answer == "4"
    assert model["calls"] == 2


# Proves no paid step follows a budget stop: when the SDK stops the loop at the
# per-role ceiling, there is no nudge, no result and only one call. A nudge would
# set the loop running and take a paid step before the ceiling is checked again.
def test_no_nudge_after_the_sdk_stopped_the_loop_for_budget(model, tmp_path, config):
    model["script"] = [("tool", ("think", {"thought": "working"})),
                       ("finish", {"message": "done", "answer": "late"})]
    result, conversation = _run(tmp_path, config, Role.BUILDER, max_budget_usd=1e-9)
    assert result is None
    assert roles_mod.stopped_by_the_sdk(conversation)
    assert model["calls"] == 1, "a second paid call was made after the ceiling"


# Checks that each mode keeps a stage ceiling for every stage the base
# configuration bounds.
@pytest.mark.parametrize("mode", available_modes(ROOT / "config/pipeline.yaml"))
def test_every_mode_keeps_a_ceiling_for_every_stage_the_base_file_bounds(mode):
    base = load_config(ROOT / "config/pipeline.yaml")
    moded = load_config(ROOT / "config/pipeline.yaml", mode=mode)
    missing = set(base.budget.stage_usd) - set(moded.budget.stage_usd)
    assert not missing, f"{mode} drops the ceilings for {sorted(missing)}"


# Checks the trial mode's ceilings: $6 for the run, $1 for the spec conversation
# and two rounds.
def test_the_trial_mode_is_what_was_authorised():
    c = load_config(ROOT / "config/pipeline.yaml", mode="trial")
    assert c.budget.run_usd == 6.0 and c.budget.stage_usd["spec"] == 1.0
    assert c.max_rounds == 2


# Checks that when two branches are reviewed by every reviewer at once, each review
# call sees the number of concurrent calls sharing the stage allowance, and the
# count is reset after the stage.
def test_parallel_reviewers_each_get_a_share_of_what_the_review_stage_has_left(
        tmp_path, config, ticket):
    import subprocess

    from harness.models import (
        Approach,
        BuildResult,
        ReviewVerdict,
        SuiteResults,
        SynthesisDecision,
        Verdict,
    )
    from harness.pipeline import Stages, run_ticket
    from harness.record.audit import AuditLog
    from harness.record.budget import concurrent_calls
    from harness.review.blind import select_reviewer_models
    from harness.runtime.git_ops import create_worktree, opaque_branch_name
    from tests.support.probes import capture_diff

    repo = tmp_path / "project"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "paginate.py").write_text("def f():\n    return 1\n")  # the ticket's file
    for args in (("init", "-q"), ("add", "-A"),
                 ("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    cfg = config.model_copy(update={"repo_path": repo, "worktree_root": tmp_path / "wt"})
    seen: list[int] = []
    builds: list[BuildResult] = []

    # Stand-in build: makes a worktree branch for the approach, edits the ticket's file
    # and returns a passing BuildResult.
    async def build(t, approach, round_no, instructions, chain=None):
        branch = opaque_branch_name(f"run-s-r{round_no}", approach.id)
        wt = create_worktree(repo=repo, root=tmp_path / "wt", branch=branch)
        (wt.path / "src" / "paginate.py").write_text(f"def f():  # {approach.id}\n    return 2\n")
        b = BuildResult(
            builder_id=f"builder-{approach.id}", approach_id=approach.id, branch=branch,
            model=cfg.builders[0].llm.model, family="openai", diff=capture_diff(worktree=wt),
            test_results=SuiteResults(passed=True, command="pytest", summary="ok"),
            worktree_path=str(wt.path))
        builds.append(b)
        return b

    # Stand-in review: records the concurrent call count and passes.
    async def review(packet, spec, role, snapshot, *_):
        seen.append(concurrent_calls.get())
        return ReviewVerdict(role=role, verdict=Verdict.PASS, **substantive(packet),
                             model=spec.model, family="x", presented_sha256=packet.diff.sha256)

    # Stand-in synthesis that selects the first branch.
    async def synthesize(t, bs, outcomes, round_no):
        return SynthesisDecision(action="select", selected_branches=(bs[0].branch,),
                                 rationale="first")

    # Stand-in escalation that returns the reason.
    async def escalate(reason, context):
        return reason

    outcome = asyncio.run(run_ticket(
        ticket=ticket, approaches=[Approach(id="A0", summary="s", tradeoffs="t"),
                                   Approach(id="A1", summary="s", tradeoffs="t")],
        config=cfg,
        stages=Stages(build=build, review=review, synthesize=synthesize, escalate=escalate,
                      snapshot_for=lambda c, slot, *_: tmp_path / f"snap-{c}-{slot}"),
        audit=AuditLog(tmp_path / "runs", "run-s"), human_approved=True))
    assert outcome.status == GATE_PASSED, outcome
    expected = sum(len(select_reviewer_models(build=b, config=cfg)) for b in builds)
    assert expected >= 4 and seen and set(seen) == {expected}
    assert concurrent_calls.get() == 1, "reset after the stage"


# --------------------------------------------------------------------------
# Resume continues the same task, under the same ceiling
# --------------------------------------------------------------------------

# Runs `harness resume <run>` with cmd_run replaced by a recorder and no sandbox.
# Returns: (exit code, the args cmd_run would have received or None).
def _resume(tmp_path, run_dir_name, monkeypatch):
    from harness import cli

    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs"})
    seen = {}
    monkeypatch.setattr(cli, "_config_for", lambda _args: config)
    monkeypatch.setattr(cli, "cmd_run", lambda args: seen.setdefault("args", args) and 0)
    monkeypatch.setattr(cli, "SANDBOXED_COMMANDS", frozenset())
    code = cli.main(["resume", run_dir_name])
    return code, seen.get("args")


# Checks that a run that ended with an answer is refused for resume (exit 2), so
# no paid re-run is started.
@pytest.mark.parametrize("status", ["awaiting_approval", "ready_for_pr", "budget_exceeded",
                                    "escalated_gate", "no_change_needed"])
def test_a_run_that_ended_with_an_answer_is_not_resumed(tmp_path, monkeypatch, status):
    from tests.support import audit_fixture as af

    run = af.write(tmp_path / "runs" / "run-a", af.run_start(), af.outcome(status),
                   af.run_end(usd=3.0))
    (run / "conversations").mkdir()
    code, args = _resume(tmp_path, "run-a", monkeypatch)
    assert code == 2 and args is None, "a paid re-run of an answered question"


# Checks that resuming an interrupted run passes the origin's recorded spend as
# prior_spend.
def test_a_resumed_run_starts_its_ledger_where_the_origin_left_off(tmp_path, monkeypatch):
    from tests.support import audit_fixture as af

    run = af.write(tmp_path / "runs" / "run-b", af.run_start(), af.outcome("interrupted"),
                   af.run_end(usd=4.25, tokens=900, usd_by_stage={"build": 4.0, "plan": 0.25}))
    (run / "conversations").mkdir()
    code, args = _resume(tmp_path, "run-b", monkeypatch)
    assert code == 0
    assert args.prior_spend == {"usd": 4.25, "tokens": 900,
                                "usd_by_stage": {"build": 4.0, "plan": 0.25},
                                "unresolved": {}, "history": {}}


# Checks that the UI offers Resume for exactly the RESUMABLE statuses.
def test_the_page_offers_resume_on_exactly_the_resumable_outcomes():
    from harness.record.statuses import RESUMABLE
    from harness.ui import reader

    offered = {s for s in reader._PHASE_OF_STATUS
               if reader.phase_of(s, running=False)["action"] == "resume"}
    assert offered == set(RESUMABLE) - {"awaiting_review"}
