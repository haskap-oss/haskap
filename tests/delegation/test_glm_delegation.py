# tests/delegation/test_glm_delegation.py
# Purpose: Checks delegation on an API route beside the GLM Coding Plan: Lead Builder
#   and Lead Reviewer helpers on the Kimi Platform, helper ancestry that keeps GLM
#   models from reviewing GLM work, and helper billing that follows the parent's route.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Runs through the production path where a model is involved (the SDK agent,
# the egress proxy, the run's ledger, the Kimi Platform's documented API as a
# stand-in) and on the engine's own types where only the rule is (see
# docs/guides/workflows.md, Delegation). The GLM API is no longer supported, so the API
# route here is the Kimi Platform. A Lead Builder's helpers work in copies of
# their own, on their scopes, on the parent's route and model, inside the run's
# one allowance and the route's shared limit. A Lead Reviewer's helper runs on
# the reviewer's model and family, is told only the candidate's opaque label,
# and works on a private copy. A candidate holding a GLM helper's work is never
# reviewed by a GLM model (every GLM model is family zai), and the exclusion
# holds for every family whose code it holds. A helper runs on its parent's
# route, never moved between the Coding Plan and an API route.

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path

import pytest

from harness import delegation as dlg
from harness.record.audit import AuditLog
from harness.runtime import confine, sandbox
from tests.delegation import test_delegation_paths as _paths
from tests.delegation.test_delegation_engine import _events, _parent, _tree
from tests.delegation.test_delegation_paths import (
    BUILT,
    World,
    _first_user,
    by_agent,
    call,
    finish,
)

ROOT = Path(__file__).resolve().parents[2]
KIMI_MODEL = "kimi/kimi-k3"
kimi = _paths.kimi      # the Kimi Platform stand-in, a fixture
needs_shell = pytest.mark.skipif(not sandbox.available()[0] or confine.abi() < 6,
                                 reason="the confined shell needs bubblewrap and Landlock ABI 6")


# Runs the Kimi Platform builder with the given delegation limits and billing.
# Returns: The result of World.run.
def _run_builder(w, *, limits, message="Change two files.", billing=None):
    from harness.agents.schemas import BuilderOut
    from harness.models import Role

    return w.run(limits=limits, billing=billing, stage="build", builder_id="builder-kimi",
                 role=Role.BUILDER, spec=w.spec(), message=message,
                 response_schema=BuilderOut, workspace=w.wt.path)


# ------------------------------------------------------------------ a Lead Builder

# Two helpers work in separate copies on their scopes, their out-of-scope files are
# flagged, they run on the parent's route and model, every request carries the one key,
# and all are charged to the run's one ledger.
@needs_shell
def test_a_lead_builders_helpers_work_in_separate_copies_on_their_scopes_inside_one_allowance(
        kimi, tmp_path, config):
    from tests.support import kimi_standin

    w = World(tmp_path, config)
    kimi.script = by_agent({
        "ASSIGNMENT d1": [call("terminal", command="echo one > a.txt && ls > seen-by-d1.txt"),
                          finish(report="wrote a.txt", changed_files=["a.txt"])],
        "ASSIGNMENT d2": [call("terminal", command="echo two > b.txt && ls > seen-by-d2.txt"),
                          finish(report="wrote b.txt", changed_files=["b.txt"])],
        "Change two files": [
            call("delegate", operation="assign", task="Write a.txt", scope=["a.txt"], wait=False),
            call("delegate", operation="assign", task="Write b.txt", scope=["b.txt"], wait=False),
            call("delegate", operation="results"),
            call("delegate", operation="integrate", id="d1"),
            call("delegate", operation="integrate", id="d2"),
            BUILT]})
    out, _ = _run_builder(w, limits=dlg.Limits(enabled=True, max_depth=1, max_children=4))
    assert out is not None and out.implemented
    # Separate copies: not the builder's, not each other's; what one wrote
    # was not there for the other, and the builder has it only by integration.
    d1, d2 = w.tree.nodes["d1"], w.tree.nodes["d2"]
    copies = {Path(d1.workspace), Path(d2.workspace), w.wt.path}
    assert len(copies) == 3, copies
    assert not (Path(d1.workspace) / "b.txt").exists() and not (Path(d2.workspace) / "a.txt").exists()
    assert (w.wt.path / "a.txt").read_text().strip() == "one"
    assert (w.wt.path / "b.txt").read_text().strip() == "two"
    # Scoped, and nothing outside the scope was taken.
    integ = {e["node_id"]: e for e in _events(w.run_dir, "delegation_integrated")}
    # Each helper also listed its own copy into a file outside its scope: flagged to the
    # builder, who was told, and what was in the other's copy never reached it.
    assert integ["d1"]["out_of_scope"] == ["seen-by-d1.txt"]
    assert integ["d2"]["out_of_scope"] == ["seen-by-d2.txt"]
    assert "b.txt" not in (w.wt.path / "seen-by-d1.txt").read_text()
    assert d1.scope == ["a.txt"] and d2.scope == ["b.txt"]
    # The parent's route and model, for each.
    adm = {e["node_id"]: e for e in _events(w.run_dir, "delegation_admitted")}
    for node in ("d1", "d2"):
        assert (adm[node]["model"], adm[node]["route"], adm[node]["billing"]) == (
            KIMI_MODEL, "kimi", "api")
    # One allowance: the builder's and both helpers' requests are all
    # charged to the run's one ledger, at the pinned prices.
    rows = [json.loads(ln) for ln in (w.run_dir / "proxy.jsonl").read_text().splitlines()]
    assert {r["role"] for r in rows} == {"builder", "helper"} and {r["provider"] for r in rows} == {"kimi"}
    assert w.ledger.usd == pytest.approx(sum(r["calculated_usd"] for r in rows), abs=1e-5)
    assert len([r for r in rows if r["role"] == "helper"]) >= 4
    # Every request carried the one key saved for the connection.
    assert {r["headers"].get("Authorization") for r in kimi.seen} == {
        "Bearer " + kimi_standin.PLATFORM_KEY}
    # Their families are the candidate's ancestry.
    assert {h["family"] for h in w.tree.integrated_by("builder-kimi", round=1)} == {"moonshot"}


# With four helpers asked at once and three allowed by the tree, the API route's own cap
# bounds how many helper requests are in flight.
@pytest.mark.parametrize("api_cap, peak", [(1, 1), (2, 2)])
@needs_shell
def test_helpers_on_the_api_route_never_pass_the_route_cap(api_cap, peak, kimi, tmp_path,
                                                          config):
    w = World(tmp_path, config)
    live, top = {"n": 0, "peak": 0}, threading.Lock()

    # Scripted Kimi model: each helper holds a request while counting how many are in
    #   flight; the builder assigns four parts, collects them and answers.
    def script(body):
        text = _first_user(body)
        if text.startswith("ASSIGNMENT"):
            if any(m.get("role") == "tool" for m in body["messages"]):
                return finish(report="done", changed_files=[])
            with top:
                live["n"] += 1
                live["peak"] = max(live["peak"], live["n"])
            time.sleep(0.5)
            with top:
                live["n"] -= 1
            return call("terminal", command="true")
        if not any(m.get("role") == "tool" for m in body["messages"]):
            return call("delegate", operation="assign", task="Look at it 1", wait=False)
        n = sum(1 for m in body["messages"] if m.get("role") == "tool")
        if n < 4:
            return call("delegate", operation="assign", task=f"Look at it {n + 1}", wait=False)
        if n == 4:
            return call("delegate", operation="results")
        return BUILT

    kimi.script = script
    limits = dlg.Limits(enabled=True, max_depth=1, max_children=6, concurrency=3,
                        api_concurrency=api_cap)
    assert limits.route_cap("api") == api_cap and limits.route_cap("subscription") == 2
    out, _ = _run_builder(w, limits=limits)
    assert out is not None
    assert live["peak"] == peak, live
    assert len([n for n in w.tree.nodes.values() if n.status == "done"]) == 4


# ------------------------------------------------------------------ a Lead Reviewer

# A reviewer's helper runs on the reviewer's model and family and is told only the
# candidate's label, never the branch, the builder or other providers.
@needs_shell
def test_a_lead_reviewers_helper_runs_on_the_reviewers_model_and_family_and_never_sees_the_builder(
        kimi, tmp_path, config):
    from harness.agents import sdk_stages
    from harness.agents.schemas import VerdictOut
    from harness.config import ModelSpec
    from harness.models import Role
    from harness.record import prices
    from harness.record.budget import Ledger
    from harness.review.families import model_family
    from harness.runtime import proxy as proxy_mod

    snap = tmp_path / "snapshots" / "candidate-a-security"
    snap.mkdir(parents=True)
    (snap / "app.py").write_text("def total(xs):\n    return sum(xs)\n")
    runs = tmp_path / "runs"
    config = config.model_copy(update={"runs_root": runs})
    ledger = Ledger(run_usd_ceiling=3.0, envelope_usd=3.0,
                    stage_usd_ceilings={"review": 3.0}, prices=prices.snapshot_for([KIMI_MODEL]))
    audit = AuditLog(runs, "run-r")
    verdict = {"message": "done", "verdict": "pass", "reasoning": "fine", "findings": [],
               "checked": ["empty input"], "evidence_claim": "", "evidence_test_path": "",
               "evidence_command": "", "evidence_observed": "", "evidence_test_source": "",
               "test_changes": [], "injection_attempt_detected": False}
    kimi.script = by_agent({
        "ASSIGNMENT d1": [finish(report="total([]) returns 0", evidence=["read it"])],
        "Review the change": [call("delegate", operation="assign", task="Try an empty list",
                                   context="Run total([]) and report.", wait=True),
                              {"tool_call": ("finish", verdict)}]})
    spec = ModelSpec(model=KIMI_MODEL, api_key_env="KIMI_API_KEY", temperature=1.0,
                     max_output_tokens=4000, num_retries=0)

    # Runs the reviewer's traced role with the delegation tree set, inside the egress
    # proxy.
    # Returns: The result of run_traced_role.
    async def go():
        from tests.support.delegation_world import lead_of

        tok = dlg.TREE.set(dlg.DelegationTree(
            dlg.Limits(enabled=True, max_depth=1, max_children=2, concurrency=1),
            run_dir=runs / "run-r", audit=audit,
            agents=lead_of("security-reviewer", KIMI_MODEL, "lead-reviewer")))
        try:
            with proxy_mod.egress(runs_root=runs, run_id="run-r", ledger=ledger):
                return await sdk_stages.run_traced_role(
                    stage="review", tracer=None, ledger=ledger, run_id="run-r", audit=audit,
                    ticket_id="T-1", candidate_id="candidate-a", round=1,
                    role=Role.SECURITY_REVIEWER, spec=spec, message="Review the change.",
                    response_schema=VerdictOut, config=config,
                    config_path=ROOT / "config/pipeline.yaml", workspace=snap,
                    hook_log=(runs / "run-r" / "hooks.jsonl").resolve())
        finally:
            dlg.TREE.reset(tok)

    out, _ = asyncio.run(go())
    assert out.verdict == "pass"
    [adm] = _events(runs / "run-r", "delegation_admitted")
    assert adm["permissions"] == "reviewer" and adm["parent_role"] == "security_reviewer"
    assert (adm["model"], adm["route"], adm["billing"]) == (KIMI_MODEL, "kimi", "api")
    assert model_family(adm["model"]) == model_family(spec.model) == "moonshot"
    helper = [p for p in kimi.seen if p["method"] == "POST"
              and _first_user(p["body"]).startswith("ASSIGNMENT d1")]
    assert helper and helper[0]["body"]["model"] == "kimi-k3"
    told = _first_user(helper[0]["body"])
    assert "candidate-a" in told, "the candidate's opaque label"
    for hidden in ("builder-kimi", "harness/run", "anthropic", "openai", "deepinfra"):
        assert hidden not in told, hidden


# ------------------------------------------------------------------ ancestry across both routes

# Returns: A BuildResult by family_model with the given helpers and lineage.
def _build(family_model: str, helpers=(), lineage=()):
    from harness.models import BuildResult, Diff, SuiteResults
    from harness.review.families import model_family

    return BuildResult(
        builder_id="b", approach_id="A", branch="br", model=family_model,
        family=model_family(family_model),
        diff=Diff(patch="p", files=("a.py",), lines_changed=1),
        test_results=SuiteResults(passed=True, command="t", summary="s"),
        worktree_path="/x", helpers=tuple(helpers), lineage=lineage)


# Returns: The configuration with the given security and architecture reviewer models.
def _pool(config, security, architecture):
    from harness.config import ModelSpec

    return config.model_copy(update={
        "security_reviewers": tuple(ModelSpec(model=m) for m in security),
        "architecture_reviewers": tuple(ModelSpec(model=m) for m in architecture)})


ALL_GLM = ("glm/glm-5.3", "glm-coding/glm-5.3", "glm-coding/glm-5.3-flash", "glm/glm-4.7")
OTHERS = ("anthropic/claude-sonnet-5", "openai/gpt-5.6-terra")


# A candidate whose builder and helper are on the two GLM routes has only the zai family
# as author, and no GLM model of either route is picked to review it.
@pytest.mark.parametrize("builder", ["glm/glm-5.3", "glm-coding/glm-5.3"])
def test_a_candidate_with_glm_work_is_never_reviewed_by_a_glm_model_on_either_route(
        builder, config):
    from harness.review.blind import select_reviewer_models
    from harness.review.families import model_family

    helper_model = "glm-coding/glm-5.3" if builder.startswith("glm/") else "glm/glm-5.3"
    b = _build(builder, helpers=[("d1", helper_model, model_family(helper_model), "abc")])
    assert b.authoring_families == frozenset({"zai"})
    cfg = _pool(config, (*ALL_GLM, OTHERS[0]), (*ALL_GLM, OTHERS[1]))
    picked = {r: m.model for r, m in select_reviewer_models(build=b, config=cfg).items()}
    assert set(picked.values()) == {OTHERS[0], OTHERS[1]}, picked
    assert not any(model_family(m) == "zai" for m in picked.values())


# With only GLM reviewers for a GLM candidate, reviewer selection raises BlindnessError.
def test_a_pool_of_only_glm_models_leaves_no_reviewer_for_a_glm_candidate(config):
    from harness.review.blind import BlindnessError, select_reviewer_models

    b = _build("glm/glm-5.3")
    with pytest.raises(BlindnessError):
        select_reviewer_models(build=b, config=_pool(config, ALL_GLM, ALL_GLM))


# A candidate holding Anthropic, GLM and OpenAI work is reviewed only by a fourth
# family.
def test_every_family_whose_helper_code_is_in_the_candidate_stays_excluded(config):
    from harness.review.blind import select_reviewer_models

    b = _build(OTHERS[0], helpers=[("d1", "glm/glm-5.3", "zai", "c1"),
                                   ("d2", OTHERS[1], "openai", "c2")])
    assert b.authoring_families == frozenset({"anthropic", "zai", "openai"})
    google = "kimi/kimi-k3"                 # a fourth family: Moonshot
    cfg = _pool(config, (*ALL_GLM, *OTHERS, google), (*OTHERS, "glm-coding/glm-5.3", google))
    picked = {m.model for m in select_reviewer_models(build=b, config=cfg).values()}
    assert picked == {google}


# Integrated helpers on either GLM Coding Plan model read as zai in the ancestry, and
# one on the Kimi Platform as moonshot.
def test_the_helpers_of_the_glm_coding_plan_join_the_candidates_ancestry_as_zai(tmp_path):
    # Stand-in runner that reports its task.
    async def runner(tree, node, parent):
        return {"report": node.task}

    # Asks and integrates one helper under a parent on each model.
    # Returns: The tree.
    async def main():
        tree = _tree(tmp_path, runner, max_depth=2)
        for model in ("glm-coding/glm-5.3", "glm-coding/glm-5.3-flash", KIMI_MODEL):
            parent = _parent(f"builder-{model[-6:]}", perms="builder", model=model)
            h = tree.offer(parent)
            out = await asyncio.to_thread(tree.request, h, f"part for {model}")
            await asyncio.to_thread(tree.results, h)
            tree.nodes[out["id"]].integrated = True
        return tree

    tree = asyncio.run(main())
    assert {n.route for n in tree.nodes.values()} == {"glm-coding", "kimi"}
    parents = {n.parent for n in tree.nodes.values()}
    got = {p: [h["family"] for h in tree.integrated_by(p)] for p in parents}
    assert sorted(got.values()) == [["moonshot"], ["zai"], ["zai"]], got
    assert {h["route"] for p in parents for h in tree.integrated_by(p)} == {"glm-coding", "kimi"}


# ------------------------------------------------------------------ billing

# A helper runs on its parent's model and route, a Coding Plan parent's as a
# subscription call and a Kimi Platform parent's as an API call.
def test_a_helpers_route_follows_its_agents_and_never_another_route(tmp_path):
    from harness.subscription import policy
    from tests.support.chain_billing import billing

    # Stand-in runner that answers.
    async def runner(tree, node, parent):
        return {"report": "x"}

    # Asks one helper under a parent on each model with the run's billing set.
    # Returns: (model, helper node) pairs.
    async def main():
        tree = _tree(tmp_path, runner)
        tok = policy.BILLING.set(billing(
            ("builder", "glm-coding", "glm-coding/glm-5.3"), ("builder", "kimi", KIMI_MODEL),
            ("builder", "glm-coding", "glm-coding/glm-5.3-flash"), allowance=3.0))
        try:
            out = []
            for model in ("glm-coding/glm-5.3", KIMI_MODEL, "glm-coding/glm-5.3-flash"):
                parent = _parent(f"builder-{len(out)}", model=model)
                h = tree.offer(parent)
                r = await asyncio.to_thread(tree.request, h, f"for {model}")
                await asyncio.to_thread(tree.results, h)
                out.append((model, tree.nodes[r["id"]]))
        finally:
            policy.BILLING.reset(tok)
        return out

    for model, node in asyncio.run(main()):
        assert node.model == model
        assert node.route == model.split("/")[0]
        assert node.billing == ("api" if node.route == "kimi" else "subscription"), model


# A tree whose parent is on the Coding Plan is plan-only: its helper is routed on the
# Coding Plan's subscription, never on an API route, and the Kimi Platform stand-in sees
# no request. The runner calls no model, so the route assertions are what tie the
# empty stand-in to the plan.
def test_the_api_stand_in_saw_no_request_for_a_plan_only_tree(kimi, tmp_path):
    # Stand-in runner that answers.
    async def runner(tree, node, parent):
        return {"report": "x"}

    # Asks one helper under a Coding Plan parent and collects it.
    # Returns: The helper's node.
    async def main():
        tree = _tree(tmp_path, runner)
        h = tree.offer(_parent("builder-x", model="glm-coding/glm-5.3"))
        asked = await asyncio.to_thread(tree.request, h, "work")
        await asyncio.to_thread(tree.results, h)
        return tree.nodes[asked["id"]]

    node = asyncio.run(main())
    assert (node.route, node.billing, node.model) == ("glm-coding", "subscription",
                                                       "glm-coding/glm-5.3")
    assert node.status == "done"
    assert kimi.seen == []
