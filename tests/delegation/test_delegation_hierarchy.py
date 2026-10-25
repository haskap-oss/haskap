# tests/delegation/test_delegation_hierarchy.py
# Purpose: Checks delegation through the production path with every agent on its own
#   connection, each helper's requests reaching only its own provider with its own key
#   and model.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/providers/test_disconnect_in_run.py and test_connection_switch_helpers.py
#   import its _lead, _lead_builder_agents and needs_shell.
#
# run_traced_role builds each agent, the SDK runs its conversation, the egress
# proxy forwards each request by its own grant, and the run's ledger admits and
# charges each call. Only the providers are stand-ins (OpenAI, Anthropic and the
# Kimi Platform; tests/support/delegation_world.py), each answering the agents of
# its own connection from a script; the GLM API is no longer supported, so no
# agent is on it. Covered: a Lead Builder whose helpers run on other providers,
# charged at their routes' prices, with every helper's family in the candidate's
# ancestry; a Lead Researcher's read-only helpers; a Lead Reviewer's blind
# helpers, which never add a verdict; three levels of leadership on three
# providers; a helper whose primary connection is gone or runs out mid-work,
# with the families that actually ran it as authors; a review helper that starts
# on a family that did not write the candidate. Every request on every connection
# offers Haskap's tools only.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness import delegation as dlg
from harness.runtime import confine, sandbox
from tests.delegation.test_delegation_agents import (
    ANTHROPIC,
    OPENAI,
    _chain,
)
from tests.support.delegation_world import (
    BUILT,
    Always,
    Connections,
    Hierarchy,
    Plan,
    approaches,
    assert_haskap_tools,
    call,
    events,
    finish,
    first_user,
    proxy_rows,
    tree_digest,
    verdict,
)

ROOT = Path(__file__).resolve().parents[2]
KIMI = ("kimi", "kimi/kimi-k3")
needs_shell = pytest.mark.skipif(not sandbox.available()[0] or confine.abi() < 6,
                                 reason="the confined shell needs bubblewrap and Landlock ABI 6")


# Function-scoped fixture: the scripted plan, the stand-in connections and the Hierarchy
# world.
# Errors: AssertionError at teardown when the plan recorded errors or a wrong key
#   reached the Kimi Platform.
@pytest.fixture
def world(tmp_path, config, monkeypatch):
    plan = Plan()
    conns = Connections(monkeypatch, plan, home=tmp_path)
    w = Hierarchy(tmp_path, config)
    w.plan, w.conns = plan, conns
    yield w
    conns.close()
    assert plan.errors == [], plan.errors
    assert conns.wrong_keys("kimi") == [], "only the Kimi Platform key reached the Kimi Platform"


# Returns: The run_traced_role arguments for a lead on model with a fast spec.
def _lead(w, role, schema, message, model, *, stage, **kw):
    from tests.support.delegation_world import fast_spec

    return dict(stage=stage, role=role, spec=fast_spec(model), message=message,
                response_schema=schema, **kw)


# ------------------------------------------------------------------ a Lead Builder

# A Lead Builder on OpenAI with helpers on the Kimi Platform and Anthropic: each
# provider sees only its own agents and model, only Haskap's tools are offered, the
# helpers spend from the lead's call at their routes' prices, and their families are the
# candidate's ancestry.
@needs_shell
def test_a_lead_builders_helpers_run_each_on_its_own_provider_with_its_own_key(world):
    from harness.agents.schemas import BuilderOut
    from harness.decide import postrun
    from harness.models import Role

    agents = {
        "builder-a": {"profile": "lead-builder", "parent": None, "chain": _chain(OPENAI)},
        "builder-a.kimi": {"profile": "builder-helper", "parent": "builder-a",
                          "chain": _chain(KIMI)},
        "builder-a.claude": {"profile": "builder-helper", "parent": "builder-a",
                             "chain": _chain(ANTHROPIC)},
    }
    p = world.plan
    p.agent("Change two files",
            call("delegate", operation="assign", task="Write a.txt", scope=["a.txt"],
                 agent="builder-a.kimi", wait=False),
            call("delegate", operation="assign", task="Write b.txt", scope=["b.txt"],
                 agent="builder-a.claude", wait=False),
            call("delegate", operation="results"),
            call("delegate", operation="integrate", id="d1"),
            call("delegate", operation="integrate", id="d2"),
            BUILT)
    p.agent("ASSIGNMENT d1", call("terminal", command="echo one > a.txt"),
            finish(report="wrote a.txt", changed_files=["a.txt"]))
    p.agent("ASSIGNMENT d2", call("terminal", command="echo two > b.txt"),
            finish(report="wrote b.txt", changed_files=["b.txt"]))
    out, _ = world.run(
        agents=agents, limits=dlg.Limits(enabled=True, max_depth=1, max_children=4),
        **_lead(world, Role.BUILDER, BuilderOut, "Change two files.", "openai/gpt-5.6-terra",
                stage="build", builder_id="builder-a", workspace=world.wt.path))
    assert out is not None and out.implemented
    assert (world.wt.path / "a.txt").read_text().strip() == "one"
    assert (world.wt.path / "b.txt").read_text().strip() == "two"

    # Each provider saw only the agents configured for it, with its own model.
    c = world.conns
    assert {w.split("\n")[0][:14] for w in c.who("openai")} == {"Change two fil"}
    assert {w.split("\n")[0][:13] for w in c.who("kimi")} == {"ASSIGNMENT d1"}
    assert {w.split("\n")[0][:13] for w in c.who("anthropic")} == {"ASSIGNMENT d2"}
    assert {p["body"]["model"] for p in c.posts("kimi")} == {"kimi-k3"}
    assert {p["body"]["model"] for p in c.posts("anthropic")} == {"claude-sonnet-5"}
    assert {p["body"]["model"] for p in c.posts("openai")} == {"gpt-5.6-terra"}
    assert world.plan.routes_of("ASSIGNMENT d1") == {"kimi"}
    assert world.plan.routes_of("ASSIGNMENT d2") == {"anthropic"}
    # Never a vendor's own sub-agent: Haskap's tools only, `delegate` for the lead.
    for route in ("openai", "kimi", "anthropic"):
        for post in c.posts(route):
            assert_haskap_tools(post["body"], may_delegate=first_user(post["body"]).startswith(
                "Change two"))
    # Admitted, billed and charged as declared.
    run_dir = world.run_dir
    adm = {e["node_id"]: e for e in events(run_dir, "delegation_admitted")}
    assert (adm["d1"]["agent"], adm["d1"]["model"], adm["d1"]["route"], adm["d1"]["billing"]) == (
        "builder-a.kimi", "kimi/kimi-k3", "kimi", "api")
    assert (adm["d2"]["agent"], adm["d2"]["route"]) == ("builder-a.claude", "anthropic")
    rows = proxy_rows(run_dir)
    assert {(r["role"], r["provider"]) for r in rows} == {
        ("builder", "openai"), ("helper", "kimi"), ("helper", "anthropic")}
    assert {r["billing"] for r in rows} == {"api"}
    assert world.ledger.usd == pytest.approx(sum(r["calculated_usd"] or 0 for r in rows),
                                             rel=1e-6)
    by_route = {r["provider"]: 0.0 for r in rows}
    for r in rows:
        by_route[r["provider"]] += r["calculated_usd"] or 0
    assert all(v > 0 for v in by_route.values()), "each route is charged at its own prices"
    carved = [e for e in events(run_dir, "call_dispatched") if e["role"] == "helper"]
    assert len(carved) == 2 and all("carved from" in e["basis"] for e in carved), (
        "an API helper of an API lead spends from the call that asked for it")
    # Both helpers' families are in the candidate's ancestry; no reviewer may share them.
    assert {(h["node"], h["family"]) for h in world.tree.integrated_by("builder-a", round=1)} == {
        ("d1", "moonshot"), ("d2", "anthropic")}
    integ = {e["node_id"]: e for e in events(run_dir, "delegation_integrated")}
    assert integ["d1"]["families"] == ["moonshot"] and integ["d2"]["families"] == ["anthropic"]
    assert postrun.check_delegation(world.audit.entries(), world.spans()) == []
    assert postrun.check_review_independence(world.audit.entries()) == []
    # Replayed from disk: the tree records each helper's declared agent and route.
    from harness.delegation import durable

    nodes = {n["id"]: n for n in durable.read(run_dir)["nodes"]}
    assert nodes["d1"]["agent"] == "builder-a.kimi" and nodes["d2"]["families"] == ["anthropic"]
    assert json.loads((run_dir / "delegations" / "d1.json").read_text())["route"] == "kimi"


# ------------------------------------------------------------------ a Lead Researcher

# A Lead Researcher on the Kimi Platform splits its question between helpers on OpenAI
# and Anthropic, which only read; the lead alone gets its variant's instructions and
# nothing is integrated.
def test_a_lead_researchers_helpers_read_on_their_own_providers_and_change_nothing(world):
    from harness import catalog
    from harness.agents.schemas import CompareOut
    from harness.decide import postrun
    from harness.models import Role
    from harness.workflow import v4

    agents = {
        "research": {"profile": "lead-researcher", "parent": None, "chain": _chain(KIMI)},
        "research.oai": {"profile": "research-helper", "parent": "research",
                         "chain": _chain(OPENAI)},
        "research.claude": {"profile": "research-helper", "parent": "research",
                            "chain": _chain(ANTHROPIC)},
    }
    p = world.plan
    p.agent("Produce three approaches",
            call("delegate", operation="assign", task="What does app.py print?",
                 expected_output="The line and what it prints.", wait=False),
            call("delegate", operation="assign", task="Is there a test for it?",
                 agent="research.claude", wait=False),
            call("delegate", operation="results"),
            approaches())
    p.agent("ASSIGNMENT d1", call("file_editor", command="view", path=str(world.repo / "app.py")),
            finish(report="app.py prints hi", findings=["app.py:1 print('hi')"]))
    p.agent("ASSIGNMENT d2", finish(report="there is none", findings=["no tests directory"]))
    config = world.config.model_copy(update={
        "variant_instructions": v4.variant_instructions(
            {"variants": {"research": "lead-researcher"}})})
    world.config = config
    from tests.support.delegation_world import fast_spec

    out, _ = world.run(
        agents=agents, limits=dlg.Limits(enabled=True, max_depth=1, max_children=3),
        stage="compare", role=Role.RND_COMPARE, spec=fast_spec("kimi/kimi-k3"),
        message="Produce three approaches.", response_schema=CompareOut)
    assert len(out.approaches) == 3
    c = world.conns
    assert [first_user(x["body"]).split("\n")[0][:13] for x in c.posts("openai")] == [
        "ASSIGNMENT d1", "ASSIGNMENT d1"]
    assert {first_user(x["body"]).split("\n")[0][:13] for x in c.posts("anthropic")} == {
        "ASSIGNMENT d2"}
    assert {first_user(x["body"]).split("\n")[0][:15] for x in c.posts("kimi")} == {
        "Produce three a"}
    # The lead is told how to lead; its helpers are not.
    lead_system = json.dumps(c.posts("kimi")[0]["body"])
    assert "LEAD RESEARCHER" in catalog.catalog().variants["lead-researcher"].instructions
    assert "LEAD RESEARCHER" in lead_system and "You may split this research" in lead_system
    for route in ("openai", "anthropic"):
        for x in c.posts(route):
            assert "LEAD RESEARCHER" not in json.dumps(x["body"])
            names = {n.removeprefix("mcp__haskap__") for n in
                     {t.get("name") or (t.get("function") or {}).get("name")
                      for t in x["body"].get("tools") or []}}
            assert names <= {"file_editor", "inspect_archive", "finish", "think"}, (
                "reads only: no shell, no editing")
            assert "delegate" not in names
    adm = {e["node_id"]: e for e in events(world.run_dir, "delegation_admitted")}
    assert {(a["permissions"], a["route"], a["agent"]) for a in adm.values()} == {
        ("reader", "openai", "research.oai"), ("reader", "anthropic", "research.claude")}
    assert not events(world.run_dir, "delegation_integrated"), "research integrates nothing"
    assert postrun.check_delegation(world.audit.entries(), world.spans()) == []


# ------------------------------------------------------------------ a Lead Reviewer

# A Lead Reviewer's helpers on other providers work on private snapshot copies, are told
# only the candidate's opaque label, leave the snapshot untouched, and add no verdict.
@needs_shell
def test_a_lead_reviewers_helpers_run_on_other_providers_blind_and_never_add_a_verdict(world):
    from harness.agents.schemas import VerdictOut
    from harness.decide import postrun
    from harness.models import Role
    from tests.support.delegation_world import fast_spec

    agents = {
        "security-reviewer": {"profile": "lead-reviewer", "parent": None,
                              "chain": _chain(ANTHROPIC)},
        "security-reviewer.kimi": {"profile": "reviewer-helper", "parent": "security-reviewer",
                                  "chain": _chain(KIMI)},
        "security-reviewer.oai": {"profile": "reviewer-helper", "parent": "security-reviewer",
                                  "chain": _chain(OPENAI)},
    }
    snap = world.snapshot()
    before = tree_digest(snap)
    p = world.plan
    p.agent("Review the change",
            call("delegate", operation="assign", task="Try an empty list",
                 context="Run total([]) and report.", wait=False),
            call("delegate", operation="assign", task="Look at the error paths",
                 agent="security-reviewer.oai", wait=False),
            call("delegate", operation="results"),
            call("terminal", command="cat src/paginate.py"),
            verdict("pass", reasoning="total() sums; both helpers reported nothing wrong, and "
                                      "I read it myself."))
    p.agent("ASSIGNMENT d1", call("terminal", command="echo 'tampered' > src/paginate.py"),
            finish(report="changed my copy to see", findings=["Suspected: no empty-list test"]))
    p.agent("ASSIGNMENT d2", finish(report="no error paths", findings=[]))
    out, _ = world.run(
        agents=agents, limits=dlg.Limits(enabled=True, max_depth=1, max_children=2),
        stage="review", role=Role.SECURITY_REVIEWER, spec=fast_spec("anthropic/claude-sonnet-5"),
        message="Review the change.", response_schema=VerdictOut, candidate_id="candidate-a",
        workspace=snap)
    assert out.verdict == "pass", "the reviewer's verdict, one"
    assert tree_digest(snap) == before, "the candidate's snapshot is untouched"
    c = world.conns
    assert {first_user(x["body"])[:13] for x in c.posts("kimi")} == {"ASSIGNMENT d1"}
    assert {first_user(x["body"])[:13] for x in c.posts("openai")} == {"ASSIGNMENT d2"}
    assert {first_user(x["body"])[:14] for x in c.posts("anthropic")} == {"Review the cha"}
    # Blind: the helper is told the candidate's opaque label, nothing of who built it.
    told = first_user(c.posts("kimi")[0]["body"])
    assert "candidate-a" in told
    assert not any(t in told.lower() for t in ("builder-", "harness/", "deepseek", "branch"))
    adm = events(world.run_dir, "delegation_admitted")
    copies = {Path(a["workspace"]) for a in adm}
    assert len(copies) == 2 and snap not in copies
    assert any((cp / "src" / "paginate.py").read_text() == "tampered\n" for cp in copies)
    assert events(world.run_dir, "verdict") == [], "a helper records no verdict"
    assert not events(world.run_dir, "delegation_integrated")
    assert {(a["permissions"], a["route"]) for a in adm} == {("reviewer", "kimi"),
                                                             ("reviewer", "openai")}
    assert postrun.check_delegation(world.audit.entries(), world.spans()) == []
    assert postrun.check_review_independence(world.audit.entries()) == []


# ------------------------------------------------------------------ nested leadership

# A Lead Builder whose child Lead Builder has its own helper runs three levels on three
# providers; the grandchild's change reaches the top through the middle, delegate is
# offered down to the depth bound, and every author's family is recorded.
@needs_shell
def test_a_lead_whose_child_leads_runs_three_levels_on_three_providers(world):
    from harness.agents.schemas import BuilderOut
    from harness.decide import postrun
    from harness.models import Role

    agents = {
        "builder-a": {"profile": "lead-builder", "parent": None, "chain": _chain(OPENAI)},
        "builder-a.lead": {"profile": "lead-builder", "parent": "builder-a",
                           "chain": _chain(ANTHROPIC)},
        "builder-a.lead.kimi": {"profile": "builder-helper", "parent": "builder-a.lead",
                               "chain": _chain(KIMI)},
    }
    p = world.plan
    p.agent("ASSIGNMENT d2", call("terminal", command="echo deep > deep.txt"),
            finish(report="wrote deep.txt", changed_files=["deep.txt"]))
    p.agent("ASSIGNMENT d1",
            call("delegate", operation="assign", task="Write deep.txt", scope=["deep.txt"],
                 wait=True),
            call("delegate", operation="integrate", id="d2"),
            call("terminal", command="echo one > a.txt"),
            finish(report="a.txt, and from d2 deep.txt", changed_files=["a.txt", "deep.txt"]))
    p.agent("Change the middle",
            call("delegate", operation="assign", task="Build the middle part, with a helper",
                 scope=["a.txt", "deep.txt"], agent="builder-a.lead", wait=True),
            call("delegate", operation="integrate", id="d1"),
            BUILT)
    out, _ = world.run(
        agents=agents, limits=dlg.Limits(enabled=True, max_depth=2, max_children=4),
        **_lead(world, Role.BUILDER, BuilderOut, "Change the middle.", "openai/gpt-5.6-terra",
                stage="build", builder_id="builder-a", workspace=world.wt.path))
    assert out is not None and out.implemented
    assert (world.wt.path / "a.txt").read_text().strip() == "one"
    assert (world.wt.path / "deep.txt").read_text().strip() == "deep", "through the middle's merge"
    c = world.conns
    assert {first_user(x["body"])[:14] for x in c.posts("openai")} == {"Change the mid"}
    assert {first_user(x["body"])[:13] for x in c.posts("anthropic")} == {"ASSIGNMENT d1"}
    assert {first_user(x["body"])[:13] for x in c.posts("kimi")} == {"ASSIGNMENT d2"}
    # `delegate` is offered down to the depth bound and no further.
    for route, may in (("openai", True), ("anthropic", True), ("kimi", False)):
        for x in c.posts(route):
            assert_haskap_tools(x["body"], may_delegate=may)
    # The middle is told how to lead, as the helper it is; the leaf is not.
    assert "LEAD BUILDER" in json.dumps(c.posts("anthropic")[0]["body"])
    assert "LEAD BUILDER" not in json.dumps(c.posts("kimi")[0]["body"])
    adm = {e["node_id"]: e for e in events(world.run_dir, "delegation_admitted")}
    assert (adm["d1"]["depth"], adm["d1"]["parent_node"], adm["d1"]["agent"]) == (
        1, "", "builder-a.lead")
    assert (adm["d2"]["depth"], adm["d2"]["parent_node"], adm["d2"]["parent"]) == (
        2, "d1", "builder-a.d1")
    assert (adm["d2"]["route"], adm["d2"]["billing_role"]) == ("kimi", "helper")
    # Any agent with a parent is billed as a helper (chain.role_of), a child
    # that leads included; its permissions are still its profile's.
    assert (adm["d1"]["billing_role"]) == "helper", "a child that leads is billed as a helper"
    assert adm["d1"]["permissions"] == "builder"
    rows = proxy_rows(world.run_dir)
    assert {(r["role"], r["provider"]) for r in rows} == {
        ("builder", "openai"), ("helper", "anthropic"), ("helper", "kimi")}
    # The ancestry holds both levels' authors.
    assert {(h["node"], h["family"], h["depth"])
            for h in world.tree.integrated_by("builder-a", round=1)} == {
        ("d1", "anthropic", 1), ("d2", "moonshot", 2)}
    assert postrun.check_delegation(world.audit.entries(), world.spans()) == []
    assert {n["id"] for n in world.checkpoint["finished"]} == {"d1", "d2"}


# ------------------------------------------------------------------ the entry that ran

# Returns: A Lead Builder on OpenAI with one builder helper per chain given.
def _lead_builder_agents(*helper_chains):
    agents = {"builder-a": {"profile": "lead-builder", "parent": None, "chain": _chain(OPENAI)}}
    for i, chain in enumerate(helper_chains):
        agents[f"builder-a.h{i}"] = {"profile": "builder-helper", "parent": "builder-a",
                                     "chain": chain}
    return agents


# A helper whose Kimi primary has no key is never sent to it, runs on its Anthropic
# backup with the transition recorded, and only Anthropic counts as its author.
@needs_shell
def test_a_helper_whose_primary_connection_is_gone_runs_on_its_backup_and_only_that_family_wrote(
        world):
    from harness.agents.schemas import BuilderOut
    from harness.models import Role
    from harness.review import families
    from harness.runtime import provider_keys

    provider_keys.delete("kimi")
    agents = _lead_builder_agents(_chain(KIMI, ANTHROPIC))
    p = world.plan
    p.agent("Change one file",
            call("delegate", operation="assign", task="Write a.txt", scope=["a.txt"], wait=True),
            call("delegate", operation="integrate", id="d1"), BUILT)
    p.agent("ASSIGNMENT d1", call("terminal", command="echo a > a.txt"),
            finish(report="wrote a.txt", changed_files=["a.txt"]))
    out, _ = world.run(
        agents=agents, limits=dlg.Limits(enabled=True, max_depth=1, max_children=2),
        **_lead(world, Role.BUILDER, BuilderOut, "Change one file.", "openai/gpt-5.6-terra",
                stage="build", builder_id="builder-a", workspace=world.wt.path))
    assert out is not None and (world.wt.path / "a.txt").read_text().strip() == "a"
    c = world.conns
    assert c.posts("kimi") == [], "the entry whose connection is gone was never asked"
    assert {first_user(x["body"])[:13] for x in c.posts("anthropic")} == {"ASSIGNMENT d1"}
    node = world.tree.nodes["d1"]
    assert [e["route"] for e in node.entries] == ["anthropic"]
    assert (node.route, node.model, node.agent) == (
        "anthropic", "anthropic/claude-sonnet-5", "builder-a.h0")
    routed = events(world.run_dir, "delegation_routed")
    assert [(e["route"], e["position"], e["in_chain"]) for e in routed] == [("anthropic", 1, True)]
    hops = events(world.run_dir, "chain_transition")
    assert [(h["agent_id"], h["from_index"], h["to_index"], h["outcome"]) for h in hops] == [
        ("builder-a.h0", 0, 1, "switched")]
    rows = world.tree.integrated_by("builder-a", round=1)
    assert {r["family"] for r in rows} == {"anthropic"}
    # A reviewer of the Kimi family is independent of this candidate; Anthropic's is not.
    wrote = {families.model_family("openai/gpt-5.6-terra"), *(r["family"] for r in rows)}
    assert families.independence_problem("kimi/kimi-k3", wrote) == ""
    assert families.independence_problem("anthropic/claude-opus-5", wrote)


# A helper whose Kimi entry ran out of balance mid-work is finished by its Anthropic
# backup, told what was done, and both families are authors, so a reviewer of either
# fails the independence check.
@needs_shell
def test_a_helper_that_moved_down_its_chain_mid_work_has_every_family_that_ran_it_as_an_author(
        world):
    from harness.agents.schemas import BuilderOut
    from harness.decide import postrun
    from harness.models import Role

    agents = _lead_builder_agents(_chain(KIMI, ANTHROPIC))
    p = world.plan
    p.agent("Change one file",
            call("delegate", operation="assign", task="Write a.txt and b.txt",
                 scope=["a.txt", "b.txt"], wait=True),
            call("delegate", operation="integrate", id="d1"), BUILT)
    # On the Kimi Platform: some of the work, then its balance is used up, for every
    # request (the client library retries a 429).
    p.agent("ASSIGNMENT d1", call("terminal", command="echo a > a.txt"),
            Always({"status": 429, "error": {
                "type": "exceeded_current_quota_error",
                "message": "Your account is suspended due to insufficient balance"}}), on="kimi")
    p.agent("ASSIGNMENT d1", call("terminal", command="echo b > b.txt"),
            finish(report="wrote both", changed_files=["a.txt", "b.txt"]), on="anthropic")
    out, _ = world.run(
        agents=agents, limits=dlg.Limits(enabled=True, max_depth=1, max_children=2),
        **_lead(world, Role.BUILDER, BuilderOut, "Change one file.", "openai/gpt-5.6-terra",
                stage="build", builder_id="builder-a", workspace=world.wt.path))
    assert out is not None
    assert {(world.wt.path / f).read_text().strip() for f in ("a.txt", "b.txt")} == {"a", "b"}
    node = world.tree.nodes["d1"]
    assert [e["route"] for e in node.entries] == ["kimi", "anthropic"]
    assert "earlier attempt" in first_user(world.conns.posts("anthropic")[0]["body"]), (
        "the backup is told what the first entry did")
    routed = events(world.run_dir, "delegation_routed")
    assert [(e["route"], e["position"]) for e in routed] == [("kimi", 0), ("anthropic", 1)]
    rows = world.tree.integrated_by("builder-a", round=1)
    assert {r["family"] for r in rows} == {"moonshot", "anthropic"}
    integ = events(world.run_dir, "delegation_integrated")[0]
    assert integ["families"] == ["moonshot", "anthropic"] and integ["route"] == "anthropic"
    fin = events(world.run_dir, "delegation_finished")[0]
    assert fin["families"] == ["moonshot", "anthropic"]
    assert postrun.check_delegation(world.audit.entries(), world.spans()) == []
    # A reviewer verdict from either family fails the run's independence check,
    # and so does the candidate's own builder's.
    audit = world.audit.entries() + [
        {"event": "build", "ticket_id": "T-1", "round": 1, "candidate_id": "candidate-a",
         "builder_id": "builder-a", "model": "openai/gpt-5.6-terra", "family": "openai",
         "helpers": [{"node": r["node"], "model": r["model"], "family": r["family"]}
                     for r in rows]}]
    for model in ("kimi/kimi-k2.6", "anthropic/claude-opus-5", "openai/gpt-5.6-sol"):
        v = {"event": "verdict", "ticket_id": "T-1", "round": 1, "candidate_id": "candidate-a",
             "role": "security_reviewer", "model": model, "family": "x"}
        assert postrun.check_review_independence([*audit, v]), model
    ok = {"event": "verdict", "ticket_id": "T-1", "round": 1, "candidate_id": "candidate-a",
          "role": "security_reviewer", "model": "glm-coding/glm-5.3", "family": "zai"}
    assert postrun.check_review_independence([*audit, ok]) == []


# With the candidate written by the Kimi family, a review helper with Kimi then OpenAI
# starts on OpenAI and a Kimi-only helper is refused.
@needs_shell
def test_a_review_helper_starts_on_a_family_that_did_not_write_the_candidate(world):
    from harness.agents import chain
    from harness.agents.schemas import VerdictOut
    from harness.models import Role
    from tests.support.delegation_world import fast_spec

    agents = {
        "security-reviewer": {"profile": "lead-reviewer", "parent": None,
                              "chain": _chain(ANTHROPIC)},
        "security-reviewer.mixed": {"profile": "reviewer-helper", "parent": "security-reviewer",
                                    "chain": _chain(KIMI, OPENAI)},
        "security-reviewer.kimi": {"profile": "reviewer-helper", "parent": "security-reviewer",
                                  "chain": _chain(KIMI)},
    }
    snap = world.snapshot()
    p = world.plan
    p.agent("Review the change",
            call("delegate", operation="assign", task="Look at the error paths", wait=True,
                 agent="security-reviewer.mixed"),
            call("delegate", operation="assign", task="Run the tests", wait=True,
                 agent="security-reviewer.kimi"),
            verdict("pass"))
    p.agent("ASSIGNMENT d1", finish(report="no error paths", findings=[]))
    token = chain.CANDIDATE_FAMILIES.set(frozenset({"moonshot"}))
    try:
        out, _ = world.run(
            agents=agents, limits=dlg.Limits(enabled=True, max_depth=1, max_children=3),
            stage="review", role=Role.SECURITY_REVIEWER,
            spec=fast_spec("anthropic/claude-sonnet-5"), message="Review the change.",
            response_schema=VerdictOut, candidate_id="candidate-a", workspace=snap)
    finally:
        chain.CANDIDATE_FAMILIES.reset(token)
    assert out.verdict == "pass"
    c = world.conns
    assert c.posts("kimi") == [], "a family that wrote the candidate is never asked to review it"
    assert {first_user(x["body"])[:13] for x in c.posts("openai")} == {"ASSIGNMENT d1"}
    nodes = world.tree.nodes
    assert (nodes["d1"].status, nodes["d1"].route, nodes["d1"].start) == ("done", "openai", 1)
    assert nodes["d2"].status == "refused" and "may review this candidate" in nodes["d2"].error
    [refused] = events(world.run_dir, "delegation_refused")
    assert refused["reason"].startswith("no model of this helper's chain may review this candidate")
