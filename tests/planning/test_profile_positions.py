# tests/planning/test_profile_positions.py
# Purpose: Checks the six positions of an agent profile as saved and loaded, the definition a run
#   starts from without --workflow-json, the refusal of definitions without agents' chains, and
#   the Task Planner's paid backup approval.
# Used by: pytest (scripts/run_tests.py collects it).
# A saved profile (a primary and up to five backups) loads as it was saved, in order, and Apply
# recommended setup leaves a profile the person chose as it is. `harness run` without
# `--workflow-json` starts from a current (wf.CURRENT) definition whose agents carry their chains:
# the person's saved profiles, else the configuration's model and its fallbacks, in order. A
# definition without agents' chains is refused as an earlier build's wherever a run would start
# from it. A Task Planner's paid backup takes a turn only once the person allowed it for that
# conversation, never on the conversation's displayed limit. Profiles are written with
# agent_profiles._write; connection states come from tests.execution.test_backup_layers.table.

from __future__ import annotations

import json
import types
from pathlib import Path

import pytest

from harness.config import load_config
from harness.runtime import agent_profiles as ap
from harness.workflow import agents as wa
from harness.workflow import definition as wf
from tests.execution.test_backup_layers import models_for, table

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"


# Returns the first n distinct positions a builder can use: up to two builder models per route,
# subscriptions and APIs mixed, in a fixed route order.
def _chain(n: int) -> list[dict]:
    out = []
    for route in ("claude-code", "chatgpt", "glm-coding", "anthropic", "openai", "kimi"):
        out += [{"route": route, "model": m} for m in models_for(route, "builder")[:2]]
    return out[:n]


# Chains of one to six positions read back in saved order through get, view (with slot names) and
# the team wa.build makes; a sixth backup is refused on save, and a person's own three-backup
# profile is left out of profile_defaults.plan's changes.
def test_a_saved_profile_loads_as_it_was_saved_and_holds_a_primary_and_five_backups():
    from harness.runtime import profile_defaults

    assert ap.POSITIONS == 6 and ap.MAX_BACKUPS == 5
    saved = {}
    for n, d in zip(range(1, 7), ("builder", "research", "coordinator", "reviewer-security",
                                  "reviewer-architecture", "documentation"), strict=True):
        chain = _chain(n)
        saved[d] = {"primary": chain[0], "backups": chain[1:], "saved_at": 1000.0 + n}
    ap._write(saved)
    rts = table({})
    for pid, raw in saved.items():
        want = [raw["primary"], *raw["backups"]]
        assert ap.get(pid).chain() == want, pid
        v = ap.view(pid, rts=rts)
        assert [{"route": r["route"], "model": r["model"]} for r in v["chain"]] == want, pid
        assert [r["slot"] for r in v["chain"]] == ["primary"] + [f"backup {i}" for i in
                                                               range(1, len(want))]
    team = wa.build({"stack": ["prepare", "implement", "independent-review"],
                     "builders": 1}, ap.saved())
    assert team["builder-a"]["chain"] == [saved["builder"]["primary"], *saved["builder"]["backups"]]
    six = _chain(7)
    with pytest.raises(ap.SelectionRefused) as refused:
        ap.save("evaluator", six[0], six[1:], rts=rts)
    assert any("At most 5 backups" in p["message"] for p in refused.value.problems)
    kept = ap.save("evaluator", six[0], six[1:4], rts=rts)       # a person's own, 3 backups
    assert kept.chain() == six[:4]
    p = profile_defaults.plan(rts)
    assert "evaluator" not in {c["profile"] for c in p["changes"]}, p["changes"]
    assert ap.get("evaluator").chain() == six[:4]


# Without saved profiles each agent's chain is the configured model then its fallbacks (a
# reviewer's pool in order) on each model's own route, the allowance is not approved by the
# configuration (only --api-spending-limit approves it), and the definition is what
# cli._resolve_workflow returns, validates and compiles; a saved profile wins.
def test_the_command_line_default_is_a_current_definition_with_every_agents_chain():
    config = load_config(CONFIG)
    d = wf.default_definition(config, CONFIG, from_config=True)
    assert d["version"] == wf.CURRENT
    agents = d["parameters"]["agents"]
    assert agents and all(a["chain"] for a in agents.values()), agents
    from harness import providers

    # The configured chain of one model spec: its model then its fallbacks, deduplicated, each on
    # the route of its own adapter.
    def configured(spec) -> list[dict]:
        return [{"route": providers.adapter_of(m).id, "model": m}
                for m in dict.fromkeys((spec.model, *spec.fallbacks))]

    assert agents["builder-a"]["chain"] == configured(config.builders[0].llm)
    pool = []
    for s in config.security_reviewers:
        pool += [e for e in configured(s) if e not in pool]
    assert len(pool) > 1 and agents["security-reviewer"]["chain"] == pool[:ap.POSITIONS]
    # What `harness run` without --workflow-json starts from is this definition.
    from harness import cli

    args = types.SimpleNamespace(workflow_json=None, origin_prices_sha="",
                                 reviewed_workflow_sha256="")
    assert cli._resolve_workflow(args, config, CONFIG) == (d, "")
    assert any(len(a["chain"]) > 1 for a in agents.values())
    assert d["parameters"]["allowance_approved"] is False
    approved = wf.default_definition(config, CONFIG, from_config=True, approved_usd=5.0)
    assert (approved["parameters"]["allowance_approved"], approved["parameters"]["run_usd"]) \
        == (True, 5.0)
    assert wf.validate(json.loads(json.dumps(d)), config, CONFIG) == d
    wf.compile_config(d, config, CONFIG)
    mine = _chain(3)
    ap._write({"research": {"primary": mine[0], "backups": mine[1:], "saved_at": 1.0}})
    d2 = wf.default_definition(config, CONFIG, from_config=True)
    assert d2["parameters"]["agents"]["research"]["chain"] == mine


# A version 2 definition, and a current one with its agents removed or with a web_search
# setting, are refused with the earlier-build words by definition_refusal, wf.validate and
# cli._resolve_workflow; the same
# definition with its agents is accepted.
def test_a_definition_without_agents_chains_is_refused_as_an_earlier_builds():
    from harness import cli
    from harness.record import run_build

    config = load_config(CONFIG)
    current = wf.default_definition(config, CONFIG, from_config=True)
    v2 = {**json.loads(json.dumps(current)), "version": 2}
    bare = json.loads(json.dumps(current))
    del bare["parameters"]["agents"]
    # The web_search setting an earlier build wrote (search_mode says it now).
    searched = json.loads(json.dumps(current))
    searched["parameters"]["web_search"] = "off"
    assert run_build.definition_refusal(current) == ""
    for old in (v2, bare, searched):
        assert "unsupported development version" in run_build.definition_refusal(old)
        with pytest.raises(wf.WorkflowError) as refused:
            wf.validate(old, config, CONFIG)
        assert "unsupported development version" in str(refused.value)
        args = types.SimpleNamespace(workflow_json=json.dumps(old), origin_prices_sha="",
                                     reviewed_workflow_sha256="")
        got, why = cli._resolve_workflow(args, config, CONFIG)
        assert got is None and "unsupported development version" in why
    args = types.SimpleNamespace(workflow_json=json.dumps(current), origin_prices_sha="",
                                 reviewed_workflow_sha256="")
    assert cli._resolve_workflow(args, config, CONFIG) == (current, "")


# With claude-code at its limit, the planner's paid Anthropic backup is skipped (and named in the
# stop and its recovery text) until approve_paid_backups; no position is eligible before that.
def test_a_planners_paid_backup_takes_a_turn_only_once_allowed_for_the_conversation(monkeypatch):
    from harness.agents import spec as spec_mod
    from harness.runtime import dispatch_gate
    from harness.ui import server

    config = load_config(CONFIG)
    claude = models_for("claude-code", "spec")[0]
    api = models_for("anthropic", "spec")[0]
    chain = [{"route": "claude-code", "model": claude}, {"route": "anthropic", "model": api}]
    session = types.SimpleNamespace(planner={"allowance_usd": 5.0, "chain": chain})
    rts = table({"claude-code": "limited"})
    import harness.agents.chain as chain_mod

    monkeypatch.setattr(chain_mod, "routes_now", lambda: rts)
    tried: list = []
    assert spec_mod.next_entry(chain, 0, tried, spec_mod.planner_gate(session, config)) is None
    assert tried[-1]["approval"] is True and tried[0]["approval"] is False
    view = spec_mod.stop_view(tried)
    assert view["approval"] == [{"route": "anthropic", "route_name": "Anthropic", "model": api}]
    failure = server._plan_stop_failure(view)
    assert failure["stop"]["approval"] and "if you allow paid backups" in failure["recovery"]
    for pos in range(1, ap.POSITIONS):
        d = dispatch_gate.decide("anthropic", auth=dispatch_gate.Authorization(
            position=pos, approved_usd=spec_mod.paid_approval(session), where="planner"),
            state="on")
        assert d.code == dispatch_gate.NOT_APPROVED, pos
    assert spec_mod.approve_paid_backups(session, config) == 5.0
    tried = []
    assert spec_mod.next_entry(chain, 0, tried, spec_mod.planner_gate(session, config)) == 1
