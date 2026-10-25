# tests/execution/test_resume_plan.py
# Purpose: Checks the resume work plan shared by the preview and the resume, the scope guard that
#   pauses a call outside the approved plan before it is sent, and the hard run request limit,
#   on chains of two to five runs.
# Used by: pytest (scripts/run_tests.py collects it).
# work_plan gives each planned call take_up, take_up_then_continue, ask_again or new, with a
# reason, marks what follows a call made again as "may be asked again", and labels its request
# count an estimate. The resume records the plan (resume_plan_approved) and a call outside it
# pauses the run before sending (paused_scope) until the larger resume is approved. Every turn
# is given at most what is left of the request limit and a request past it is never sent.
# Chains run on tests/support/resume_chain_world.py: the real run_traced_role, plan_role, resume
# preview and the CLI's setup, with a stand-in plan session. Synthetic records only.

from __future__ import annotations

import asyncio
import json
import threading

import pytest

from harness.record import work_plan
from harness.subscription import request_limit
from tests.support.resume_chain_world import CALLS, CONFIG, World, plan_calls


# Autouse: resets the run's request limit before and after each test.
@pytest.fixture(autouse=True)
def _fresh_limit():
    request_limit.reset()
    yield
    request_limit.reset()


# ------------------------------------------------------------------ the work plan

# Returns a resume preview report for a run that escalated at the gate: every finished call
#   taken up by its text except the dependency check, whose answer is not settled.
def _unsettled_dependency_report() -> dict:
    took = [{"role": r, "round": n, "conversation_id": f"{i:032x}", "verdict": "take_up",
             "by": "its text"}
            for i, (r, n) in enumerate([("rnd_compare", None), ("builder", 1),
                                        ("documentation", 1), ("browser_acceptance", 1),
                                        ("security_reviewer", 1), ("architecture_reviewer", 1),
                                        ("synthesizer", 1)])]
    return {"ended": {"ticket_outcome": "escalated_gate"},
            "defect_fixed": {"resumable": True, "kind": "unsettled_takeup"},
            "finished": [*took,
                         {"role": "dependency_check", "round": None, "conversation_id": "d" * 32,
                          "verdict": "ask_again", "by": "its answer is not a settled result"},
                         {"role": "escalation", "round": None, "conversation_id": "e" * 32,
                          "verdict": "take_up", "by": "its text"}],
            "calls": [], "at_risk": []}


# Only the unsettled dependency check is sent again; the escalation after it may be asked again,
#   and the request estimate and rendered plan say so without any money amount.
def test_a_resume_asks_only_the_unsettled_dependency_check_and_says_what_may_follow():
    plan = work_plan.from_report(_unsettled_dependency_report(), bounds={"dependency_check": 40, "escalation": 40},
                                 recorded={"escalation": [1, 1]},
                                 search_per_call={"dependency_check": 2})
    sends = [it for it in plan["items"] if it["decision"] in work_plan.SENDS
             and not it.get("may_ask_again")]
    assert [(it["role"], it["decision"]) for it in sends] == [("dependency_check", "ask_again")]
    assert sum(it["decision"] == "take_up" for it in plan["items"]) == 8
    esc = next(it for it in plan["items"] if it["role"] == "escalation")
    assert "Dependency check answers differently" in esc["may_ask_again"]
    assert plan["rest_open"] is False
    est = plan["estimate"]
    assert est["label"] == "estimate" and est["requests_low"] == 1
    # The dependency check at its own bound (40 + the nudge), the escalation at
    # most twice what it used before: 41 + 2. The limit the resume runs under.
    assert est["requests_high"] == 43
    text = "\n".join(work_plan.render(plan, 43))
    assert "ASK_AGAIN: Dependency check" in text and "up to 2 web search" in text
    assert "an estimate" in text and "$" not in text and "USD" not in text
    assert "If a planned call's answer means more work" in text


# Each verdict and call action maps to its plan decision and reason, and the plan's digest
#   ignores wording but changes with a decision.
def test_decisions_reasons_and_the_digest():
    rep = {"ended": {"ticket_outcome": "interrupted"}, "at_risk": [{"conversation_id": "b" * 32}],
           "finished": [
               {"role": "rnd_compare", "conversation_id": "a" * 32,
                "verdict": "take_up_then_continue", "by": "for the search the task needs"},
               {"role": "security_reviewer", "round": 1, "conversation_id": "b" * 32,
                "verdict": "take_up", "by": "its text"},
               {"role": "helper", "conversation_id": "c" * 32, "verdict": "not_checked",
                "by": "the delegation tree's"}],
           "calls": [{"role": "builder", "conversation_id": "f" * 32, "action": "recover",
                      "origin_status": "interrupted"},
                     {"role": "documentation", "conversation_id": "9" * 32, "action": "continue",
                      "origin_status": "paused", "detail": "its session goes on."}]}
    plan = work_plan.from_report(rep)
    by = {it["role"]: it for it in plan["items"]}
    assert by["rnd_compare"]["decision"] == "take_up_then_continue"
    assert by["security_reviewer"]["may_ask_again"]
    assert by["helper"]["decision"] == "take_up" and by["helper"]["may_ask_again"]
    assert by["builder"]["decision"] == "take_up" and "runtime's own record" in by["builder"]["reason"]
    assert by["documentation"]["decision"] == "ask_again"
    assert plan["rest_open"] is True
    again = work_plan.from_report(json.loads(json.dumps(rep)))
    assert again["sha256"] == plan["sha256"]
    rep["finished"][1]["by"] = "its text, reworded"          # wording: the same plan
    assert work_plan.from_report(rep)["sha256"] == plan["sha256"]
    rep["finished"][1]["verdict"] = "ask_again"              # a decision: another plan
    assert work_plan.from_report(rep)["sha256"] != plan["sha256"]


# Calls that come before the dependency check in the workflow are not marked may-ask-again,
#   although an older run's dependency check is listed first; the unfinished escalation is new.
def test_what_may_change_follows_the_workflow_not_the_order_runs_are_listed_in():
    rep = {"ended": {"ticket_outcome": "escalated_gate"}, "calls": [], "at_risk": [],
           "finished": [{"role": "dependency_check", "conversation_id": "d" * 32,
                         "verdict": "ask_again", "by": "not settled", "from_run": "run-a"},
                        {"role": "rnd_compare", "conversation_id": "a" * 32,
                         "verdict": "take_up", "by": "its text"},
                        {"role": "synthesizer", "round": 1, "conversation_id": "b" * 32,
                         "verdict": "take_up", "by": "its text"}]}
    by = {it["role"]: it for it in work_plan.from_report(rep)["items"]}
    assert not by["rnd_compare"].get("may_ask_again")
    assert not by["synthesizer"].get("may_ask_again")
    assert by["escalation"]["decision"] == "new" and by["escalation"]["may_ask_again"]


# ------------------------------------------------------------------ the guard itself

# A synthesizer call left without an answer is placed in its round from its audit record, so
#   the documentation call before it in that round is taken up without may-ask-again.
def test_a_call_left_unanswered_in_a_round_does_not_make_the_calls_before_it_in_that_round_uncertain(
        tmp_path, monkeypatch):
    from harness.agents import schemas as S
    from harness.agents.sdk_stages import conversations_dir
    from harness.models import Role

    w = World(tmp_path, monkeypatch)
    calls = (("compare", Role.RND_COMPARE, S.CompareOut, "Produce exactly three approaches for: T"),
             ("document", Role.DOCUMENTATION, S.DocumentationOut, "Document T", 1),
             ("synthesize", Role.SYNTHESIZER, S.SynthesisOut, "Decide between the candidates of T", 1))
    w.run("run-a", calls=calls, stop_after=len(calls), outcome="interrupted")
    audit = [json.loads(x) for x in (w.runs / "run-a" / "audit.jsonl").read_text().splitlines()]
    [conv] = [e["conversation_id"] for e in audit
              if e.get("event") == "plan_call" and e.get("role") == "synthesizer"]
    # The coordinator's call ended without an answer (the run stopped during
    # it): its records as the product's chain step writes them then.
    rec_path = conversations_dir(w.config, "run-a") / conv / "plan.json"
    rec = json.loads(rec_path.read_text())
    rec.update(status="running", answer=None)
    rec_path.write_text(json.dumps(rec))
    for name in ("audit.jsonl", "spans.jsonl"):
        f = w.runs / "run-a" / name
        rows = [json.loads(x) for x in f.read_text().splitlines()]
        for r in rows:
            if r.get("conversation_id") == conv and "outcome" in r:
                r["outcome"] = "interrupted"
        f.write_text("".join(json.dumps(r) + "\n" for r in rows))
    plan = work_plan.compute(w.runs / "run-a", config_path=CONFIG)
    by = {it["role"]: it for it in plan["items"]}
    assert by["documentation"]["decision"] == work_plan.TAKE_UP, by["documentation"]
    assert not by["documentation"].get("may_ask_again"), by["documentation"]
    assert by["synthesizer"]["decision"] == work_plan.ASK_AGAIN and by["synthesizer"]["round"] == 1
    assert not by["rnd_compare"].get("may_ask_again"), by["rnd_compare"]


# Returns a request_limit.Scope for an approved plan of items (digest "x").
def _scope(items, rest_open=False):
    return request_limit.Scope.of_plan({"items": items, "rest_open": rest_open, "sha256": "x"})


# Audit stand-in that keeps the recorded events in rows.
class _Audit:
    # Starts with no rows.
    def __init__(self):
        self.rows = []

    # Appends e to rows.
    def record(self, e):
        self.rows.append(e)


# A planned call is sent once and a second send pauses as outside the plan and is recorded;
#   continuing a finished call, and new work when the rest is not open, pause too; a helper
#   goes on only as part of a call the run admitted (below).
def test_a_call_outside_the_plan_pauses_before_sending_and_is_recorded():
    audit = _Audit()
    request_limit.configure(limit=None, audit=audit, scope=_scope(
        [{"role": "dependency_check", "round": None, "decision": "ask_again"}]))
    tok = request_limit.CALL.set({"role": "dependency_check", "round": None,
                                  "finished_before": True})
    request_limit.before_send("new")                       # planned: goes on
    with pytest.raises(request_limit.ScopePaused) as stop:  # a second one is not
        request_limit.before_send("new")
    request_limit.CALL.reset(tok)
    assert stop.value.reason == "outside"
    assert stop.value.detail.startswith("Paused before sending: Dependency check was finished")
    assert [type(e).__name__ for e in audit.rows] == ["RequestLimitPaused"]
    tok = request_limit.CALL.set({"role": "rnd_compare", "finished_before": True})
    with pytest.raises(request_limit.ScopePaused, match="go on with it in its thread"):
        request_limit.before_send("continue")
    request_limit.CALL.reset(tok)
    # New work: only where the rest of the workflow runs.
    for open_, raises in ((True, False), (False, True)):
        request_limit.configure(limit=None, scope=_scope([], rest_open=open_))
        tok = request_limit.CALL.set({"role": "builder", "round": 2, "finished_before": False})
        if raises:
            with pytest.raises(request_limit.ScopePaused, match="new work the approved plan"):
                request_limit.before_send("new")
        else:
            request_limit.before_send("new")
        request_limit.CALL.reset(tok)


# Sends a call of `role` in round `rnd` (new work), as a helper asked for by `asked` (a
#   (role, round) place) when given.
# Returns: "" when it went on, else the pause's detail.
def _send(role, rnd, asked=None):
    from types import SimpleNamespace

    from harness import delegation

    node = delegation.HELPER_NODE.set((None, SimpleNamespace(role=asked[0], round=asked[1]))
                                      if asked else None)
    tok = request_limit.CALL.set({"role": role, "round": rnd, "finished_before": False})
    try:
        request_limit.before_send("new")
        return ""
    except request_limit.ScopePaused as stop:
        return stop.detail
    finally:
        request_limit.CALL.reset(tok)
        delegation.HELPER_NODE.reset(node)


# With the rest of the workflow open, the plan holds new work from the round where the run
#   stopped on (that round, later ones, the gate); new work in an earlier round, or before
#   the rounds once they began, pauses unsent. A helper goes on as part of the call that
#   asked for it only when the run admitted that call; one the plan lists goes on by itself.
def test_new_work_and_helpers_outside_the_rest_of_the_workflow_pause():
    stopped_in_round_2 = [{"role": "rnd_compare", "round": None, "decision": "take_up"},
                          {"role": "builder", "round": 1, "decision": "take_up"},
                          {"role": "builder", "round": 2, "decision": "ask_again"}]
    request_limit.configure(limit=None, scope=_scope(stopped_in_round_2, rest_open=True))
    assert _send("builder", 2) == ""                       # planned
    assert _send("security_reviewer", 2) == ""             # the rest: the round it stopped in
    assert _send("builder", 3) == "" and _send("dependency_check", None) == ""
    for role, rnd in (("security_reviewer", 1), ("test_engineer", None)):
        why = _send(role, rnd)
        assert why.startswith("Paused before sending: ") and "had passed it" in why, why
        assert "the rest of the workflow runs from round 2" in why
    # Helpers: of an admitted call, yes; of a call never admitted, or of nobody, no.
    assert _send("helper", 2, asked=("builder", 2)) == ""
    assert _send("helper", 3, asked=("helper", 2)) == "", "a helper of an admitted helper"
    why = _send("helper", 1, asked=("architecture_reviewer", 1))
    assert "a helper asked for by Architecture reviewer of round 1 is part of a call the " \
           "approved plan does not include" in why, why
    assert "is part of a call" in _send("helper", None)
    # A helper the plan lists (a finished one that may be asked again) goes on by itself.
    request_limit.configure(limit=None, scope=_scope(
        [{"role": "helper", "round": 1, "decision": "take_up", "may_ask_again": "x"}],
        rest_open=True))
    assert _send("helper", 1) == "" and "is part of a call" in _send("helper", 1)
    # Nothing done yet: the whole workflow is the rest.
    request_limit.configure(limit=None, scope=_scope([], rest_open=True))
    assert _send("rnd_compare", None) == "" and _send("builder", 1) == ""


# Concurrent reservations never grant more than the limit in total; the proxy's per-request
#   count refuses past it and can give one back; with no limit a reservation is not lowered.
def test_the_limit_is_hard_across_calls_at_once():
    request_limit.configure(limit=10)
    grants = []

    # Reserves 4 requests, records the grant (0 when paused) and settles it as used.
    def turn():
        try:
            g, _ = request_limit.reserve(4)
        except request_limit.ScopePaused:
            grants.append(0)
            return
        grants.append(g)
        request_limit.settle(g, g)

    threads = [threading.Thread(target=turn) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(grants) == 10 and request_limit.used() == 10
    with pytest.raises(request_limit.ScopePaused, match="used its request limit"):
        request_limit.before_send("new")
    # The proxy's count, before a request is sent; one refused later is given back.
    request_limit.configure(limit=2)
    assert request_limit.take_one() == "" and request_limit.take_one() == ""
    assert "request limit of 2 model requests; not sent" in request_limit.take_one()
    request_limit.untake()
    assert request_limit.take_one() == ""
    # No limit: nothing is lowered.
    request_limit.configure(limit=None)
    assert request_limit.reserve(7) == (7, False)


# On the real plan path a turn is given what is left of the limit as max_requests and the run
#   pauses at it; a call outside the plan opens no session.
def test_a_plan_turn_is_given_what_the_run_has_left_and_pauses_there(monkeypatch, tmp_path):
    from harness.agents import schemas
    from harness.config import ModelSpec
    from harness.models import Role
    from harness.subscription import plan_role

    w = World(tmp_path, monkeypatch)
    w.requests = 5
    opened = []
    real = plan_role.session
    monkeypatch.setattr(plan_role, "session", lambda **k: (opened.append(k), real(**k))[1])
    request_limit.configure(limit=3)

    # Runs one synthesizer call on the plan path.
    # Returns: its result.
    def call():
        return asyncio.run(plan_role.run_role_on_plan(
            role=Role.SYNTHESIZER, spec=ModelSpec(model="openai/gpt-5.6-terra",
                                                  api_key_env="OPENAI_API_KEY"),
            message="m", response_schema=schemas.SynthesisOut, config=w.config,
            config_path=w.config.repo_path / "x.yaml", workspace=None))

    with pytest.raises(request_limit.ScopePaused) as stop:
        call()
    assert stop.value.reason == "limit" and request_limit.used() == 3
    assert [t["max_requests"] for t in w.turns] == [3]
    request_limit.configure(limit=None, scope=_scope([]))
    tok = request_limit.CALL.set({"role": "synthesizer", "finished_before": True})
    try:
        with pytest.raises(request_limit.ScopePaused):
            call()
    finally:
        request_limit.CALL.reset(tok)
    assert len(opened) == 1, "nothing was opened, nothing sent, for the call outside the plan"


# Under a request grant, an API call's step bound is what the run has left; without one it is
#   max_iterations_per_agent.
def test_an_api_calls_step_bound_is_what_the_run_has_left(tmp_path, monkeypatch):
    from harness.agents import roles
    from harness.models import Role

    w = World(tmp_path, monkeypatch)
    request_limit.configure(limit=5)
    request_limit.settle(None, 3)
    tok = request_limit.GRANT.set(request_limit.grant_steps(40))
    try:
        assert roles._steps_for(w.config, Role.BUILDER) == 2
    finally:
        request_limit.GRANT.reset(tok)
    assert roles._steps_for(w.config, Role.BUILDER) == w.config.max_iterations_per_agent


# A request-limit stop is recorded as a resumable paused_scope outcome with a resume_scope
#   checkpoint.
def test_the_stop_is_recorded_as_a_pause_for_approval(tmp_path):
    from harness import pipeline
    from harness.record import checkpoints, statuses
    from harness.record.audit import AuditLog

    audit = AuditLog(tmp_path, "run-x")
    stop = request_limit.ScopePaused("limit", "Paused before sending: this run used its "
                                     "request limit (3 of 3 model requests).", used=3, limit=3)
    tok = checkpoints.RUN_DIR.set(audit.dir)
    try:
        pipeline._record_budget_stop(audit, type("T", (), {"id": "T-1"})(), stop, round_no=1,
                                     stage="build", rounds_used=1)
    finally:
        checkpoints.RUN_DIR.reset(tok)
    rows = [json.loads(x) for x in (audit.dir / "audit.jsonl").read_text().splitlines()]
    assert [e["status"] for e in rows if e["event"] == "ticket_outcome"] == ["paused_scope"]
    content = checkpoints.latest(audit.dir)["content"]
    assert content["kind"] == "resume_scope" and content["reason"] == "limit"
    assert "paused_scope" in statuses.RESUMABLE


# The CLI setup refuses an approved plan digest that differs from the current plan, and refuses
#   approve_larger when the run did not pause for approval.
def test_a_resume_refuses_a_plan_other_than_the_one_shown(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from harness.cli import _request_limit_setup

    w = World(tmp_path, monkeypatch)
    w.run("run-a", stop_after=2)
    args = SimpleNamespace(config=str(CONFIG), request_limit=0, approved_plan="0" * 64,
                           approve_larger=False, approved_by="")
    why = _request_limit_setup(args, w.config, None, None, "run-a")
    assert why.startswith("the work plan changed since it was shown")
    args.approved_plan = work_plan.compute(w.runs / "run-a", config_path=args.config)["sha256"]
    assert _request_limit_setup(args, w.config, None, None, "run-a") == ""
    args.approve_larger = True
    assert "did not pause for approval" in _request_limit_setup(args, w.config, None, None,
                                                                 "run-a")


# A resume started with an approved plan (or an approved larger resume) whose plan cannot be
#   computed now is refused before anything starts; one started without either still runs
#   under the default request limit, recorded as "not computed".
def test_a_resume_with_an_approved_plan_that_cannot_be_computed_does_not_start(
        tmp_path, monkeypatch):
    from types import SimpleNamespace

    from harness.cli import _request_limit_setup
    from harness.record import resume_preview

    w = World(tmp_path, monkeypatch)
    w.run("run-a", stop_after=2)
    shown = work_plan.compute(w.runs / "run-a", config_path=CONFIG)["sha256"]

    # The preview's records cannot be read now (a damaged audit log, a broken build).
    def unreadable(*a, **k):
        raise OSError("the run's records cannot be read")

    monkeypatch.setattr(resume_preview, "preview", unreadable)
    for approved in ({"approved_plan": shown}, {"approve_larger": True}):
        request_limit.reset()
        args = SimpleNamespace(**{"config": str(CONFIG), "request_limit": 0, "approved_plan": "",
                                  "approve_larger": False, "approved_by": "", **approved})
        why = _request_limit_setup(args, w.config, None, None, "run-a")
        assert why.startswith("the resume's work plan could not be computed (the run's records "
                              "cannot be read), so it cannot be checked against the plan you "
                              "approved; nothing was started"), why
        assert getattr(args, "resume_plan", None) is None and request_limit.STATE.limit is None
    args = SimpleNamespace(config=str(CONFIG), request_limit=0, approved_plan="",
                           approve_larger=False, approved_by="")
    assert _request_limit_setup(args, w.config, None, None, "run-a") == ""
    assert args.resume_plan["plan_sha256"] == "" and \
        args.resume_plan["approved_by"].startswith("not computed: ")


# A taken-up call whose caller asks for more (a search) continues in its own thread only when
#   the approved plan says take_up_then_continue; otherwise the run pauses before sending.
def test_a_taken_up_call_goes_on_in_its_thread_only_when_the_plan_says_so(tmp_path, monkeypatch):
    from harness.agents import schemas
    from harness.agents.sdk_stages import conversations_dir
    from harness.config import ModelSpec
    from harness.models import Role
    from harness.subscription import plan_role

    w = World(tmp_path, monkeypatch)
    w.run("run-a", stop_after=1)
    store = conversations_dir(w.config, "run-a")
    spec = ModelSpec(model="openai/gpt-5.6-terra", api_key_env="OPENAI_API_KEY")

    # Resumes run-a's compare call into run own's store, with a follow-up asking for a search.
    # Returns: the call's result.
    def resume(own: str):
        return asyncio.run(plan_role.run_role_on_plan(
            role=Role.RND_COMPARE, spec=spec, message="Produce exactly three approaches for: T",
            response_schema=schemas.CompareOut, config=w.config, config_path=CONFIG,
            replay_from=store, resume_dir=conversations_dir(w.config, own),
            followup=lambda answer: "Search the web first.", replayed_sink=[]))

    tok = request_limit.CALL.set({"role": "rnd_compare", "round": None, "finished_before": True})
    try:
        request_limit.configure(limit=None, scope=_scope([]))
        before = len(w.turns)
        with pytest.raises(request_limit.ScopePaused, match="go on with it in its thread"):
            resume("run-b")
        assert len(w.turns) == before
        request_limit.configure(limit=None, scope=_scope(
            [{"role": "rnd_compare", "round": None, "decision": "take_up_then_continue"}]))
        resume("run-c")
        sent = w.turns[before:]
        assert len(sent) == 1 and "Search the web first." in sent[0]["text"]
    finally:
        request_limit.CALL.reset(tok)


# ------------------------------------------------------------------ chains of runs

# A resume of a run that finished all four calls sends nothing and records one approved plan.
def test_a_chain_of_two_takes_everything_up(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    a = w.run("run-a", stop_after=4, outcome="escalated_gate")
    assert len(a["sent"]) == 4
    b = w.run("run-b", "run-a")
    assert b["sent"] == [] and b["requests"] == 0 and b["paused"] is None
    assert {p["outcome"] for p in plan_calls(b)} == {"replayed"}
    assert [e["event"] for e in b["audit"]].count("resume_plan_approved") == 1


# A resume of an interrupted resume takes up the three finished calls and sends only the
#   escalation that was never made.
def test_an_interrupted_resume_then_new_work_where_the_run_stopped(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.run("run-a", stop_after=3)                       # interrupted: the escalation not made
    b = w.run("run-b", "run-a", stop_after=2)          # interrupted again, after two take-ups
    assert b["sent"] == []
    c = w.run("run-c", "run-b")
    assert [t["text"][:9] for t in c["sent"]] == ["Summarise"], "only the work never done"
    assert [p["outcome"] for p in plan_calls(c)] == ["replayed", "replayed", "replayed", "ok"]
    assert c["plan"]["rest_open"] is True


# A coordinator whose model changed since its finished call pauses the resume unsent with a
#   plain reason; the approved larger resume then asks it again and makes the missing call.
def test_five_runs_a_provider_change_pauses_then_the_larger_resume_makes_one_call(
        tmp_path, monkeypatch):
    from harness.models import Role

    w = World(tmp_path, monkeypatch)
    w.run("run-a", stop_after=2)
    w.run("run-b", "run-a", stop_after=1)
    c = w.run("run-c", "run-b", stop_after=3)
    assert [t["text"][:5] for t in c["sent"]] == ["Check"]
    # run-d: the coordinator's model was changed by hand since; the plan (from
    # the records) takes it up, the run would ask it again: paused, unsent.
    other = {Role.SYNTHESIZER: "openai/gpt-5.6-luna"}
    d = w.run("run-d", "run-c", models=other)
    assert d["sent"] == [] and d["paused"] is not None and d["paused"].reason == "outside"
    paused = [e for e in d["audit"] if e["event"] == "request_limit_paused"]
    assert len(paused) == 1 and paused[0]["agent"] == "synthesizer"
    assert paused[0]["detail"] == ("Paused before sending: Coordinator was finished in an "
                                   "earlier run of this lineage and the approved plan takes it "
                                   "up, but this run would ask it again. Nothing was sent; "
                                   "approve the larger resume to let it run.")
    assert [e["status"] for e in d["audit"] if e["event"] == "ticket_outcome"] == ["paused_scope"]
    e = w.run("run-e", "run-d", models=other, approve_larger=True)
    assert e["paused"] is None
    assert [t["text"][:6] for t in e["sent"]] == ["Decide", "Summar"]
    assert [p["outcome"] for p in plan_calls(e)] == ["replayed", "ok", "replayed", "ok"]
    plan = next(x for x in e["audit"] if x["event"] == "resume_plan_approved")
    assert plan["approved_by"] == "you (Approve the larger resume)"
    assert plan["extra"][0]["role"] == "synthesizer"


# A resume of a run that stopped in round 2 sends nothing for new work in round 1, a part of the
#   workflow the run had passed: it pauses with the reason. Approving the larger resume lets that
#   call run, and the rest of the workflow (the escalation at the gate) runs without a pause.
def test_new_work_in_a_round_the_run_had_passed_pauses_until_the_larger_resume(
        tmp_path, monkeypatch):
    from harness.agents import schemas as S
    from harness.models import Role

    compare, *_rest, escalate = CALLS
    first = [compare, ("synthesize", Role.SYNTHESIZER, S.SynthesisOut, "Decide round 1 of T", 1),
             ("synthesize", Role.SYNTHESIZER, S.SynthesisOut, "Decide round 2 of T", 2), escalate]
    later = [*first[:2], ("dependency_check", Role.DEPENDENCY_CHECK, S.DependencyOut,
                          "Check the packages of T", 1), *first[2:]]
    w = World(tmp_path, monkeypatch)
    a = w.run("run-a", calls=first, stop_after=3)        # interrupted in round 2
    assert len(a["sent"]) == 3
    b = w.run("run-b", "run-a", calls=later)
    assert b["sent"] == [] and b["paused"] is not None and b["paused"].reason == "outside"
    assert b["plan"]["rest_open"] is True
    assert b["paused"].detail == (
        "Paused before sending: Dependency check of round 1 is new work the approved plan does "
        "not include (the earlier runs had passed it: the rest of the workflow runs from round "
        "2). Nothing was sent; approve the larger resume to let it run.")
    assert [e["status"] for e in b["audit"] if e["event"] == "ticket_outcome"] == ["paused_scope"]
    c = w.run("run-c", "run-b", calls=later, approve_larger=True)
    assert c["paused"] is None
    assert [t["text"][:9] for t in c["sent"]] == ["Check the", "Summarise"]


# A resume stopped at its request limit pauses as paused_scope; resumed with the larger plan it
#   makes only the calls not finished and replays the finished one.
def test_the_limit_stops_the_run_then_it_resumes_without_redoing_anything(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.run("run-a", stop_after=1)
    w.requests = 5
    b = w.run("run-b", "run-a", limit=3)
    assert b["paused"] is not None and b["paused"].reason == "limit"
    assert b["requests"] == 3 and [t["max_requests"] for t in b["sent"]] == [3]
    assert [e["status"] for e in b["audit"] if e["event"] == "ticket_outcome"] == ["paused_scope"]
    w.requests = 1
    c = w.run("run-c", "run-b", approve_larger=True)
    assert c["paused"] is None and c["plan"]["request_limit"] == 6
    roles = [p["role"] for p in plan_calls(c) if p["outcome"] == "ok"]
    assert roles == ["synthesizer", "dependency_check", "escalation"]
    assert [p["outcome"] for p in plan_calls(c) if p["role"] == "rnd_compare"] == ["replayed"]
