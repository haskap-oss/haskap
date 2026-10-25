# tests/ui/test_pause_words.py
# Purpose: Checks that a paused run is described as paused (harness.ui.pause_words) and
#   that the claims checker reading the pages against the records catches untrue pause
#   claims (harness.record.pause_claims).
# Used by: pytest (scripts/run_tests.py collects it).
#
# The records are synthetic, in the shape a run writes them.
# The whole path (a real sandboxed run paused at its request limit, its Activity in
# Chrome) is tests/journeys/test_approval_ready_path.py's request-limit test.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.record import checkpoints, events, pause_claims
from harness.ui import context_view, execution, pause_words, story

TS = "2026-10-16T04:32:28.000000Z"


# Returns an audit row of `event` with the fixed timestamp and run id and the given
# fields.
def row(event: str, **kw) -> dict:
    return {"ts": TS, "run_id": "run-synthetic", "event": event, **kw}


# Returns a state_checkpoint row for T-1 at `version`, saved for `reason`.
def checkpoint(version: int, reason: str) -> dict:
    return row("state_checkpoint", ticket_id="T-1", version=version, sha256="0" * 64,
               path=f"state/v{version:06d}.json", reason=reason, agent="", conversation_id="")


# Returns a request_limit_paused row of the builder at its limit of 13 requests, for
# `reason` ("limit" or "outside") in round `rnd`.
def paused(reason: str = "limit", rnd: int = 3) -> dict:
    return row("request_limit_paused", reason=reason, agent="builder", round=rnd, used=13,
               limit=13, plan_sha256="",
               detail="Paused before sending: this run used its request limit.")


# Returns a role_ended row for builder-a's build in round `rnd` with `outcome`.
def builder_end(outcome: str, rnd: int = 3) -> dict:
    return row("role_ended", stage="build", role="builder", outcome=outcome, ticket_id="T-1",
               builder_id="builder-a", candidate_id="candidate-a", round=rnd, detail="")


# Returns the check_started and check_ended rows of check `name` for candidate-a in
# round `rnd`, ended with `outcome`.
def check(name: str, outcome: str, rnd: int = 3) -> list[dict]:
    ids = {"ticket_id": "T-1", "round": rnd, "candidate_id": "candidate-a",
           "builder_id": "builder-a", "reviewer_role": None}
    return [row("check_started", check=name, **ids),
            row("check_ended", check=name, outcome=outcome, duration_ms=1,
                detail="the candidate added no test, so nothing exercises the change", **ids)]


# Returns a ticket_outcome row for T-1 with `status`.
def outcome(status: str) -> dict:
    return row("ticket_outcome", ticket_id="T-1", status=status, rounds_used=1)


# Parses audit rows into event objects.
def typed(rows: list[dict]) -> list[events.AuditEvent]:
    return [events.parse(r) for r in rows]


# ------------------------------------------------------------------ the words


# Each pause status has its own ending sentence; approval, round-cap and gate endings
# have none.
@pytest.mark.parametrize("status,said", [
    ("paused_limit", "The run paused with its work saved"),
    ("paused_budget", "The run paused at the spending threshold"),
    ("paused_by_owner", "You paused the run"),
    ("paused_scope", "The run paused before sending, with its work saved"),
    ("awaiting_approval", ""), ("escalated_round_cap", ""), ("escalated_gate", "")])
def test_a_pause_is_said_as_one_and_nothing_else_is(status, said):
    assert pause_words.ending(status) == said


# A pause before sending names the request limit (with the larger-budget offer) or the
# call outside the approved resume plan.
def test_a_pause_before_sending_names_what_it_paused_at():
    assert pause_words.ending("paused_scope", [paused("limit")]) == (
        "The run paused at its request limit: approve the larger budget to give it more model requests")
    assert "outside its approved resume plan" in pause_words.ending(
        "paused_scope", [paused("outside")])


# A loop's ending is the run's ending only when its status is the run's status; a loop
# that handed its work on, or any pause, is not.
def test_a_loop_s_ending_is_the_run_s_only_when_it_ended_the_run():
    assert pause_words.loop_ending_applies("awaiting_approval", "awaiting_approval")
    # An earlier loop that handed its work on, and any pause: not the run's ending.
    assert not pause_words.loop_ending_applies("awaiting_approval", "handed_on")
    assert not pause_words.loop_ending_applies("paused_scope", "escalated_round_cap")


# A limit checkpoint's Activity words name the request limit or the call outside the
# resume plan when that pause precedes it, and a usage limit otherwise; a pause belongs
# only to the checkpoint right after it.
def test_a_checkpoint_at_a_limit_names_the_limit_the_run_paused_at():
    words = context_view.activity_words(
        events.parse(checkpoint(20, "limit")), previous=typed([paused("limit")]))
    assert words == "Checkpoint saved (version 20) at the run's request limit.", words
    words = context_view.activity_words(
        events.parse(checkpoint(20, "limit")), previous=typed([paused("outside")]))
    assert words.endswith("before a call outside the approved resume plan."), words
    # No pause before sending recorded: the checkpoint says a usage limit.
    assert context_view.activity_words(events.parse(checkpoint(20, "limit")), previous=[]) \
        == "Checkpoint saved (version 20) at a usage limit."
    # A request-limit pause belongs to its own checkpoint, not a later one.
    earlier = typed([paused("limit"), checkpoint(19, "limit")])
    assert pause_words.checkpoint_why("limit", earlier) == ""
    assert pause_words.checkpoint_why("milestone", typed([paused("limit")])) == ""


# ------------------------------------------------------------------ the checks


# Returns the checks of round 3 by check name, as story._checks reads them from the
# rows.
def _checks(rows: list[dict]) -> dict:
    return {k[0]: v for k, v in story._checks(typed(rows)).items() if k[1] == 3}


# After a paused build, the efficacy check is not reached (keeping its recorded outcome)
# while the tests check keeps its result.
def test_the_regression_check_of_a_build_a_pause_cut_short_is_not_reached():
    rows = [builder_end("paused"), *check("tests", "passed"), *check("efficacy", "unverified"),
            outcome("paused_scope")]
    got = _checks(rows)
    assert (got["efficacy"]["outcome"], got["efficacy"]["recorded_outcome"]) == (
        "not_reached", "unverified"), got
    assert execution.check_state("efficacy", got["efficacy"]["outcome"]) == "not_reached"
    # The tests ran and say what they found.
    assert got["tests"]["outcome"] == "passed"


# A builder ending in error is not read as a pause from other records: its efficacy check
# keeps what it recorded.
def test_a_build_ended_error_is_never_read_as_paused():
    rows = [paused("limit"), builder_end("error"), *check("efficacy", "could_not_run"),
            outcome("paused_scope")]
    assert _checks(rows)["efficacy"]["outcome"] == "could_not_run"


# After a finished build, or a failed build in a run that did not pause, the efficacy
# check's unverified result stands and shows as failed.
@pytest.mark.parametrize("rows", [
    # A build that finished: its regression check is its verdict.
    [builder_end("ok"), *check("efficacy", "unverified"), outcome("escalated_round_cap")],
    # A builder that failed in a run that did not pause.
    [builder_end("error"), *check("efficacy", "unverified"), outcome("agent_failed")],
], ids=["finished", "failed"])
def test_a_regression_check_of_a_build_no_pause_cut_short_stands(rows):
    got = _checks(rows)["efficacy"]
    assert got["outcome"] == "unverified" and "recorded_outcome" not in got, got
    assert execution.check_state("efficacy", got["outcome"]) == "failed"


# ------------------------------------------------------------------ the claims


# Writes the run directory with `rows`, a budget checkpoint file of `kind` and `reason`,
# and the budget_checkpoint row that points to it.
# Returns: (run directory, the rows as written).
def _run(tmp_path: Path, rows: list[dict], kind: str = "resume_scope", reason: str = "limit"):
    run_dir = tmp_path / "run-synthetic"
    run_dir.mkdir()
    cp = checkpoints.write(run_dir, {"kind": kind, "reason": reason})
    rows = [*rows, row("budget_checkpoint", ticket_id="T-1", round=3, stage="build", **cp)]
    (run_dir / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return run_dir, rows


PAUSED_RUN = [
    row("loop_outcome", ticket_id="T-1", blueprint="long-horizon", kind="completed",
        status="handed_on", detail="", iterations=2, best={}, state_version=14),
    paused("limit"), builder_end("paused"), *check("efficacy", "unverified"),
    checkpoint(20, "limit"), outcome("paused_scope")]


# Returns the page's reading of PAUSED_RUN (timeline, executions and activity feed), all
# true to its records; `over` replaces top-level parts.
def _view(**over) -> dict:
    view = {
        "timeline": [
            {"id": "check:efficacy:3:candidate-a:", "kind": "check", "check": "efficacy",
             "round": 3, "candidate_id": "candidate-a", "state": "not_reached",
             "outcome": "not_reached", "recorded_outcome": "unverified"},
            {"id": "event:20", "kind": "event", "event": "loop", "loop_event": "state_checkpoint",
             "record": 5, "words": "Checkpoint saved (version 20) at the run's request limit."},
            {"id": "event:21", "kind": "event", "event": "outcome", "status": "paused_scope",
             "said": "The run paused at its request limit: approve the larger budget to give it more model requests",
             "paused": True},
            {"id": "event:not_reached", "kind": "event", "event": "not_reached", "paused": True,
             "steps": []}],
        "execution": {"executions": [
            {"id": "check:efficacy:3:candidate-a:", "kind": "check", "check": "efficacy",
             "round": 3, "candidate_id": "candidate-a", "state": "not_reached"}]},
        "activity": [
            {"event": "state_checkpoint", "ts": TS,
             "what": "checkpoint saved (version 20) at the run's request limit"},
            {"event": "ticket_outcome", "ts": TS,
             "what": "the run paused at its request limit: approve the larger budget to give it "
                     "more model requests"}]}
    view.update(over)
    return view


# The claims checker finds nothing unbacked in a true view of the paused run.
def test_the_paused_run_s_pages_agree_with_its_records(tmp_path):
    run_dir, rows = _run(tmp_path, PAUSED_RUN)
    assert pause_claims.unbacked(run_dir, rows, _view()) == []


# Updates every timeline entry whose event or kind is `event` with `change`; a None
# value removes that key.
# Returns: the same view, changed in place.
def _tamper(view: dict, event: str, **change) -> dict:
    for o in view["timeline"]:
        if o.get("event") == event or o.get("kind") == event:
            o.update(change)
            for k in [k for k, v in change.items() if v is None]:
                o.pop(k)
    return view


# Each untrue claim (ending words, cause, a cut-short or unrun check shown failed) is
# reported with its reason.
@pytest.mark.parametrize("tamper,expect", [
    # 1. an ending word that contradicts the recorded pause
    (lambda v: _tamper(v, "outcome", loop="completed", said=None),
     "the run recorded 'paused_scope', a pause"),
    (lambda v: _tamper(v, "outcome", said=None), "says 'The run ended: paused_scope'"),
    (lambda v: _tamper(v, "not_reached", paused=None), "not reached because it stopped"),
    (lambda v: {**v, "activity": [{"event": "ticket_outcome", "ts": TS,
                                   "what": "the task ended: paused: waiting"}]},
     "activity feed: says 'the task ended"),
    # 2. a pause cause that contradicts the checkpoint's kind
    (lambda v: _tamper(v, "loop", words="Checkpoint saved (version 20) at a usage limit."),
     "its request limit"),
    # 3. "failed" for a check the pause cut short, or with no recorded run
    (lambda v: _tamper(v, "check", state="failed"), "cut short by the run's pause"),
    (lambda v: {**v, "execution": {"executions": [
        {"id": "check:tests:3:candidate-a:", "kind": "check", "check": "tests", "round": 3,
         "candidate_id": "candidate-a", "state": "failed"}]}},
     "shown failed; no run of it is recorded"),
], ids=["loop-words", "ended", "not-reached-stopped", "feed", "cause", "cut-failed", "no-run"])
def test_each_untrue_pause_claim_is_caught(tmp_path, tamper, expect):
    run_dir, rows = _run(tmp_path, PAUSED_RUN)
    found = pause_claims.unbacked(run_dir, rows, tamper(_view()))
    assert any(expect in x for x in found), found


# A plan_limit checkpoint described as the run's request limit is reported as a usage
# limit.
def test_a_usage_limit_checkpoint_says_a_usage_limit(tmp_path):
    rows = [*PAUSED_RUN[:1], checkpoint(20, "limit"), outcome("paused_limit")]
    run_dir, rows = _run(tmp_path, rows, kind="plan_limit", reason="")
    view = _view(timeline=[{"id": "event:20", "kind": "event", "event": "loop",
                            "loop_event": "state_checkpoint", "record": 1,
                            "words": "Checkpoint saved (version 20) at the run's request limit."}],
                 activity=[])
    found = pause_claims.unbacked(run_dir, rows, view)
    assert any("'plan_limit', its usage limit" in x for x in found), found


# The context panel's last checkpoint says "at the run's request limit" after a
# request-limit pause, and "at a usage limit" without one.
def test_the_context_panel_s_last_checkpoint_names_the_limit_too(tmp_path):
    rows = [paused("limit"), checkpoint(20, "limit")]
    got = context_view.view(tmp_path, raw=rows)["run"]["last_checkpoint"]
    assert (got["reason"], got["why"]) == ("limit", "at the run's request limit"), got
    got = context_view.view(tmp_path, raw=[checkpoint(20, "limit")])["run"]["last_checkpoint"]
    assert got["why"] == "at a usage limit", got


# An outcome shown in the words of a loop that handed its work on is reported; without
# the loop's words nothing is.
def test_an_ending_in_the_words_of_a_loop_that_handed_on_is_caught(tmp_path):
    rows = [*PAUSED_RUN[:1], outcome("escalated_round_cap")]
    run_dir, rows = _run(tmp_path, rows)
    view = {"timeline": [{"id": "event:2", "kind": "event", "event": "outcome",
                          "status": "escalated_round_cap", "loop": "Completed"}]}
    found = pause_claims.unbacked(run_dir, rows, view)
    assert any("a loop that handed its work on" in x for x in found), found
    view["timeline"][0].pop("loop")
    assert pause_claims.unbacked(run_dir, rows, view) == []
