# tests/delegation/test_delegation_reliability.py
# Purpose: Checks delegation when things go wrong: a helper that never answers, a run
#   that stops or pauses with helpers at work, and two processes resuming one run.
# Used by: pytest (scripts/run_tests.py collects it); tests/support/prelive.py indexes
#   its tests for make test-prelive.
#
# An unresponsive helper: the agent's wait ends when the agent is interrupted;
# the run's stop and time limit end it within a stated time; one that ignores
# its stop is given up on after STOP_WAIT_SECONDS and recorded so; its work so
# far is kept and never merged; nothing it started is left running. A pause
# anywhere (a spending stop, a plan limit, the person's stop): nothing new is
# dispatched in any branch, top-level roles included, while calls already sent
# settle and are accounted, and the checkpoint says so. Two resumes of one
# stopped run in two processes: each unfinished helper runs once, the other
# process waits and takes its result, and a resume that dies holding a helper
# hands it to the other. Tree-level tests use a stand-in runner on real threads
# and event loops; the real path runs on the local Kimi stand-in, as in
# tests/delegation/test_delegation.py.

from __future__ import annotations

import asyncio
import contextlib
import json
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from harness import delegation as dlg
from harness.delegation import durable
from harness.record.budget import BudgetExceeded, Ledger
from tests.delegation.test_delegation_engine import _events, _origin, _parent, _tree

ROOT = Path(__file__).resolve().parents[2]


# ------------------------------------------------------------------ an unresponsive helper

# The delegate tool's wait for a helper ends within seconds when the conversation is
# interrupted, while the helper is still at work, and the helper ends interrupted with
# its agent.
def test_an_agent_s_wait_for_its_helpers_ends_when_it_is_interrupted(tmp_path):
    from harness.delegation.tool import HaskapDelegateExecutor

    gate = threading.Event()

    # Stand-in runner that waits on a gate.
    async def runner(tree, node, parent):
        await asyncio.to_thread(gate.wait, 30)
        return {"report": "late"}

    # Starts a helper, waits for it in a thread, interrupts the executor and times the
    # end of the wait.
    # Returns: The results, the time taken and the helper's status.
    async def main():
        tree = _tree(tmp_path, runner)
        h = tree.offer(_parent())
        r = await asyncio.to_thread(tree.request, h, "never answers")
        waiting = asyncio.ensure_future(asyncio.to_thread(tree.results, h, [r["id"]]))
        await asyncio.sleep(0.3)
        assert not waiting.done()
        t0 = time.monotonic()
        HaskapDelegateExecutor(h).interrupt()
        got = await asyncio.wait_for(waiting, 5)
        took = time.monotonic() - t0
        gate.set()
        await tree.end(h, asyncio.CancelledError())
        return got, took, tree.nodes[r["id"]].status

    got, took, status = asyncio.run(main())
    assert took < 2.0, took
    assert got[0]["status"] in ("admitted", "running"), "the wait ended, not the helper"
    assert status == "interrupted"


# A helper that ignores its cancel is given up on after STOP_WAIT_SECONDS (shortened)
# and recorded as interrupted and outstanding, and its late end changes nothing
# recorded.
def test_a_helper_that_ignores_its_stop_is_given_up_on_and_recorded(tmp_path, monkeypatch):
    monkeypatch.setattr(dlg, "STOP_WAIT_SECONDS", 0.5)
    release, started = threading.Event(), threading.Event()

    # Stand-in runner that swallows cancellation until released.
    async def runner(tree, node, parent):
        started.set()
        while not release.is_set():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.sleep(0.05)
        return {"report": "too late"}

    # Starts the helper, closes the tree, and times the close.
    # Returns: The tree, the helper id, the checkpoint, the time taken and the durable
    #   record.
    async def main():
        tree = _tree(tmp_path, runner)
        h = tree.offer(_parent())
        r = await asyncio.to_thread(tree.request, h, "deaf to its stop")
        assert await asyncio.to_thread(started.wait, 10), "the helper never started"
        t0 = time.monotonic()
        cp = await tree.close(reason="interrupted")
        took = time.monotonic() - t0
        on_disk = durable.read(tree.run_dir)
        release.set()
        task = tree.nodes[r["id"]].task_ref
        with contextlib.suppress(BaseException):
            await asyncio.wait_for(task, 5)
        return tree, r["id"], cp, took, on_disk

    tree, nid, cp, took, on_disk = asyncio.run(main())
    assert 0.4 <= took < 3.0, took
    [n] = on_disk["nodes"]
    assert n["status"] == "interrupted" and n["outstanding"], n
    assert "did not stop within" in n["error"], n["error"]
    assert cp["resumable"] == [nid] and cp["remaining"][0]["outstanding"]
    assert durable.checkpoint(tree.run_dir) == cp
    # Its late end changes nothing recorded: it stays interrupted.
    assert durable.read(tree.run_dir)["nodes"][0]["status"] == "interrupted"
    [fin] = _events(tree.run_dir, "delegation_finished")
    assert fin["outcome"] == "interrupted"


# A working helper whose call never returns ends failed at the run's deadline, and its
# agent is told.
def test_a_helper_is_ended_by_the_run_s_time_limit(tmp_path):
    from harness.record.deadline import Deadline

    # Stand-in runner that sleeps for an hour.
    async def runner(tree, node, parent):
        await asyncio.sleep(3600)
        return {"report": "never"}

    # Starts the helper under a one-second deadline and waits for its result.
    # Returns: The results and the time taken.
    async def main():
        tree = _tree(tmp_path, runner)
        tree.deadline = Deadline(1.0)
        h = tree.offer(_parent())
        r = await asyncio.to_thread(tree.request, h, "never answers")
        t0 = time.monotonic()
        res = await asyncio.to_thread(tree.results, h, [r["id"]], timeout=30)
        return res, time.monotonic() - t0

    res, took = asyncio.run(main())
    assert took < 5.0, took
    assert res[0]["status"] == "failed" and "time limit" in res[0]["error"], res


# ------------------------------------------------------------------ the real path

# Runs git in cwd.
# Returns: Its stripped stdout.
# Errors: subprocess.CalledProcessError when git fails.
def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


# Function-scoped fixture: the Kimi Platform stand-in as the proxy's upstream with its
# key and a release event for held answers; shut down afterwards.
@pytest.fixture
def kimi(monkeypatch):
    from harness.runtime import credentials
    from harness.runtime import proxy as proxy_mod
    from tests.support import kimi_standin

    srv = kimi_standin.start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi", srv.base + "/v1")
    monkeypatch.setitem(credentials._SECRETS, "KIMI_API_KEY", kimi_standin.PLATFORM_KEY)
    srv.release = threading.Event()
    yield srv
    srv.release.set()
    srv.shutdown()


# Returns: A Kimi stand-in script in which the builder delegates, and the helper writes
#   a file and then its next request is held until released.
def _hung_helper_script(srv, hung: threading.Event):
    # Returns: The scripted reply for the builder or the helper (holding the helper's
    #   second request).
    def script(body):
        text = json.dumps(body.get("messages") or [])
        acted = sum(1 for m in body.get("messages") or [] if m.get("role") == "tool")
        if "ASSIGNMENT d1" in text:
            if not acted:
                return {"tool_call": ("terminal", {"command": "echo partial > notes.txt"})}
            hung.set()
            srv.release.wait(120)
            return {"tool_call": ("finish", {"message": "done", "report": "too late"})}
        if not acted:
            return {"tool_call": ("delegate", {"operation": "assign", "task": "Create notes.txt",
                                               "context": "Use the shell.", "wait": True})}
        return {"tool_call": ("finish", {"message": "done", "implemented": False,
                                         "no_change_needed": False, "abstain_reason": "",
                                         "blocked_reason": "its helper did not finish",
                                         "what_changed": "", "test_added": "",
                                         "unrelated_observations": []})}
    return script


# Returns: The proxy's request threads still alive.
def _proxy_threads(proxy) -> list[threading.Thread]:
    return [t for t in threading.enumerate()
            if getattr(getattr(t, "_target", None), "__self__", None) is proxy._server]


# On the real path a helper whose request is never answered ends within seconds of the
# stop or the deadline, its change committed on its own branch and never merged, its
# call settled with the unanswered request counted, and nothing left running.
@pytest.mark.parametrize("how", ["stop", "time_limit"])
def test_a_helper_whose_model_never_answers_is_ended_with_its_work_kept(kimi, tmp_path, config,
                                                                        how):
    from harness.runtime import confine, sandbox

    if not sandbox.available()[0] or confine.abi() < 6:
        pytest.skip("the confined shell needs bubblewrap and Landlock ABI 6")
    from harness.agents import sdk_stages
    from harness.agents.schemas import BuilderOut
    from harness.config import ModelSpec
    from harness.models import Role
    from harness.record import prices
    from harness.record.audit import AuditLog
    from harness.record.deadline import Deadline
    from harness.runtime import git_ops
    from harness.runtime import proxy as proxy_mod
    from tests.support import procs

    repo = tmp_path / "copy"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "app.py").write_text("print('hi')\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    wt = git_ops.create_worktree(repo=repo, root=repo / ".haskap-worktrees",
                                 branch="harness/run-h/aaaaaaaaaa", base_ref="HEAD")
    run_id, runs = "run-h", tmp_path / "runs"
    config = config.model_copy(update={"repo_path": repo, "runs_root": runs})
    ledger = Ledger(run_usd_ceiling=3.0, envelope_usd=3.0,
                    stage_usd_ceilings={"build": 3.0}, prices=prices.snapshot_for(["kimi/kimi-k3"]))
    audit = AuditLog(runs, run_id)
    hung = threading.Event()
    kimi.script = _hung_helper_script(kimi, hung)
    spec = ModelSpec(model="kimi/kimi-k3", api_key_env="KIMI_API_KEY", temperature=1.0,
                     max_output_tokens=4000, num_retries=0)
    before = procs.descendants()
    seen = {}

    # Runs the builder until the helper's request is held, then cancels it or lets the
    # deadline pass, and closes the tree.
    async def main():
        from tests.support.delegation_world import lead_of

        tree = dlg.DelegationTree(
            dlg.Limits(enabled=True, max_depth=1, max_children=2, concurrency=1),
            run_dir=runs / run_id, audit=audit,
            deadline=Deadline(8.0) if how == "time_limit" else None,
            agents=lead_of("builder-kimi", "kimi/kimi-k3"))
        tok = dlg.TREE.set(tree)
        try:
            with proxy_mod.egress(runs_root=runs, run_id=run_id, ledger=ledger) as proxy:
                seen["proxy"] = proxy
                role = asyncio.ensure_future(sdk_stages.run_traced_role(
                    stage="build", tracer=None, ledger=ledger, run_id=run_id, audit=audit,
                    ticket_id="T-1", builder_id="builder-kimi", round=1,
                    role=Role.BUILDER, spec=spec, message="Add notes.",
                    response_schema=BuilderOut, config=config,
                    config_path=ROOT / "config/pipeline.yaml", workspace=wt.path,
                    hook_log=(runs / run_id / "hooks.jsonl").resolve()))
                assert await asyncio.to_thread(hung.wait, 60), "the helper's request was held"
                t0 = time.monotonic()
                if how == "stop":
                    role.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await asyncio.wait_for(role, 60)
                    seen["outcome"] = "cancelled"
                else:
                    out, _ = await asyncio.wait_for(role, 60)
                    seen["outcome"] = out
                    seen["past_deadline"] = -tree.deadline.remaining()
                seen["took"] = time.monotonic() - t0
                seen["cp"] = await tree.close(
                    reason="interrupted" if how == "stop" else "ended", ledger=ledger)
            seen["after_stop"] = time.monotonic()
        finally:
            dlg.TREE.reset(tok)

    asyncio.run(main())
    # Ended in seconds after the stop, or after the deadline (8 s from the
    # start), not at the role's 90-minute ceiling.
    if how == "stop":
        assert seen["took"] < 5, seen["took"]
    else:
        assert 0 <= seen["past_deadline"] < 5, seen["past_deadline"]
    [n] = durable.read(runs / run_id)["nodes"]
    if how == "stop":
        assert seen["outcome"] == "cancelled"
        assert n["status"] == "interrupted", n
    else:
        assert seen["outcome"] is not None and not seen["outcome"].implemented
        assert n["status"] == "failed" and "time limit" in n["error"], n
    # What it reached: committed on its own branch, in its record, never merged.
    assert n["tip"] and "notes.txt" in n["changed_files"] and not n["integrated"], n
    record = json.loads((runs / run_id / n["record"]).read_text())
    assert "+partial" in record["patch"]
    msg = _git(repo, "log", "-1", "--format=%B", n["tip"])
    assert f"Haskap-Delegation: {n['id']} (interrupted)" in msg
    assert not (wt.path / "notes.txt").exists(), "nothing was merged into the builder's work"
    assert not _events(runs / run_id, "delegation_integrated")
    cp = seen["cp"]
    assert cp["resumable"] == [n["id"]] and cp["remaining"][0]["partial"]["commit"] == n["tip"]
    # Its call is settled: no hold or reservation left, the unanswered request
    # counted at its reservation, and the checkpoint has no open call.
    assert not ledger.holds and not ledger.inflight
    assert cp["outstanding"] == {"calls": [], "reserved_usd": 0.0, "held_usd": 0.0}
    charged = [e for e in _events(runs / run_id, "call_charged") if e["role"] == "helper"]
    assert len(charged) == 1 and charged[0]["calculated_usd"] > 0, charged
    # Nothing outlived the run: the held request's thread was ended with the
    # proxy (and recorded), and no tool process or sandbox is left.
    assert _proxy_threads(seen["proxy"]) == [], "a request thread outlived the run"
    rows = [json.loads(x) for x in (runs / run_id / "proxy.jsonl").read_text().splitlines()]
    assert [r["role"] for r in rows if r["status"] != 200] == ["helper"], rows
    # Ending is not instant on a busy machine: what is still exiting is given
    # a few seconds; anything left after them outlived the run.
    stop = time.monotonic() + 10
    while procs.descendants() - before and time.monotonic() < stop:
        time.sleep(0.1)
    assert procs.descendants() - before == set(), procs.started_here()


# ------------------------------------------------------------------ a pause stops all dispatch

# After one agent's helper hits a spending stop, no waiting helper or new request starts
# anywhere, while another agent's in-flight helper finishes, is charged, and is listed
# finished with no call open.
def test_after_a_pause_nothing_new_is_dispatched_and_running_calls_settle(tmp_path):
    ledger = Ledger(run_usd_ceiling=10.0, envelope_usd=10.0,
                    stage_usd_ceilings={"build": 10.0})
    in_flight, answer = threading.Event(), threading.Event()
    started: list[tuple[str, float]] = []
    lock = threading.Lock()

    # Stand-in runner: "spend" raises BudgetExceeded; others admit, reserve and settle a
    # ledger call around a held answer.
    async def runner(tree, node, parent):
        with lock:
            started.append((node.task, time.time()))
        if node.task == "spend":
            raise BudgetExceeded("run", 10.0, 10.0, "USD", stage="build",
                                 detail="the run's working allowance is spent")
        hold = ledger.admit(call_id=f"call-{node.id}", stage="build", role="helper",
                            model="kimi/kimi-k3", builder_id=node.builder_id)
        dlg.note_call(hold.call_id)
        ledger.reserve_request(call_id=hold.call_id, request_id=f"req-{node.id}",
                               input_usd=0.01, output_rate=0.0, requested=100, minimum=1)
        in_flight.set()
        await asyncio.to_thread(answer.wait, 30)
        ledger.request_done(hold.call_id, f"req-{node.id}", 0.004)
        ledger.settle(hold.call_id, cost=0.004, tokens=120, outcome="ok")
        return {"report": f"{node.task}: done"}

    # Starts B's long helper and its dependant, triggers A's spending stop, sends C's
    # burst, then releases and closes.
    # Returns: The tree, the answers, the results, the halt time and the checkpoint.
    async def main():
        tree = _tree(tmp_path, runner, concurrency=4, max_children=20)
        a, b, c = _parent("builder-a"), _parent("builder-b"), _parent("builder-c")
        ha, hb, hc = tree.offer(a), tree.offer(b), tree.offer(c)
        a.call_task = asyncio.ensure_future(asyncio.sleep(60))
        running = await asyncio.to_thread(tree.request, hb, "long")
        await asyncio.to_thread(in_flight.wait, 10)
        waiting = await asyncio.to_thread(tree.request, hb, "after it", "", [running["id"]])
        spend = await asyncio.to_thread(tree.request, ha, "spend")
        await asyncio.to_thread(tree.results, ha, [spend["id"]])
        halted_at = tree.halted["at"]
        burst = await asyncio.gather(*[asyncio.to_thread(tree.request, hc, f"more {i}")
                                       for i in range(8)])
        answer.set()
        res = await asyncio.to_thread(tree.results, hb, [running["id"]], timeout=10)
        for h in (ha, hb, hc):
            await tree.end(h, tree.stop_for(h))
        cp = await tree.close(reason="paused", ledger=ledger)
        return tree, running, waiting, spend, burst, res, halted_at, cp

    tree, running, waiting, spend, burst, res, halted_at, cp = asyncio.run(main())
    assert tree.halted["kind"] == "budget"
    assert [t for t, at in started if at >= halted_at] == [], started
    assert {t for t, _ in started} == {"long", "spend"}
    assert all(not r["ok"] and "stopped dispatching" in r["refused"] for r in burst), burst
    assert tree.nodes[waiting["id"]].status == "interrupted"
    assert tree.nodes[waiting["id"]].started == 0.0, "the waiting helper never started"
    # The call already sent settled: its answer kept, its cost on the ledger.
    assert res[0]["status"] == "done" and res[0]["result"]["report"] == "long: done"
    assert ledger.usd == pytest.approx(0.004) and not ledger.holds and not ledger.inflight
    assert running["id"] in [f["id"] for f in cp["finished"]]
    assert cp["outstanding"] == {"calls": [], "reserved_usd": 0.0, "held_usd": 0.0}
    assert set(cp["resumable"]) == {waiting["id"], spend["id"]}


# A helper admitted before the stop but reaching its start after it ends interrupted,
# not started.
def test_a_helper_admitted_as_the_pause_lands_is_not_started(tmp_path, monkeypatch):
    ran = []
    gate, at_claim = threading.Event(), threading.Event()

    # Stand-in runner: records the task.
    async def runner(tree, node, parent):
        ran.append(node.task)
        return {"report": "ran"}

    real_claim = dlg.DelegationTree._claim

    # Holds the helper between its admission and its start until the gate opens.
    async def slow_claim(self, node):
        # Between the admission and the start: where the stop lands.
        at_claim.set()
        await asyncio.to_thread(gate.wait, 10)
        return await real_claim(self, node)

    monkeypatch.setattr(dlg.DelegationTree, "_claim", slow_claim)

    # Admits a helper, halts the tree while it waits at its start, then releases it.
    # Returns: The results.
    async def main():
        tree = _tree(tmp_path, runner)
        h = tree.offer(_parent())
        r = await asyncio.to_thread(tree.request, h, "admitted before the stop")
        assert await asyncio.to_thread(at_claim.wait, 10), "the helper never reached its start"
        tree.halt(BudgetExceeded("run", 3.0, 3.0, "USD", stage="build", detail="spent"))
        gate.set()
        res = await asyncio.to_thread(tree.results, h, [r["id"]], timeout=10)
        return res

    res = asyncio.run(main())
    assert ran == [], "it was started after the stop"
    assert res[0]["status"] == "interrupted" and "not started" in res[0]["error"], res


# A top-level role call made after a plan-limit pause raises the same kind of stop
# before anything is dispatched.
def test_a_role_call_after_a_pause_is_not_dispatched(tmp_path, monkeypatch):
    from harness.agents import sdk_stages
    from harness.models import Role
    from harness.subscription import classify
    from harness.subscription.plan_role import PlanPaused

    dispatched = []

    # Records a dispatched role call.
    async def call(**kw):
        dispatched.append(kw["role"])
        return None, None

    monkeypatch.setattr(sdk_stages, "_run_traced_role_call", call)
    stop = PlanPaused(classify.Failure(classify.EXHAUSTED, "5-hour limit"), provider="openai",
                      model="gpt-5.5", role="builder", thread_id="th-1", stage="build")

    # Halts the tree with the plan stop and makes a reviewer's role call.
    # Returns: The stop raised.
    async def main():
        tree = _tree(tmp_path, None)
        tok = dlg.TREE.set(tree)
        try:
            tree.halt(stop, where="builder-a")
            with pytest.raises(PlanPaused) as caught:
                await sdk_stages.run_traced_role(
                    stage="review", tracer=None, ledger=None, run_id="run-t",
                    role=Role.SECURITY_REVIEWER, spec=object(), message="review",
                    config=None, config_path=None)
            return caught.value
        finally:
            dlg.TREE.reset(tok)

    raised = asyncio.run(main())
    assert dispatched == []
    assert raised is not stop and raised.failure.kind == classify.EXHAUSTED


# A helper requested while its agent ends is refused (or ended with it), never started
# with nobody to end it.
def test_a_request_racing_its_agent_s_end_is_refused_not_left_running(tmp_path, monkeypatch):
    ran = []
    asked, ended = threading.Event(), threading.Event()

    # Stand-in runner: records the task.
    async def runner(tree, node, parent):
        ran.append(node.task)
        return {"report": "ran"}

    real = dlg.DelegationTree._declared

    # Holds the request after it has looked its agent up until the agent has ended.
    def slow_declared(self, parent, agent):
        # The request has looked its agent up; the agent ends meanwhile.
        asked.set()
        ended.wait(10)
        return real(self, parent, agent)

    monkeypatch.setattr(dlg.DelegationTree, "_declared", slow_declared)

    # Starts the request, ends the agent meanwhile, and waits for anything started.
    # Returns: The tree and the request's answer.
    async def main():
        tree = _tree(tmp_path, runner)
        h = tree.offer(_parent())
        req = asyncio.ensure_future(asyncio.to_thread(tree.request, h, "late ask"))
        await asyncio.to_thread(asked.wait, 10)
        await tree.end(h)
        ended.set()
        out = await req
        # Whatever the request started has ended before the tree is read.
        started = [asyncio.wrap_future(n.future) for n in tree.nodes.values() if n.future]
        if started:
            await asyncio.wait(started, timeout=10)
        return tree, out

    tree, out = asyncio.run(main())
    assert not out["ok"] and "ended" in out["refused"], out
    assert ran == [] and not [n for n in tree.nodes.values() if n.status in dlg.ACTIVE]


# Once the run's own task is cancelled, a new request is refused and a helper admitted
# just before is not started.
def test_a_stopping_run_starts_no_helper(tmp_path, monkeypatch):
    ran = []
    gate = threading.Event()

    # Stand-in runner: records the task.
    async def runner(tree, node, parent):
        ran.append(node.task)
        return {"report": "ran"}

    real_claim = dlg.DelegationTree._claim

    # Holds the helper at its start until the gate opens.
    async def slow_claim(self, node):
        await asyncio.to_thread(gate.wait, 10)
        return await real_claim(self, node)

    monkeypatch.setattr(dlg.DelegationTree, "_claim", slow_claim)

    # Admits a helper, cancels the run's task, asks again, then releases the first.
    # Returns: Both answers and the results.
    async def main():
        tree = _tree(tmp_path, runner)
        run = asyncio.ensure_future(asyncio.sleep(60))     # the run's own task
        tree.run_task = run
        h = tree.offer(_parent())
        before = await asyncio.to_thread(tree.request, h, "admitted before the stop")
        run.cancel()
        after = await asyncio.to_thread(tree.request, h, "asked as the run stops")
        gate.set()
        res = await asyncio.to_thread(tree.results, h, [before["id"]], timeout=10)
        return before, after, res

    before, after, res = asyncio.run(main())
    assert before["ok"]
    assert not after["ok"] and "stopped" in after["refused"], after
    assert ran == []
    assert res[0]["status"] == "interrupted" and "not started" in res[0]["error"], res


# ------------------------------------------------------------------ two processes resume one run

# Starts tests.support.delegation_resume_worker in a subprocess to resume run-origin as
# run_id, holding each helper for hold seconds.
# Returns: The process.
def _resume_in(tmp_path: Path, run_id: str, log: Path, go: Path, hold: float):
    return subprocess.Popen(
        [sys.executable, "-m", "tests.support.delegation_resume_worker", str(tmp_path / "runs"),
         "run-origin", run_id, str(log), str(go), "--hold", str(hold),
         "--ready", str(tmp_path / f"{run_id}.ready")],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


# Polls pred every 20 ms.
# Errors: AssertionError when one of the processes exits early or seconds pass.
def _until(pred, what: str, procs_=(), seconds: float = 60.0) -> None:
    end = time.monotonic() + seconds
    while not pred():
        for p in procs_:
            assert p.poll() is None, f"a resume exited early: {p.communicate()[1][-3000:]}"
        assert time.monotonic() < end, f"timed out waiting for {what}"
        time.sleep(0.02)


# Two resume processes started together each replay d1 and run each unfinished helper
# exactly once between them, the other taking the same result, and the origin is left
# unchanged.
def test_two_processes_resuming_one_run_run_each_unfinished_helper_once(tmp_path):
    origin = _origin(tmp_path)
    before = (origin / "delegations" / "tree.json").read_bytes()
    log, go = tmp_path / "ran.log", tmp_path / "go"
    procs_ = {r: _resume_in(tmp_path, r, log, go, 1.0) for r in ("run-p1", "run-p2")}
    # Both up and waiting, then started together.
    _until(lambda: all((tmp_path / f"{r}.ready").exists() for r in procs_), "both resumes",
           procs_.values())
    go.write_text("go")
    outs = {}
    for r, p in procs_.items():
        stdout, stderr = p.communicate(timeout=120)
        assert p.returncode == 0, stderr[-3000:]
        outs[r] = json.loads(stdout.strip().splitlines()[-1])
    starts = [ln.split() for ln in log.read_text().splitlines() if " start " in ln]
    assert sorted(n for _, _, n in starts) == ["d2", "d3"], starts
    assert len({pid for pid in (o["pid"] for o in outs.values())}) == 2
    for r, out in outs.items():
        assert [a["id"] for a in out["asked"]] == ["d1", "d2", "d3"]
        res = out["results"]
        assert res["d1"]["status"] == "replayed"
        assert {res[i]["status"] for i in ("d2", "d3")} <= {"done", "replayed"}, res
        tree = durable.read(tmp_path / "runs" / r)
        assert tree["root_run"] == "run-origin" and tree["resumed_from"] == "run-origin"
        assert {n["id"]: n["status"] for n in tree["nodes"]} == {
            i: res[i]["status"] for i in ("d1", "d2", "d3")}
        assert tree["checkpoint"]["resumable"] == [] and len(tree["checkpoint"]["finished"]) == 3
    for nid in ("d2", "d3"):
        [(runner_run, _, _)] = [s for s in starts if s[2] == nid]
        statuses = {r: outs[r]["results"][nid]["status"] for r in outs}
        assert statuses[runner_run] == "done", (nid, statuses)
        other = next(r for r in outs if r != runner_run)
        assert statuses[other] == "replayed"
        # The one that waited was given the same result, not one of its own.
        assert outs[other]["results"][nid]["result"]["report"].endswith(f"in {runner_run}")
    assert (origin / "delegations" / "tree.json").read_bytes() == before, "the origin is read only"


# When the resume running the helpers is killed, the waiting resume takes them over and
# finishes each exactly once.
def test_a_resume_that_dies_holding_a_helper_hands_it_to_the_other(tmp_path):
    _origin(tmp_path)
    log, go = tmp_path / "ran.log", tmp_path / "go"
    first = _resume_in(tmp_path, "run-k1", log, go, 60.0)
    _until(lambda: (tmp_path / "run-k1.ready").exists(), "the first resume", [first])
    go.write_text("go")
    t0 = time.monotonic()
    while log.read_text().count(" start ") < 2 if log.exists() else True:
        assert time.monotonic() - t0 < 60, "the first resume did not start its helpers"
        time.sleep(0.05)
    second = _resume_in(tmp_path, "run-k2", log, go, 0.5)

    # Returns: True once the second resume has asked for both held helpers.
    def asked_again() -> bool:
        try:
            asked = _events(tmp_path / "runs" / "run-k2", "delegation_requested")
        except ValueError:
            return False                # a line being written
        return {"d2", "d3"} <= {e["node_id"] for e in asked}
    _until(asked_again, "the second resume to ask for the held helpers", [second])
    time.sleep(1.5)                     # an absence window: it waits on the first one's claims
    assert "run-k2" not in log.read_text(), "it waits while the claims are held"
    first.send_signal(signal.SIGKILL)
    first.wait(30)
    stdout, stderr = second.communicate(timeout=120)
    assert second.returncode == 0, stderr[-3000:]
    out = json.loads(stdout.strip().splitlines()[-1])
    lines = [ln.split() for ln in log.read_text().splitlines()]
    ends = sorted((r, n) for r, what, n in lines if what == "end")
    assert ends == [("run-k2", "d2"), ("run-k2", "d3")], lines
    assert {out["results"][i]["status"] for i in ("d2", "d3")} == {"done"}
    for nid in ("d2", "d3"):
        claim = durable.claim_path(tmp_path / "runs", "run-origin",
                                   next(n["key"] for n in durable.read(
                                       tmp_path / "runs" / "run-k2")["nodes"] if n["id"] == nid))
        rec = json.loads(claim.read_text())
        assert rec["status"] == "done" and rec["run_id"] == "run-k2", rec
