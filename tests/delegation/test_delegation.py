# tests/delegation/test_delegation.py
# Purpose: Checks delegation basics: the tree's admission and refusal rules with a
#   stand-in runner, a builder and a reviewer delegating end to end through the
#   production path, a person's steering of helpers, the accepted task in a helper's
#   message, and that no harness tool type shares a class name with the SDK's.
# Used by: pytest (scripts/run_tests.py collects it).
#
# With a stand-in runner (no model): admission and refusal by each shared limit,
# the same assignment being the same helper, dependencies, cancellation of a
# whole subtree, and a resumed run taking a finished helper's result instead of
# running it again. End to end: a builder on the Kimi Platform (a local stand-in
# in Kimi's documented shape) asks for a helper with the real delegate tool; the
# helper runs as its own traced role, in its own worktree, under the path guard,
# on the same ledger; the builder takes its change with integrate.

from __future__ import annotations

import asyncio
import json
import subprocess
import time
from pathlib import Path

import pytest

from harness import delegation as dlg
from harness.record.audit import AuditLog
from tests.support.delegation_world import agent_for, declared_for, lead_of

ROOT = Path(__file__).resolve().parents[2]
KIMI = "kimi/kimi-k3"


# Minimal model spec on the Kimi Platform.
class _Spec:
    model = "kimi/kimi-k3"


# Returns: A builder Parent with reader permissions at depth, as the lead declared for the Kimi
#   Platform model (declared_for).
def _parent(depth=0, label="builder-x", node_id=""):
    return dlg.Parent(label=label, role="builder", stage="build", spec=_Spec(),
                      permissions="reader", depth=depth, node_id=node_id,
                      agent_id=agent_for(KIMI) if not node_id else "")


# Returns: The audit rows of run_dir whose event is name, or [] when there is no audit.
def _events(run_dir: Path, name: str) -> list[dict]:
    path = run_dir / "audit.jsonl"
    return [json.loads(ln) for ln in path.read_text().splitlines()
            if json.loads(ln).get("event") == name] if path.exists() else []


# Polls pred every 10 ms.
# Errors: AssertionError naming what when seconds pass.
async def _until(pred, what: str, seconds: float = 10.0) -> None:
    end = time.monotonic() + seconds
    while not pred():
        assert time.monotonic() < end, f"timed out waiting for {what}"
        await asyncio.sleep(0.01)


# Returns: A DelegationTree under tmp_path/runs/run-t with the stand-in runner, the given
#   declaration (default: the Kimi Platform lead, declared_for) and limits (defaults: depth 2,
#   3 helpers, concurrency 2).
def _tree(tmp_path, runner, agents=None, **limits):
    audit = AuditLog(tmp_path / "runs", "run-t")
    lim = dlg.Limits(enabled=True, **{"max_depth": 2, "max_children": 3, "concurrency": 2, **limits})
    return dlg.DelegationTree(lim, run_dir=tmp_path / "runs" / "run-t", audit=audit, runner=runner,
                              agents=agents if agents is not None else declared_for(KIMI))


# The same assignment is the same helper, a request over the helper limit and one on an
# unknown dependency are refused and recorded, and the admitted helpers finish.
def test_admission_follows_the_shared_limits_and_says_which_refused(tmp_path):
    # Stand-in runner that reports its task.
    async def runner(tree, node, parent):
        return {"report": f"did {node.task}"}

    # Makes the five requests and collects the results.
    # Returns: The tree, the answers and the results.
    async def main():
        tree = _tree(tmp_path, runner, max_children=2)
        h = tree.offer(_parent())
        a = await asyncio.to_thread(tree.request, h, "check the parser")
        same = await asyncio.to_thread(tree.request, h, "check the parser")
        b = await asyncio.to_thread(tree.request, h, "check the lexer")
        over = await asyncio.to_thread(tree.request, h, "check the printer")
        bad_dep = await asyncio.to_thread(tree.request, h, "x", "", ["d99"])
        res = await asyncio.to_thread(tree.results, h, [])
        return tree, a, same, b, over, bad_dep, res

    _, a, same, b, over, bad_dep, res = asyncio.run(main())
    assert a["ok"] and same["duplicate"] and same["id"] == a["id"], "the same ask is the same helper"
    assert b["ok"]
    assert not over["ok"] and "limit of 2 helpers" in over["refused"]
    assert not bad_dep["ok"]
    assert {r["status"] for r in res if r["id"] in (a["id"], b["id"])} == {"done"}
    run_dir = tmp_path / "runs" / "run-t"
    assert len(_events(run_dir, "delegation_refused")) == 2
    assert {e["node_id"] for e in _events(run_dir, "delegation_finished")} == {a["id"], b["id"]}


# An agent at the depth limit is not offered the tool.
def test_depth_is_limited_and_a_helper_at_the_limit_gets_no_tool(tmp_path):
    # Stand-in runner that answers.
    async def runner(tree, node, parent):
        return {"report": "ok"}

    # Offers a top-level agent and one at the limit.
    # Returns: Both offers.
    async def main():
        tree = _tree(tmp_path, runner, max_depth=1)
        top = tree.offer(_parent(depth=0))
        at_limit = tree.offer(_parent(depth=1, node_id="d1"))
        return top, at_limit

    top, at_limit = asyncio.run(main())
    assert top is not None and at_limit is None


# A helper that depends on another runs after it, and cancelling a running helper ends
# it and the helper it asked for itself as cancelled.
def test_dependencies_run_in_order_and_cancel_takes_the_subtree(tmp_path):
    order = []
    gate = asyncio.Event()
    below = {}

    # Stand-in runner: records the order; the "slow" task asks a helper of its own (which
    # waits on the gate too) and waits on the gate.
    async def runner(tree, node, parent):
        order.append(node.id)
        if node.task == "slow":
            sub = dlg.Parent(label="builder-x", role="builder", stage="build", spec=_Spec(),
                             permissions="reader", depth=node.depth, node_id=node.id)
            h = tree.offer(sub)
            assert h is not None, "the slow helper was not offered helpers of its own"
            below.update(await asyncio.to_thread(tree.request, h, "slow child"))
        if node.task in ("slow", "slow child"):
            await gate.wait()
        return {"report": node.task}

    # Runs the first helper, a dependent one and a slow one with a helper of its own, then
    # cancels the slow one.
    # Returns: The three answers, the cancel answer, the results and the tree.
    async def main():
        # The lead's reading helper leads reading helpers of its own.
        lead = agent_for(KIMI)
        chain = [{"route": "kimi", "model": KIMI}]
        nested = {lead: {"profile": "lead-builder", "parent": None, "chain": chain},
                  f"{lead}.r": {"profile": "lead-researcher", "parent": lead, "chain": chain},
                  f"{lead}.r.r": {"profile": "research-helper", "parent": f"{lead}.r",
                                  "chain": chain}}
        tree = _tree(tmp_path, runner, agents=nested, concurrency=3, max_children=4)
        h = tree.offer(_parent())
        first = await asyncio.to_thread(tree.request, h, "first")
        await asyncio.to_thread(tree.results, h, [first["id"]])
        second = await asyncio.to_thread(tree.request, h, "second", "", [first["id"]])
        slow = await asyncio.to_thread(tree.request, h, "slow")
        await _until(lambda: below.get("id") in order or tree.nodes[slow["id"]].status in dlg.TERMINAL,
                     "the slow helper's own helper to start")
        assert below.get("ok"), (below, tree.nodes[slow["id"]].status, tree.nodes[slow["id"]].error)
        cancelled = await asyncio.to_thread(tree.cancel, h, slow["id"])
        await _until(lambda: all(tree.nodes[i].status in dlg.TERMINAL
                                 for i in (slow["id"], second["id"], below["id"])),
                     "the helpers to end")
        res = {r["id"]: r for r in await asyncio.to_thread(tree.results, h, [], wait=False)}
        return first, second, slow, cancelled, res, tree

    first, second, slow, cancelled, res, tree = asyncio.run(main())
    assert order.index(first["id"]) < order.index(second["id"])
    assert cancelled["ok"] and res[slow["id"]]["status"] == "cancelled"
    assert below["ok"] and tree.nodes[below["id"]].parent_node == slow["id"]
    assert tree.nodes[below["id"]].status == "cancelled", "the cancel left the helper's own helper"
    assert res[second["id"]]["status"] == "done"


# A resumed run takes a finished helper's result as replayed instead of running it
# again.
def test_a_resumed_run_takes_a_finished_helper_instead_of_running_it(tmp_path):
    ran = []

    # Stand-in runner: records the helper id.
    async def runner(tree, node, parent):
        ran.append(node.id)
        return {"report": "found it"}

    # Runs and collects one helper in the origin run.
    async def first():
        tree = _tree(tmp_path / "origin", runner)
        h = tree.offer(_parent())
        r = await asyncio.to_thread(tree.request, h, "find the bug")
        await asyncio.to_thread(tree.results, h, [r["id"]])

    asyncio.run(first())
    assert ran == ["d1"]

    # Asks for the same helper in a resumed run.
    # Returns: The results.
    async def resumed():
        audit = AuditLog(tmp_path / "runs", "run-r")
        tree = dlg.DelegationTree(dlg.Limits(enabled=True), run_dir=tmp_path / "runs" / "run-r",
                                  audit=audit, runner=runner,
                                  replay_from=tmp_path / "origin" / "runs" / "run-t",
                                  agents=declared_for(KIMI))
        h = tree.offer(_parent())
        r = await asyncio.to_thread(tree.request, h, "find the bug")
        return await asyncio.to_thread(tree.results, h, [r["id"]])

    res = asyncio.run(resumed())
    assert ran == ["d1"], "the finished helper was not run again"
    assert res[0]["status"] == "replayed" and res[0]["result"]["report"] == "found it"


# With delegation disabled nothing is offered.
def test_disabled_delegation_offers_nothing(tmp_path):
    # Returns: The offer on a disabled tree.
    async def main():
        tree = dlg.DelegationTree(dlg.Limits(enabled=False), run_dir=None,
                                  agents=declared_for(KIMI))
        return tree.offer(_parent())

    assert asyncio.run(main()) is None


# ------------------------------------------------------------------ end to end

# Runs git in cwd.
# Returns: Its stripped stdout.
# Errors: subprocess.CalledProcessError when git fails.
def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


# Function-scoped fixture: the Kimi Platform stand-in as the proxy's upstream with its
# key; shut down afterwards.
@pytest.fixture
def kimi(monkeypatch):
    from harness.runtime import credentials
    from harness.runtime import proxy as proxy_mod
    from tests.support import kimi_standin

    srv = kimi_standin.start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi", srv.base + "/v1")
    monkeypatch.setitem(credentials._SECRETS, "KIMI_API_KEY", kimi_standin.PLATFORM_KEY)
    yield srv
    srv.shutdown()


# A Kimi builder delegates through the real tool, the helper's change is integrated with
# its lineage in the commit, the path guard checked its tools, and the ledger charges
# both roles.
def test_a_builder_delegates_and_integrates_through_the_real_path(kimi, tmp_path, config):
    from harness.runtime import confine, sandbox

    if not sandbox.available()[0] or confine.abi() < 6:
        pytest.skip("the confined shell needs bubblewrap and Landlock ABI 6")
    from harness.agents import sdk_stages
    from harness.agents.schemas import BuilderOut
    from harness.config import ModelSpec
    from harness.models import Role
    from harness.record import prices
    from harness.record.budget import Ledger
    from harness.runtime import git_ops
    from harness.runtime import proxy as proxy_mod

    repo = tmp_path / "copy"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "app.py").write_text("print('hi')\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    wt = git_ops.create_worktree(repo=repo, root=repo / ".haskap-worktrees",
                                 branch="harness/run-d/aaaaaaaaaa", base_ref="HEAD")
    run_id = "run-d"
    runs = tmp_path / "runs"
    config = config.model_copy(update={"repo_path": repo, "runs_root": runs})
    ledger = Ledger(run_usd_ceiling=3.0, envelope_usd=3.0,
                    stage_usd_ceilings={"build": 3.0}, prices=prices.snapshot_for(["kimi/kimi-k3"]))
    audit = AuditLog(runs, run_id)
    kimi.replies = [
        {"tool_call": ("delegate", {"operation": "assign", "task": "Create notes.txt saying hello",
                                    "context": "Use the shell.", "wait": True})},
        {"tool_call": ("terminal", {"command": "echo hello > notes.txt"})},
        {"tool_call": ("finish", {"message": "done", "report": "created notes.txt",
                                  "changed_files": ["notes.txt"]})},
        {"tool_call": ("delegate", {"operation": "integrate", "id": "d1"})},
        {"tool_call": ("finish", {"message": "done", "implemented": True, "no_change_needed": False,
                                  "abstain_reason": "", "blocked_reason": "",
                                  "what_changed": "notes.txt from a helper", "test_added": "",
                                  "unrelated_observations": []})},
    ]
    spec = ModelSpec(model="kimi/kimi-k3", api_key_env="KIMI_API_KEY", temperature=1.0,
                     max_output_tokens=4000, num_retries=0)

    # Runs the builder's traced role with the delegation tree set, inside the egress
    # proxy.
    # Returns: The result of run_traced_role.
    async def go():
        tok = dlg.TREE.set(dlg.DelegationTree(
            dlg.Limits(enabled=True, max_depth=1, max_children=2, concurrency=1),
            run_dir=runs / run_id, audit=audit, agents=lead_of("builder-kimi", KIMI)))
        try:
            with proxy_mod.egress(runs_root=runs, run_id=run_id, ledger=ledger):
                return await sdk_stages.run_traced_role(
                    stage="build", tracer=None, ledger=ledger, run_id=run_id, audit=audit,
                    ticket_id="T-1", builder_id="builder-kimi", round=1,
                    role=Role.BUILDER, spec=spec, message="Add notes.", response_schema=BuilderOut,
                    config=config, config_path=ROOT / "config/pipeline.yaml", workspace=wt.path,
                    hook_log=(runs / run_id / "hooks.jsonl").resolve())
        finally:
            dlg.TREE.reset(tok)

    out, _ = asyncio.run(go())
    assert out is not None and out.implemented
    assert (wt.path / "notes.txt").read_text().strip() == "hello", "the helper's change was integrated"
    run_dir = runs / run_id
    admitted = _events(run_dir, "delegation_admitted")[0]
    assert admitted["permissions"] == "builder" and admitted["model"] == "kimi/kimi-k3"
    fin = _events(run_dir, "delegation_finished")[0]
    assert fin["outcome"] == "done" and "notes.txt" in fin["changed_files"]
    integ = _events(run_dir, "delegation_integrated")[0]
    assert integ["builder_id"] == "builder-kimi" and integ["conflicts"] == []
    started = [e for e in _events(run_dir, "role_started") if e["role"] == "helper"]
    assert started and started[0]["builder_id"] == "builder-kimi.d1"
    log = _git(repo, "log", "--all", "--format=%B")
    assert "Haskap-Delegation: d1" in log, "the helper's commit carries its lineage"
    hooks = [json.loads(ln) for ln in (run_dir / "hooks.jsonl").read_text().splitlines()]
    assert any(h.get("role") == "helper" for h in hooks), "the guard checked the helper's tools"
    rows = [json.loads(ln) for ln in (run_dir / "proxy.jsonl").read_text().splitlines()]
    assert ledger.usd == pytest.approx(sum(r["calculated_usd"] or 0 for r in rows), rel=1e-6)
    assert {r["role"] for r in rows} == {"builder", "helper"}


# A reviewer's helper may run and change things in a private copy of the snapshot, while
# the reviewer's snapshot is untouched and the helper records no verdict.
def test_a_reviewer_s_helper_works_on_its_own_copy_and_never_on_the_candidate(kimi, tmp_path,
                                                                              config):
    from harness.runtime import confine, sandbox

    if not sandbox.available()[0] or confine.abi() < 6:
        pytest.skip("the confined shell needs bubblewrap and Landlock ABI 6")
    from harness.agents import sdk_stages
    from harness.agents.schemas import VerdictOut
    from harness.config import ModelSpec
    from harness.models import Role
    from harness.record import prices
    from harness.record.budget import Ledger
    from harness.runtime import proxy as proxy_mod

    snap = tmp_path / "snapshots" / "candidate-a-security"
    snap.mkdir(parents=True)
    (snap / "app.py").write_text("def total(xs):\n    return sum(xs)\n")
    before = (snap / "app.py").read_bytes()
    runs = tmp_path / "runs"
    config = config.model_copy(update={"runs_root": runs})
    ledger = Ledger(run_usd_ceiling=3.0, envelope_usd=3.0,
                    stage_usd_ceilings={"review": 3.0}, prices=prices.snapshot_for(["kimi/kimi-k3"]))
    audit = AuditLog(runs, "run-r")
    kimi.replies = [
        {"tool_call": ("delegate", {"operation": "assign", "task": "Try an empty list",
                                    "context": "Run total([]) and report.", "wait": True})},
        {"tool_call": ("terminal", {"command": "echo probe > probe.txt && echo edited >> app.py"})},
        {"tool_call": ("finish", {"message": "done", "report": "total([]) returns 0",
                                  "evidence": ["python3 -c ..."]})},
        {"tool_call": ("finish", {"message": "done", "verdict": "pass", "reasoning": "fine",
                                  "findings": [], "checked": ["empty input"], "evidence_claim": "",
                                  "evidence_test_path": "", "evidence_command": "",
                                  "evidence_observed": "", "evidence_test_source": "",
                                  "test_changes": [], "injection_attempt_detected": False})},
    ]
    spec = ModelSpec(model="kimi/kimi-k3", api_key_env="KIMI_API_KEY", temperature=1.0,
                     max_output_tokens=4000, num_retries=0)

    # Runs the reviewer's traced role with the delegation tree set, inside the egress
    # proxy.
    # Returns: The result of run_traced_role.
    async def go():
        tok = dlg.TREE.set(dlg.DelegationTree(
            dlg.Limits(enabled=True, max_depth=1, max_children=2, concurrency=1),
            run_dir=runs / "run-r", audit=audit,
            agents=lead_of("security-reviewer", KIMI, "lead-reviewer")))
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
    admitted = _events(runs / "run-r", "delegation_admitted")[0]
    copy = Path(admitted["workspace"])
    assert admitted["permissions"] == "reviewer" and copy != snap
    assert (copy / "probe.txt").exists() and b"edited" in (copy / "app.py").read_bytes()
    assert not (snap / "probe.txt").exists() and (snap / "app.py").read_bytes() == before
    assert _events(runs / "run-r", "verdict") == [], "a helper records no verdict"


# Steering stops one helper, redirects another with its reason, adds a note to the
# agents' preface, and records a scope change as needing approval; an empty note is
# refused.
def test_a_person_can_stop_or_redirect_a_helper_and_leave_a_note(tmp_path):
    from harness.delegation import steering

    gate = asyncio.Event()

    # Stand-in runner that waits on a gate.
    async def runner(tree, node, parent):
        await gate.wait()
        return {"report": "never"}

    # Starts two helpers, applies four steering entries, and waits for the helpers to
    # end.
    # Returns: The tree, the steering, and the two answers.
    async def main():
        tree = _tree(tmp_path, runner)
        audit = tree.audit
        h = tree.offer(_parent())
        a = await asyncio.to_thread(tree.request, h, "long investigation")
        b = await asyncio.to_thread(tree.request, h, "second investigation")
        st = steering.Steering(tmp_path / "runs" / "run-t", tree=tree, audit=audit)
        steering.append(st.run_dir, "stop_helper", node_id=a["id"])
        steering.append(st.run_dir, "redirect_helper", node_id=b["id"],
                        text="look at the parser instead")
        steering.append(st.run_dir, "note", text="the tests are flaky on CI; ignore that")
        steering.append(st.run_dir, "revision", text="also add a CLI flag")
        st.apply_new()
        await _until(lambda: all(tree.nodes[i].status in dlg.TERMINAL for i in (a["id"], b["id"])),
                     "the stopped and redirected helpers to end")
        return tree, st, a, b

    tree, st, a, b = asyncio.run(main())
    assert tree.nodes[a["id"]].status == "cancelled"
    assert tree.nodes[b["id"]].status == "cancelled"
    assert "look at the parser instead" in tree.nodes[b["id"]].error
    assert "flaky on CI" in st.preface()
    applied = _events(tmp_path / "runs" / "run-t", "steering_applied")
    assert [e["action"] for e in applied] == ["stop_helper", "redirect_helper", "note", "revision"]
    assert "needs approval" in applied[-1]["outcome"], "a scope change is never applied from here"
    with pytest.raises(ValueError):
        steering.append(st.run_dir, "note", text="  ")


# A helper's message holds the accepted task, and its admission record names the task
# and its digest.
def test_a_helper_is_given_the_accepted_task_and_its_admission_names_it(tmp_path, monkeypatch):
    from harness.agents import sdk_stages
    from harness.agents.schemas import HelperOut

    seen = {}

    # Records the role call's arguments and answers.
    async def fake(**kw):
        seen.update(kw)
        return HelperOut(report="read it"), None

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake)

    # Asks one helper on a tree with an accepted task and collects it.
    # Returns: The answer.
    async def main():
        tree = _tree(tmp_path, None)
        # The helper template's model settings (its chain's one model).
        tree.spec_for = lambda model, role: _Spec()
        tree.accepted = {"ticket_id": "T-7", "sha256": "ab" * 32,
                         "text": "# T-7: Fix the total\n\n## Notes\n\nattachment spec.pdf sha256 cd..."}
        parent = dlg.Parent(label="builder-a", role="builder", stage="build", spec=_Spec(),
                            permissions="reader", workspace=tmp_path, agent_id=agent_for(KIMI),
                            call={"tracer": None, "ledger": None, "run_id": "run-t", "audit": None,
                                  "config": None, "config_path": None, "hook_log": None})
        h = tree.offer(parent)
        out = await asyncio.to_thread(tree.request, h, "check the parser")
        await asyncio.to_thread(tree.results, h, [out["id"]])
        return out

    out = asyncio.run(main())
    assert out["ok"], out
    assert "THE ACCEPTED TASK the whole run is for (T-7)" in seen["message"]
    assert "attachment spec.pdf sha256" in seen["message"]
    admitted = _events(tmp_path / "runs" / "run-t", "delegation_admitted")[0]
    assert admitted["ticket_id"] == "T-7" and admitted["ticket_sha256"] == "ab" * 32


# No two SDK or harness Action or Observation classes share a class name, because the
# SDK reads stored conversations back by class name and a clash makes them unreadable,
# so a resume would pay again for finished calls.
def test_harness_tool_types_never_share_a_name_with_the_sdk_s():
    import contextlib
    import importlib
    import pkgutil

    import openhands.tools
    from openhands.sdk.tool.schema import Action, Observation

    for m in pkgutil.walk_packages(openhands.tools.__path__, "openhands.tools."):
        with contextlib.suppress(Exception):   # optional extras: their classes are not loaded
            importlib.import_module(m.name)
    import harness.agents.browser_tool
    import harness.agents.closer_view_tool
    import harness.agents.confined_tools
    import harness.delegation.tool
    import harness.research.tools  # noqa: F401

    # Yields every subclass of cls, recursively.
    def every(cls):
        for sub in cls.__subclasses__():
            yield sub
            yield from every(sub)

    for base in (Action, Observation):
        names: dict[str, set[str]] = {}
        for sub in every(base):
            names.setdefault(sub.__name__, set()).add(sub.__module__)
        dup = {n: m for n, m in names.items() if len(m) > 1}
        assert not dup, f"{base.__name__} classes sharing a name: {dup}"
