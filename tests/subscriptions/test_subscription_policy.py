# tests/subscriptions/test_subscription_policy.py
# Purpose: Checks a run's billing record, the classification of plan failures, and the
#   continuation of runs paused at a plan limit (scheduler, decisions and resume
#   requests).
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/ui/test_resume_search_switch.py imports CONFIG and paused_run.
# Deterministic: no runtime, no network. The account is a value; the run folders are
# written here the way a paused run writes them.

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from harness.config import load_config
from harness.record import checkpoints
from harness.subscription import classify, continuation, policy
from tests.support import chain_billing


# Autouse fixture: declares the pinned Codex runtime present, since these tests are
# about routing and billing (whether it is installed is checked in
# tests/subscriptions/test_subscription_codex.py).
@pytest.fixture(autouse=True)
def codex_installed(monkeypatch, tmp_path):
    from harness.runtime import toolchains

    monkeypatch.setattr(toolchains, "codex", lambda: {"version": "test", "home": tmp_path,
                                                      "binary": tmp_path / "codex"})

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
KNOWN = {m: {"input_modalities": ["text", "image"]} for m in ("gpt-5.6-terra", "gpt-5.6-luna")}


# Returns a connected policy.Account with two known models, with kw overriding fields.
def account(**kw) -> policy.Account:
    base = {"auth_state": "connected", "models": ["gpt-5.6-terra", "gpt-5.6-luna"],
            "known": KNOWN}
    return policy.Account(**{**base, **kw})


# Checks that a limit whose reset has passed is over, and one with a future or no reset
# is not.
def test_a_limit_with_a_reset_time_in_the_past_is_over():
    acc = account(limit={"kind": "allowance_exhausted", "reset_at": time.time() - 5})
    assert acc.limited_now() is False
    assert account(limit={"kind": "allowance_exhausted", "reset_at": time.time() + 60}).limited_now()
    assert account(limit={"kind": "allowance_exhausted", "reset_at": None}).limited_now()


# ------------------------------------------------------------------ in the run

# Checks that billing routes plan roles to the plan and others to the API, and that a
# recorded transition is read back by a process that continues the run.
def test_billing_sends_plan_roles_to_the_plan_and_the_rest_to_api(tmp_path):
    # Returns a run billing with a builder on ChatGPT and a synthesizer on Anthropic's
    # API.
    def frame():
        return chain_billing.billing(("builder", "chatgpt", "openai/gpt-5.6-terra"),
                                     ("synthesizer", "anthropic", "anthropic/claude-opus-5"),
                                     allowance=2.0, run_dir=tmp_path)
    b = frame()
    assert b.backend_for("builder", "openai/gpt-5.6-terra") == "plan"
    assert b.backend_for("synthesizer", "anthropic/claude-opus-5") == "api"
    b.record(to="api_fallback", reason="allowance_exhausted", role="builder",
             model="openai/gpt-5.6-terra")
    # Recorded beside the run, and read back by a process that continues it.
    again = frame()
    assert again.state == "api_fallback" and again.plan_roles == b.plan_roles
    [rec] = policy.transitions(tmp_path)
    assert rec["from"] == "plan" and rec["to"] == "api_fallback" and rec["allowance_usd"] == 2
    assert rec["policy"] == policy.CHAINS


# ------------------------------------------------------------------ failures

# Checks that a 429 with no kind is RATE_UNKNOWN, unconfirmed, with no reset and an
# explanation.
def test_a_429_whose_kind_was_lost_is_unknown_and_explained():
    f = classify.classify({"codexErrorInfo": {"responseTooManyFailedAttempts": {"httpStatusCode": 429}},
                           "message": "exceeded retry limit, last status: 429 Too Many Requests"})
    assert f.kind == classify.RATE_UNKNOWN and not f.confirmed and f.reset_at is None
    assert f.view()["explained"] == classify.EXPLAINED[classify.RATE_UNKNOWN]


# Checks that the subscription sharing limit is a confirmed EXHAUSTED failure labelled
# as the apps' allowance.
def test_the_sharing_limit_is_a_confirmed_limit_labelled_as_the_apps_allowance():
    f = classify.classify({"codexErrorInfo": "other", "message": json.dumps(
        {"error": {"code": "subscription_sharing_usage_limit_exceeded"}})})
    assert f.kind == classify.EXHAUSTED and f.confirmed
    assert f.label == "Usage limit for apps on this plan reached"
    assert "rather than your whole ChatGPT plan" in f.view()["explained"]


# Checks the failure kind classify derives from each structured Codex error and rate
# limit snapshot.
@pytest.mark.parametrize("error,limits,kind", [
    ({"codexErrorInfo": "usageLimitExceeded"}, {}, classify.EXHAUSTED),
    ({"codexErrorInfo": {"responseTooManyFailedAttempts": {"httpStatusCode": 429}}}, {},
     classify.RATE_UNKNOWN),
    ({"codexErrorInfo": "rateLimitExceeded"}, {}, classify.LIMITED),
    ({"codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 401}}}, {}, classify.AUTH),
    ({"codexErrorInfo": "unauthorized"}, {}, classify.AUTH),
    ({"codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 403}}}, {}, classify.REFUSED),
    ({"codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 503}}}, {}, classify.OUTAGE),
    ({"codexErrorInfo": "serverOverloaded"}, {}, classify.OUTAGE),
    ({"codexErrorInfo": {"responseStreamDisconnected": {"httpStatusCode": None}}}, {},
     classify.AMBIGUOUS),
    ({"codexErrorInfo": "contextWindowExceeded"}, {}, classify.ROLE),
    ({"codexErrorInfo": "other", "message": json.dumps({"error": {
        "code": "subscription_sharing_unsupported_capability"}})}, {}, classify.UNSUPPORTED),
    ({"codexErrorInfo": "other", "message": json.dumps({"error": {
        "code": "subscription_sharing_usage_limit_exceeded"}})}, {}, classify.EXHAUSTED),
    ({"codexErrorInfo": "other", "message": json.dumps({"error": {
        "code": "subscription_sharing_user_not_eligible"}})}, {}, classify.REFUSED),
    # Far ahead: the parameters are made when the suite is collected.
    ({"codexErrorInfo": {"responseTooManyFailedAttempts": {"httpStatusCode": 429}}},
     {"primary": {"usedPercent": 100, "resetsAt": time.time() + 10 ** 8}}, classify.EXHAUSTED),
])
def test_failures_are_classified_from_structured_signals(error, limits, kind):
    assert classify.classify(error, limits).kind == kind


# Checks that the reset time comes only from the provider's snapshot, never from message
# text.
def test_a_reset_time_is_only_ever_the_provider_s():
    later = time.time() + 900
    f = classify.classify({"codexErrorInfo": "usageLimitExceeded"},
                          {"primary": {"usedPercent": 100, "resetsAt": later},
                           "secondary": {"usedPercent": 40, "resetsAt": later + 9999}})
    assert f.reset_at == later
    assert classify.classify({"codexErrorInfo": "usageLimitExceeded"}, {}).reset_at is None
    # Message text is shown, never read for a decision.
    assert classify.classify({"codexErrorInfo": "usageLimitExceeded",
                              "message": "try again at 4:33 AM"}, {}).reset_at is None


# ------------------------------------------------------------------ continuation

# Writes a run folder as a run paused at a plan limit on openai leaves it.
# Returns: The run folder.
def paused_run(runs: Path, name: str, *, reset_at=None, on_limit="resume_automatically",
               kind="allowance_exhausted", used=10.0, seconds=3600.0) -> Path:
    run = runs / name
    run.mkdir(parents=True)
    cp = checkpoints.write(run, {"ticket_id": "T-1", "round": 1, "stage": "build",
                                 "detail": "Plan usage limit reached", "spend": {},
                                 "envelope_usd": 2.0, "working_usd": 1.8,
                                 "workflow_sha256": "", "deadline": {"seconds": seconds, "used": used},
                                 "kind": "plan_limit", "failure": {"kind": kind,
                                                                   "label": "Plan usage limit reached"},
                                 "provider": "openai", "model": "gpt-5.6-terra", "role": "builder",
                                 "thread_id": "thread-1", "reset_at": reset_at,
                                 "on_limit": on_limit, "policy": "subscription_only"})
    lines = [{"event": "budget_checkpoint", "ticket_id": "T-1", "round": 1, "stage": "build",
              "checkpoint_id": cp["checkpoint_id"], "sha256": cp["sha256"], "path": cp["path"],
              "detail": "x", "recorded_usd": 0.0, "envelope_usd": 2.0, "working_usd": 1.8},
             {"event": "ticket_outcome", "ticket_id": "T-1", "status": "paused_limit",
              "rounds_used": 1}]
    (run / "audit.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    return run


# Checks that the scheduler resumes a run only after its reset plus the margin, once,
# and that a restarted scheduler finds the decision already made.
def test_the_scheduler_resumes_once_after_the_reset_and_not_before(tmp_path):
    reset = time.time() + 600
    run = paused_run(tmp_path, "run-a", reset_at=reset)
    started: list = []
    now = [time.time()]
    s = continuation.Scheduler(tmp_path, lambda rid, aid: started.append((rid, aid)),
                               account_state=lambda: "connected", clock=lambda: now[0])
    assert s.tick() == [] and started == []
    now[0] = reset + continuation.MARGIN_SECONDS + 1
    assert s.tick() == ["run-a"]
    # Restarted: a new scheduler finds the decision already made.
    s2 = continuation.Scheduler(tmp_path, lambda rid, aid: started.append((rid, aid)),
                                account_state=lambda: "connected", clock=lambda: now[0])
    assert s2.tick() == [] and len(started) == 1
    [rec] = checkpoints.records(run)
    assert rec["by"] == "automatic" and rec["how"] == "plan" and rec["state"] == "approved"


# Checks that four schedulers scanning at once start one resume.
def test_two_schedulers_at_once_start_one_resume(tmp_path):
    reset = time.time() - 3600
    paused_run(tmp_path, "run-b", reset_at=reset)
    started: list = []
    barrier = threading.Barrier(4)

    # Runs one scheduler scan after the barrier.
    def go():
        s = continuation.Scheduler(tmp_path, lambda rid, aid: started.append(aid),
                                   account_state=lambda: "connected")
        barrier.wait()
        s.tick()

    ts = [threading.Thread(target=go) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(started) == 1


# Checks that a run is not due without a reset time, when set to ask, when its sign-in
# is at fault or expired, or when its time allowance is used.
@pytest.mark.parametrize("kw,state,why", [
    ({"reset_at": None}, "connected", "did not say"),
    ({"on_limit": "ask_me"}, "connected", "waiting for you"),
    ({"kind": "auth_expired"}, "connected", "sign-in"),
    ({}, "expired", "not signed in"),
    ({"used": 3600.0}, "connected", "time allowance"),
])
def test_no_automatic_resume_without_a_reset_time_a_choice_a_sign_in_or_time(tmp_path, kw, state, why):
    args = {"reset_at": time.time() - 3600, **kw}
    run = paused_run(tmp_path, "run-c", **args)
    ok, reason = continuation.due(run, time.time(), state)
    assert not ok and why in reason


# Checks that continue_plan takes no paid amount, that a person's and the scheduler's
# choices are one decision with a repeat flagged, and that an approval is applied once.
def test_a_person_s_choice_and_the_scheduler_s_are_one_decision(tmp_path):
    run = paused_run(tmp_path, "run-d", reset_at=time.time() - 3600)
    cp = continuation.checkpoint(run)
    # The one way on is the chain (no separate "continue on API keys" with
    # its own amount: paid work stays within the run's one allowance).
    with pytest.raises(TypeError):
        checkpoints.continue_plan(run, checkpoint_id=cp["checkpoint_id"],
                                  checkpoint_sha=cp["sha256"], key="tab-0", how="api",
                                  fallback_usd=3)
    mine = checkpoints.continue_plan(run, checkpoint_id=cp["checkpoint_id"],
                                     checkpoint_sha=cp["sha256"], key="tab-1", by="you")
    scheduler = checkpoints.continue_plan(run, checkpoint_id=cp["checkpoint_id"],
                                          checkpoint_sha=cp["sha256"], key="auto-1",
                                          by="automatic")
    resend = checkpoints.continue_plan(run, checkpoint_id=cp["checkpoint_id"],
                                       checkpoint_sha=cp["sha256"], key="tab-1", by="you")
    assert (mine["how"], mine["by"], mine["amount_usd"]) == ("plan", "you", 0.0)
    assert scheduler["already"] and scheduler["approval_id"] == mine["approval_id"]
    assert resend["repeat"]
    assert continuation.due(run, time.time(), "connected") == (False, "already decided")
    checkpoints.apply(run, approval_id=mine["approval_id"], new_run_id="run-e")
    with pytest.raises(checkpoints.AuthorisationError):
        checkpoints.apply(run, approval_id=mine["approval_id"], new_run_id="run-f")


# Checks that manual mode is kept, stops the scheduler, and leaves the next step to the
# person.
def test_switching_to_manual_survives_a_restart_and_stops_the_scheduler(tmp_path):
    run = paused_run(tmp_path, "run-g", reset_at=time.time() - 3600)
    continuation.set_mode(run, "manual")
    assert continuation.intent(run) ["mode"] == "manual"
    s = continuation.Scheduler(tmp_path, lambda *a: None, account_state=lambda: "connected")
    assert s.tick() == []
    v = continuation.view(run, account_state="connected")
    assert v["next"] == "your_choice" and v["intent"]["set_by"] == "you"


# Checks that a spending checkpoint cannot be continued as a plan limit.
def test_a_spending_checkpoint_is_not_continued_as_a_plan_limit(tmp_path):
    run = tmp_path / "run-h"
    run.mkdir()
    cp = checkpoints.write(run, {"ticket_id": "T-1", "kind": "spending", "envelope_usd": 2.0,
                                 "workflow_sha256": ""})
    (run / "audit.jsonl").write_text(json.dumps({
        "event": "budget_checkpoint", "ticket_id": "T-1", "round": 1, "stage": "build",
        "checkpoint_id": cp["checkpoint_id"], "sha256": cp["sha256"], "path": cp["path"],
        "detail": "x", "recorded_usd": 0.0, "envelope_usd": 2.0, "working_usd": 1.8}) + "\n")
    with pytest.raises(checkpoints.AuthorisationError, match="spending threshold"):
        checkpoints.continue_plan(run, checkpoint_id=cp["checkpoint_id"],
                                  checkpoint_sha=cp["sha256"], key="k")


# Checks that a run paused for an expired sign-in asks for a sign-in, then offers a
# resume to the person, never to the scheduler.
def test_a_run_paused_for_a_sign_in_waits_for_one_and_then_offers_to_resume(tmp_path):
    run = paused_run(tmp_path, "run-i", kind="auth_expired", reset_at=None)
    assert continuation.view(run, account_state="expired")["next"] == "sign_in"
    assert continuation.view(run, account_state="connected")["next"] == "your_choice"
    assert continuation.due(run, time.time(), "connected")[0] is False, \
        "a renewed sign-in is resumed by you, not by the scheduler"


# Checks that four tabs pressing Resume at once start one run and all get the same
# decision.
def test_resume_requests_from_several_tabs_start_one_run(tmp_path):
    from harness.ui import server

    config = load_config(CONFIG).model_copy(update={"runs_root": tmp_path / "runs"})
    run = paused_run(tmp_path / "runs", "run-tabs", reset_at=None)
    state = server.UIState(config, CONFIG, tmp_path / "tickets")
    spawned: list = []

    # Stand-in started process that never exits.
    class Proc:
        pid = 4242

        # Returns None (still running).
        def poll(self):
            return None

    # Stand-in spawn: records argv and returns a Proc.
    def spawn(argv, **kw):
        spawned.append(argv)
        return Proc()

    state.spawn = spawn
    answers: list = []
    barrier = threading.Barrier(4)

    # One tab's Resume request after the barrier.
    def tab(i):
        barrier.wait()
        answers.append(state.continuation_action("run-tabs", {"action": "resume", "key": f"tab-{i}"}))

    ts = [threading.Thread(target=tab, args=(i,)) for i in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(spawned) == 1, spawned
    ids = {a["decision"]["approval_id"] for a in answers}
    assert len(ids) == 1 and all(a.get("run_id") for a in answers)
    assert [r["state"] for r in checkpoints.records(run)] == ["approved"]


# Checks that four concurrent resume requests for an interrupted run start one run.
def test_two_tabs_resuming_an_interrupted_run_start_one(tmp_path):
    from harness.ui import server

    config = load_config(CONFIG).model_copy(update={"runs_root": tmp_path / "runs"})
    # An interrupted run as the harness writes one: a whole record of this
    # version, which ends in the operator's stop.
    from harness.record import events
    from tests.support import trouble_world as tw

    log, _run = tw.start(tmp_path / "runs", "run-stopped")
    log.record(events.RunInterrupted())
    state = server.UIState(config, CONFIG, tmp_path / "tickets")
    spawned: list = []

    # Stand-in started process that never exits.
    class Proc:
        pid = 4343

        # Returns None (still running).
        def poll(self):
            return None

    state.spawn = lambda argv, **kw: (spawned.append(argv), Proc())[1]
    barrier = threading.Barrier(4)
    answers: list = []

    # One tab's resume request after the barrier.
    def tab(i):
        barrier.wait()
        answers.append(state.resume_run("run-stopped", request_id=f"req-tab-{i:04d}"))

    ts = [threading.Thread(target=tab, args=(i,)) for i in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(spawned) == 1 and len({a["run_id"] for a in answers}) == 1, answers


# Checks that haskapTimeout is classified alike on Codex, Claude Code and the Kimi Code
# CLI: the role's failure, not a pause.
def test_a_turn_ended_by_its_time_limit_is_the_role_s_on_every_plan_runtime():
    from harness.subscription import claude_runtime, kimi_runtime

    codex = classify.classify({"codexErrorInfo": "haskapTimeout",
                               "message": "the turn exceeded its time limit"})
    claude = claude_runtime.failure_of(claude_runtime.TurnResult(
        status="failed", error={"code": "haskapTimeout", "message": "time limit"}))
    kimi = kimi_runtime.failure_of(kimi_runtime.TurnResult(
        status="failed", error={"code": "haskapTimeout", "message": "time limit"}))
    assert codex.kind == claude.kind == kimi.kind == classify.ROLE
    assert codex.code == claude.code == kimi.code == "haskapTimeout"
    assert codex.kind not in classify.PAUSES


# Checks that closing the UI server ends its scheduler thread, since the scheduler reads
# whatever environment is current at each scan.
def test_a_closed_ui_stops_its_plan_limit_scheduler(tmp_path):
    from harness.ui import server

    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs", "archive_root": tmp_path / "archive",
                "copy_root": tmp_path / "copies"})
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    sched = srv.RequestHandlerClass.state.continuations

    # Returns the live threads running this server's scheduler.
    def scanning():
        return [t for t in threading.enumerate()
                if getattr(getattr(t, "_target", None), "__self__", None) is sched and t.is_alive()]

    assert scanning(), "the UI started its scheduler"
    srv.server_close()
    deadline = time.monotonic() + 5
    while scanning() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not scanning(), "the scheduler outlived its closed UI"


