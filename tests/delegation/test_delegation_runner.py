# tests/delegation/test_delegation_runner.py
# Purpose: Checks how a helper's configuration reaches the role call that runs it
#   (harness.delegation.runner.run_helper).
# Used by: pytest (scripts/run_tests.py collects it).
#
# run_helper runs an admitted helper through run_traced_role as the helper role.
# These tests stand in for the call and read what it was given: the template's
# own model settings, the role its billing is keyed by, the declared agent (for
# the chain the call runs on), the helper's node, the instructions a child that
# leads is told, and that the run's billing is held to the template (a helper
# declared on a subscription never runs on API keys, nor the other way). The
# calls on every connection are tested in tests/delegation/test_delegation_hierarchy.py.

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from harness import delegation as dlg
from harness.agents import chain, sdk_stages
from harness.agents.schemas import HelperOut
from harness.config import ModelSpec
from harness.delegation import runner
from harness.record.audit import AuditLog
from tests.delegation.test_delegation_agents import (
    ANTHROPIC,
    CHATGPT_PLAN,
    CLAUDE_PLAN,
    GLM,
    OPENAI,
    _chain,
    _events,
    _parent,
)

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"


# Minimal stand-in configuration with variant instructions and model_copy.
class _Config:
    # Keeps the variant instructions.
    def __init__(self, **variants):
        self.variant_instructions = dict(variants)

    # Returns: A copy with update applied.
    def model_copy(self, update):
        out = _Config()
        out.__dict__.update(self.__dict__, **update)
        return out


# Returns: The declared agents: a Lead Researcher with helpers on the GLM API, the
#   Claude subscription and an Anthropic-then-OpenAI chain, and a child Lead Researcher
#   with its own helper.
def _roster():
    return {
        "research": {"profile": "lead-researcher", "parent": None, "chain": _chain(OPENAI)},
        "research.glm": {"profile": "research-helper", "parent": "research",
                         "chain": _chain(GLM)},
        "research.sub": {"profile": "research-helper", "parent": "research",
                         "chain": _chain(CLAUDE_PLAN)},
        "research.api": {"profile": "research-helper", "parent": "research",
                         "chain": _chain(ANTHROPIC, OPENAI)},
        "research.lead": {"profile": "lead-researcher", "parent": "research",
                          "chain": _chain(GLM)},
        "research.lead.helper": {"profile": "research-helper", "parent": "research.lead",
                                 "chain": _chain(OPENAI)},
    }


# Asks for helpers as a Lead Researcher would (asks: (task, agent)) with run_traced_role
# replaced by a recorder.
# Returns: (the tree, the answers, the results, the recorded calls).
def _run(tmp_path, monkeypatch, asks, *, billing=None, base=None, depth=2, spec_for=None):
    from harness.subscription import policy

    calls: list[dict] = []

    # Records the call's arguments, the current agent and the helper node, and answers.
    async def fake(**kw):
        calls.append({**kw, "current_agent": chain.CURRENT_AGENT.get(),
                      "node": dlg.helper_node()})
        return HelperOut(report="ok"), None

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake)
    base = base or _Config(researcher="the research lead's own")
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)

    # Offers the Lead Researcher, asks each helper, collects them and closes the tree.
    # Returns: The tree, the answers and the results.
    async def main():
        tok = policy.BILLING.set(billing) if billing is not None else None
        try:
            audit = AuditLog(tmp_path / "runs", "run-r")
            tree = dlg.DelegationTree(
                dlg.Limits(enabled=True, max_depth=depth, max_children=8),
                run_dir=tmp_path / "runs" / "run-r", audit=audit, agents=_roster(),
                spec_for=spec_for)
            parent = _parent("research", role="rnd_compare", perms="reader", workspace=repo,
                             repo=repo, call={"tracer": None, "ledger": None, "run_id": "run-r",
                                              "audit": audit, "config": base,
                                              "config_path": CONFIG, "hook_log": None})
            h = tree.offer(parent)
            outs = []
            for task, agent in asks:
                outs.append(await asyncio.to_thread(tree.request, h, task, agent=agent))
            res = await asyncio.to_thread(tree.results, h)
            await tree.close(reason="ended")
            return tree, outs, res
        finally:
            if tok is not None:
                policy.BILLING.reset(tok)

    tree, outs, res = asyncio.run(main())
    return tree, outs, res, calls


# Each helper call gets its template's model and credential, its own agent (so its chain
# is the template's), the helper billing role and depth, an unchanged configuration, and
# a recorded entry when its chain has one entry.
def test_the_helper_call_is_given_its_templates_settings_agent_and_billing_role(
        tmp_path, monkeypatch):
    tree, outs, res, calls = _run(tmp_path, monkeypatch, [("one", "research.glm"),
                                                          ("two", "research.api")])
    assert all(o["ok"] for o in outs) and {r["status"] for r in res} == {"done"}
    by = {c["node"].id: c for c in calls}
    glm, api = by["d1"], by["d2"]
    # The template's primary entry's model and credential, not the lead's.
    assert (glm["spec"].model, glm["spec"].api_key_env) == ("glm/glm-5.3", "ZAI_API_KEY")
    assert (api["spec"].model, api["spec"].api_key_env) == (
        "anthropic/claude-sonnet-5", "ANTHROPIC_API_KEY")
    # The agent the call is, so its chain is the template's (not its parent's);
    # the role its billing is keyed by is its profile's.
    assert (glm["current_agent"], api["current_agent"]) == ("research.glm", "research.api")
    assert glm["_billing_role"] == api["_billing_role"] == "helper"
    assert glm["role"].value == "helper" and glm["permissions"] == "reader"
    assert glm["_helper_depth"] == 1 and glm["builder_id"] == "research.d1"
    # The run's own configuration is never changed for a plain helper.
    assert "helper" not in glm["config"].variant_instructions
    assert glm["config"].variant_instructions == {"researcher": "the research lead's own"}
    [a1, a2] = sorted(_events(tmp_path / "runs" / "run-r", "delegation_admitted"),
                      key=lambda e: e["node_id"])
    assert (a1["agent"], a1["profile"], a1["billing_role"]) == (
        "research.glm", "research-helper", "helper")
    assert [c["route"] for c in a2["chain"]] == ["anthropic", "openai"]
    assert a2["family"] == "anthropic"
    # A single-entry chain: the entry that runs is known and recorded.
    assert [e["route"] for e in tree.nodes["d1"].entries] == ["glm"]
    assert tree.nodes["d2"].entries == [], "a chain with backups says which ran as it moves"


# A child that leads gets its lead variant's instructions and the nested note, and its
# own helper gets neither those nor the run lead's.
def test_a_child_that_leads_is_told_how_and_its_helpers_are_not_told_its_instructions(
        tmp_path, monkeypatch):
    from harness import catalog

    tree, outs, _res, calls = _run(tmp_path, monkeypatch, [("mid", "research.lead")])
    assert outs[0]["ok"]
    [c] = calls
    told = c["config"].variant_instructions["helper"]
    assert catalog.catalog().variants["lead-researcher"].instructions.strip() in told
    assert told.endswith(runner.NESTED_NOTE) and "LEAD RESEARCHER" in told
    assert c["current_agent"] == "research.lead" and c["spec"].model == "glm/glm-5.3"
    # Its own helper, asked for from inside it, is given neither its parent's
    # instructions nor the run's lead's.
    seen: list[dict] = []

    # Offers the child lead on a second tree and asks its declared helper.
    # Returns: The helper's answer.
    async def go():
        nested_cfg = c["config"]
        node = c["node"]
        sub_parent = _parent("research.lead", role="helper", perms="reader", depth=1,
                             node_id=node.id, label=node.builder_id,
                             call={"tracer": None, "ledger": None, "run_id": "run-r",
                                   "audit": None, "config": nested_cfg, "config_path": CONFIG,
                                   "hook_log": None})
        sub = dlg.DelegationTree(dlg.Limits(enabled=True, max_depth=2),
                                 run_dir=tmp_path / "runs" / "run-n", agents={
                                     **_roster()})
        sub.nodes[node.id] = node
        h = sub.offer(sub_parent)
        assert h, "a child that leads may ask for the helpers declared under it"
        out = await asyncio.to_thread(sub.request, h, "leaf", agent="research.lead.helper")
        await asyncio.to_thread(sub.results, h)
        return out

    # Records the leaf call's arguments and answers.
    async def fake(**kw):
        seen.append(kw)
        return HelperOut(report="ok"), None

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake)
    assert asyncio.run(go())["ok"]
    [leaf] = seen
    assert "helper" not in leaf["config"].variant_instructions
    assert leaf["spec"].model == "openai/gpt-5.6-terra" and leaf["_helper_depth"] == 2
    assert tree.nodes["d1"].agent == "research.lead"


# A helper declared on the Claude subscription fails before running when the run's
# billing has no chain for it, and runs on the subscription when it does.
def test_a_helper_declared_on_a_subscription_is_never_run_on_api_keys(tmp_path, monkeypatch):
    from harness.subscription import policy
    from tests.support.chain_billing import billing

    # The run's billing has no chain for the helper's agent: its model would
    # run on its own adapter, the Anthropic API.
    tree, outs, res, calls = _run(tmp_path, monkeypatch, [("x", "research.sub")],
                                  billing=policy.RunBilling())
    assert outs[0]["ok"] and calls == [], "refused before it ran"
    assert res[0]["status"] == "failed"
    assert "declared on claude-code (subscription)" in res[0]["error"]
    assert "API keys" in res[0]["error"]
    # With the helper's agent and its chain in the run's billing it runs.
    plan = billing(agents={"research.sub": _roster()["research.sub"]})
    tree, outs, res, calls = _run(tmp_path / "plan", monkeypatch, [("x", "research.sub")],
                                  billing=plan)
    assert res[0]["status"] == "done" and len(calls) == 1
    assert calls[0]["spec"].model == "anthropic/claude-sonnet-5"
    assert tree.nodes["d1"].billing == "subscription" and tree.nodes["d1"].account == "claude-code"


# A helper declared on the OpenAI API fails before running when the run's billing would
# put its model on a plan.
def test_a_helper_declared_on_api_keys_is_never_run_on_a_subscription(tmp_path, monkeypatch):
    from tests.support.chain_billing import billing

    # The same engine role and model are on a plan for another agent of the
    # run, and the run's billing has no chain for this one.
    plan = billing(agents={"research.plan": {"profile": "research-helper", "parent": "research",
                                             "chain": _chain(CHATGPT_PLAN)}})
    roster = _roster()
    roster["research.openai"] = {"profile": "research-helper", "parent": "research",
                                 "chain": _chain(OPENAI)}

    # Errors: AssertionError, as the helper must not run.
    async def fake(**kw):
        raise AssertionError("it must not run")

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake)

    # Asks the API helper under the plan billing and collects it.
    # Returns: The answer and the results.
    async def main():
        from harness.subscription import policy as p

        tok = p.BILLING.set(plan)
        try:
            tree = dlg.DelegationTree(dlg.Limits(enabled=True, max_depth=1),
                                      run_dir=tmp_path / "runs" / "run-x", agents=roster)
            repo = tmp_path / "repo"
            repo.mkdir(exist_ok=True)
            parent = _parent("research", role="rnd_compare", perms="reader", workspace=repo,
                             repo=repo, call={"tracer": None, "ledger": None, "run_id": "r",
                                              "audit": None, "config": _Config(),
                                              "config_path": CONFIG, "hook_log": None})
            h = tree.offer(parent)
            out = await asyncio.to_thread(tree.request, h, "x", agent="research.openai")
            res = await asyncio.to_thread(tree.results, h)
            return out, res
        finally:
            p.BILLING.reset(tok)

    out, res = asyncio.run(main())
    assert out["ok"] and res[0]["status"] == "failed"
    assert "declared on openai (api)" in res[0]["error"] and "subscription" in res[0]["error"]


# A helper with no declared template and chain is not started: its parent's spec is never
# used in its place.
def test_a_helper_without_a_declared_template_is_not_started():
    from types import SimpleNamespace

    from harness.delegation import runner

    with pytest.raises(RuntimeError, match="not started"):
        runner.spec_of(None, SimpleNamespace(agent="", chain=[], start=0),
                       SimpleNamespace(spec=ModelSpec(model="openai/gpt-5.6-terra")))


# A chain entry's billing and account follow its route.
@pytest.mark.parametrize("model, route, billing", [
    ("glm/glm-5.3", "glm", "api"), ("glm-coding/glm-5.3", "glm-coding", "subscription"),
    ("anthropic/claude-sonnet-5", "claude-code", "subscription"),
    ("openai/gpt-5.6-terra", "chatgpt", "subscription")])
def test_the_template_settings_are_built_for_each_connection(model, route, billing):
    entry = dlg.agent_mod.Entry(route, model)
    assert entry.billing == billing and entry.account == route


# A runner defined in harness.agents.sdk_stages, or none, is replaced by
# runner.run_helper, while any other stand-in runner is kept.
def test_a_caller_that_still_passes_the_runner_that_was_in_sdk_stages_gets_the_moved_one():
    # Stand-in runner marked as defined in harness.agents.sdk_stages.
    async def old_copy(tree, node, parent):
        return {}

    old_copy.__module__ = "harness.agents.sdk_stages"
    tree = dlg.DelegationTree(dlg.Limits(enabled=True), run_dir=None, runner=old_copy)
    assert tree.runner is runner.run_helper
    assert dlg.DelegationTree(dlg.Limits(enabled=True), run_dir=None).runner is runner.run_helper

    # Stand-in runner of this module.
    async def stand_in(tree, node, parent):
        return {}

    assert dlg.DelegationTree(dlg.Limits(enabled=True), run_dir=None,
                              runner=stand_in).runner is stand_in


# The delegate tool's description names the helpers declared under the lead (and says
# which lead their own) without their models or providers, and a child lead's names only
# its own helpers.
def test_the_delegate_tool_names_the_helpers_configured_for_a_lead_and_never_their_models():
    from harness.delegation.tool import HaskapDelegateAction, HaskapDelegateTool

    # Offers the lead and the child lead.
    # Returns: The tree and the two handles.
    async def main():
        tree = dlg.DelegationTree(dlg.Limits(enabled=True), run_dir=None, agents=_roster())
        lead = _parent("research", role="rnd_compare", perms="reader")
        mid = _parent("research.lead", role="helper", perms="reader", depth=1, node_id="d1")
        tree.nodes["d1"] = dlg.Node("d1", "h", "research", "", 1, "rnd_compare", "reader", "t",
                                    "", [], "", "k", agent="research.lead")
        return tree, tree.offer(lead), tree.offer(mid)

    tree, top, middle = asyncio.run(main())
    [tool] = HaskapDelegateTool.create(None, handle=top)
    text = tool.description
    for helper in ("research.glm", "research.sub", "research.api", "research.lead"):
        assert f'"{helper}"' in text
    assert "Research helper" in text and "leads helpers of its own" in text
    assert not any(m in text for m in ("glm-5.3", "claude-sonnet", "gpt-5.6", "openai", "anthropic"))
    [sub] = HaskapDelegateTool.create(None, handle=middle)
    assert '"research.lead.helper"' in sub.description and '"research.glm"' not in sub.description
    assert "agent" in HaskapDelegateAction.model_fields
    tree.release(top), tree.release(middle)
