# tests/delegation/test_delegation_engine.py
# Purpose: Checks the delegation engine's shared lifecycle: limits under concurrent
#   dispatch, stops that reach the whole tree, the durable tree and its checkpoint,
#   resumes that run each unfinished helper once, the handoff a helper gets and the
#   evidence its parent keeps, and the integrity rules for helper calls.
# Used by: pytest (scripts/run_tests.py collects it); test_checkpoint_failed.py,
#   test_glm_delegation.py and test_delegation_reliability.py under tests/delegation
#   import its helpers.
#
# Tree-level tests use a stand-in runner (no model) on real threads and event
# loops, as the delegate tool calls the tree from the agent's worker thread. The
# production path (run_traced_role, the egress proxy, the ledger, git and the
# sandbox) is tested in tests/delegation/test_delegation.py and the end-to-end
# delegation tests.

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path

from harness import delegation as dlg
from harness.delegation import durable, gates, handoff
from harness.record.audit import AuditLog
from harness.record.budget import BudgetExceeded
from tests.support.delegation_world import agent_for, declared_for

ROOT = Path(__file__).resolve().parents[2]
# The models the parents here run on: each is a declared lead whose helpers run on it.
MODELS = ("kimi/kimi-k3", "kimi-code/kimi-for-coding", "glm-coding/glm-5.3",
          "glm-coding/glm-5.3-flash")


# Minimal model spec carrying only a model reference.
class _Spec:
    # Keeps model.
    def __init__(self, model: str = "kimi/kimi-k3") -> None:
        self.model = model


# Returns: A delegation Parent with the given label, role, permissions, depth, model and
#   round, as the lead declared for its model (declared_for).
def _parent(label="builder-x", *, role="builder", perms="reader", depth=0, node_id="",
            model="kimi/kimi-k3", round=1, **kw):
    kw.setdefault("agent_id", agent_for(model))
    return dlg.Parent(label=label, role=role, stage="build", spec=_Spec(model),
                      permissions=perms, depth=depth, node_id=node_id,
                      identity={"ticket_id": "T-1", "round": round, "builder_id": label}, **kw)


# Returns: A DelegationTree under root/runs/run_id with the stand-in runner, the leads of
#   MODELS declared and the given limits (defaults: depth 2, 6 helpers, concurrency 3),
#   replaying from replay_from when set.
def _tree(root: Path, runner, run_id="run-t", replay_from=None, **limits):
    audit = AuditLog(root / "runs", run_id)
    lim = dlg.Limits(enabled=True, **{"max_depth": 2, "max_children": 6, "concurrency": 3,
                                      **limits})
    return dlg.DelegationTree(lim, run_dir=root / "runs" / run_id, audit=audit, runner=runner,
                              replay_from=replay_from, agents=declared_for(*MODELS))


# Returns: The audit rows of run_dir whose event is name, or [] when there is no audit.
def _events(run_dir: Path, name: str) -> list[dict]:
    path = run_dir / "audit.jsonl"
    rows = [json.loads(ln) for ln in path.read_text().splitlines()] if path.exists() else []
    return [r for r in rows if r.get("event") == name]


# ------------------------------------------------------------------ limits

# Thirty assignments at once from six agents, half on a subscription account, keep the
# total and active limits and the per-billing-kind ones (subscription and API), and
# every admitted helper has its own id.
def test_parallel_dispatch_from_several_agents_keeps_every_limit(tmp_path):
    active = {"all": 0, "subscription": 0, "api": 0}
    peak = dict.fromkeys(active, 0)
    lock = threading.Lock()

    # Stand-in runner: counts the helpers running in total and per billing kind and
    # records the peaks.
    async def runner(tree, node, parent):
        with lock:
            active["all"] += 1
            active[node.billing] += 1
            for k, n in active.items():
                peak[k] = max(peak[k], n)
        await asyncio.sleep(0.05)
        with lock:
            active["all"] -= 1
            active[node.billing] -= 1
        return {"report": node.task}

    # Offers six parents, asks five helpers each at once, and collects them.
    # Returns: The tree and the answers.
    async def main():
        tree = _tree(tmp_path, runner, max_children=10, concurrency=4)
        parents = [_parent(f"builder-{i}", model="kimi-code/kimi-for-coding" if i % 2
                           else "kimi/kimi-k3") for i in range(6)]
        handles = [tree.offer(p) for p in parents]
        outs = await asyncio.gather(*[asyncio.to_thread(tree.request, h, f"part {j} of {i}")
                                      for i, h in enumerate(handles) for j in range(5)])
        await asyncio.gather(*[asyncio.to_thread(tree.results, h) for h in handles])
        return tree, outs

    _, outs = asyncio.run(main())
    admitted = [o for o in outs if o.get("ok")]
    assert len(admitted) == 10 and len({o["id"] for o in admitted}) == 10
    assert len([o for o in outs if "limit of 10 helpers" in o.get("refused", "")]) == 20
    assert 2 <= peak["all"] <= 4
    assert 1 <= peak["subscription"] <= dlg.SUBSCRIPTION_HELPERS
    assert peak["api"] <= 4
    body = durable.read(tmp_path / "runs" / "run-t")
    done = [n for n in body["nodes"] if n["status"] == "done"]
    assert len(done) == 10 and {n["billing"] for n in done} == {"subscription", "api"}
    sub = next(n for n in done if n["billing"] == "subscription")
    assert sub["account"] == "kimi-code" and sub["route"] == "kimi-code"


# On an account that takes one session at a time, an agent waiting for its helper lends
# it its place and takes it back after, with every place returned once.
def test_an_agent_waiting_for_its_helpers_lends_them_its_place():
    # Holds the account's one place, asks a helper on the same account and waits for it.
    # Returns: The results, whether the place is held again after, and the gate's value.
    async def main():
        gate = asyncio.Semaphore(1)

        # Stand-in helper runner that holds the account's gate while it answers.
        async def runner(tree, node, parent):
            async with gates.holding(gate):
                return {"report": "read it"}

        tree = dlg.DelegationTree(dlg.Limits(enabled=True), run_dir=None, runner=runner,
                                  agents=declared_for(*MODELS))
        parent = _parent()
        token = gates.HELD.set(parent.gates)
        try:
            async with gates.holding(gate):
                h = tree.offer(parent)

                # Asks the helper and waits for its result.
                # Returns: The results.
                def ask():
                    tree.request(h, "read the parser")
                    return tree.results(h)

                out = await asyncio.wait_for(asyncio.to_thread(ask), timeout=20)
                held_after = gate.locked()
        finally:
            gates.HELD.reset(token)
        return out, held_after, gate._value

    out, held_after, value = asyncio.run(main())
    assert out[0]["status"] == "done"
    assert held_after, "the agent has its place back before it goes on"
    assert value == 1, "every place lent was returned, none twice"


# ------------------------------------------------------------------ stops

# A helper stopped by the run's spending limit halts dispatch, cancels the agent's own
# call with that stop, interrupts its siblings and the queued helper, refuses later
# requests, and leaves a checkpoint with all three resumable.
def test_a_spending_stop_in_a_helper_stops_dispatch_and_the_agent_above_it(tmp_path):
    started = asyncio.Event()

    # Stand-in runner: the "spend" task raises BudgetExceeded for the run; others wait.
    async def runner(tree, node, parent):
        if node.task == "spend":
            raise BudgetExceeded("run", 3.0, 3.0, "USD", stage="build",
                                 detail="the run's working allowance is spent")
        started.set()
        await asyncio.sleep(60)
        return {"report": "never"}

    # Starts a long helper, queues one after it, starts the spending one, then asks
    # again and closes the tree.
    # Returns: The tree, the answers, whether the agent's call was cancelled, the stop
    #   and the checkpoint.
    async def main():
        tree = _tree(tmp_path, runner, concurrency=3)
        parent = _parent()
        h = tree.offer(parent)
        parent.call_task = asyncio.ensure_future(asyncio.sleep(60))   # the agent's own call
        long = await asyncio.to_thread(tree.request, h, "long")
        await started.wait()
        queued = await asyncio.to_thread(tree.request, h, "after it", "", [long["id"]])
        spend = await asyncio.to_thread(tree.request, h, "spend")
        await asyncio.to_thread(tree.results, h, [spend["id"]])
        await asyncio.wait([parent.call_task], timeout=10)   # the stop reaches the agent's call
        later = await asyncio.to_thread(tree.request, h, "one more")
        cancelled = parent.call_task.cancelled()
        stop = tree.stop_for(h)
        await tree.end(h, stop)                 # as run_traced_role does when it stops
        cp = await tree.close(reason="paused")
        return tree, long, queued, spend, later, cancelled, stop, cp

    tree, long, queued, spend, later, cancelled, stop, cp = asyncio.run(main())
    nodes = tree.nodes
    assert nodes[spend["id"]].status == "interrupted" and "allowance is spent" in nodes[spend["id"]].error
    assert tree.halted["kind"] == "budget" and tree.halted["node"] == spend["id"]
    assert cancelled and isinstance(stop, BudgetExceeded), "the agent stops with its helper's stop"
    assert nodes[queued["id"]].status == "interrupted" and nodes[queued["id"]].started == 0.0, (
        "the queued helper never started")
    assert nodes[long["id"]].status == "interrupted", "its sibling ends with the agent"
    assert not later["ok"] and "stopped dispatching" in later["refused"]
    run_dir = tmp_path / "runs" / "run-t"
    assert len(_events(run_dir, "delegation_halted")) == 1
    assert cp["reason"] == "paused" and cp["finished"] == []
    assert set(cp["resumable"]) == {long["id"], queued["id"], spend["id"]}
    assert durable.checkpoint(run_dir) == cp
    [ev] = _events(run_dir, "delegation_checkpoint")
    assert set(ev["resumable"]) == set(cp["resumable"]) and ev["path"] == "delegations/tree.json"


# A helper refused for too little delegation allowance fails as not started, and the run
# goes on.
def test_too_little_left_for_a_helper_refuses_it_without_stopping_the_run(tmp_path):
    # Stand-in runner that raises BudgetExceeded for the delegation allowance.
    async def runner(tree, node, parent):
        raise BudgetExceeded("delegation", 1.0, 3.0, "USD", stage="build",
                             detail="the asking call has $0.01 of its $0.50 left")

    # Asks one helper, collects it, and asks another.
    # Returns: The tree, the result and the second answer.
    async def main():
        tree = _tree(tmp_path, runner)
        h = tree.offer(_parent())
        r = await asyncio.to_thread(tree.request, h, "something")
        res = await asyncio.to_thread(tree.results, h, [r["id"]])
        again = await asyncio.to_thread(tree.request, h, "something else")
        return tree, res, again

    tree, res, again = asyncio.run(main())
    assert res[0]["status"] == "failed" and "not started" in res[0]["error"]
    assert tree.halted is None and again["ok"]


# ------------------------------------------------------------------ resumes

# Runs a builder that asked three helpers: one finished, two still at work when the run
# was stopped.
# Returns: The origin run directory.
def _origin(root: Path):
    going: list[str] = []
    both = asyncio.Event()

    # Stand-in runner: the "finished part" answers with a finding; the others wait.
    async def runner(tree, node, parent):
        if node.task == "finished part":
            return {"report": "finished", "findings": ["src/a.py:3 is the bug"]}
        going.append(node.task)
        if len(going) == 2:
            both.set()
        await asyncio.sleep(60)
        return {"report": "never"}

    # Asks and collects the first helper, starts the other two, and closes the tree as
    # interrupted.
    async def main():
        tree = _tree(root, runner, run_id="run-origin")
        h = tree.offer(_parent("builder-1", round=1))
        a = await asyncio.to_thread(tree.request, h, "finished part")
        await asyncio.to_thread(tree.results, h, [a["id"]])
        await asyncio.to_thread(tree.request, h, "second part")
        await asyncio.to_thread(tree.request, h, "third part")
        await asyncio.wait_for(both.wait(), 10)          # both at work when the run stops
        await tree.close(reason="interrupted")
    asyncio.run(main())
    return root / "runs" / "run-origin"


# Two resumes of the same run at once each replay the finished helper and run each
# unfinished helper exactly once between them, the other taking its result.
def test_two_concurrent_resumes_run_each_unfinished_helper_once(tmp_path):
    origin = _origin(tmp_path)
    cp = durable.checkpoint(origin)
    assert [f["id"] for f in cp["finished"]] == ["d1"] and cp["resumable"] == ["d2", "d3"]
    ran: list[tuple[str, str]] = []
    lock = threading.Lock()

    # Runs one resume of the origin in its own event loop and stores what it asked and
    # got in out.
    def resume(run_id: str, out: dict) -> None:
        # Stand-in runner: records which resume ran which task.
        async def runner(tree, node, parent):
            with lock:
                ran.append((run_id, node.task))
            await asyncio.sleep(0.3)
            return {"report": f"{node.task} in {run_id}"}

        # Asks the three helpers again and collects them.
        async def main():
            tree = _tree(tmp_path, runner, run_id=run_id, replay_from=origin)
            h = tree.offer(_parent("builder-1", round=1))
            asked = [await asyncio.to_thread(tree.request, h, t)
                     for t in ("finished part", "second part", "third part")]
            res = await asyncio.to_thread(tree.results, h)
            out.update(asked=asked, res={r["id"]: r for r in res})
        asyncio.run(main())

    outs = {"run-r1": {}, "run-r2": {}}
    threads = [threading.Thread(target=resume, args=(r, o)) for r, o in outs.items()]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert sorted(t for _, t in ran) == ["second part", "third part"], ran
    for out in outs.values():
        assert [a["id"] for a in out["asked"]] == ["d1", "d2", "d3"], "ids carry over"
        assert all(a.get("duplicate") for a in out["asked"])
        assert out["res"]["d1"]["status"] == "replayed"
        assert out["res"]["d1"]["result"]["findings"] == ["src/a.py:3 is the bug"]
        assert {out["res"][i]["status"] for i in ("d2", "d3")} <= {"done", "replayed"}
    # Whichever ran a helper, the other took its result.
    for nid in ("d2", "d3"):
        assert sorted(o["res"][nid]["status"] for o in outs.values()) == ["done", "replayed"]


# A resumed agent's unfinished helpers are not restarted until it asks for them, another
# round's agent gets none, and asking one by id starts it.
def test_a_resumed_agent_does_not_restart_helpers_it_does_not_ask_for(tmp_path):
    origin = _origin(tmp_path)
    ran = []

    # Stand-in runner: records the task.
    async def runner(tree, node, parent):
        ran.append(node.task)
        return {"report": "ok"}

    # Reads both agents' results without waiting, then asks for d3 by id and closes the
    # tree.
    # Returns: Both agents' results, d3's result and the checkpoint.
    async def main():
        tree = _tree(tmp_path, runner, run_id="run-r", replay_from=origin)
        h = tree.offer(_parent("builder-1", round=1))
        other = tree.offer(_parent("builder-1", round=2))   # another round: not its helpers
        mine = await asyncio.to_thread(tree.results, h, [], wait=False)
        theirs = await asyncio.to_thread(tree.results, other, [], wait=False)
        # Asking for one helper by id starts it.
        third = await asyncio.to_thread(tree.results, h, ["d3"])
        cp = await tree.close(reason="ended")
        return mine, theirs, third, cp

    mine, theirs, third, cp = asyncio.run(main())
    assert theirs == []
    got = {r["id"]: r["status"] for r in mine}
    assert sorted(got) == ["d1", "d2", "d3"] and got["d1"] == "replayed", got
    # Results with no ids starts the agent's unfinished helpers too, and a started one may
    # have ended before the answer is made (the stand-in runner returns at once).
    started = {"queued", "admitted", "running", "done"}
    assert {got["d2"], got["d3"]} == {"resumable"} or {got["d2"], got["d3"]} <= started, got
    assert third[0]["status"] == "done"
    assert "third part" in ran
    assert "d1" in [f["id"] for f in cp["finished"]]


# ------------------------------------------------------------------ handoff

# A helper's brief holds its assignment, expected output, scope, required checks,
# findings, context, the accepted task and its base commit, and a reviewer's helper is
# told only the candidate's label; back to the parent, blockers and unfinished work stay
# whole while the bulk is capped.
def test_the_handoff_is_explicit_and_the_parent_keeps_every_blocker(tmp_path):
    node = dlg.Node("d4", "h", "builder-1", "", 1, "builder", "builder",
                    "Add a regression test for an empty list", "test_paginate.py uses pytest.",
                    [], "", "k", expected_output="The test, and whether it fails before the fix.",
                    scope=["test_paginate.py"], checks=["python -m pytest -q test_paginate.py"],
                    round=2, candidate_id="candidate-b")
    parent = _parent("builder-1", perms="builder", round=2)
    parent.brief = {"findings": "Revision instructions from round 1:\nRaise on per_page < 1.",
                    "base": "abc123def4567890"}
    msg, ident = handoff.brief(node, parent, Path("/w/tree-1"), accepted={
        "ticket_id": "T-1", "text": "# T-1\n\n## Notes\n\nattachment spec.pdf sha256 cd... "
                                    "excerpt: 'per_page must be positive'"},
        test_command="python -m pytest -q")
    for part in ("ASSIGNMENT d4 from the builder (builder-1, round 2)",
                 "EXPECTED OUTPUT:\nThe test, and whether it fails before the fix.",
                 "SCOPE: you may change only these paths", "- test_paginate.py",
                 "REQUIRED CHECKS", "- python -m pytest -q test_paginate.py",
                 "the run's test command: python -m pytest -q",
                 "FINDINGS THAT APPLY", "Raise on per_page < 1.",
                 "CONTEXT FROM THAT AGENT:\ntest_paginate.py uses pytest.",
                 "THE ACCEPTED TASK the whole run is for (T-1)", "excerpt: 'per_page must be positive'",
                 "at commit abc123def456", "WHERE YOU WORK: /w/tree-1"):
        assert part in msg, part
    assert "/w/tree-1" not in ident, "the conversation key does not depend on the run's paths"
    # A reviewer's helper is told the candidate's label and nothing about its author.
    rnode = dlg.Node("d5", "h", "security_reviewer of candidate-b", "", 1, "security_reviewer",
                     "reviewer", "Try an empty list", "", [], "", "k", candidate_id="candidate-b")
    rmsg, _ = handoff.brief(rnode, _parent("security_reviewer of candidate-b",
                                           role="security_reviewer", perms="reviewer"),
                            Path("/s/copy"), accepted={})
    assert "candidate candidate-b's review snapshot" in rmsg
    assert "SCOPE" not in rmsg and "FINDINGS" not in rmsg and "commit" not in rmsg
    # Back to the parent: blockers and unfinished work whole, the bulk capped.
    node.status = "done"
    node.out_of_scope = ["src/paginate.py"]
    node.result = {"report": "x" * 50_000, "findings": [f"finding {i} " + "y" * 3000
                                                        for i in range(200)],
                   "evidence": ["z" * 5000] * 100,
                   "incomplete": [f"part {i} is not done" for i in range(80)],
                   "uncertainties": ["whether per_page=0 is reachable"],
                   "tests": [{"command": "pytest -q", "outcome": "failed", "detail": "1 failed"}]}
    text = handoff.fit([node.view(full=False), node.view(full=True)])
    assert len(text) <= handoff.LIMIT
    views = json.loads(text)
    for v in views:
        assert len(v["result"]["incomplete"]) == 80
        assert v["result"]["uncertainties"] == ["whether per_page=0 is reachable"]
        assert v["result"]["tests"][0]["outcome"] == "failed"
        assert v["result"]["out_of_scope"] == ["src/paginate.py"]
        assert v["record"] == "delegations/d4.json"


# HelperOut asks for tests, unfinished work, uncertainties, evidence and changed files,
# and never the commit, which the harness records.
def test_a_helper_answers_with_tests_and_unfinished_work_and_the_harness_fills_its_commit():
    from harness.agents.schemas import HelperOut
    from harness.subscription.schema import strict

    props = HelperOut.model_json_schema()["properties"]
    assert {"tests", "incomplete", "uncertainties", "evidence", "changed_files"} <= set(props)
    assert "commit" not in props, "the commit is the harness's to record, not the model's"
    assert "commit" not in strict(HelperOut)["properties"]
    out = HelperOut.model_validate({"report": "r", "tests": [
        {"command": "pytest -q", "outcome": "passed"}], "incomplete": ["the docs"]})
    assert out.tests[0].outcome == "passed" and out.incomplete == ["the docs"]


# ------------------------------------------------------------------ integrity

# Returns: The requested and admitted audit events of one helper.
def _admitted(nid="d1", parent="builder-1", model="kimi/kimi-k3", billing="api", **kw):
    return [{"event": "delegation_requested", "node_id": nid, "parent": parent,
             "parent_role": "builder", "depth": 1, "task": "t"},
            {"event": "delegation_admitted", "node_id": nid, "permissions": "builder",
             "model": model, "route": model.split("/")[0], "builder_id": f"{parent}.{nid}",
             "parent": parent, "parent_role": "builder", "billing": billing,
             "billing_role": "builder", "round": 1, **kw}]


# Returns: A helper span for builder_id on model.
def _helper_span(builder_id="builder-1.d1", model="kimi/kimi-k3", **kw):
    return {"span_id": "s-" + builder_id, "stage": "build", "role": "helper",
            "builder_id": builder_id, "model": model, "outcome": "ok", "round": 1,
            "grant_id": "g", **kw}


# Returns: The integrity state the violations classify to.
def _classify(violations):
    from harness.decide import integrity

    return integrity.classify([{"invariant": v.invariant, "detail": v.detail}
                               for v in violations])["state"]


# The post-run delegation check passes matching helper calls and fails a missing,
# unknown, wrong-model, wrong-billing, unended or wrongly taken helper call; a recorded
# switch to the approved API model and a replayed helper pass.
def test_helper_calls_must_match_the_helpers_admitted():
    from harness.decide.postrun import check_delegation

    done = {"event": "delegation_finished", "node_id": "d1", "outcome": "done"}
    ok = check_delegation([*_admitted(), done], [_helper_span()])
    assert ok == []
    cases = {
        # A helper finished, but the only helper call is another one's.
        "missing": ([*_admitted(), done, *_admitted("d2"),
                     {"event": "delegation_finished", "node_id": "d2", "outcome": "failed"}],
                    [_helper_span("builder-1.d2")]),
        # A helper call no admitted helper accounts for.
        "unknown": ([*_admitted(), done], [_helper_span(), _helper_span("builder-9.d7")]),
        # On another model than it was admitted with, and no switch recorded.
        "model": ([*_admitted(), done], [_helper_span(model="openai/gpt-5.6-terra")]),
        # Admitted on a subscription account, billed to API keys.
        "billing": ([*_admitted(model="kimi-code/kimi-for-coding", billing="subscription"),
                     done], [_helper_span(model="kimi-code/kimi-for-coding")]),
        # Admitted, never ended.
        "unended": (_admitted(), [_helper_span()]),
        # Its work taken by a builder that did not ask for it.
        "taken": ([*_admitted(), done, {"event": "delegation_integrated", "node_id": "d1",
                                        "builder_id": "builder-2", "branch": "b"}],
                  [_helper_span()]),
    }
    for name, (audit, spans) in cases.items():
        v = check_delegation(audit, spans)
        assert v, name
        assert _classify(v) == "failed", (name, v)
    # A switch to the approved API model is not a mismatch.
    switched = [*_admitted(model="kimi-code/kimi-for-coding", billing="subscription"), done,
                {"event": "billing_transition", "billed_to": "api_fallback",
                 "model": "kimi/kimi-k3"}]
    assert check_delegation(switched, [_helper_span(model="kimi/kimi-k3")]) == []
    # Replayed from the run resumed: no call of its own is needed.
    replayed = [{"event": "delegation_requested", "node_id": "d1", "parent": "builder-1",
                 "parent_role": "builder", "depth": 1, "task": "t"},
                {"event": "delegation_finished", "node_id": "d1", "outcome": "replayed"}]
    assert check_delegation(replayed, []) == []


# A ChatGPT-plan builder's helper whose call went on API keys with no recorded switch
# fails as an unexpected billing route.
def test_a_plan_parent_s_helper_on_api_keys_is_an_unexpected_route():
    from harness.decide.postrun import check_subscription_calls

    audit = [{"event": "billing_routes", "policy": "chains", "chain_routes": [
                  {"agent": "builder-a", "model": "openai/gpt-5.5", "route": "chatgpt",
                   "kind": "plan"}]},
             *_admitted(model="openai/gpt-5.5", billing="subscription")]
    v, _ = check_subscription_calls([_helper_span(model="openai/gpt-5.5")], audit)
    assert [x.invariant for x in v] == ["unexpected-billing-route"]


# ------------------------------------------------------------------ roles and tools

# The reader roles that may delegate are exactly the listed ones, the browser and
# picture roles may not, and every role named is a Role.
def test_every_role_with_something_to_hand_on_may_ask():
    from harness.models import Role

    readers = {"rnd_compare", "spec", "planner", "synthesizer", "dependency_check",
               "escalation", "test_engineer"}
    assert {r for r, p in dlg.PERMISSIONS.items() if p == "reader"} == readers
    for role in ("browser_acceptance", "visual_inspector"):
        assert dlg.PERMISSIONS.get(role) is None, role
    assert set(dlg.PERMISSIONS) <= {r.value for r in Role}


# The SDK's own task and workflow tools are never allowed or held by any role's agent;
# only the harness's delegate is.
def test_the_sdk_s_own_delegation_tools_are_never_offered():
    import openhands.tools.task.definition
    import openhands.tools.workflow.definition  # noqa: F401
    from openhands.sdk import Conversation
    from openhands.sdk.tool.registry import list_registered_tools

    from harness.agents import roles
    from harness.agents.schemas import HelperOut
    from harness.config import ModelSpec
    from harness.models import Role
    from harness.subscription.plan_role import _placeholder_llm

    native = {"task", "task_tool_set", "workflow", "workflow_tool_set", "delegate",
              "DelegateTool"}
    registered = set(list_registered_tools())
    assert {"task", "workflow"} <= registered, "the SDK registers its own"
    assert not (native & roles.ALLOWED_TOOLS)
    spec = ModelSpec(model="kimi/kimi-k3", api_key_env="KIMI_API_KEY")
    cases = [(Role.BUILDER, None), (Role.SECURITY_REVIEWER, None), (Role.SYNTHESIZER, None),
             (Role.PLANNER, None), (Role.HELPER, "builder"), (Role.HELPER, "reader")]
    for role, perm in cases:
        agent = roles.build_agent(role=role, spec=spec, response_schema=HelperOut,
                                  usage_id=role.value, llm=_placeholder_llm(),
                                  delegation="dlg-test", permissions=perm)
        conv = Conversation(agent=agent, workspace=str(ROOT), max_iteration_per_run=1)
        try:
            conv._ensure_agent_ready()
            held = set(conv.agent.tools_map)
        finally:
            conv.close()
        assert "delegate" in held, (role, held)        # the harness's own, by its model-facing name
        assert not (held & (native - {"delegate"})), (role, held)
        assert {t.name for t in agent.tools} <= roles.ALLOWED_TOOLS
