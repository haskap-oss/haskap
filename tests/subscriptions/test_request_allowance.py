# tests/subscriptions/test_request_allowance.py
# Purpose: Checks a run's initial request allowance, kept apart from the most a run can
#   be given, and how larger budgets and resumes are held to it.
# Used by: pytest (scripts/run_tests.py collects it).
# The ceiling (500, Settings, Execution) is only the most a run can be given, even with
# approval. A new run is allowed its workflow's expected use plus the margin (50%), or
# the fallback (100) when its calls cannot be listed
# (harness.subscription.request_budget, harness.workflow.estimate). Up to twice that a
# person may give; more needs "Approve the larger budget" (--approve-larger-budget), on
# the command line and through the page's server alike. A resume continues within what
# its task was authorized, a larger budget approved on the way included, across a killed
# process; a budget pause says what was used, what approving adds and why, and resumes
# without sending finished work again. Stand-ins only
# (tests/support/resume_chain_world.py); synthetic records.

from __future__ import annotations

import json
import signal
import subprocess
import sys
import textwrap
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


# Autouse fixture: clears the request settings variable and resets the request limit
# before and after each test.
@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    from harness.runtime import request_settings

    monkeypatch.delenv(request_settings.ENV, raising=False)
    request_limit.reset()
    yield
    request_limit.reset()


# Sets the request settings for this process through request_settings.ENV.
def _settings(monkeypatch, **values) -> None:
    from harness.runtime import request_settings

    monkeypatch.setenv(request_settings.ENV, json.dumps(values))


# Returns a version 4 workflow definition for stack with params applied, and the config.
def _definition(stack: list[str] | None = None, **params) -> tuple[dict, object]:
    from harness.config import load_config
    from harness.workflow import v4

    cfg = load_config(CONFIG)
    p = v4.build_parameters(cfg, stack)
    p.update(params)
    return {"version": 4, "parameters": p}, cfg


# Returns a small definition: one round of a focused change with delegation off, and the
# config.
def _small() -> tuple[dict, object]:
    # One round of a focused change, no delegated helpers: research, one
    # build, its two reviews, the optional steps at half.
    d, cfg = _definition(max_rounds=1)
    d["parameters"]["delegation"] = {**d["parameters"]["delegation"], "enabled": False}
    return d, cfg


# Runs the CLI's request limit setup for a run, as harness run does, with the given
# limit and approval.
# Returns: The refusal text ("" when accepted) and the limit record set on the
# arguments.
def _setup(tmp_path, definition, cfg, run_id="run-new", resumed_from="", **given):
    from harness.cli import _request_limit_setup
    from harness.record.audit import AuditLog

    audit = AuditLog(tmp_path / "runs", run_id)
    args = SimpleNamespace(config=str(CONFIG), request_limit=given.get("limit", 0),
                           approve_larger_budget=given.get("approve", False),
                           approved_plan="", approve_larger=False, approved_by="")
    why = _request_limit_setup(args, cfg.model_copy(update={"runs_root": tmp_path / "runs"}),
                               audit, definition, resumed_from)
    return why, getattr(args, "request_limit_set", None)


# ------------------------------------------------------------------ the allowance

# Checks that a new run's allowance lies between expected use and the worst case, that
# the budget line says all three figures, and that the run records and is held to it.
def test_a_new_run_records_and_is_held_to_its_allowance_with_the_three_figures(tmp_path):
    # The figures themselves are the estimator's (tests/subscriptions/
    # test_request_estimate.py holds them to their invariants); here: what
    # the run records, is held to and says.
    small, cfg = _small()
    info = request_budget.for_new_run(small, cfg)
    e, n, w = info["expected"], info["limit"], info["worst_case"]
    assert not info["fallback"] and e < n < w and n < info["ceiling"] == 500, info
    assert info["basis"] == f"about {e} expected for this workflow, plus 50%"
    line = request_budget.line(info)
    assert line.startswith(f"Request limit: {n} (default: about {e} expected for this workflow, "
                           f"plus 50%; at most 500 per run; change it with --request-limit, above "
                           f"{info['approve_above']} with --approve-larger-budget too). If every "
                           f"loop ran to its bound, this workflow could need up to {w} requests; "
                           f"the run pauses before sending past {n}, and more can be approved "
                           "then."), line
    # A worst case within the limit is said as the most it can need.
    assert f"). At most {n} even in the worst case." in request_budget.line(
        {**info, "worst_case": n})
    # What the run records and is held to.
    why, rec = _setup(tmp_path, small, cfg)
    assert why == "" and rec["limit"] == n and rec["by"] == "default"
    assert (rec["expected"], rec["worst_case"]) == (e, w)
    assert request_limit.left() == n
    first = json.loads((tmp_path / "runs/run-new" / request_ledger.FILE).read_text()
                       .splitlines()[0])
    assert (first["op"], first["limit"]) == ("limit", n)


# Checks that a definition whose calls cannot be listed, or a failing estimator, gets
# the fallback, held to the ceiling.
def test_with_no_reliable_estimate_a_run_gets_the_fallback(monkeypatch):
    from harness.workflow import estimate

    _small_def, cfg = _small()
    for d in (None, {"version": 2, "parameters": {}}, {"version": 4, "parameters": None}):
        info = request_budget.for_new_run(d, cfg)
        assert info["limit"] == 100 and info["fallback"] is True and info["expected"] is None
        assert info["basis"] == "no reliable estimate for this workflow, so the fallback of 100"

    # Stand-in estimator that raises KeyError.
    def broken(params):
        raise KeyError("models")

    monkeypatch.setattr(estimate, "expected_requests", broken)
    assert request_budget.for_new_run(_small_def, cfg)["limit"] == 100
    _settings(monkeypatch, fallback=70)
    assert request_budget.for_new_run(None, cfg)["limit"] == 70
    _settings(monkeypatch, fallback=400, ceiling=150)
    got = request_budget.for_new_run(None, cfg)
    assert got["limit"] == 150 and "held to the most a run can be given (150)" in got["basis"]


# Checks the defaults, that refused values write nothing, that other keys of the file
# are kept, the handoff to a run, and the effect of the margin and approval threshold.
def test_the_settings_are_validated_kept_together_and_handed_into_the_sandbox(monkeypatch):
    from harness.runtime import request_settings as rs

    s = rs.current()
    assert (s.ceiling, s.margin_pct, s.fallback, s.ask_above_pct) == (500, 50, 100, 100)
    bad = rs.save({"margin_pct": -1, "fallback": 5})
    assert bad["ok"] is False and set(bad["errors"]) == {"margin_pct", "fallback"}
    assert rs.current().saved is False, "a refused value writes nothing"
    # Keys of the same file other settings own (the token limits) are kept.
    rs._path().parent.mkdir(parents=True, exist_ok=True)
    rs._path().write_text(json.dumps({"version": 1, "tokens": {"input_per_run": 7}}))
    assert rs.save({"margin_pct": 25})["ok"] is True
    assert rs.save({"ask_above_pct": 0, "planning": 40})["ok"] is True
    s = rs.current()
    assert (s.ceiling, s.margin_pct, s.fallback, s.ask_above_pct, s.planning) == (
        500, 25, 100, 0, 40)
    assert json.loads(rs._path().read_text())["tokens"] == {"input_per_run": 7}
    monkeypatch.setenv(rs.ENV, rs.handoff())
    assert rs.current().margin_pct == 25 and rs.current().ask_above_pct == 0
    assert rs.current().planning == 40
    small, cfg = _small()
    info = request_budget.for_new_run(small, cfg)
    # The expected use + 25%, in tens; with nothing above it free of approval.
    assert info["limit"] == max(30, -(-info["expected"] * 125 // 1000) * 10)
    assert info["approve_above"] == info["limit"]


# ------------------------------------------------------------------ larger budgets

# Checks that up to twice the allowance is accepted, more is refused without
# --approve-larger-budget and accepted with it, and a definition's own limit follows the
# same rule.
def test_more_than_twice_the_allowance_needs_explicit_approval_on_the_command_line(tmp_path):
    small, cfg = _small()
    info = request_budget.for_new_run(small, cfg)
    n, ask = info["limit"], info["approve_above"]
    assert ask == 2 * n < 400 <= info["ceiling"]
    why, rec = _setup(tmp_path, small, cfg, "run-ask", limit=ask)
    assert why == "" and rec["by"] == "you" and rec["approved_larger"] is False
    why, rec = _setup(tmp_path, small, cfg, "run-ask1", limit=ask + 1)
    assert rec is None and why.startswith(
        f"the request limit {ask + 1} is more than this run is given without approval ({ask}; "
        f"its default is {n}: {info['basis']}); approve the larger budget "
        "(--approve-larger-budget)"), why
    # The long workflow's up-front request: one explicit approval, recorded.
    why, rec = _setup(tmp_path, small, cfg, "run-400", limit=400, approve=True)
    assert why == "" and rec["limit"] == 400 and rec["approved_larger"] is True
    assert rec["by"] == "you (Approve the larger budget)" and rec["default"] == n
    # A definition's own limit is held to the same rule.
    small["parameters"]["request_limit"] = 300
    why, rec = _setup(tmp_path, small, cfg, "run-def")
    assert rec is None and why.startswith("the request limit 300 is more than this run is given")


# Checks the page server's argument builder: the threshold needs approval and the
# ceiling is always refused with a recovery hint.
def test_the_server_refuses_more_than_the_threshold_without_approval_and_the_ceiling_always():
    from harness.ui.server import _request_limit_args

    small, cfg = _small()
    info = request_budget.for_new_run(small, cfg)
    n, ask = info["limit"], info["approve_above"]
    assert _request_limit_args(ask, False, info) == ["--request-limit", str(ask)]
    refused = _request_limit_args(ask + 1, False, info)
    assert refused["kind"] == "larger_budget" and refused["approve_above"] == ask
    assert f"more than this run is given without your approval ({ask}; its default is {n})" \
        in refused["error"]
    assert _request_limit_args(ask + 1, True, info) == ["--request-limit", str(ask + 1),
                                                        "--approve-larger-budget"]
    top = _request_limit_args(501, True, info)
    assert top["kind"] == "input" and "above the most a run can be given (500)" in top["error"]
    assert "Settings → Execution" in top["recovery"]


# Checks that the ceiling refuses an approved 501 and caps "Approve the larger budget"
# after a limit pause.
def test_the_ceiling_caps_every_limit_even_an_approved_one(tmp_path, monkeypatch):
    from harness.cli import _request_limit_setup

    small, cfg = _small()
    why, rec = _setup(tmp_path, small, cfg, "run-top", limit=501, approve=True)
    assert rec is None and why.startswith(
        "the request limit 501 is above the most a run can be given (500, Settings → "
        "Execution → Model requests per run)"), why
    # "Approve the larger budget" after a limit pause: twice the limit, never
    # above the ceiling.
    w = World(tmp_path / "w", monkeypatch)
    a = w.run("run-a", limit=6)                         # three calls, then none left
    assert a["paused"] is not None and a["paused"].reason == "limit"
    _settings(monkeypatch, ceiling=10)
    from harness.ui import scope_view

    v = scope_view.view(w.runs / "run-a", "paused_scope")
    assert (v["extra_requests"], v["new_limit"]) == (10, 10), v
    args = SimpleNamespace(config=str(CONFIG), request_limit=0, approved_plan="",
                           approve_larger=True, approved_by="", approve_larger_budget=False)
    assert _request_limit_setup(args, w.config, None, None, "run-a") == ""
    assert args.request_limit_set["limit"] == 10


# ------------------------------------------------------------------ resumes

# Checks that a resume gets what is left of the task's authorized 40, not 40 again from
# its definition.
def test_a_resume_does_not_take_a_fresh_budget_from_the_definition(tmp_path):
    small, cfg = _small()
    small["parameters"]["request_limit"] = 40
    cfg = cfg.model_copy(update={"runs_root": tmp_path / "runs"})
    why, rec = _setup(tmp_path, small, cfg, "run-a")
    assert why == "" and rec["limit"] == 40 and rec["by"] == "the task's own limit"
    request_limit.reset()
    request_limit.attach(tmp_path / "runs/run-a")
    g, _ = request_limit.reserve(30)
    request_limit.settle(g, 30)
    (tmp_path / "runs/run-b").mkdir(parents=True)
    from harness.record import run_build

    # A resume that stopped before sending anything (its record says so).
    (tmp_path / "runs/run-b/audit.jsonl").write_text(json.dumps(
        {"event": "run_start", "resumed_from": "run-a",
         "features": list(run_build.FEATURES), "schema_version": 7,
         "role_instructions": "agent-context"}) + "\n")
    info = request_budget.for_resume(None, tmp_path / "runs/run-b", small, cfg)
    # What is left of the 40, not 40 again for every resume.
    assert (info["kind"], info["authorized"], info["limit"]) == ("rest", 40, 10), info
    # And the resume is held to it, its definition's 40 notwithstanding.
    request_limit.reset()
    why, rec = _setup(tmp_path, small, cfg, "run-b", resumed_from="run-a")
    assert why == "" and rec["limit"] == 10 and rec["by"] == "default", (why, rec)


# Checks that a resume with a work plan stays within what is left, saying what the plan
# may need.
def test_a_plan_bounded_resume_stays_within_what_is_left(tmp_path, monkeypatch):
    from harness.record import work_plan

    w = World(tmp_path, monkeypatch)
    w.run("run-a", outcome="escalated_gate", limit=12)
    # Its dependency answer cannot be read now: the resume asks it again.
    unreadable_answer(w, "run-a", "dependency_check")
    plan = work_plan.compute(w.runs / "run-a", config_path=CONFIG)
    high = plan["estimate"]["requests_high"]
    got = request_budget.for_resume(plan, w.runs / "run-a", None, w.config)
    # 12 authorized, 8 used: 4 left, though the plan's calls may need up to 45.
    assert high == 45 and got["authorized"] == 12 and got["lineage_used"] == 8
    assert got["kind"] == "rest" and got["limit"] == 4, got
    assert got["basis"].endswith(f"; its work plan may need up to {high}"), got


# Checks that a budget pause states used, extra and why, and that the approved resume
# sends only the calls not yet made.
def test_a_budget_pause_says_used_proposed_and_why_and_resumes_without_repeating(
        tmp_path, monkeypatch):
    from harness.ui import scope_view

    w = World(tmp_path, monkeypatch)
    a = w.run("run-a", limit=4)                         # research 2, coordinator 2, then none left
    assert a["paused"] is not None and a["paused"].reason == "limit" and a["requests"] == 4
    v = scope_view.view(w.runs / "run-a", "paused_scope")
    # Consumed, what approving adds (all of it more: a resume counts its own), why.
    assert (v["used"], v["limit"], v["extra_requests"], v["new_limit"]) == (4, 4, 8, 8), v
    assert v["why_needed"] and v["role_words"], v
    b = w.run("run-b", "run-a", approve_larger=True)
    assert b["paused"] is None and b["plan"]["request_limit"] == 8
    sent = [t["text"][:6] for t in b["sent"]]
    assert sent == ["Check ", "Summar"], "only the calls the paused run had not made"
    assert {p["role"] for p in plan_calls(b) if p["outcome"] == "ok"} == {
        "dependency_check", "escalation"}


_KILLED = textwrap.dedent("""
    import os, signal, sys
    from pathlib import Path
    import pytest
    from tests.support import resume_chain_world as rcw

    mp = pytest.MonkeyPatch()
    real = rcw.World._call
    async def call(self, **kw):
        out = await real(self, **kw)
        if kw["stage"] == "dependency_check":
            os.kill(os.getpid(), signal.SIGKILL)       # killed between two calls
        return out
    mp.setattr(rcw.World, "_call", call)
    w = rcw.World(Path(sys.argv[1]), mp)
    w.run("run-b", "run-a", approve_larger=True)
""")


# Checks that an approved larger budget stays part of the task's authorization after the
# resumed process is killed, so the next resume gets what is left and repeats nothing.
def test_an_approved_larger_budget_is_kept_across_a_killed_resume(tmp_path, monkeypatch):
    from harness.cli import _request_limit_setup

    w = World(tmp_path, monkeypatch)
    w.run("run-a", limit=4)                             # paused at 4 of 4
    # "Approve the larger budget": run-b is given 8 more, then its process is
    # killed after the dependency check.
    done = subprocess.run([sys.executable, "-c", _KILLED, str(tmp_path)], cwd=ROOT,
                          capture_output=True, text=True, timeout=300, check=False)
    assert done.returncode == -signal.SIGKILL, done.stderr[-2000:]
    used = request_ledger.lineage_used(w.runs / "run-b")
    assert used["requests"] == 6 and used["unreported"] == 0, used
    # The task's authorization is the 4 used before run-b plus the 8 approved
    # for it: 6 are left.
    info = request_budget.for_resume(None, w.runs / "run-b", None, w.config)
    assert (info["authorized"], info["limit"]) == (12, 6), info
    args = SimpleNamespace(config=str(CONFIG), request_limit=0, approved_plan="",
                           approve_larger=False, approved_by="", approve_larger_budget=False)
    assert _request_limit_setup(args, w.config, None, None, "run-b") == ""
    assert args.request_limit_set["limit"] == 6 and args.request_limit_set["by"] == "default"
    # Resumed with that, nothing asked again: only the escalation is sent.
    c = w.run("run-c", "run-b")
    assert c["paused"] is None and [t["text"][:6] for t in c["sent"]] == ["Summar"]
    assert c["plan"]["request_limit"] == 6
