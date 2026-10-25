# tests/support/fix_world.py
# Purpose: Run records for a journey run and paused runs, SIMULATED with the harness's own writers.
# Used by: tests/ui/test_check_outcome_pages.py, tests/ui/test_resume_from_page.py,
#   tests/ui/test_resume_truth.py, tests/subscriptions/test_browser_request_bound.py,
#   tests/ui/test_resume_controls_ui.py.
# Written with AuditLog.record and the declared events, and the run definition through
# graph_world, in the shape of a live journey run (no content of it is used):
# * `journey_run`: the test engineer's tests sent back once by the fixed rules
#   (acceptance_tests_sent_back) and corrected; round 1's acceptance tests on a copy fail one of
#   146 parametrised tests, the application starts, browser acceptance FINISHES (its role ended
#   "ok") and its recorded result FAILED and blocks; reviewers pass; the coordinator asks for
#   round 2; round 2 passes everything and waits for approval.
# * `paused_run`: a run that ended paused, as `status` says (escalated_request_bound,
#   paused_limit or paused_budget).
# * `refused_resume` and `plan_limit_run`: a resume refused on its saved definition, and a run
#   paused at a plan limit with a checkpoint.

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from harness.record import events
from tests.support import audit_fixture as af
from tests.support import exec_world as xw
from tests.support import graph_world as gw

BUILDER = gw.BUILDER_ID
FILE = "tests/test_acceptance_converter.py"


# The 146 acceptance test ids, mostly parametrised: four functions with parameters and a few without.
# Errors: AssertionError when the list is not 146 long.
def acceptance_ids() -> list[str]:
    out = []
    for a in ("1", "2.5", "-3.75", "0"):
        for u in ("m", "km", "mi", "ft"):
            for v in ("m", "km", "mi", "ft"):
                out.append(f"{FILE}::test_convert_value_length_pairs[{a}-{u}-{v}]")
    for a in ("0", "100", "-40", "36.6"):
        for u in ("C", "F", "K"):
            for v in ("C", "F", "K"):
                out.append(f"{FILE}::test_convert_value_temperature_pairs[{a}-{u}-{v}]")
    out += [f"{FILE}::test_api_convert_invalid_returns_400_json_error_no_history[{i}]" for i in range(20)]
    out += [f"{FILE}::test_{n}" for n in (
        "index_lists_units", "history_empty", "history_limit_10", "history_order",
        "api_convert_success", "api_convert_identity", "api_malformed_json",
        "page_options_have_values", "page_shows_result", "page_shows_error",
        "default_db_under_app_folder", "requirements_declare_flask_and_pytest",
        "readme_documents_run", "static_assets_served", "history_persists_restart",
        "api_history_json", "api_rejects_mismatched_kinds", "rounding_six_places",
        "negative_values", "zero_values", "large_values", "unit_names_case",
        "form_submits_via_fetch", "no_external_requests", "port_from_env",
        "health_route")]
    assert len(out) == 146, len(out)
    return out


FAILING = f"{FILE}::test_page_options_have_values"


# Starts the journey run: the definition, ticket validation, a skipped Research and preparation,
# the test engineer twice (its first tests sent back by the fixed rules) and the accepted tests.
# Returns: (audit log, run directory).
def _head(root: Path, run_id: str, d: dict, c):
    log, run_dir = gw._start(root, run_id, d, c)
    log.record(gw._resolved(d).model_copy(update={"ts": c(0.3)}))
    log.record(events.TicketValidated(ticket_id="T-1", ts=c(1)))
    log.record(events.StageSkipped(ticket_id="T-1", stage="compare", role="rnd_compare",
                                   condition="the plan has no Research and preparation: the builder "
                                             "works from the task as written", ts=c(1.2)))
    # The test engineer, twice: its first tests sent back by the fixed rules.
    xw._role(log, c, 2, 99, stage="test_design", role="test_engineer", model=gw.CLAUDE, tools=6)
    log.record(events.AcceptanceTestsSentBack(
        ticket_id="T-1", attempt=1,
        problems=[("AC8 is covered only by tests that only check that files or names exist or contain "
                  "text (test_requirements_mention_flask); test the behaviour it states through the "
                  "interface"),
                  ("test_page_loads can skip itself; a test written first must fail, not skip, while "
                  "the code is missing")],
        criteria=[{"id": "AC8", "status": "existence_only",
                   "note": "its tests (test_requirements_mention_flask) only check that files or "
                           "names exist or contain text",
                   "tests": [f"{FILE}::test_requirements_mention_flask"],
                   "problems": [("AC8 is covered only by tests that only check that files or names "
                                "exist or contain text (test_requirements_mention_flask); test the "
                                "behaviour it states through the interface")]}],
        general=[("test_page_loads can skip itself; a test written first must fail, not skip, while "
                 "the code is missing")], ts=c(99.5)))
    xw._role(log, c, 100, 160, stage="test_design", role="test_engineer", model=gw.CLAUDE, tools=8)
    ids = acceptance_ids()
    log.record(events.AcceptanceTests(
        ticket_id="T-1", commit="0" * 40, files=[FILE],
        tests=[{"test_id": t, "covers": "AC1"} for t in ids], untestable=[],
        base_results={t: "failed" for t in ids}, revised=True,
        coverage=[{"id": f"AC{i}", "status": "behaviour", "tests": [], "behaviour": [],
                   "method": "", "note": ""} for i in range(1, 10)], ts=c(161)))
    (run_dir / "conversations").mkdir(exist_ok=True)
    return log, run_dir


# Records round `rnd`'s acceptance test check (the `failing` ids failed, with a failure excerpt for
# each) and the application launch check, from time `t`.
def _checks(log, c, rnd: int, t: float, *, failing: list[str]) -> None:
    ids = acceptance_ids()
    results = {i: ("failed" if i in failing else "passed") for i in ids}
    log.record(events.CheckStarted(check="acceptance_tests", ticket_id="T-1", round=rnd,
                                   candidate_id="candidate-a", builder_id=BUILDER, ts=c(t)))
    log.record(events.CheckEnded(check="acceptance_tests", outcome="failed" if failing else "passed",
                                 duration_ms=1000, ticket_id="T-1", round=rnd,
                                 candidate_id="candidate-a", builder_id=BUILDER,
                                 detail=", ".join(f"{k}: {v}" for k, v in results.items())[:3000],
                                 ts=c(t + 1)))
    # Why it failed: a failing test's kind, cause and excerpt.
    # Round 2 passes, so it has none.
    why = {f: {"kind": "environment", "cause": "playwright._impl._errors.Error: Executable doesn't exist",
               "excerpt": "_ test_page_options_have_values _\n>   browser = p.chromium.launch()\n"
                          "E   playwright._impl._errors.Error: Executable doesn't exist at "
                          "/ms-playwright/chromium (simulated)"} for f in failing}
    log.record(events.AcceptanceTestsRun(
        ticket_id="T-1", round=rnd, candidate_id="candidate-a", revision=str(rnd) * 40, results=results,
        **({"failures": why, "runner": {"end": "tests_failed",
                                        "words": "the tests ran and at least one failed (exit 1)"},
            "log": f"specialists/tests/candidate-a-r{rnd}/output.log"} if failing else {}),
        ts=c(t + 1.1)))
    log.record(events.CheckStarted(check="app_launch", ticket_id="T-1", round=rnd,
                                   candidate_id="candidate-a", builder_id=BUILDER, ts=c(t + 1.2)))
    log.record(events.CheckEnded(check="app_launch", outcome="ready", duration_ms=450, detail="",
                                 ticket_id="T-1", round=rnd, candidate_id="candidate-a",
                                 builder_id=BUILDER, ts=c(t + 1.7)))


# Records round `rnd`'s browser acceptance role and its result: 1 of 14 assertions failed and
# blocking when `failed`, else all 12 held.
def _specialist(log, c, rnd: int, t: float, *, failed: bool) -> None:
    xw._role(log, c, t, t + 150, stage="acceptance", role="browser_acceptance",
             candidate_id="candidate-a", rnd=rnd, model=gw.SOL, tools=37)
    asserts = [{"id": f"A{i}", "kind": "assert_text", "passed": not (failed and i == 3),
                "selector": "select option" if i == 3 else "#result",
                "expected": "value attributes" if i == 3 else "ok",
                "actual": "no value attributes" if (failed and i == 3) else "ok"}
               for i in range(1, 15 if failed else 13)]
    log.record(events.SpecialistChecked(
        ticket_id="T-1", round=rnd, stage="acceptance", role="browser_acceptance",
        profile="browser-acceptance@1", revision=str(rnd) * 40,
        outcome="failed" if failed else "passed", authority="blocking", blocking=failed,
        summary=("1 of 14 assertions failed; replaying the recorded steps without the model failed "
                 "the same way." if failed else "All 12 assertions held."),
        candidate_id="candidate-a", reproduced=True if failed else None, assertions=asserts,
        classification="application" if failed else "", label="Browser acceptance",
        ts=c(t + 152)))


# Writes the journey run described in the module comment under `root`.
# Returns: the run directory.
def journey_run(root: Path, run_id: str = "run-fix-journey") -> Path:
    c = gw.Clock(datetime(2026, 10, 12, 10, 52, 37, tzinfo=UTC))
    d = xw.team(helpers={})
    log, run_dir = _head(root, run_id, d, c)
    spans: list = []
    xw._round(log, c, 1, 200, tests_passed=True, lines=349, spans=spans)
    _checks(log, c, 1, 534, failing=[FAILING])
    _specialist(log, c, 1, 540, failed=True)
    for role, t in (("security_reviewer", 700), ("architecture_reviewer", 701)):
        xw._role(log, c, t, t + 25, stage="review", role=role, candidate_id="candidate-a", rnd=1,
                 model=gw.SOL, tools=1)
        log.record(af.verdict(role=role, verdict="pass", model=gw.SOL["model"], round=1, ts=c(t + 26)))
    log.record(events.CandidateStatuses(ticket_id="T-1", round=1, statuses=[
        {"branch": "b1", "candidate_id": "candidate-a", "builder_id": BUILDER, "state": "failed_check",
         "reasons": [("browser acceptance: 1 of 14 assertions failed; replaying the recorded steps "
                     "without the model failed the same way.")]}], ts=c(730)))
    xw._role(log, c, 731, 770, stage="synthesize", role="synthesizer", rnd=1, model=gw.KIMI_CODE)
    log.record(events.Synthesis(ticket_id="T-1", round=1, action="revise", branches=[],
                                rationale="Browser acceptance failed (simulated).", ts=c(771)))
    log.record(events.RepairBaseline(ticket_id="T-1", round=1, branch="b1", candidate_id="candidate-a",
                                     commit="f" * 40, chosen_by="coordinator", ts=c(772)))
    xw._round(log, c, 2, 780, tests_passed=True, lines=349, spans=spans)
    _checks(log, c, 2, 1114, failing=[])
    _specialist(log, c, 2, 1120, failed=False)
    for role, t in (("security_reviewer", 1280), ("architecture_reviewer", 1281)):
        xw._role(log, c, t, t + 30, stage="review", role=role, candidate_id="candidate-a", rnd=2,
                 model=gw.SOL, tools=2)
        log.record(af.verdict(role=role, verdict="pass", model=gw.SOL["model"], round=2, branch="b2",
                              ts=c(t + 31)))
    log.record(events.CandidateStatuses(ticket_id="T-1", round=2, statuses=[
        {"branch": "b2", "candidate_id": "candidate-a", "builder_id": BUILDER, "state": "eligible",
         "reasons": []}], ts=c(1320)))
    log.record(events.StageSkipped(ticket_id="T-1", round=2, stage="synthesize", role="synthesizer",
                                   condition="exactly one candidate is eligible, so there is nothing "
                                             "to choose between", ts=c(1321)))
    log.record(events.StageSkipped(ticket_id="T-1", round=2, stage="dependency_check",
                                   role="dependency_check",
                                   condition="no dependency manifest changed in the selected diff",
                                   ts=c(1322)))
    log.record(events.Gate(ticket_id="T-1", round=2, branch="b2", passed=False,
                           failures=["human_approval"], findings=[], ts=c(1330)))
    log.record(events.StageSkipped(ticket_id="T-1", round=2, stage="escalate", role="escalation",
                                   condition="every check passed except human approval, which a "
                                             "person gives after reading the diff", ts=c(1330.5)))
    log.record(af.outcome("awaiting_approval", rounds_used=2).model_copy(update={"ts": c(1331)}))
    log.record(af.run_end().model_copy(update={"ts": c(1332)}))
    gw._spans(run_dir, spans)
    return run_dir


# Writes a run whose round 1 builder paused (its requests used, or a plan limit), the run paused
# with its work saved, ending with outcome `status`.
# Returns: the run directory.
def paused_run(root: Path, run_id: str, status: str) -> Path:
    c = gw.Clock(datetime(2026, 10, 12, 9, 0, 0, tzinfo=UTC))
    d = xw.team(helpers={})
    log, run_dir = gw._start(root, run_id, d, c)
    log.record(gw._resolved(d).model_copy(update={"ts": c(0.3)}))
    log.record(events.TicketValidated(ticket_id="T-1", ts=c(1)))
    log.record(af.round_start(1).model_copy(update={"ts": c(2)}))
    xw._role(log, c, 3, 300, stage="build", role="builder", builder_id=BUILDER,
             candidate_id="candidate-a", rnd=1, model=gw.CLAUDE, tools=4, outcome="paused")
    if status == "escalated_request_bound":
        log.record(events.Escalated(ticket_id="T-1", reason="request_bound",
                                    detail="Builder used all 40 requests (simulated)", rounds=1,
                                    ts=c(301)))
    log.record(af.outcome(status).model_copy(update={"ts": c(302)}))
    log.record(af.run_end().model_copy(update={"ts": c(303)}))
    (run_dir / "conversations").mkdir(exist_ok=True)
    return run_dir


# Moves every chain of the team definition to a subscription route (no API key route).
# Returns: the same dict, changed in place.
def _subscriptions_only(d: dict) -> dict:
    swap = {"openai": gw.ASTRA, "kimi": gw.KIMI_CODE}
    for a in (d.get("parameters") or {}).get("agents", {}).values():
        a["chain"] = [swap.get(e.get("route"), e) for e in a.get("chain") or []]
    return d


# Writes the run that resumed `origin_dir` with `approval_id` and refused to start on its saved
# definition: its approval applied, a run_failed refusal with the recorded reason, no work.
# Returns: the run directory.
# Side effects: applies the checkpoint approval in origin_dir.
def refused_resume(root: Path, origin_dir: Path, run_id: str, approval_id: str) -> Path:
    from harness.record import checkpoints
    from harness.record.audit import AuditLog
    from harness.workflow import definition as wf

    c = gw.Clock(datetime(2026, 10, 12, 13, 14, 0, tzinfo=UTC))
    run_dir = Path(root) / run_id
    run_dir.mkdir(parents=True)
    log = AuditLog(Path(root), run_id)
    log.record(af.run_start(objective="", workflow_sha256=wf.sha256(wf.load_saved(origin_dir)),
                            resumed_from=origin_dir.name, ts=c(0)))
    checkpoints.apply(origin_dir, approval_id=approval_id, new_run_id=run_id)
    log.record(events.RunFailed(stage=None, outcome="refused", ts=c(1), detail=(
        "the workflow definition cannot run: stack.plan.merged: has 2 entries; this definition "
        "has 3 (the structure is generated, not edited)")))
    log.record(af.run_end().model_copy(update={"ts": c(2)}))
    return run_dir


# Writes a run made from `origin` (its working_copy names it; no work in a copy yet) that paused at
# a plan limit with a checkpoint, as harness.subscription.continuation reads one, so the person may
# continue it.
# Inputs: subscriptions_only puts every chain on a subscription route; reset_at (epoch seconds) is
#   the reset the provider said, and on_limit the run's choice at setup ("ask", or
#   "resume_automatically").
# Returns: the run directory.
def plan_limit_run(root: Path, run_id: str, origin: Path, *, subscriptions_only: bool = False,
                   reset_at: float | None = None, on_limit: str = "ask") -> Path:
    from harness.record import checkpoints

    c = gw.Clock(datetime(2026, 10, 12, 9, 0, 0, tzinfo=UTC))
    d = xw.team(helpers={})
    if subscriptions_only:
        d = _subscriptions_only(d)
    log, run_dir = gw._start(root, run_id, d, c)
    log.record(events.WorkingCopy(path="", origin=str(origin), base_sha="0" * 40, reused=False,
                                  ts=c(0.2)))
    log.record(events.TicketValidated(ticket_id="T-1", ts=c(1)))
    log.record(af.round_start(1).model_copy(update={"ts": c(2)}))
    xw._role(log, c, 3, 300, stage="build", role="builder", builder_id=BUILDER,
             candidate_id="candidate-a", rnd=1, model=gw.CLAUDE, tools=4, outcome="paused")
    cp = checkpoints.write(run_dir, {"kind": "plan_limit", "reason": "limit",
                                     "on_limit": on_limit, "provider": "openai",
                                     **({"reset_at": reset_at} if reset_at else {}),
                                     "model": "openai/gpt-6-sol", "role": "builder",
                                     "failure": {"kind": "limit", "label": "Usage limit reached"},
                                     "envelope_usd": 0.0})
    log.record(events.BudgetCheckpoint(ticket_id="T-1", round=1, stage="build",
                                       checkpoint_id=cp["checkpoint_id"], sha256=cp["sha256"],
                                       path=cp["path"], detail="simulated plan limit",
                                       recorded_usd=0.0, envelope_usd=0.0, working_usd=0.0,
                                       ts=c(301)))
    log.record(af.outcome("paused_limit").model_copy(update={"ts": c(302)}))
    log.record(af.run_end().model_copy(update={"ts": c(303)}))
    (run_dir / "conversations").mkdir(exist_ok=True)
    return run_dir


__all__ = ("FAILING", "acceptance_ids", "journey_run", "paused_run", "plan_limit_run",
           "refused_resume")
