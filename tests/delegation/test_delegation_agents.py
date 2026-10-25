# tests/delegation/test_delegation_agents.py
# Purpose: Checks that each helper runs on its own declared model and connection: the
#   declaration, the refusals, and the delegation tree at every depth.
# Used by: pytest (scripts/run_tests.py collects it); its helpers (declared, _parent,
#   _tree, _ask, _sub_parent, _events, GLM) are imported by
#   tests/support/trouble_world.py, tests/planning/test_delegation_hierarchy_plan.py,
#   test_delegation_runner.py, test_delegation_hierarchy.py,
#   test_nested_lead_reviewer.py, test_nested_reviewer_role.py and two modules under
#   tests/providers.
#
# A run's definition declares, under each lead, the helper templates it may ask
# for (parameters.agents, harness.delegation.agents). The tests run the
# delegation tree on its own types (a stand-in runner, real threads and event
# loops, as the delegate tool calls it) and check what the harness decides: a
# helper is an instance of a declared template, on that template's route, model,
# billing and account, never its parent's, with agent picking the template and
# the first of the right kind as default; a lead with no helper declared, a
# helper not declared under it, and a declaration the run does not allow are
# refused and recorded; a child that is itself a lead asks for its own helpers
# up to the depth limit, and ids, durable records, caps, stops and resumes work
# at every depth; the families whose models ran any of a candidate's work are
# tracked at any depth. The production path (run_traced_role, the egress proxy,
# real runtimes) is tested in tests/delegation/test_delegation_hierarchy.py.

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path

from harness import delegation as dlg
from harness.delegation import agents, durable
from harness.record.audit import AuditLog

ROOT = Path(__file__).resolve().parents[2]


# Minimal model spec carrying only a model reference.
class _Spec:
    # Keeps model.
    def __init__(self, model: str = "glm-coding/glm-5.3") -> None:
        self.model = model


# Returns: A chain of {"route", "model"} entries from (route, model) pairs.
def _chain(*entries):
    return [{"route": r, "model": m} for r, m in entries]


GLM = ("glm", "glm/glm-5.3")
GLM_PLAN = ("glm-coding", "glm-coding/glm-5.3")
OPENAI = ("openai", "openai/gpt-5.6-terra")
ANTHROPIC = ("anthropic", "anthropic/claude-sonnet-5")
CLAUDE_PLAN = ("claude-code", "anthropic/claude-sonnet-5")
CHATGPT_PLAN = ("chatgpt", "openai/gpt-5.6-terra")


# Returns: The declared agents of a team: a Lead Builder on the GLM Coding Plan with
#   builder helpers on three other connections, a plain builder, a Lead Researcher and a
#   Lead Reviewer, each lead with its own helpers, plus extra.
def declared(**extra) -> dict:
    out = {
        "builder-a": {"profile": "lead-builder", "parent": None, "chain": _chain(GLM_PLAN)},
        "builder-a.glm": {"profile": "builder-helper", "parent": "builder-a",
                          "chain": _chain(GLM)},
        "builder-a.oai": {"profile": "builder-helper", "parent": "builder-a",
                          "chain": _chain(OPENAI, ANTHROPIC)},
        "builder-a.claude": {"profile": "builder-helper", "parent": "builder-a",
                             "chain": _chain(CLAUDE_PLAN)},
        "builder-b": {"profile": "builder", "parent": None, "chain": _chain(ANTHROPIC)},
        "research": {"profile": "lead-researcher", "parent": None, "chain": _chain(OPENAI)},
        "research.glm": {"profile": "research-helper", "parent": "research",
                         "chain": _chain(GLM)},
        "security-reviewer": {"profile": "lead-reviewer", "parent": None,
                              "chain": _chain(ANTHROPIC)},
        "security-reviewer.glm": {"profile": "reviewer-helper", "parent": "security-reviewer",
                                  "chain": _chain(GLM)},
        "security-reviewer.oai": {"profile": "reviewer-helper", "parent": "security-reviewer",
                                  "chain": _chain(OPENAI)},
    }
    out.update(extra)
    return out


# Returns: A delegation Parent for agent_id with its role, permissions, depth, model and
#   identity (defaults follow the agent id).
def _parent(agent_id="builder-a", *, role=None, perms=None, depth=0, node_id="", label=None,
            model="glm-coding/glm-5.3", round=1, **kw):
    role = role or {"builder-a": "builder", "builder-b": "builder", "research": "rnd_compare",
                    "security-reviewer": "security_reviewer"}.get(agent_id, "helper")
    perms = perms or {"builder": "builder", "rnd_compare": "reader",
                      "security_reviewer": "reviewer"}.get(role, "builder")
    label = label or agent_id
    return dlg.Parent(label=label, role=role, stage="build", spec=_Spec(model),
                      permissions=perms, depth=depth, node_id=node_id, agent_id=agent_id,
                      identity={"ticket_id": "T-1", "round": round, "builder_id": label,
                                "candidate_id": "candidate-a"}, **kw)


# Returns: A DelegationTree under root/runs/run_id with the stand-in runner, the given
#   limits (defaults: depth 2, 12 helpers, concurrency 4) and roster (default
#   declared()).
def _tree(root: Path, runner, *, roster=None, run_id="run-t", replay_from=None, **limits):
    audit = AuditLog(root / "runs", run_id)
    lim = dlg.Limits(enabled=True, **{"max_depth": 2, "max_children": 12, "concurrency": 4,
                                      **limits})
    return dlg.DelegationTree(lim, run_dir=root / "runs" / run_id, audit=audit, runner=runner,
                              replay_from=replay_from,
                              agents=declared() if roster is None else roster)


# Returns: The audit rows of run_dir whose event is name, or [] when there is no audit.
def _events(run_dir: Path, name: str) -> list[dict]:
    path = run_dir / "audit.jsonl"
    rows = [json.loads(ln) for ln in path.read_text().splitlines()] if path.exists() else []
    return [r for r in rows if r.get("event") == name]


# Calls tree.request in a worker thread, as the delegate tool does.
# Returns: The request's answer.
async def _ask(tree, handle, *args, **kw):
    return await asyncio.to_thread(tree.request, handle, *args, **kw)


# ------------------------------------------------------------------ the declaration

# The delegation module's role-to-slot table is the workflow's.
def test_the_slot_table_is_the_workflows():
    from harness.workflow.resolve import ROLE_SLOTS

    for role, slots in ROLE_SLOTS.items():
        assert agents.ROLE_SLOTS[role] == slots, role


# The three lead profiles are catalogue variants of the slots they lead, need
# delegation, carry their role's permissions, and their helpers are of the same kind.
def test_each_lead_profile_is_a_catalogue_variant_of_the_slot_it_leads():
    from harness import catalog
    from harness.runtime import agent_profiles as ap

    cat = catalog.catalog()
    leads = [p for p in ap.PROFILES if p.lead]
    assert {p.id for p in leads} == {"lead-builder", "lead-researcher", "lead-reviewer"}
    for p in leads:
        v = cat.variants[p.id]
        base = cat.profiles[p.variant_of]
        assert p.variant_of in v.variant_of and "delegation" in v.requires
        assert base.role == p.role or p.id == "lead-reviewer", p.id
        assert dlg.PERMISSIONS[p.role] == agents.kind_of(p.id) != "", p.id
        for child in p.children:
            c = ap.BY_ID[child]
            assert c.helper and agents.kind_of(child) == agents.kind_of(p.id), (p.id, child)
    # Lead Researcher works on the research slot, Lead Reviewer on both
    # reviewers' and Lead Builder on the builders'.
    assert cat.variants["lead-researcher"].variant_of == ("research",)
    assert set(cat.variants["lead-reviewer"].variant_of) == {"reviewer-security",
                                                             "reviewer-architecture"}
    assert cat.variants["lead-builder"].variant_of == ("builder",)
    assert agents.kind_of("lead-researcher") == "reader"
    assert agents.kind_of("lead-reviewer") == "reviewer"
    assert agents.kind_of("research-helper") == "reader"
    assert agents.kind_of("reviewer-helper") == "reviewer"
    assert agents.kind_of("builder-helper") == "builder"


# A valid declaration, also nested, has no problems; a helper too deep, a missing or
# wrong lead, an unknown profile, an empty, duplicate, too long or unknown chain, a
# parent loop and a helper with more permissions than its lead are each reported.
def test_a_valid_declaration_has_no_problems_and_each_fault_is_named():
    assert agents.problems(declared(), max_depth=2) == []
    nested = declared(**{
        "builder-a.lead": {"profile": "lead-builder", "parent": "builder-a",
                           "chain": _chain(OPENAI)},
        "builder-a.lead.glm": {"profile": "builder-helper", "parent": "builder-a.lead",
                               "chain": _chain(GLM)}})
    assert agents.problems(nested, max_depth=2) == []
    # One level too deep: the problem is on the helper that is too deep, and only there.
    assert [p for p, _m in agents.problems(nested, max_depth=1)] == ["parameters.agents.builder-a.lead.glm"]

    # Asserts that declaring entry under entry_id gives at least one parameters.agents
    # problem.
    # Returns: The problems.
    def bad(entry_id, entry):
        got = agents.problems(declared(**{entry_id: entry}), max_depth=2)
        assert got and all(p.startswith("parameters.agents.") for p, _m in got), got
        return got

    chain = _chain(GLM)
    # A helper's lead must exist, lead, and be of the helper's kind.
    bad("x", {"profile": "builder-helper", "parent": "nobody", "chain": chain})
    bad("x", {"profile": "builder-helper", "parent": "builder-b", "chain": chain})
    bad("x", {"profile": "builder-helper", "parent": "research", "chain": chain})
    bad("x", {"profile": "builder-helper", "parent": None, "chain": chain})
    # A profile and a chain that exist.
    bad("x", {"profile": "no-such-profile", "parent": None, "chain": chain})
    bad("x", {"profile": "builder", "parent": None, "chain": []})
    bad("x", {"profile": "builder", "parent": None,
              "chain": _chain(GLM, GLM)})
    bad("x", {"profile": "builder", "parent": None,       # one past the six positions
              "chain": _chain(GLM, GLM_PLAN, OPENAI, ANTHROPIC, CLAUDE_PLAN, CHATGPT_PLAN,
                              ("kimi", "kimi/kimi-k3"))})
    bad("x", {"profile": "builder", "parent": None, "chain": [{"route": "nowhere", "model": "m"}]})
    # Parents that loop.
    loop = declared(l1={"profile": "lead-builder", "parent": "l2", "chain": chain},
                    l2={"profile": "lead-builder", "parent": "l1", "chain": chain})
    assert any("loop" in m for _p, m in agents.problems(loop))
    # A helper may have fewer permissions than its lead, never more: a reader
    # serves any lead, a builder's helper serves no reader.
    good = declared(**{"builder-a.reads": {"profile": "research-helper", "parent": "builder-a",
                                           "chain": chain}})
    assert agents.problems(good) == []
    assert agents.may_serve("reader", "builder") and agents.may_serve("builder", "builder")
    assert not agents.may_serve("builder", "reader") and not agents.may_serve("reviewer", "builder")
    assert agents.problems(None) == []
    assert agents.problems([]) != []


# agent_of maps a role call to its team slot: builders by their configured order or own
# id, research and the reviewers by role, a helper to none.
def test_the_team_slot_a_call_belongs_to():
    from harness.config import BuilderSpec, ModelSpec

    roster = agents.Roster(declared())
    spec = ModelSpec(model="openai/gpt-5.6-terra", api_key_env="OPENAI_API_KEY")

    # Configuration with two builders.
    class Cfg:
        builders = (BuilderSpec(id="builder-openai", llm=spec), BuilderSpec(id="builder-glm",
                                                                            llm=spec))

    assert agents.agent_of("builder", "builder-openai", Cfg, roster) == "builder-a"
    assert agents.agent_of("builder", "builder-glm", Cfg, roster) == "builder-b"
    assert agents.agent_of("builder", "builder-a", Cfg, roster) == "builder-a"
    assert agents.agent_of("rnd_compare", "", Cfg, roster) == "research"
    assert agents.agent_of("security_reviewer", "", Cfg, roster) == "security-reviewer"
    assert agents.agent_of("architecture_reviewer", "", Cfg, roster) == "design-reviewer"
    assert agents.agent_of("helper", "", Cfg, roster) == ""


# ------------------------------------------------------------------ own model and connection

# A lead's three helpers (the default and two named) each run on their own template's
# route, model, billing and account, never the lead's, and the durable record and audit
# say so with every family of a chain whose entry is not known.
def test_a_helper_runs_as_the_template_declared_under_its_lead_never_as_its_parent(tmp_path):
    seen: dict[str, dict] = {}

    # Stand-in runner: records the helper's agent, profile, model, route, billing,
    # account and permissions.
    async def runner(tree, node, parent):
        seen[node.id] = {"agent": node.agent, "profile": node.profile, "model": node.model,
                         "route": node.route, "billing": node.billing, "account": node.account,
                         "billing_role": node.billing_role, "perm": node.permissions}
        return {"report": node.task}

    # Asks the default helper and two named ones, collects them, and closes the tree.
    # Returns: The three answers.
    async def main():
        tree = _tree(tmp_path, runner)
        h = tree.offer(_parent("builder-a"))
        a = await _ask(tree, h, "first")
        b = await _ask(tree, h, "second", agent="builder-a.oai")
        c = await _ask(tree, h, "third", agent="builder-a.claude")
        await asyncio.to_thread(tree.results, h)
        await tree.close(reason="ended")
        return a, b, c

    asked = asyncio.run(main())
    assert all(x["ok"] for x in asked)
    assert seen["d1"] == {"agent": "builder-a.glm", "profile": "builder-helper",
                          "model": "glm/glm-5.3", "route": "glm", "billing": "api",
                          "account": "glm", "billing_role": "helper", "perm": "builder"}
    assert (seen["d2"]["route"], seen["d2"]["billing"]) == ("openai", "api")
    assert (seen["d3"]["route"], seen["d3"]["billing"], seen["d3"]["account"]) == (
        "claude-code", "subscription", "claude-code")
    assert {s["route"] for s in seen.values()}.isdisjoint({"glm-coding"}), "never the lead's"
    run_dir = tmp_path / "runs" / "run-t"
    body = durable.read(run_dir)
    rows = {n["id"]: n for n in body["nodes"]}
    assert rows["d2"]["agent"] == "builder-a.oai" and rows["d2"]["profile"] == "builder-helper"
    assert [c["route"] for c in rows["d2"]["chain"]] == ["openai", "anthropic"], "its declared chain"
    assert rows["d2"]["families"] == ["openai", "anthropic"], (
        "which entry ran is not known, so a family of its chain may have written the work")
    assert [e["agent"] for e in _events(run_dir, "delegation_requested")] == [
        "builder-a.glm", "builder-a.oai", "builder-a.claude"]
    for f in body["checkpoint"]["finished"]:
        assert f["agent"] and f["route"] != "glm-coding"


# Helpers of a Lead Researcher and a Lead Reviewer run as their own templates with
# reader and reviewer permissions, the first of the kind by default.
def test_a_helper_of_a_lead_researcher_and_a_lead_reviewer_runs_as_theirs(tmp_path):
    seen = {}

    # Stand-in runner: records the parent, agent, permissions, route and model.
    async def runner(tree, node, parent):
        seen[node.id] = (parent.agent_id, node.agent, node.permissions, node.route, node.model)
        return {"report": "r"}

    # Asks one helper of the researcher and two of the reviewer and collects them.
    # Returns: The three answers.
    async def main():
        tree = _tree(tmp_path, runner)
        r = tree.offer(_parent("research"))
        v = tree.offer(_parent("security-reviewer"))
        x = await _ask(tree, r, "what does the library document")
        y = await _ask(tree, v, "inspect the parser", agent="security-reviewer.oai")
        z = await _ask(tree, v, "inspect the writer")
        await asyncio.to_thread(tree.results, r)
        await asyncio.to_thread(tree.results, v)
        return x, y, z

    x, y, z = asyncio.run(main())
    assert x["ok"] and y["ok"] and z["ok"]
    assert seen["d1"] == ("research", "research.glm", "reader", "glm", "glm/glm-5.3")
    assert seen["d2"] == ("security-reviewer", "security-reviewer.oai", "reviewer", "openai",
                          "openai/gpt-5.6-terra")
    assert seen["d3"][1] == "security-reviewer.glm", "the first of its kind by default"


# A lead with no helpers declared is offered the tool but each request is refused and
# recorded, costing nothing against the limit, while an agent that leads no one is not
# offered it.
def test_a_lead_with_no_helper_declared_is_refused_and_a_plain_agent_is_not_given_the_tool(
        tmp_path):
    ran = []

    # Stand-in runner: records the helper id.
    async def runner(tree, node, parent):
        ran.append(node.id)
        return {"report": "r"}

    roster = declared()
    roster.pop("builder-a.glm"), roster.pop("builder-a.oai"), roster.pop("builder-a.claude")

    # Offers a lead without helpers, a plain builder and an unknown agent, and asks the
    # lead twice.
    # Returns: The tree, the three handles and the two answers.
    async def main():
        tree = _tree(tmp_path, runner, roster=roster, max_children=1)
        lead = tree.offer(_parent("builder-a"))
        plain = tree.offer(_parent("builder-b"))
        unknown = tree.offer(_parent("somewhere-else"))
        out = await _ask(tree, lead, "do this part")
        again = await _ask(tree, lead, "do another part")
        await tree.close(reason="ended")
        return tree, lead, plain, unknown, out, again

    tree, lead, plain, unknown, out, again = asyncio.run(main())
    assert lead, "a lead is given the means to ask, and told why when it cannot"
    assert plain is None and unknown is None, "an agent that leads no one is never offered it"
    assert not out["ok"] and out["refused"].startswith("no helper is configured for this agent")
    assert not again["ok"] and ran == []
    refused = _events(tmp_path / "runs" / "run-t", "delegation_refused")
    assert [e["reason"].split(":")[0] for e in refused] == [
        "no helper is configured for this agent"] * 2
    # A refusal costs nothing against the run's limit of helpers.
    assert tree.limits.max_children == 1 and not [
        n for n in tree.nodes.values() if n.status != "refused"]


# Naming another lead's helper or an undeclared one is refused, listing only the lead's
# own helpers.
def test_a_helper_named_that_is_not_declared_under_the_lead_is_refused(tmp_path):
    # Errors: AssertionError, as nothing may run.
    async def runner(tree, node, parent):
        raise AssertionError("nothing may run")

    # Asks for another lead's helper and a made-up one.
    # Returns: The two answers.
    async def main():
        tree = _tree(tmp_path, runner)
        h = tree.offer(_parent("builder-a"))
        other = await _ask(tree, h, "x", agent="security-reviewer.glm")     # another lead's
        made_up = await _ask(tree, h, "x", agent="builder-a.gpt-9")
        return other, made_up

    other, made_up = asyncio.run(main())
    for out in (other, made_up):
        assert not out["ok"] and "no helper named" in out["refused"]
        assert '"builder-a.glm"' in out["refused"] and '"builder-a.claude"' in out["refused"]
        assert "security-reviewer" not in out["refused"].split("the ones that are:")[1], (
            "another lead's helpers are not offered")


# A builder's helper declared under a reader lead is reported and never run; a reader
# declared under a builder lead runs as a reader serving the builder.
def test_a_template_with_more_permissions_than_its_lead_is_never_run_and_one_with_fewer_is(
        tmp_path):
    roster = declared(**{
        "research.writes": {"profile": "builder-helper", "parent": "research",
                            "chain": _chain(GLM)},
        "builder-a.reads": {"profile": "research-helper", "parent": "builder-a",
                            "chain": _chain(OPENAI)}})
    roster.pop("research.glm")
    seen = {}

    # Stand-in runner: records the agent, permissions and whom it serves.
    async def runner(tree, node, parent):
        seen[node.id] = (node.agent, node.permissions, node.serves)
        return {"report": "r"}

    # Asks the researcher's default and named builder helper, and the builder's reader.
    # Returns: The three answers.
    async def main():
        tree = _tree(tmp_path, runner, roster=roster)
        r = tree.offer(_parent("research"))
        b = tree.offer(_parent("builder-a"))
        more = await _ask(tree, r, "x")
        named = await _ask(tree, r, "x", agent="research.writes")
        fewer = await _ask(tree, b, "look", agent="builder-a.reads", scope=["a.txt"])
        await asyncio.to_thread(tree.results, b)
        return more, named, fewer

    more, named, fewer = asyncio.run(main())
    assert not more["ok"] and not named["ok"]
    assert more["refused"].startswith("no helper is configured")
    assert agents.problems(roster) and any("research.writes" in p for p, _m in
                                           agents.problems(roster))
    assert fewer["ok"] and seen == {fewer["id"]: ("builder-a.reads", "reader", "builder")}


# A tree whose run declares no agents offers no agent the means to ask: no helper runs on
# its parent's model and route.
def test_a_tree_that_declares_no_agents_offers_no_helper(tmp_path):
    # Stand-in runner: any helper fails the test.
    async def runner(tree, node, parent):
        raise AssertionError("a helper ran without a declared template")

    # Offers a lead on a tree without a roster.
    # Returns: The offer.
    async def main():
        audit = AuditLog(tmp_path / "runs", "run-l")
        tree = dlg.DelegationTree(dlg.Limits(enabled=True), run_dir=tmp_path / "runs" / "run-l",
                                  audit=audit, runner=runner, agents=None)
        return tree.offer(_parent("", model="openai/gpt-5.6-terra"))

    assert asyncio.run(main()) is None


# ------------------------------------------------------------------ caps and gates

# With helpers on two API routes and two plan accounts, each route's and account's own
# cap and the tree's total cap hold.
def test_each_connections_cap_holds_with_helpers_on_several_connections(tmp_path):
    live: dict[str, int] = {}
    peak: dict[str, int] = {}
    total = {"n": 0, "peak": 0}
    lock = threading.Lock()

    # Stand-in runner: counts the helpers running per billing and account and in total,
    # and records the peaks.
    async def runner(tree, node, parent):
        key = f"{node.billing}:{node.account}"
        with lock:
            for d, k in ((live, key),):
                d[k] = d.get(k, 0) + 1
                peak[k] = max(peak.get(k, 0), d[k])
            total["n"] += 1
            total["peak"] = max(total["peak"], total["n"])
        await asyncio.sleep(0.08)
        with lock:
            live[key] -= 1
            total["n"] -= 1
        return {"report": node.task}

    roster = declared(**{"builder-a.chatgpt": {"profile": "builder-helper",
                                               "parent": "builder-a",
                                               "chain": _chain(CHATGPT_PLAN)}})

    # Asks three helpers of each of four templates and collects them.
    async def main():
        tree = _tree(tmp_path, runner, roster=roster, max_children=20, concurrency=5,
                     subscription_concurrency=1, api_concurrency=2)
        h = tree.offer(_parent("builder-a"))
        for agent in ("builder-a.glm", "builder-a.oai", "builder-a.claude",
                      "builder-a.chatgpt"):
            for i in range(3):
                await _ask(tree, h, f"{agent} part {i}", agent=agent)
        await asyncio.to_thread(tree.results, h)

    asyncio.run(main())
    assert peak["api:glm"] <= 2 and peak["api:openai"] <= 2
    assert peak["subscription:claude-code"] == 1 and peak["subscription:chatgpt"] == 1
    assert total["peak"] <= 5
    assert set(peak) == {"api:glm", "api:openai", "subscription:claude-code",
                         "subscription:chatgpt"}


# ------------------------------------------------------------------ nested leadership

# Returns: declared() plus a child Lead Builder under builder-a on OpenAI with two
#   helpers of its own (GLM API and Claude subscription).
def _nested_roster() -> dict:
    return declared(**{
        "builder-a.lead": {"profile": "lead-builder", "parent": "builder-a",
                           "chain": _chain(OPENAI)},
        "builder-a.lead.glm": {"profile": "builder-helper", "parent": "builder-a.lead",
                               "chain": _chain(GLM)},
        "builder-a.lead.claude": {"profile": "builder-helper", "parent": "builder-a.lead",
                                  "chain": _chain(CLAUDE_PLAN)},
    })


# Returns: The Parent a helper's own role call is, as run_traced_role builds it.
def _sub_parent(node, tree):
    return dlg.Parent(
        label=node.builder_id, role="helper", stage="build", spec=_Spec(node.model),
        permissions=node.permissions, depth=node.depth, node_id=node.id,
        identity={"ticket_id": "T-1", "round": node.round, "builder_id": node.builder_id,
                  "candidate_id": node.candidate_id},
        billing_role=node.billing_role, gates=node.held)


# Returns: A stand-in runner whose builder-a.lead child asks two helpers of its own and
#   reports their statuses, and whose leaves answer (with hang, the child and its second
#   leaf sleep that long).
def _leading_runner(log=None, hang=None):
    # Runs one helper: the child lead delegates to its two leaves, other helpers report
    #   their task.
    async def runner(tree, node, parent):
        if log is not None:
            log.append((node.id, node.agent))
        token = dlg.HELPER_NODE.set((tree, node))
        try:
            if node.agent == "builder-a.lead":
                sub = _sub_parent(node, tree)
                h = tree.offer(sub)
                if h is None:
                    return {"report": "no helpers for me", "incomplete": ["no helpers"]}
                try:
                    a = await _ask(tree, h, "leaf one", agent="builder-a.lead.glm")
                    b = await _ask(tree, h, "leaf two", agent="builder-a.lead.claude")
                    got = await asyncio.to_thread(tree.results, h, [a["id"], b["id"]])
                    if hang is not None:
                        await asyncio.sleep(hang)
                finally:
                    await tree.end(h)
                return {"report": "led: " + ", ".join(g["status"] for g in got)}
            if node.task.startswith("leaf") and hang is not None and node.id == "d3":
                await asyncio.sleep(hang)
            return {"report": node.task}
        finally:
            dlg.HELPER_NODE.reset(token)
    return runner


# A child lead asks for its own two helpers, which run at depth two on their own
# connections, and the tree and durable record are addressable at every depth.
def test_a_child_that_leads_asks_for_its_own_helpers_on_other_connections(tmp_path):
    # Asks the child lead, collects it and closes the tree.
    # Returns: The tree, the results and the checkpoint.
    async def main():
        tree = _tree(tmp_path, _leading_runner(), roster=_nested_roster())
        top = tree.offer(_parent("builder-a"))
        lead = await _ask(tree, top, "the middle part", agent="builder-a.lead")
        res = await asyncio.to_thread(tree.results, top, [lead["id"]])
        cp = await tree.close(reason="ended")
        return tree, res, cp

    tree, res, cp = asyncio.run(main())
    assert res[0]["status"] == "done" and res[0]["result"]["report"] == "led: done, done"
    n = tree.nodes
    assert (n["d1"].agent, n["d1"].depth, n["d1"].route) == ("builder-a.lead", 1, "openai")
    assert (n["d2"].agent, n["d2"].depth, n["d2"].parent_node, n["d2"].route) == (
        "builder-a.lead.glm", 2, "d1", "glm")
    assert (n["d3"].agent, n["d3"].billing, n["d3"].account) == (
        "builder-a.lead.claude", "subscription", "claude-code")
    assert n["d2"].parent == n["d1"].builder_id == "builder-a.d1", "the tree is addressable"
    assert {x["id"] for x in cp["finished"]} == {"d1", "d2", "d3"}
    body = durable.read(tmp_path / "runs" / "run-t")
    assert {r["id"]: (r["depth"], r["parent_node"], r["agent"], r["route"])
            for r in body["nodes"]} == {
        "d1": (1, "", "builder-a.lead", "openai"),
        "d2": (2, "d1", "builder-a.lead.glm", "glm"),
        "d3": (2, "d1", "builder-a.lead.claude", "claude-code")}


# At the depth limit a child lead is given no means to ask, and the total helper limit
# counts every depth together.
def test_the_depth_and_the_total_bound_the_tree_at_every_level(tmp_path):
    # Asks the child lead on a tree limited to depth one.
    # Returns: The tree and the results.
    async def main():
        tree = _tree(tmp_path, _leading_runner(), roster=_nested_roster(), max_depth=1,
                     max_children=10)
        top = tree.offer(_parent("builder-a"))
        lead = await _ask(tree, top, "the middle part", agent="builder-a.lead")
        res = await asyncio.to_thread(tree.results, top, [lead["id"]])
        return tree, res

    tree, res = asyncio.run(main())
    assert res[0]["status"] == "done"
    assert res[0]["result"]["incomplete"] == ["no helpers"], (
        "at the depth limit the child is given no means to ask")
    assert set(tree.nodes) == {"d1"}

    # The total counts every depth together.
    # Asks the child lead on a tree limited to two helpers in total.
    # Returns: The tree and the results.
    async def total():
        t = _tree(tmp_path, _leading_runner(), roster=_nested_roster(), max_depth=2,
                  max_children=2, run_id="run-total")
        top = t.offer(_parent("builder-a"))
        lead = await _ask(t, top, "the middle part", agent="builder-a.lead")
        res = await asyncio.to_thread(t.results, top, [lead["id"]])
        return t, res

    t, res = asyncio.run(total())
    assert sorted(n.status for n in t.nodes.values()) == ["done", "done", "refused"]
    assert "limit of 2 helpers" in next(n.error for n in t.nodes.values() if n.status == "refused")


# A child lead cannot name its own lead's other helpers; it is offered only the
# templates under it.
def test_a_child_is_only_ever_given_the_templates_under_it(tmp_path):
    # Stand-in runner: the child lead asks for its lead's helper and reports the answer.
    async def runner(tree, node, parent):
        if node.agent == "builder-a.lead":
            h = tree.offer(_sub_parent(node, tree))
            try:
                out = await _ask(tree, h, "x", agent="builder-a.oai")
            finally:
                await tree.end(h)
            return {"report": json.dumps(out)}
        return {"report": "r"}

    # Asks the child lead and collects it.
    # Returns: The results.
    async def main():
        tree = _tree(tmp_path, runner, roster=_nested_roster())
        top = tree.offer(_parent("builder-a"))
        lead = await _ask(tree, top, "x", agent="builder-a.lead")
        return await asyncio.to_thread(tree.results, top, [lead["id"]])

    res = asyncio.run(main())
    out = json.loads(res[0]["result"]["report"])
    assert not out["ok"] and "no helper named" in out["refused"]
    assert '"builder-a.lead.glm"' in out["refused"] and "builder-a.oai" not in out["refused"].split(
        "the ones that are:")[1]


# ------------------------------------------------------------------ stop and resume at depth

# Stopping a child lead cancels it and both helpers it started on other connections.
def test_stopping_a_child_stops_everything_it_started_on_every_connection(tmp_path):
    started = {"n": 0}

    # Stand-in runner: the child lead starts two leaves and every helper then sleeps.
    async def runner(tree, node, parent):
        token = dlg.HELPER_NODE.set((tree, node))
        try:
            if node.agent == "builder-a.lead":
                h = tree.offer(_sub_parent(node, tree))
                try:
                    await _ask(tree, h, "leaf one", agent="builder-a.lead.glm")
                    await _ask(tree, h, "leaf two", agent="builder-a.lead.claude")
                    await asyncio.sleep(60)
                finally:
                    await tree.end(h)
            started["n"] += 1
            await asyncio.sleep(60)
            return {"report": "never"}
        finally:
            dlg.HELPER_NODE.reset(token)

    # Starts the tree, waits for the leaves, cancels d1 and waits for everything to end.
    # Returns: The tree and the statuses seen while running.
    async def main():
        tree = _tree(tmp_path, runner, roster=_nested_roster())
        top = tree.offer(_parent("builder-a"))
        await _ask(tree, top, "the middle part", agent="builder-a.lead")
        for _ in range(100):
            if started["n"] == 2:
                break
            await asyncio.sleep(0.05)
        live = {i: n.status for i, n in tree.nodes.items()}
        assert tree.cancel_by_id("d1")          # a person stops the middle helper
        for _ in range(100):
            if all(n.status not in dlg.ACTIVE for n in tree.nodes.values()):
                break
            await asyncio.sleep(0.05)
        return tree, live

    tree, live = asyncio.run(main())
    assert set(live.values()) <= {"running", "admitted"} and len(live) == 3
    assert {i: n.status for i, n in tree.nodes.items()} == {
        "d1": "cancelled", "d2": "cancelled", "d3": "cancelled"}


# A run stopped while the child lead waits on its second leaf is resumed: the finished
# leaf is replayed with no call, and the child lead and the interrupted leaf run once
# each, keeping their ids.
def test_a_resume_replays_what_finished_at_depth_and_reruns_only_what_was_interrupted(tmp_path):
    log1: list[tuple[str, str]] = []

    # Stand-in runner for the first run: the child lead's first leaf finishes, the
    # second hangs until the run is stopped.
    async def first(tree, node, parent):
        log1.append((node.id, node.agent))
        token = dlg.HELPER_NODE.set((tree, node))
        try:
            if node.agent == "builder-a.lead":
                h = tree.offer(_sub_parent(node, tree))
                try:
                    a = await _ask(tree, h, "leaf one", agent="builder-a.lead.glm")
                    await asyncio.to_thread(tree.results, h, [a["id"]])
                    await _ask(tree, h, "leaf two", agent="builder-a.lead.claude")
                    await asyncio.sleep(60)
                finally:
                    await tree.end(h, asyncio.CancelledError())
            if node.task == "leaf two":
                await asyncio.sleep(60)
            return {"report": f"{node.task} done"}
        finally:
            dlg.HELPER_NODE.reset(token)

    # Runs the first run until the second leaf starts, then stops it.
    # Returns: The checkpoint.
    # Errors: AssertionError when the second leaf never starts.
    async def origin():
        tree = _tree(tmp_path, first, roster=_nested_roster(), run_id="run-origin")
        top = tree.offer(_parent("builder-a"))
        await _ask(tree, top, "the middle part", agent="builder-a.lead")
        for _ in range(1000):               # stopped once the second leaf is at work
            if any(agent == "builder-a.lead.claude" for _, agent in log1):
                break
            await asyncio.sleep(0.01)
        else:
            raise AssertionError("the second leaf never started")
        await tree.end(top, asyncio.CancelledError())
        return await tree.close(reason="interrupted")

    cp = asyncio.run(origin())
    assert [f["id"] for f in cp["finished"]] == ["d2"]
    assert set(cp["resumable"]) == {"d1", "d3"}
    assert {f["id"]: f["route"] for f in cp["finished"]} == {"d2": "glm"}
    origin_dir = tmp_path / "runs" / "run-origin"
    assert durable.checkpoint(origin_dir) == cp

    log2: list[tuple[str, str]] = []

    # Stand-in runner for the resumed run: the child lead asks both leaves again and
    # reports their statuses.
    async def second(tree, node, parent):
        log2.append((node.id, node.agent))
        token = dlg.HELPER_NODE.set((tree, node))
        try:
            if node.agent == "builder-a.lead":
                h = tree.offer(_sub_parent(node, tree))
                try:
                    a = await _ask(tree, h, "leaf one", agent="builder-a.lead.glm")
                    b = await _ask(tree, h, "leaf two", agent="builder-a.lead.claude")
                    got = await asyncio.to_thread(tree.results, h, [a["id"], b["id"]])
                finally:
                    await tree.end(h)
                return {"report": "led: " + ", ".join(g["status"] for g in got)}
            return {"report": f"{node.task} done again"}
        finally:
            dlg.HELPER_NODE.reset(token)

    # Runs the resumed tree to its end.
    # Returns: The tree, the child lead's answer, the results and the checkpoint.
    async def resumed():
        tree = _tree(tmp_path, second, roster=_nested_roster(), run_id="run-resumed",
                     replay_from=origin_dir)
        top = tree.offer(_parent("builder-a"))
        lead = await _ask(tree, top, "the middle part", agent="builder-a.lead")
        res = await asyncio.to_thread(tree.results, top, [lead["id"]])
        cp2 = await tree.close(reason="ended")
        return tree, lead, res, cp2

    tree, lead, res, cp2 = asyncio.run(resumed())
    assert lead["id"] == "d1" and lead["duplicate"], "ids carry over"
    assert sorted(i for i, _ in log2) == ["d1", "d3"], (
        "the finished leaf is not run again; the interrupted ones are, once each")
    assert res[0]["result"]["report"] == "led: replayed, done"
    assert {n.id: n.status for n in tree.nodes.values()} == {
        "d1": "done", "d2": "replayed", "d3": "done"}
    assert {f["id"] for f in cp2["finished"]} == {"d1", "d2", "d3"}
    replays = _events(tmp_path / "runs" / "run-resumed", "delegation_finished")
    assert {e["node_id"]: e["outcome"] for e in replays} == {
        "d1": "done", "d2": "replayed", "d3": "done"}


# ------------------------------------------------------------------ what ran, and its family

# The families of every integrated helper, at any depth, are the candidate's authors:
# every chain family until the entry that ran is recorded, then only that one; work not
# taken is not an author.
def test_the_families_of_every_helper_whose_work_was_taken_join_the_candidate_at_any_depth(
        tmp_path):
    # Stand-in runner: notes the single chain entry as the one that ran.
    async def runner(tree, node, parent):
        token = dlg.HELPER_NODE.set((tree, node))
        try:
            if node.chain and len(node.chain) == 1:
                # one entry: the one that runs
                dlg.note_ran(node.chain[0]["route"], node.chain[0]["model"])
            return {"report": "r"}
        finally:
            dlg.HELPER_NODE.reset(token)

    # Asks four helpers of builder-a (the fourth the child lead) and one helper of the
    # child lead, and collects them.
    # Returns: The tree and the five answers.
    async def main():
        tree = _tree(tmp_path, runner, roster=_nested_roster(), max_children=10)
        top = tree.offer(_parent("builder-a"))
        a = await _ask(tree, top, "a", agent="builder-a.glm")
        b = await _ask(tree, top, "b", agent="builder-a.oai")
        c = await _ask(tree, top, "c", agent="builder-a.claude")
        mid = await _ask(tree, top, "mid", agent="builder-a.lead")
        await asyncio.to_thread(tree.results, top)
        # d5 is the middle helper's own helper, asked as the middle helper would ask it.
        sub = _sub_parent(tree.nodes[mid["id"]], tree)
        h2 = tree.offer(sub)
        leaf = await _ask(tree, h2, "leaf", agent="builder-a.lead.glm")
        await asyncio.to_thread(tree.results, h2)
        return tree, a, b, c, mid, leaf

    tree, a, b, c, mid, leaf = asyncio.run(main())
    for nid in (a["id"], b["id"], c["id"], mid["id"], leaf["id"]):
        tree.nodes[nid].integrated = True
    rows = tree.integrated_by("builder-a", round=1)
    by_node: dict[str, set[str]] = {}
    for r in rows:
        by_node.setdefault(r["node"], set()).add(r["family"])
    # d2 declared two entries and nobody said which ran: both families count.
    assert by_node[b["id"]] == {"openai", "anthropic"}
    assert by_node[a["id"]] == {"zai"} and by_node[c["id"]] == {"anthropic"}
    assert by_node[mid["id"]] == {"openai"}
    # The middle helper's own helper is at depth 2, and counts for the candidate.
    assert by_node[leaf["id"]] == {"zai"}
    assert {r["depth"] for r in rows if r["node"] == leaf["id"]} == {2}
    # Once the call path says which entry ran, only that entry's family does.
    tree.record_entry(tree.nodes[b["id"]], "anthropic", "anthropic/claude-sonnet-5",
                      reason="primary unavailable: the connection is not signed in")
    rows = tree.integrated_by("builder-a", round=1)
    assert {r["family"] for r in rows if r["node"] == b["id"]} == {"anthropic"}
    routed = _events(tmp_path / "runs" / "run-t", "delegation_routed")
    last = [e for e in routed if e["node_id"] == b["id"]][-1]
    assert (last["route"], last["family"], last["in_chain"], last["position"]) == (
        "anthropic", "anthropic", True, 1)
    # A work not taken is not an author.
    tree.nodes[a["id"]].integrated = False
    assert "zai" in {r["family"] for r in tree.integrated_by("builder-a", round=1)}, \
        "the leaf's, still taken"
    tree.nodes[leaf["id"]].integrated = False
    assert "zai" not in {r["family"] for r in tree.integrated_by("builder-a", round=1)}
    # The audit and the record carry the families.
    assert tree.nodes[b["id"]].record()["families"] == ["anthropic"]


# A helper that ran on an entry its template does not declare is routed out of chain,
# and the post-run check reports delegation-misattributed.
def test_an_entry_the_template_does_not_declare_is_recorded_as_a_break(tmp_path):
    from harness.decide.postrun import check_delegation

    # Stand-in runner: notes an undeclared OpenAI entry as the one that ran.
    async def runner(tree, node, parent):
        token = dlg.HELPER_NODE.set((tree, node))
        try:
            dlg.note_ran("openai", "openai/gpt-5.6-terra", reason="primary")
            return {"report": "r"}
        finally:
            dlg.HELPER_NODE.reset(token)

    # Asks the GLM-only helper and collects it.
    async def main():
        tree = _tree(tmp_path, runner)
        h = tree.offer(_parent("builder-a"))
        out = await _ask(tree, h, "x", agent="builder-a.glm")      # declared: GLM only
        await asyncio.to_thread(tree.results, h, [out["id"]])

    asyncio.run(main())
    [routed] = _events(tmp_path / "runs" / "run-t", "delegation_routed")
    assert routed["in_chain"] is False and routed["position"] == -1
    audit = AuditLog(tmp_path / "runs", "run-t").entries()
    admitted = [{"event": "delegation_admitted", "node_id": "d1", "permissions": "builder",
                 "model": "glm/glm-5.3", "route": "glm", "builder_id": "builder-a.d1",
                 "parent": "builder-a", "billing": "api", "billing_role": "helper",
                 "chain": [{"route": "glm", "model": "glm/glm-5.3"}]}]
    finished = [{"event": "delegation_finished", "node_id": "d1", "outcome": "done"}]
    problems = check_delegation([*audit, *admitted, *finished],
                                [{"span_id": "s", "stage": "build", "role": "helper",
                                  "builder_id": "builder-a.d1", "model": "glm/glm-5.3",
                                  "outcome": "ok", "grant_id": "g"}])
    # The one break: d1 on the model and route it actually ran, which its chain does not list.
    assert [v.invariant for v in problems] == ["delegation-misattributed"], problems
    assert "d1" in problems[0].detail and "openai/gpt-5.6-terra" in problems[0].detail


# The post-run check accepts a helper span on any entry of its declared chain and
# reports one on any other model.
def test_a_helper_may_run_on_any_entry_of_its_declared_chain_and_no_other(tmp_path):
    from harness.decide.postrun import check_delegation

    chain = [{"route": "openai", "model": "openai/gpt-5.6-terra", "family": "openai"},
             {"route": "anthropic", "model": "anthropic/claude-sonnet-5", "family": "anthropic"}]
    audit = [{"event": "delegation_requested", "node_id": "d1", "parent": "builder-a",
              "parent_role": "builder", "depth": 1, "task": "t"},
             {"event": "delegation_admitted", "node_id": "d1", "permissions": "builder",
              "model": "openai/gpt-5.6-terra", "route": "openai", "billing": "api",
              "builder_id": "builder-a.d1", "parent": "builder-a", "billing_role": "helper",
              "round": 1, "chain": chain},
             {"event": "delegation_routed", "node_id": "d1", "route": "anthropic",
              "model": "anthropic/claude-sonnet-5", "billing": "api", "in_chain": True},
             {"event": "delegation_finished", "node_id": "d1", "outcome": "done"}]

    # Returns: A helper span on model.
    def span(model):
        return {"span_id": "s", "stage": "build", "role": "helper", "builder_id": "builder-a.d1",
                "model": model, "outcome": "ok", "round": 1, "grant_id": "g"}

    assert check_delegation(audit, [span("anthropic/claude-sonnet-5")]) == []
    assert check_delegation(audit, [span("openai/gpt-5.6-terra")]) == []
    bad = check_delegation(audit, [span("glm/glm-5.3")])
    assert bad and bad[0].invariant == "delegation-misattributed"


# ------------------------------------------------------------------ review helpers

# With the candidate written by the zai family, a review helper whose chain is only GLM
# is refused, and a mixed one starts on its first non-zai entry, which alone counts as
# its family.
def test_a_review_helper_starts_on_the_first_entry_whose_family_wrote_none_of_the_candidate(
        tmp_path):
    from harness.agents import chain

    roster = declared(**{
        "security-reviewer.mixed": {"profile": "reviewer-helper", "parent": "security-reviewer",
                                    "chain": _chain(GLM, OPENAI)},
    })
    seen = {}

    # Stand-in runner: records the route and starting position.
    async def runner(tree, node, parent):
        seen[node.id] = (node.route, node.start)
        return {"report": "r"}

    # Offers the reviewer under the candidate's families and asks three of its helpers.
    # Returns: The tree and the three answers.
    async def main():
        token = chain.CANDIDATE_FAMILIES.set(frozenset({"zai"}))
        try:
            tree = _tree(tmp_path, runner, roster=roster)
            h = tree.offer(_parent("security-reviewer"))
        finally:
            chain.CANDIDATE_FAMILIES.reset(token)
        glm_only = await _ask(tree, h, "x", agent="security-reviewer.glm")
        mixed = await _ask(tree, h, "y", agent="security-reviewer.mixed")
        other = await _ask(tree, h, "z", agent="security-reviewer.oai")
        await asyncio.to_thread(tree.results, h)
        return tree, glm_only, mixed, other

    tree, glm_only, mixed, other = asyncio.run(main())
    assert not glm_only["ok"] and "may review this candidate" in glm_only["refused"]
    assert "zai family" in glm_only["refused"]
    assert mixed["ok"] and other["ok"]
    assert seen == {mixed["id"]: ("openai", 1), other["id"]: ("openai", 0)}
    node = tree.nodes[mixed["id"]]
    assert (node.route, node.model, node.start) == ("openai", "openai/gpt-5.6-terra", 1)
    assert node.record()["families"] == ["openai"], "the entry it was never run on is no author"


# Helpers of three leads on one GLM API connection, and the depth-two helpers of a GLM
# child lead under one of them, never run more than one at a time. The child lead
# lends its place while it waits for its own helpers, so only the other helpers are
# counted.
def test_helpers_of_every_lead_and_depth_share_each_connections_cap(tmp_path):
    live = {"n": 0, "peak": 0}
    depths = set()
    lock = threading.Lock()

    # Stand-in runner: the child lead asks two helpers of its own and waits for them;
    # every other helper counts the helpers running and records the peak and its depth.
    async def runner(tree, node, parent):
        if node.agent == "builder-a.lead":
            token = dlg.HELPER_NODE.set((tree, node))
            try:
                h = tree.offer(_sub_parent(node, tree))
                assert h is not None, "the child lead was not offered helpers"
                asked = [await _ask(tree, h, f"leaf {i}", agent="builder-a.lead.glm")
                         for i in range(2)]
                got = await asyncio.to_thread(tree.results, h, [a["id"] for a in asked])
                await tree.end(h)
            finally:
                dlg.HELPER_NODE.reset(token)
            return {"report": "led: " + ", ".join(g["status"] for g in got)}
        with lock:
            live["n"] += 1
            live["peak"] = max(live["peak"], live["n"])
            depths.add(node.depth)
        await asyncio.sleep(0.06)
        with lock:
            live["n"] -= 1
        return {"report": "r"}

    roster = declared(**{
        "builder-a.lead": {"profile": "lead-builder", "parent": "builder-a",
                           "chain": _chain(GLM)},
        "builder-a.lead.glm": {"profile": "builder-helper", "parent": "builder-a.lead",
                               "chain": _chain(GLM)}})

    # Asks two GLM helpers under each of three leads, and the GLM child lead under
    # builder-a, and collects them.
    # Returns: The tree.
    async def main():
        tree = _tree(tmp_path, runner, roster=roster, max_children=20, concurrency=6,
                     api_concurrency=1)
        tops = [tree.offer(_parent(a)) for a in ("builder-a", "research", "security-reviewer")]
        await _ask(tree, tops[0], "lead the leaves", agent="builder-a.lead")
        for h, agent in zip(tops, ("builder-a.glm", "research.glm", "security-reviewer.glm"),
                            strict=True):
            for i in range(2):
                await _ask(tree, h, f"{agent} {i}", agent=agent)
        await asyncio.to_thread(tree.results, tops[0])
        await asyncio.to_thread(tree.results, tops[1])
        await asyncio.to_thread(tree.results, tops[2])
        return tree

    tree = asyncio.run(main())
    leaves = [n for n in tree.nodes.values() if n.agent == "builder-a.lead.glm"]
    assert [(n.depth, n.status) for n in leaves] == [(2, "done"), (2, "done")]
    assert depths == {1, 2}, "helpers at both depths were counted"
    assert live["peak"] == 1, "one GLM API connection, one cap, whoever asked and at any depth"


# A plan account's gate counts top-level roles and helpers together; a lead waiting for
# its helpers lends its place and takes it back, with no deadlock and every place
# returned once.
def test_an_accounts_gate_is_shared_by_a_lead_its_helpers_and_the_other_roles_of_the_account(
        tmp_path, monkeypatch):
    from harness.delegation import gates
    from harness.subscription import plan_role

    monkeypatch.setattr(plan_role, "PLAN_CONCURRENCY", 1)
    inside: dict[str, int] = {}
    peak: dict[str, int] = {}
    lock = threading.Lock()

    # Holds account's plan gate for seconds while counting who is inside.
    async def session(account: str, seconds: float):
        async with gates.holding(plan_role._gate(account)):
            with lock:
                inside[account] = inside.get(account, 0) + 1
                peak[account] = max(peak.get(account, 0), inside[account])
            await asyncio.sleep(seconds)
            with lock:
                inside[account] -= 1

    # Stand-in runner: runs one session on the helper's account.
    async def runner(tree, node, parent):
        await session(node.account, 0.05)
        return {"report": "r"}

    roster = declared(**{"builder-a.plan": {"profile": "builder-helper", "parent": "builder-a",
                                            "chain": _chain(GLM_PLAN)}})

    # A GLM Coding Plan call holding its place that asks a helper on that plan and one
    # on the Claude subscription and waits for them.
    # Returns: The helpers' results.
    async def lead_role(tree):
        lead = _parent("builder-a", model="glm-coding/glm-5.3")
        gates.HELD.set(lead.gates)
        h = tree.offer(lead)
        async with gates.holding(plan_role._gate("glm-coding")):
            await _ask(tree, h, "on the plan", agent="builder-a.plan")
            await _ask(tree, h, "on the other", agent="builder-a.claude")
            res = await asyncio.to_thread(tree.results, h)
            # Its place is back: nothing else holds the account's one place.
            assert plan_role._gate("glm-coding").locked()
        return res

    # Runs the lead's call beside another Claude subscription role.
    # Returns: The lead's results and the places left on each gate.
    async def main():
        tree = _tree(tmp_path, runner, roster=roster, max_children=10, concurrency=6,
                     subscription_concurrency=4)
        # Another top-level role of the Claude subscription runs at the same time.
        res, _ = await asyncio.wait_for(asyncio.gather(lead_role(tree),
                                                       session("claude-code", 0.15)), timeout=30)
        return res, {a: await _places(plan_role._gate(a)) for a in ("glm-coding", "claude-code")}

    res, left = asyncio.run(main())
    assert [r["status"] for r in res] == ["done", "done"], "no deadlock: the lead lent its place"
    assert peak == {"glm-coding": 1, "claude-code": 1}, peak
    assert left == {"glm-coding": 1, "claude-code": 1}, "every place lent was returned, none twice"


# Returns: How many places the gate lets in now, found by taking places until it would
#   wait and giving them back.
async def _places(gate: asyncio.Semaphore) -> int:
    taken = 0
    while not gate.locked():
        await gate.acquire()
        taken += 1
    for _ in range(taken):
        gate.release()
    return taken


# A tree over a run directory reads its declared agents from its saved version 4
# definition, an explicit argument wins, and a version 2 definition declares none.
def test_the_agents_a_run_declares_are_read_from_its_saved_definition(tmp_path):
    run_dir = tmp_path / "runs" / "run-d"
    run_dir.mkdir(parents=True)
    (run_dir / "workflow.json").write_text(json.dumps(
        {"version": 4, "parameters": {"agents": declared()}}))

    # Stand-in runner that answers.
    async def runner(tree, node, parent):
        return {"report": "r"}

    # Returns: A DelegationTree over the run directory with kw.
    def tree(**kw):
        return dlg.DelegationTree(dlg.Limits(enabled=True), run_dir=run_dir, runner=runner, **kw)

    assert sorted(tree().roster.templates) == sorted(declared())
    assert tree(agents=None).roster is None
    assert tree(agents={"a": {"profile": "builder", "chain": _chain(GLM)}}).roster.get("a")
    other = tmp_path / "runs" / "run-e"
    other.mkdir()
    assert dlg.DelegationTree(dlg.Limits(enabled=True), run_dir=other).roster is None
    (other / "workflow.json").write_text(json.dumps(
        {"version": 2, "parameters": {"agents": declared()}}))
    assert dlg.declared_in(other) is None, "a version 2 definition declares no agents (versions 3 and 4 do)"
    assert dlg.declared_in(None) is None


# The workflow accepts a Lead Researcher only in the research slot with delegation on,
# giving research its instructions, and each lead sits in its role's slot with that
# role's permissions.
def test_the_workflow_runs_a_lead_researcher_in_the_research_slot_and_only_there():
    from harness import catalog
    from harness.workflow import agents as wf_agents
    from harness.workflow import v4
    from tests.support import team_world as tw

    # Returns: The derived parameters with slot made a Lead Researcher and delegation
    #   changed, and the profile problems.
    def with_lead(stack, slot, **delegation):
        params = v4.build_parameters(tw.config(), stack)
        params["agents"][slot]["profile"] = "lead-researcher"
        params["delegation"] = {**params["delegation"], **delegation}
        params = wf_agents.derive(params)
        # The slots' profiles only: no model is chosen for anyone here.
        return params, [p for p in wf_agents.check(params) if p.path.endswith(".profile")]

    for stack in (["prepare"], ["prepare", "implement", "independent-review"]):
        params, problems = with_lead(stack, "research")
        assert problems == [], stack
        assert v4.variant_instructions(params) == {
            "rnd_compare": catalog.catalog().variants["lead-researcher"].instructions.strip()}
        assert v4.team_variants(params)["research"].name == "Lead Researcher"
    _params, problems = with_lead(None, "builder-a")
    assert [p.message for p in problems] == [
        "Builder can be Builder or Lead Builder, not Lead Researcher"]
    params, [off] = with_lead(None, "research", enabled=False)
    # Refused on the lead's slot, for the reason delegation is off (the run's own).
    assert off.path == "parameters.agents.research.profile" and v4.delegation_problem(params)
    assert v4.delegation_problem(params) in off.message
    # Each lead is in the slot its role runs in, with that role's permissions.
    slots = {"lead-builder": "builder-a", "lead-researcher": "research",
             "lead-reviewer": "security-reviewer"}
    from harness.runtime import agent_profiles as ap
    from harness.workflow.resolve import ROLE_SLOTS

    for lead, slot in slots.items():
        role = ap.BY_ID[lead].role
        assert slot in ROLE_SLOTS[role], lead
        assert dlg.PERMISSIONS[role] == agents.kind_of(lead)


# A Lead Builder's default helper is its first builder helper, not a reader declared
# before it.
def test_the_default_helper_is_the_first_of_the_leads_own_kind(tmp_path):
    roster = declared()
    roster = {"builder-a": roster["builder-a"],
              "builder-a.reads": {"profile": "research-helper", "parent": "builder-a",
                                  "chain": _chain(OPENAI)},
              "builder-a.writes": {"profile": "builder-helper", "parent": "builder-a",
                                   "chain": _chain(GLM)}}
    seen = {}

    # Stand-in runner: records the agent and permissions.
    async def runner(tree, node, parent):
        seen[node.id] = (node.agent, node.permissions)
        return {"report": "r"}

    # Asks the default helper and a named reader.
    # Returns: The two answers.
    async def main():
        tree = _tree(tmp_path, runner, roster=roster)
        h = tree.offer(_parent("builder-a"))
        default = await _ask(tree, h, "write it", scope=["a.txt"])
        named = await _ask(tree, h, "look at it", agent="builder-a.reads")
        await asyncio.to_thread(tree.results, h)
        return default, named

    default, named = asyncio.run(main())
    assert seen[default["id"]] == ("builder-a.writes", "builder")
    assert seen[named["id"]] == ("builder-a.reads", "reader")
