# tests/subscriptions/test_request_budget.py
# Purpose: Checks that every run has a request limit before anything is sent, counted
#   durably in the run's ledger, and how resumes, races, every request path and scope
#   pauses are held to it.
# Used by: pytest (scripts/run_tests.py collects it).
# A new run gets its initial allowance (its expected use plus the margin, within the
# ceiling in Settings, Execution); a resume gets what is left of the task's budget, at
# most its plan's upper estimate (harness.subscription.request_budget), also when its
# remaining work is not known (rest_open); more than twice the default needs "Approve
# the larger budget", recorded. The count is the run's ledger on disk
# (harness.subscription.request_ledger): written before a request is sent, under one
# file lock every thread and process shares, each turn counted once, a turn never
# reported counted at what it was given. A scope pause says what would be repeated or
# added, why, and the requests approving it gives; the person may approve it or keep the
# run stopped. Stand-ins only (tests/support/resume_chain_world.py, the helper search's
# session stand-in); synthetic records.

from __future__ import annotations

import asyncio
import json
import signal
import subprocess
import sys
import textwrap
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.subscription import request_budget, request_ledger, request_limit
from tests.support.resume_chain_world import (
    CONFIG,
    World,
    plan_calls,
    unreadable_answer,
)

ROOT = Path(__file__).resolve().parents[2]


# Autouse fixture: resets the request limit before and after each test.
@pytest.fixture(autouse=True)
def _fresh_limit():
    request_limit.reset()
    yield
    request_limit.reset()


# Sets the request ceiling for this process through request_settings.ENV.
def _ceiling(monkeypatch, n: int) -> None:
    from harness.runtime import request_settings

    monkeypatch.setenv(request_settings.ENV, json.dumps({"ceiling": n}))


# Returns a version 4 workflow definition for stack and the config.
def _definition(stack: list[str] | None = None) -> tuple[dict, object]:
    from harness.config import load_config
    from harness.workflow import v4

    cfg = load_config(CONFIG)
    return {"version": 4, "parameters": v4.build_parameters(cfg, stack)}, cfg


# Returns every row of the run's request ledger.
def _ledger(run_dir: Path) -> list[dict]:
    return [json.loads(x) for x in (run_dir / request_ledger.FILE).read_text().splitlines()]


# ------------------------------------------------------------------ defaults

# Checks the ceiling's default of 500, that invalid values are refused and write
# nothing, and that a saved value is handed into a run.
def test_the_ceiling_is_a_setting_validated_and_handed_into_the_sandbox(monkeypatch):
    from harness.runtime import request_settings

    monkeypatch.delenv(request_settings.ENV, raising=False)
    assert request_settings.current().ceiling == request_settings.CEILING_DEFAULT == 500
    assert request_settings.save({"ceiling": 5})["ok"] is False
    assert request_settings.save({"ceiling": True})["ok"] is False
    assert request_settings.current().ceiling == 500, "a refused value writes nothing"
    assert request_settings.save({"ceiling": 300})["ok"] is True
    assert request_settings.current().ceiling == 300
    handed = request_settings.handoff()
    monkeypatch.setenv(request_settings.ENV, handed)
    assert request_settings.current().ceiling == 300


# Runs the CLI's request limit setup for a new run with the given limit and approval.
# Returns: The refusal text, the arguments, the run folder and its request_limit_set
# events.
def _setup(tmp_path, definition, cfg, **given):
    from harness.cli import _request_limit_setup
    from harness.record.audit import AuditLog

    audit = AuditLog(tmp_path / "runs", given.pop("run_id", "run-new"))
    args = SimpleNamespace(config=str(CONFIG), request_limit=given.get("limit", 0),
                           approve_larger_budget=given.get("approve", False),
                           approved_plan="", approve_larger=False, approved_by="")
    why = _request_limit_setup(args, cfg.model_copy(update={"runs_root": tmp_path / "runs"}),
                               audit, definition, "")
    rows = [json.loads(x) for x in (audit.dir / "audit.jsonl").read_text().splitlines()] \
        if (audit.dir / "audit.jsonl").exists() else []
    return why, args, audit.dir, [e for e in rows if e["event"] == "request_limit_set"]


# Checks that a new run records its default in the audit and the ledger, that up to
# twice the default is the person's choice, more needs approval, and a definition's own
# limit follows the same rules and the ceiling.
def test_a_new_run_records_its_default_and_a_larger_limit_needs_approval(tmp_path):
    research, cfg = _definition(["prepare-delegated"])
    info = request_budget.for_new_run(research, cfg)
    n, ask = info["limit"], info["approve_above"]
    why, _args, run_dir, set_ = _setup(tmp_path, research, cfg)
    assert why == "" and set_[0]["limit"] == n and set_[0]["by"] == "default"
    assert _ledger(run_dir)[0]["op"] == "limit" and _ledger(run_dir)[0]["limit"] == n
    assert request_limit.left() == n
    # A limit the person gives for this run, up to twice the default, is
    # their own choice; more needs their approval, recorded.
    why, _a, _d, set_ = _setup(tmp_path, research, cfg, limit=ask, run_id="run-some")
    assert why == "" and request_limit.STATE.limit == ask and set_[0]["by"] == "you"
    why, *_ = _setup(tmp_path, research, cfg, limit=400, run_id="run-big-no")
    assert why.startswith("the request limit 400 is more than this run is given without "
                          f"approval ({ask}; its default is {n}")
    why, _a, _d, set_ = _setup(tmp_path, research, cfg, limit=400, approve=True, run_id="run-big")
    assert why == "" and request_limit.STATE.limit == 400
    assert set_[0]["by"] == "you (Approve the larger budget)"
    assert set_[0]["approved_larger"] is True and set_[0]["default"] == n
    why, _a, _d, set_ = _setup(tmp_path, research, cfg, limit=50, run_id="run-low")
    assert why == "" and set_[0]["by"] == "you" and not set_[0]["approved_larger"]
    # A definition's own limit above that was not given for this run: it
    # needs the approval; above the ceiling nothing allows it.
    research["parameters"]["request_limit"] = 400
    why, *_ = _setup(tmp_path, research, cfg, run_id="run-def")
    assert why.startswith("the request limit 400 is more than this run is given without approval")
    why, _a, _d, set_ = _setup(tmp_path, research, cfg, approve=True, run_id="run-def-ok")
    assert why == "" and set_[0]["approved_larger"] is True
    research["parameters"]["request_limit"] = 900
    why, *_ = _setup(tmp_path, research, cfg, approve=True, run_id="run-def-top")
    assert why.startswith("the request limit 900 is above the most a run can be given (500")


# ------------------------------------------------------------------ resumes

# Checks that a resume with unknown remaining work gets what is left of the task's
# budget, shown in the preview, and is held to it.
def test_unknown_remaining_work_gets_what_is_left_of_the_task_never_unlimited(
        tmp_path, monkeypatch):
    from harness.record import resume_preview

    _ceiling(monkeypatch, 20)
    w = World(tmp_path, monkeypatch)
    a = w.run("run-a", stop_after=2)                    # interrupted: 2 calls, 4 requests
    assert a["requests"] == 4
    rep = resume_preview.preview(w.runs / "run-a", config_path=CONFIG, check_ticket=False)
    lim = rep["request_limit"]
    assert rep["plan"]["rest_open"] and lim["kind"] == "rest" and lim["limit"] == 16
    assert lim["line"].startswith("Request limit: 16 (default: what is left of this task's 20 "
                                  "after the 4 its runs used")
    text = resume_preview.render(rep)
    assert "Request limit: 16 (default" in text and "none set" not in text
    w.requests = 5
    b = w.run("run-b", "run-a")
    assert b["plan"]["request_limit"] == 16 and b["paused"] is None and b["requests"] == 10
    setrow = next(e for e in b["audit"] if e["event"] == "request_limit_set")
    assert setrow["kind"] == "rest" and setrow["lineage_used"] == 4 and setrow["by"] == "default"


# Checks that resumes across generations use up the task's budget, the last pauses at
# it, and a further resume needs a given and approved budget.
def test_multiple_generations_use_up_the_task_budget_then_need_approval(tmp_path, monkeypatch):
    from harness.cli import _request_limit_setup

    _ceiling(monkeypatch, 12)
    w = World(tmp_path, monkeypatch)
    w.run("run-a", stop_after=1)                        # 2
    w.run("run-b", "run-a", stop_after=2)               # research taken up; 2 more
    c = w.run("run-c", "run-b", stop_after=3)           # 2 more: 6 in all
    assert c["plan"]["request_limit"] == 12 - 4
    used = request_ledger.lineage_used(w.runs / "run-c")
    assert used["requests"] == 6 and [r["requests"] for r in used["runs"]] == [2, 2, 2]
    w.requests = 7
    d = w.run("run-d", "run-c")                         # 6 left: stopped at it
    assert d["plan"]["request_limit"] == 6
    assert d["paused"] is not None and d["paused"].reason == "limit" and d["requests"] == 6
    # Nothing is left: a further resume does not start at its default...
    args = SimpleNamespace(config=str(CONFIG), request_limit=0, approved_plan="",
                           approve_larger=False, approved_by="", approve_larger_budget=False)
    why = _request_limit_setup(args, w.config, None, None, "run-d")
    assert why.startswith("this task has no model requests left (what is left of this task's 12 "
                          "after the 12 its runs used")
    # ...only with a budget the person gives and approves (any
    # number is more than twice nothing), recorded.
    args.request_limit = 6
    assert _request_limit_setup(args, w.config, None, None, "run-d").startswith(
        "the request limit 6 is more than is left under the current limit (0")
    args.approve_larger_budget = True
    assert _request_limit_setup(args, w.config, None, None, "run-d") == ""
    assert args.request_limit_set["by"] == "you (Approve the larger budget)"
    assert args.request_limit_set["approved_larger"] is True


# Checks that a resume with a bounded plan gets its upper estimate, held to the ceiling.
def test_a_resume_its_plan_bounds_gets_the_estimate_within_the_ceiling(tmp_path, monkeypatch):
    from harness.record import work_plan

    w = World(tmp_path, monkeypatch)
    w.run("run-a", outcome="escalated_gate")
    # Its dependency answer cannot be read now: the resume asks it again.
    unreadable_answer(w, "run-a", "dependency_check")
    plan = work_plan.compute(w.runs / "run-a", config_path=CONFIG)
    got = request_budget.for_resume(plan, w.runs / "run-a", None, w.config)
    high = plan["estimate"]["requests_high"]
    # The dependency check at its bound + the nudge, the escalation at most
    # twice what it used before.
    assert got["kind"] == "plan" and got["limit"] == high == 41 + 2 * w.requests
    _ceiling(monkeypatch, 30)
    got = request_budget.for_resume(plan, w.runs / "run-a", None, w.config)
    assert got["limit"] == 30 and f"the plan's upper estimate is {high}" in got["basis"]


# ------------------------------------------------------------------ the ledger

_CHILD = textwrap.dedent("""
    import os, signal, sys
    from harness.subscription import request_limit
    run_dir, mode = sys.argv[1], sys.argv[2]
    request_limit.attach(run_dir)
    g, _ = request_limit.reserve(7)
    if mode == "settled":
        request_limit.settle(g, 2)
    os.kill(os.getpid(), signal.SIGKILL)
""")


# Runs the _CHILD script with argv in a new process.
# Returns: Its exit code.
def _child(*argv: str) -> int:
    return subprocess.run([sys.executable, "-c", _CHILD, *argv], cwd=ROOT, check=False,
                          capture_output=True, timeout=120).returncode


# Checks that a process killed after reserving counts its whole grant as unreported, a
# settled one counts what it reported, and a repeated settle changes nothing.
def test_a_process_killed_between_reserve_and_record_is_counted_conservatively(
        tmp_path, monkeypatch):
    run_dir = tmp_path / "runs" / "run-k"
    request_limit.configure(limit=50, run_dir=run_dir)
    assert _child(str(run_dir), "sent") == -signal.SIGKILL
    got = request_ledger.consumed(run_dir)
    assert got["requests"] == 7 and got["unreported"] == 7 and got["open"] == 7
    # Settled, then killed: counted as reported, once.
    assert _child(str(run_dir), "settled") == -signal.SIGKILL
    got = request_ledger.consumed(run_dir)
    assert got["requests"] == 9
    # The same process (the run) sees both: what is left is lower by 9.
    assert request_limit.left() == 50 - 9
    # A restart that writes the same settle again (a resent record) changes nothing.
    rid = next(r["id"] for r in _ledger(run_dir) if r["op"] == "settle")
    with request_ledger.Book(run_dir).tx() as tx:
        tx.append({"op": "settle", "id": rid, "spent": 2})
    assert request_ledger.consumed(run_dir)["requests"] == 9


_RACER = textwrap.dedent("""
    import sys
    from harness.subscription import request_limit
    request_limit.attach(sys.argv[1])
    got = 0
    while True:
        try:
            g, _ = request_limit.reserve(3)
        except request_limit.ScopePaused:
            break
        request_limit.settle(g, int(g))
        got += int(g)
        if request_limit.take_one() == "":
            got += 1
    print(got)
""")


# Checks that four processes and four threads reserving and taking at once use exactly
# the limit of 97.
def test_processes_and_threads_racing_cannot_pass_the_limit(tmp_path):
    run_dir = tmp_path / "runs" / "run-race"
    request_limit.configure(limit=97, run_dir=run_dir)
    procs = [subprocess.Popen([sys.executable, "-c", _RACER, str(run_dir)], cwd=ROOT,
                              stdout=subprocess.PIPE, text=True) for _ in range(4)]
    mine: list[int] = []

    # Reserves and settles 2 at a time until the limit pauses it.
    def thread():
        n = 0
        while True:
            try:
                g, _ = request_limit.reserve(2)
            except request_limit.ScopePaused:
                break
            request_limit.settle(g, int(g))
            n += int(g)
        mine.append(n)

    threads = [threading.Thread(target=thread) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    theirs = [int(p.communicate(timeout=120)[0].strip()) for p in procs]
    assert sum(theirs) + sum(mine) == 97, (theirs, mine)
    assert request_ledger.consumed(run_dir)["requests"] == 97
    assert request_limit.used() == 97 and request_limit.left() == 0


# ------------------------------------------------------------------ every path counts

# Checks that helper search turns are granted what is left, stop before sending at the
# limit, and that a turn that raised counts its whole grant as unreported.
def test_helper_searches_count_and_stop_at_the_limit_before_sending(tmp_path, monkeypatch):
    from harness.research import helper_search as hs
    from harness.research import routes
    from tests.research_vision.test_search_routes import (
        ITEM,
        rts_of,
        session_factory,
    )

    session, opened = session_factory(items=[ITEM])
    route = routes.route_for("chatgpt", rts_of(monkeypatch), with_refusal=False)
    search = hs.RuntimeSearch(route, model="openai/gpt-6-luna", counter=hs.SearchCounter(limit=9),
                              session=session, status=lambda: route)
    run_dir = tmp_path / "runs" / "run-h"
    request_limit.configure(limit=7, run_dir=run_dir)
    search.search("haskap", 1)                          # its turn reports 2
    assert request_limit.used() == 2 and opened[-1]["turn"]["max_requests"] == 4
    search.search("haskap", 1)
    search.search("haskap", 1)                          # 3 left: the turn may use 3
    assert [o["turn"]["max_requests"] for o in opened] == [4, 4, 3]
    assert request_limit.used() == 6
    search.search("haskap", 1)
    assert opened[-1]["turn"]["max_requests"] == 1
    n = len(opened)
    with pytest.raises(request_limit.ScopePaused):
        search.search("haskap", 1)
    assert len(opened) == n + 1 and "turn" not in opened[-1], "opened, never sent"
    assert {r["op"] for r in _ledger(run_dir)} >= {"reserve", "settle"}
    # A search turn that raised (its runtime went away mid-turn): nothing was
    # reported, so it counts at its whole grant, on the record as unreported.
    from tests.research_vision import test_search_routes as sr

    # Stand-in session turn that raises ConnectionResetError.
    def broken(self, **kw):
        raise ConnectionResetError("the runtime went away")

    request_limit.configure(limit=20, run_dir=tmp_path / "runs" / "run-h2")
    monkeypatch.setattr(sr.FakeSession, "turn", broken)
    with pytest.raises(BaseException):  # noqa: B017 - whatever the turn raised
        search.search("haskap", 1)
    got = request_ledger.consumed(tmp_path / "runs" / "run-h2")
    assert got["requests"] == got["unreported"] == 4 and got["confirmed"] == 0, got


# Runs one plan call (a synthesizer by default) in the resume chain world.
# Returns: The call's result and conversation.
def _plan_call(w, role=None):
    from harness.agents import schemas
    from harness.config import ModelSpec
    from harness.models import Role
    from harness.subscription import plan_role

    return asyncio.run(plan_role.run_role_on_plan(
        role=role or Role.SYNTHESIZER, spec=ModelSpec(model="openai/gpt-5.6-terra",
                                                      api_key_env="OPENAI_API_KEY"),
        message="m", response_schema=schemas.SynthesisOut, config=w.config,
        config_path=w.config.repo_path / "x.yaml", workspace=None))


# Checks that a failed turn and its retry are each settled at what they used.
def test_failed_and_retried_turns_each_count(tmp_path, monkeypatch):
    from harness.subscription import classify
    from tests.support import resume_chain_world as rcw

    w = World(tmp_path, monkeypatch)
    monkeypatch.setattr(classify, "BACKOFF_SECONDS", (0.0, 0.0))
    real = rcw.Session.turn
    calls = []

    # Stand-in session turn: fails with an outage using 3 requests first, then runs
    # normally.
    def flaky(self, **kw):
        calls.append(kw["max_requests"])
        if len(calls) == 1:
            return {"status": "failed", "text": "", "usage": {}, "requests": 3,
                    "failure": classify.Failure(classify.OUTAGE, "overloaded",
                                                code="overloaded").view(), "runtime": {}}
        return real(self, **kw)

    monkeypatch.setattr(rcw.Session, "turn", flaky)
    run_dir = tmp_path / "runs" / "run-r"
    request_limit.configure(limit=100, run_dir=run_dir)
    _plan_call(w)
    assert len(calls) == 2, "retried once"
    assert request_limit.used() == 3 + w.requests
    settles = [r for r in _ledger(run_dir) if r["op"] == "settle"]
    assert [r["spent"] for r in settles] == [3, w.requests]


# Checks that a turn that raises is settled as unreported at its whole grant.
def test_a_turn_that_raises_counts_what_it_was_given(tmp_path, monkeypatch):
    from tests.support import resume_chain_world as rcw

    w = World(tmp_path, monkeypatch)

    # Stand-in session turn that raises ConnectionResetError.
    def broken(self, **kw):
        raise ConnectionResetError("the runtime went away mid-turn")

    monkeypatch.setattr(rcw.Session, "turn", broken)
    run_dir = tmp_path / "runs" / "run-x"
    request_limit.configure(limit=25, run_dir=run_dir)
    with pytest.raises(BaseException):  # noqa: B017 - whatever the call raises
        _plan_call(w)
    settle = next(r for r in _ledger(run_dir) if r["op"] == "settle")
    granted = next(r for r in _ledger(run_dir) if r["op"] == "reserve")["n"]
    assert settle["unreported"] is True and settle["spent"] == granted > 0
    assert request_limit.used() == granted


# Checks that after the plan path's use the API backup gets only what is left, its proxy
# refuses past the limit, and the pause does not move the chain.
def test_a_fallback_to_another_route_cannot_go_past_the_limit(tmp_path, monkeypatch):
    from harness.agents import chain

    w = World(tmp_path, monkeypatch)
    run_dir = tmp_path / "runs" / "run-f"
    request_limit.configure(limit=5, run_dir=run_dir)
    w.requests = 4
    _plan_call(w)                                       # the primary, on its plan
    # The backup's API call: its step bound is what is left, and its proxy
    # refuses a request past the limit before it is sent.
    assert request_limit.grant_steps(40) == 1
    assert request_limit.take_one("req-backup-1") == ""
    assert "request limit of 5 model requests; not sent" in request_limit.take_one("req-backup-2")
    with pytest.raises(request_limit.ScopePaused) as stop:
        request_limit.before_send("new")
    assert chain.cause_of(getattr(stop.value, "failure", None)) is None
    assert request_ledger.consumed(run_dir)["requests"] == 5


# ------------------------------------------------------------------ scope expansion

# Checks that a resume reaching a call outside its plan pauses unsent, the pause view
# says what, why and how many, and ending it refuses a later larger resume.
def test_a_scope_pause_says_what_why_and_how_many_and_can_be_kept_stopped(
        tmp_path, monkeypatch):
    from harness.cli import _request_limit_setup
    from harness.models import Role
    from harness.record import checkpoints
    from harness.ui import scope_view

    w = World(tmp_path, monkeypatch)
    w.run("run-a", stop_after=2)
    other = {Role.SYNTHESIZER: "openai/gpt-5.6-luna"}
    b = w.run("run-b", "run-a", models=other)
    assert b["paused"] is not None and b["paused"].reason == "outside" and b["sent"] == []
    v = scope_view.view(w.runs / "run-b", "paused_scope")
    assert v["work"] == "repeated" and v["role_words"] == "Coordinator"
    assert v["why_needed"].startswith("The run being resumed finished this call")
    assert v["extra_requests"] == 41 and v["new_limit"] == v["limit"] + 41
    assert v["state"] == "" and v["checkpoint_id"]
    # Keep it stopped: the run ends there; no larger resume is approved after.
    checkpoints.end(w.runs / "run-b", checkpoint_id=v["checkpoint_id"], key="k")
    assert scope_view.view(w.runs / "run-b", "paused_scope")["state"] == "ended"
    args = SimpleNamespace(config=str(CONFIG), request_limit=0, approved_plan="",
                           approve_larger=True, approved_by="", approve_larger_budget=False)
    assert "was ended at this pause" in _request_limit_setup(args, w.config, None, None, "run-b")


# Checks that one approval covers only the call it paused for; a second call outside the
# plan pauses again unsent.
def test_one_approval_covers_one_call_a_further_expansion_pauses_again(tmp_path, monkeypatch):
    from harness.models import Role

    w = World(tmp_path, monkeypatch)
    w.run("run-a", stop_after=3)
    other = {Role.SYNTHESIZER: "openai/gpt-5.6-luna", Role.DEPENDENCY_CHECK: "openai/gpt-5.6-luna"}
    b = w.run("run-b", "run-a", models=other)
    assert b["paused"].call["role"] == "synthesizer"
    c = w.run("run-c", "run-b", models=other, approve_larger=True)
    assert c["paused"] is not None and c["paused"].reason == "outside"
    assert c["paused"].call["role"] == "dependency_check"
    assert [t["text"][:6] for t in c["sent"]] == ["Decide"], "only the approved call was sent"
    assert [p["role"] for p in plan_calls(c) if p["outcome"] == "ok"] == ["synthesizer"]


# Checks the page server's request limit arguments with and without approval and for an
# out-of-range value.
def test_the_server_starts_a_larger_limit_only_with_the_approval():
    from harness.ui.server import _request_limit_args

    assert _request_limit_args(None, False, 500) == []
    assert _request_limit_args(300, False, 500) == ["--request-limit", "300"]
    refused = _request_limit_args(800, False, 500)
    assert isinstance(refused, dict) and refused["kind"] == "larger_budget"
    assert "more than this run is given without your approval (500" in refused["error"]
    assert _request_limit_args(800, True, 500) == ["--request-limit", "800",
                                                   "--approve-larger-budget"]
    assert _request_limit_args(0, True, 500) == []
    assert _request_limit_args(20000, True, 500)["kind"] == "input"
