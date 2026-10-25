# tests/planning/test_delegation_hierarchy_plan.py
# Purpose: Checks delegation across the GLM Coding Plan and the API connections, with the pinned
#   Claude Code running the plan's agents, including a plan usage limit inside the tree and the
#   restart that replays it.
# Used by: pytest (scripts/run_tests.py collects it).
# The GLM Coding Plan is Claude Code, unmodified, in its own sandbox with Z.ai's documented
# environment, against a stand-in coding endpoint (tests/support/zai_coding_world.py). The other
# connections are stand-ins reached through Haskap's egress proxy: Kimi Platform
# (tests/support/kimi_standin.py), OpenAI and Anthropic (tests/support/provider_standin.py). Each
# lead runs through tests/support/delegation_world.Hierarchy, its agents scripted by a Plan.
# Covered: a plan lead with API helpers, an API lead with a plan helper, and a plan limit one and
# two levels down (the run stops with finished work kept; a restart replays finished helpers
# without calling them). The tests need the pinned Claude Code (`./setup.sh install claude-code`),
# bubblewrap and Landlock ABI 6, and are marked toolchain.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness import delegation as dlg
from harness.runtime import confine, sandbox
from tests.delegation.test_delegation_agents import (
    ANTHROPIC,
    GLM_PLAN,
    OPENAI,
    _chain,
)
from tests.support import glm_coding_fixture
from tests.support.delegation_world import (
    BUILT,
    Always,
    Connections,
    Hierarchy,
    Plan,
    assert_haskap_tools,
    call,
    events,
    fast_spec,
    finish,
    first_user,
    proxy_rows,
)
from tests.support.zai_coding_world import limit

glm_coding = glm_coding_fixture.glm
KIMI = ("kimi", "kimi/kimi-k3")
ROOT = Path(__file__).resolve().parents[2]

pytestmark = [
    pytest.mark.toolchain,
    glm_coding_fixture.needs_claude(),
    pytest.mark.skipif(not sandbox.available()[0] or confine.abi() < 6,
                       reason="the confined shell needs bubblewrap and Landlock ABI 6"),
]


# A Hierarchy world: a Plan scripting every agent, the Kimi Platform, OpenAI and Anthropic
# stand-ins behind the egress proxy, and the plan's Claude Code answered from the same Plan.
# On teardown closes the stand-ins and asserts no unscripted request, only Kimi Platform's own
# key on its requests, and no Claude Code request beyond api.z.ai.
@pytest.fixture
def world(glm_coding, tmp_path, config, monkeypatch):
    plan = Plan()
    conns = Connections(monkeypatch, plan, home=tmp_path)
    glm_coding.world.reply = plan.coding
    w = Hierarchy(tmp_path, config)
    w.plan, w.conns, w.coding = plan, conns, glm_coding
    yield w
    conns.close()
    assert plan.errors == [], plan.errors
    assert conns.wrong_keys() == [], "Kimi Platform saw only its own key"
    assert glm_coding.world.foreign == [], "Claude Code reached only api.z.ai"


# Returns the run_traced_role keyword arguments for a build-stage call of model with message,
# in the world's worktree, with BuilderOut as the schema and agent_id as the builder id.
def _builder(w, model, message, *, agent_id="builder-a"):
    from harness.agents.schemas import BuilderOut
    from harness.models import Role

    return {"stage": "build", "role": Role.BUILDER, "spec": fast_spec(model), "message": message,
            "response_schema": BuilderOut, "builder_id": agent_id, "workspace": w.wt.path}


# Returns the request bodies the stand-in Z.ai coding endpoint received.
def _coding_requests(w) -> list[dict]:
    return [m["body"] for m in w.coding.world.messages]


# Asserts that no file under the world's runs folder contains the plan's key, the Kimi Platform
# key or a provider stand-in's key.
def _no_key_in_the_record(w) -> None:
    from tests.support import kimi_standin, provider_standin

    keys = [w.coding.key, kimi_standin.PLATFORM_KEY, *provider_standin.GOOD.values()]
    for f in w.runs.rglob("*"):
        if f.is_file():
            data = f.read_bytes()
            for k in keys:
                assert k.encode() not in data, (f, k[:12])


# ------------------------------------------------------------------ the plan leads

# A plan lead's three API helpers each reach only their own connection; the lead is a plan call
# with no dollars, the helpers are API rows charged to the ledger, and the three helpers'
# families are the candidate's authors.
def test_a_lead_on_the_glm_coding_plan_has_helpers_on_kimi_platform_openai_and_anthropic(world):
    from harness.decide import postrun

    agents = {
        "builder-a": {"profile": "lead-builder", "parent": None, "chain": _chain(GLM_PLAN)},
        "builder-a.kimi": {"profile": "builder-helper", "parent": "builder-a",
                           "chain": _chain(KIMI)},
        "builder-a.oai": {"profile": "builder-helper", "parent": "builder-a",
                          "chain": _chain(OPENAI)},
        "builder-a.claude": {"profile": "builder-helper", "parent": "builder-a",
                             "chain": _chain(ANTHROPIC)},
    }
    p = world.plan
    p.agent("Change three files",
            call("delegate", operation="assign", task="Write a.txt", scope=["a.txt"],
                 agent="builder-a.kimi", wait=False),
            call("delegate", operation="assign", task="Write b.txt", scope=["b.txt"],
                 agent="builder-a.oai", wait=False),
            call("delegate", operation="assign", task="Write c.txt", scope=["c.txt"],
                 agent="builder-a.claude", wait=False),
            call("delegate", operation="results"),
            call("delegate", operation="integrate", id="d1"),
            call("delegate", operation="integrate", id="d2"),
            call("delegate", operation="integrate", id="d3"),
            BUILT)
    for n, name in ((1, "a"), (2, "b"), (3, "c")):
        p.agent(f"ASSIGNMENT d{n}", call("terminal", command=f"echo {name} > {name}.txt"),
                finish(report=f"wrote {name}.txt", changed_files=[f"{name}.txt"]))
    out, _ = world.run(
        agents=agents, limits=dlg.Limits(enabled=True, max_depth=1, max_children=4),
        **_builder(world, "glm-coding/glm-5.3", "Change three files."))
    assert out is not None and out.implemented
    for name in "abc":
        assert (world.wt.path / f"{name}.txt").read_text().strip() == name
    # The plan's endpoint saw the lead only, as Claude Code, with the plan's key.
    coding = _coding_requests(world)
    assert coding and all(first_user(b).startswith("Change three files") for b in coding)
    assert world.coding.world.hosts() == {"api.z.ai"}
    assert all(m["auth"] == "bearer" for m in world.coding.world.messages)
    for b in coding:
        assert_haskap_tools(b, may_delegate=True)
    # Each API saw its helper only, with its own model and key.
    c = world.conns
    assert {first_user(x["body"])[:13] for x in c.posts("kimi")} == {"ASSIGNMENT d1"}
    assert {first_user(x["body"])[:13] for x in c.posts("openai")} == {"ASSIGNMENT d2"}
    assert {first_user(x["body"])[:13] for x in c.posts("anthropic")} == {"ASSIGNMENT d3"}
    for route in ("kimi", "openai", "anthropic"):
        for x in c.posts(route):
            assert_haskap_tools(x["body"], may_delegate=False)
    # Billing: the lead is a plan call and holds no dollars; the helpers are API
    # calls on their own routes, charged from the run's allowance.
    run_dir = world.run_dir
    [lead_call] = events(run_dir, "plan_call")
    assert (lead_call["role"], lead_call["provider"]) == ("builder", "glm-coding")
    assert lead_call["runtime"]["subagents_spawned"] == 0
    rows = proxy_rows(run_dir)
    assert {(r["role"], r["provider"]) for r in rows} == {
        ("helper", "kimi"), ("helper", "openai"), ("helper", "anthropic")}
    assert {r["billing"] for r in rows} == {"api"}
    assert world.ledger.usd == pytest.approx(sum(r["calculated_usd"] or 0 for r in rows),
                                             rel=1e-6)
    adm = {e["node_id"]: e for e in events(run_dir, "delegation_admitted")}
    assert {(a["agent"], a["route"], a["billing"]) for a in adm.values()} == {
        ("builder-a.kimi", "kimi", "api"), ("builder-a.oai", "openai", "api"),
        ("builder-a.claude", "anthropic", "api")}
    assert {h["family"] for h in world.tree.integrated_by("builder-a", round=1)} == {
        "moonshot", "openai", "anthropic"}
    assert postrun.check_delegation(world.audit.entries(), world.spans()) == []
    _no_key_in_the_record(world)


# A Kimi Platform lead's plan helper runs in a Claude Code session of its own on the plan's key
# (a subscription node, no sub-agents), the OpenAI helper runs on the API, and both helpers'
# families are the candidate's authors.
def test_a_lead_on_kimi_platform_has_a_helper_on_the_coding_plan_and_one_on_openai(world):
    from harness.decide import postrun
    from harness.models import BuildResult  # noqa: F401

    agents = {
        "builder-a": {"profile": "lead-builder", "parent": None, "chain": _chain(KIMI)},
        "builder-a.plan": {"profile": "builder-helper", "parent": "builder-a",
                           "chain": _chain(GLM_PLAN)},
        "builder-a.oai": {"profile": "builder-helper", "parent": "builder-a",
                          "chain": _chain(OPENAI)},
    }
    p = world.plan
    p.agent("Change two files",
            call("delegate", operation="assign", task="Write a.txt", scope=["a.txt"],
                 agent="builder-a.plan", wait=False),
            call("delegate", operation="assign", task="Write b.txt", scope=["b.txt"],
                 agent="builder-a.oai", wait=False),
            call("delegate", operation="results"),
            call("delegate", operation="integrate", id="d1"),
            call("delegate", operation="integrate", id="d2"),
            BUILT)
    p.agent("ASSIGNMENT d1", call("terminal", command="echo a > a.txt"),
            finish(report="wrote a.txt", changed_files=["a.txt"]))
    p.agent("ASSIGNMENT d2", call("terminal", command="echo b > b.txt"),
            finish(report="wrote b.txt", changed_files=["b.txt"]))
    out, _ = world.run(
        agents=agents, limits=dlg.Limits(enabled=True, max_depth=1, max_children=3),
        **_builder(world, "kimi/kimi-k3", "Change two files."))
    assert out is not None and out.implemented
    assert {(world.wt.path / f).read_text().strip() for f in ("a.txt", "b.txt")} == {"a", "b"}
    # The plan's Claude Code ran the helper, in a session of its own on the plan's key;
    # the lead never touched the plan's endpoint.
    coding = _coding_requests(world)
    assert coding and all(first_user(b).startswith("ASSIGNMENT d1") for b in coding)
    for b in coding:
        assert_haskap_tools(b, may_delegate=False)
    assert world.coding.world.hosts() == {"api.z.ai"} and world.coding.world.foreign == []
    c = world.conns
    assert {first_user(x["body"])[:14] for x in c.posts("kimi")} == {"Change two fil"}
    assert {first_user(x["body"])[:13] for x in c.posts("openai")} == {"ASSIGNMENT d2"}
    assert c.posts("anthropic") == []
    run_dir = world.run_dir
    [helper_call] = events(run_dir, "plan_call")
    assert (helper_call["role"], helper_call["provider"]) == ("helper", "glm-coding")
    assert helper_call["runtime"]["subagents_spawned"] == 0, "Claude Code's own sub-agents stay off"
    assert helper_call["runtime"]["runtime"] == "glm-coding"
    node = world.tree.nodes["d1"]
    assert (node.billing, node.account, node.route, node.agent) == (
        "subscription", "glm-coding", "glm-coding", "builder-a.plan")
    rows = proxy_rows(run_dir)
    assert {(r["role"], r["provider"]) for r in rows} == {("builder", "kimi"),
                                                          ("helper", "openai")}
    assert world.ledger.usd == pytest.approx(sum(r["calculated_usd"] or 0 for r in rows),
                                             rel=1e-6)
    # Both helpers' families, the plan's GLM and OpenAI, are the candidate's authors.
    fam = {h["family"] for h in world.tree.integrated_by("builder-a", round=1)}
    assert fam == {"zai", "openai"}
    assert postrun.check_delegation(world.audit.entries(), world.spans()) == []
    _no_key_in_the_record(world)


# ------------------------------------------------------------------ a limit inside a child

# A plan limit in the second helper raises PlanPaused with d1's work integrated and checkpointed;
# a restart replaying the first run skips Kimi Platform for d1 and runs d2 again on the plan.
def test_a_limit_inside_a_child_stops_the_run_with_its_work_kept_and_a_restart_replays_it(
        world, tmp_path, config, monkeypatch):
    from harness.agents.schemas import BuilderOut  # noqa: F401
    from harness.delegation import durable
    from harness.subscription import plan_role

    agents = {
        "builder-a": {"profile": "lead-builder", "parent": None, "chain": _chain(OPENAI)},
        "builder-a.kimi": {"profile": "builder-helper", "parent": "builder-a",
                           "chain": _chain(KIMI)},
        "builder-a.plan": {"profile": "builder-helper", "parent": "builder-a",
                           "chain": _chain(GLM_PLAN)},
    }
    lead = (call("delegate", operation="assign", task="Write a.txt", scope=["a.txt"],
                 agent="builder-a.kimi", wait=True),
            call("delegate", operation="integrate", id="d1"),
            call("delegate", operation="assign", task="Write b.txt", scope=["b.txt"],
                 agent="builder-a.plan", wait=True),
            call("delegate", operation="integrate", id="d2"),
            BUILT)
    p = world.plan
    p.agent("Change two files", *lead)
    p.agent("ASSIGNMENT d1", call("terminal", command="echo a > a.txt"),
            finish(report="wrote a.txt", changed_files=["a.txt"]))
    # The plan's usage limit, in the second helper: the endpoint says so.
    p.agent("ASSIGNMENT d2", Always(limit("1308", reset_at=4_102_444_800)))
    with pytest.raises(plan_role.PlanPaused) as stop:
        world.run(agents=agents, limits=dlg.Limits(enabled=True, max_depth=1, max_children=3),
                  **_builder(world, "openai/gpt-5.6-terra", "Change two files."))
    assert stop.value.provider == "glm-coding"
    # It went through the normal lifecycle: the run stopped dispatching, the
    # tree and its checkpoint say what finished and what can resume.
    tree = world.tree
    assert tree.halted["kind"] == "plan_limit" and tree.halted["node"] == "d2"
    assert {i: n.status for i, n in tree.nodes.items()} == {"d1": "done", "d2": "interrupted"}
    cp = world.checkpoint
    assert [f["id"] for f in cp["finished"]] == ["d1"] and cp["resumable"] == ["d2"]
    assert cp["finished"][0]["integrated"] and cp["finished"][0]["route"] == "kimi"
    assert cp["remaining"][0]["agent"] == "builder-a.plan"
    assert (world.wt.path / "a.txt").read_text().strip() == "a", "the integrated work is kept"
    assert events(world.run_dir, "delegation_halted")[0]["kind"] == "plan_limit"
    assert durable.checkpoint(world.run_dir) == cp
    origin = world.run_dir
    assert len(world.conns.posts("kimi")) == 2, "d1 ran once"

    # Restart: a new run takes the first's tree. d1 is replayed from its record
    # (no request to Kimi Platform for it); d2 runs again, on the plan, now answered.
    # Clearing the recorded limit stands for its reset (the time it names has not really passed):
    # nothing is sent to find out, so the record is what the restart reads.
    from harness.providers import accounts
    from harness.subscription import glm_coding

    assert accounts.limit_state((glm_coding.account() or {}).get("limit"))["limited"], \
        "the run recorded the plan's limit"
    glm_coding.update_account(limit=None)
    w2 = Hierarchy(tmp_path / "second", config, run_id="run-h2")
    # The resumed builder starts from the checkpoint its origin saved, which
    # holds what it had integrated (d1's file).
    (w2.wt.path / "a.txt").write_text((world.wt.path / "a.txt").read_text())
    plan2 = Plan()
    conns2 = Connections(monkeypatch, plan2, home=tmp_path)
    world.coding.world.reply = plan2.coding
    try:
        plan2.agent("Change two files", *lead)
        plan2.agent("ASSIGNMENT d2", call("terminal", command="echo b > b.txt"),
                    finish(report="wrote b.txt", changed_files=["b.txt"]))
        out, _ = w2.run(
            agents=agents, limits=dlg.Limits(enabled=True, max_depth=1, max_children=3),
            replay_from=origin,
            **_builder(w2, "openai/gpt-5.6-terra", "Change two files."))
        assert out is not None and out.implemented
        assert plan2.errors == [], plan2.errors
        assert conns2.posts("kimi") == [], "the finished helper was not called again"
        assert plan2.routes_of("ASSIGNMENT d2") == {"glm-coding"}
        assert {i: n.status for i, n in w2.tree.nodes.items()} == {
            "d1": "replayed", "d2": "done"}
        assert w2.tree.nodes["d1"].integrated, "taken already, and not applied twice"
        assert (w2.wt.path / "a.txt").read_text().strip() == "a"
        assert (w2.wt.path / "b.txt").read_text().strip() == "b"
        fin = {e["node_id"]: e for e in events(w2.run_dir, "delegation_finished")}
        assert fin["d1"]["outcome"] == "replayed" and fin["d1"]["resumed_from"] == "run-h"
        assert fin["d2"]["outcome"] == "done"
        assert {n["id"] for n in w2.checkpoint["finished"]} == {"d1", "d2"}
        assert json.loads((w2.run_dir / "delegations" / "tree.json").read_text()
                          )["resumed_from"] == "run-h"
    finally:
        conns2.close()


# OpenAI lead, a child lead on Anthropic, and two leaves (Kimi Platform, the plan): the plan
# leaf's limit stops every level with what it reached; a restart replays the Kimi Platform leaf
# from its record (no call), runs the middle again from its saved work, and the plan leaf again.
def test_a_limit_two_levels_down_stops_the_whole_tree_and_a_restart_replays_what_finished(
        world, tmp_path, config, monkeypatch):
    from harness.agents.schemas import BuilderOut  # noqa: F401
    from harness.decide import postrun
    from harness.subscription import plan_role

    agents = {
        "builder-a": {"profile": "lead-builder", "parent": None, "chain": _chain(OPENAI)},
        "builder-a.lead": {"profile": "lead-builder", "parent": "builder-a",
                           "chain": _chain(ANTHROPIC)},
        "builder-a.lead.kimi": {"profile": "builder-helper", "parent": "builder-a.lead",
                                "chain": _chain(KIMI)},
        "builder-a.lead.plan": {"profile": "builder-helper", "parent": "builder-a.lead",
                                "chain": _chain(GLM_PLAN)},
    }
    lead = (call("delegate", operation="assign", task="Build the middle part",
                 scope=["a.txt", "b.txt"], agent="builder-a.lead", wait=True),
            call("delegate", operation="integrate", id="d1"),
            BUILT)
    middle = (call("delegate", operation="assign", task="Write a.txt", scope=["a.txt"],
                   agent="builder-a.lead.kimi", wait=True),
              call("delegate", operation="integrate", id="d2"),
              call("delegate", operation="assign", task="Write b.txt", scope=["b.txt"],
                   agent="builder-a.lead.plan", wait=True),
              call("delegate", operation="integrate", id="d3"),
              finish(report="a.txt and b.txt", changed_files=["a.txt", "b.txt"]))
    p = world.plan
    p.agent("Change the middle", *lead)
    p.agent("ASSIGNMENT d1", *middle)
    p.agent("ASSIGNMENT d2", call("terminal", command="echo a > a.txt"),
            finish(report="wrote a.txt", changed_files=["a.txt"]))
    p.agent("ASSIGNMENT d3", Always(limit("1308", reset_at=4_102_444_800)))
    limits = dlg.Limits(enabled=True, max_depth=2, max_children=6)
    with pytest.raises(plan_role.PlanPaused):
        world.run(agents=agents, limits=limits,
                  **_builder(world, "openai/gpt-5.6-terra", "Change the middle."))
    tree = world.tree
    assert {i: (n.status, n.depth, n.agent) for i, n in tree.nodes.items()} == {
        "d1": ("interrupted", 1, "builder-a.lead"),
        "d2": ("done", 2, "builder-a.lead.kimi"),
        "d3": ("interrupted", 2, "builder-a.lead.plan")}
    assert tree.halted["kind"] == "plan_limit" and tree.halted["node"] == "d3"
    cp = world.checkpoint
    assert [f["id"] for f in cp["finished"]] == ["d2"] and cp["finished"][0]["integrated"]
    assert cp["resumable"] == ["d1", "d3"]
    kept = {r["id"]: r["partial"]["changed_files"] for r in cp["remaining"] if r["partial"]}
    assert kept["d1"] == ["a.txt"], "the middle kept what it had taken from d2"
    assert kept["d3"] == [], "the leaf that hit the limit had changed nothing"
    origin = world.run_dir

    from harness.providers import accounts
    from harness.subscription import glm_coding

    assert accounts.limit_state((glm_coding.account() or {}).get("limit"))["limited"], \
        "the run recorded the plan's limit"
    glm_coding.update_account(limit=None)       # stands for the limit's reset
    w2 = Hierarchy(tmp_path / "second", config, run_id="run-h2")
    plan2 = Plan()
    conns2 = Connections(monkeypatch, plan2, home=tmp_path)
    world.coding.world.reply = plan2.coding
    try:
        plan2.agent("Change the middle", *lead)
        plan2.agent("ASSIGNMENT d1", *middle)
        plan2.agent("ASSIGNMENT d3", call("terminal", command="echo b > b.txt"),
                    finish(report="wrote b.txt", changed_files=["b.txt"]))
        out, _ = w2.run(agents=agents, limits=limits, replay_from=origin,
                        **_builder(w2, "openai/gpt-5.6-terra", "Change the middle."))
        assert out is not None and out.implemented
        assert plan2.errors == [], plan2.errors
        assert conns2.posts("kimi") == [], "the finished leaf was not called again"
        assert plan2.routes_of("ASSIGNMENT d1") == {"anthropic"}
        assert plan2.routes_of("ASSIGNMENT d3") == {"glm-coding"}
        assert {i: n.status for i, n in w2.tree.nodes.items()} == {
            "d1": "done", "d2": "replayed", "d3": "done"}
        assert {(w2.wt.path / f).read_text().strip() for f in ("a.txt", "b.txt")} == {"a", "b"}
        # The candidate holds every level's work: the middle's, and its leaves'.
        assert {(h["node"], h["family"], h["depth"])
                for h in w2.tree.integrated_by("builder-a", round=1)} == {
            ("d1", "anthropic", 1), ("d2", "moonshot", 2), ("d3", "zai", 2)}
        assert postrun.check_delegation(w2.audit.entries(), w2.spans()) == []
    finally:
        conns2.close()
