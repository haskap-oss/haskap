# tests/execution/test_run_progress.py
# Purpose: Checks what the run reader makes of progress records (check start and end, the
#   heartbeat) and of the states a person reads on a live or finished run.
# Used by: pytest (scripts/run_tests.py collects it).
# A live run's record goes quiet for minutes between stage boundaries (an agent thinking, a
# suite running, an efficacy revert, a block's evidence re-run). Approval outstanding is not
# a failed check, a step the run never reached is not "pending", a stop is not a block, and
# spend that is not yet priced is not shown as the whole cost. Progress records decide
# nothing; test_progress_decides_nothing checks that in the source.

from __future__ import annotations

import ast
import json
from pathlib import Path

from harness.record import events, heartbeat, operations
from harness.record.checks import checking
from harness.ui import reader
from tests.support import audit_fixture as F

ROOT = Path(__file__).resolve().parents[2]
COPY = "/home/someone/haskap-copies/target-9f2c1a"


# A WorkingCopy event for COPY made from /home/someone/target.
def _copy() -> events.WorkingCopy:
    return events.WorkingCopy(path=COPY, origin="/home/someone/target", base_sha="a" * 40,
                              reused=False)


# The round stage of a live view.
def _rnd(lv: dict) -> dict:
    return next(s for s in lv["stages"] if s["kind"] == "round")


# Minimal audit stand-in for `checking`: collects every recorded event in `records`.
class _Log:
    # Starts with no records.
    def __init__(self):
        self.records = []

    # Appends the event `e`.
    def record(self, e):
        self.records.append(e)


# ----------------------------------------------------------------- checks

# `checking` records check_started and check_ended around its block; a block that raises
# still ends, with outcome error, and every end has a duration.
def test_a_check_is_recorded_around_its_work_and_ends_even_when_it_raises():
    log = _Log()
    with checking(log, "tests", ticket_id="T-1", round=1, candidate_id="c1") as c:
        c.outcome = "passed"
    try:
        with checking(log, "efficacy", ticket_id="T-1", round=1, candidate_id="c1"):
            raise RuntimeError("git failed")
    except RuntimeError:
        pass
    kinds = [(e.EVENT, getattr(e, "outcome", "")) for e in log.records]
    assert kinds == [("check_started", ""), ("check_ended", "passed"),
                     ("check_started", ""), ("check_ended", "error")]
    assert all(e.duration_ms >= 0 for e in log.records if isinstance(e, events.CheckEnded))


# A builder lane under a running check reports assessing, names the check and its start,
# and progress shows it; a finished check's activity row names candidate, builder, result
# and duration.
def test_a_builder_being_checked_says_which_check_and_since_when(tmp_path):
    run = F.write(tmp_path / "run-c", F.run_start(), _copy(), F.round_start(1),
                  F.role_started(), F.role_ended(),
                  events.CheckStarted(check="tests", ticket_id="T-1", round=1,
                                      candidate_id="candidate-a", builder_id="builder-x"),
                  events.CheckEnded(check="tests", outcome="passed", duration_ms=4000,
                                    ticket_id="T-1", round=1, candidate_id="candidate-a",
                                    builder_id="builder-x"),
                  events.CheckStarted(check="efficacy", ticket_id="T-1", round=1,
                                      candidate_id="candidate-a", builder_id="builder-x"))
    lv = reader.live_view(run)
    lane = _rnd(lv)["builders"][0]
    assert lane["status"] == "assessing" and "efficacy" in lane["detail"]
    assert lane["check"]["check"] == "efficacy" and lane["check"]["since"]
    working = lv["progress"]["working"]
    assert [w["check"] for w in working if w["kind"] == "check"] == ["efficacy"]
    assert lv["progress"]["round"] == 1 and lv["progress"]["phase"] == "checking"
    [ended] = [a for a in lv["activity"] if a["event"] == "check_ended"]
    assert ended["candidate_id"] == "candidate-a" and ended["builder_id"] == "builder-x"
    assert "passed" in ended["what"] and "4s" in ended["what"]


# ------------------------------------------------------------ what it was

# A gate failing only on human approval reads as awaiting approval: that check is pending,
# not failed, and activity says your approval is outstanding.
def test_approval_outstanding_is_waiting_for_you_not_a_failed_check(tmp_path):
    run = F.finished(tmp_path / "run-g", "awaiting_approval",
                     events.Gate(ticket_id="T-1", round=1, branch="b", passed=False,
                                 failures=["human_approval"],
                                 findings=[{"check": "tests", "passed": True, "detail": "ok"},
                                           {"check": "human_approval", "passed": False,
                                            "detail": "not recorded"}]))
    gate = _rnd(reader.live_view(run))["gate"]
    assert gate["status"] == "awaiting_approval"
    assert [c["state"] for c in gate["checks"]] == ["passed", "pending"]
    words = [a["what"] for a in reader.live_view(run)["activity"]]
    assert "the final checks passed; your approval is outstanding" in words


# In an interrupted run, synthesis and gate read not_reached, the planner reads skipped with
# a detail that depends on the ticket's source, and the run state is stopped, not blocked.
def test_a_step_a_finished_run_never_reached_is_not_pending(tmp_path):
    run = F.write(tmp_path / "run-n", F.run_start(), _copy(),
                  events.TicketSource(origin="spec", detail="from a conversation"),
                  F.round_start(1), F.role_started(), F.role_ended(outcome="interrupted"),
                  F.outcome("interrupted"), F.run_end())
    lv = reader.live_view(run)
    rnd = _rnd(lv)
    assert rnd["synthesis"]["status"] == "not_reached"
    assert rnd["gate"]["status"] == "not_reached"
    planner = next(s for s in lv["stages"] if s["id"] == "planner")["lanes"][0]
    assert planner["status"] == "skipped" and planner["detail"]
    # Said as where the ticket came from: a ticket given as a file reads otherwise.
    filed = F.write(tmp_path / "run-n2", F.run_start(), _copy(),
                    events.TicketSource(origin="file", detail="from a file"),
                    F.round_start(1), F.role_started(), F.role_ended(outcome="interrupted"),
                    F.outcome("interrupted"), F.run_end())
    other = next(s for s in reader.live_view(filed)["stages"] if s["id"] == "planner")["lanes"][0]
    assert other["status"] == "skipped" and other["detail"] != planner["detail"]
    assert lv["state"] == operations.STOPPED, "a stop is not a block"


# A run with a heartbeat but no outcome is running while the beat lasts; once it stops the
# run reads interrupted, in a blocked phase whose action is resume (it continues from its
# record, like an interrupted run; "lost" lets the page check that first), with a next step.
def test_a_run_whose_process_said_goodbye_without_an_outcome_is_lost(tmp_path):
    run = F.write(tmp_path / "run-l", F.run_start(), _copy(), F.round_start(1),
                  F.role_started())
    beat = heartbeat.Heartbeat(run, "run-l").start()
    assert reader.live_view(run)["running"] is True
    beat.stop()
    lv = reader.live_view(run)
    assert lv["running"] is False and lv["state"] == operations.INTERRUPTED
    assert lv["phase"]["phase"] == "blocked" and lv["phase"]["action"] == "resume"
    assert lv["phase"]["lost"] is True and lv["phase"]["next"]


# --------------------------------------------------------------- spend

# A live run's unpriced proxy calls are counted with their tokens, and its spend is marked
# incomplete with one working agent and nothing recorded as priced.
def test_unpriced_calls_are_counted_and_the_total_is_not_called_complete(tmp_path):
    run = F.write(tmp_path / "run-s", F.run_start(), _copy(), F.round_start(1),
                  F.role_started())
    (run / "proxy.jsonl").write_text("".join(json.dumps(F.proxy_row(
        grant_id="g-live", run_id=run.name, tokens=1200)) + "\n" for _ in range(3)))
    beat = heartbeat.Heartbeat(run, "run-s").start()     # the run is live
    try:
        sp = reader.live_view(run)["spend"]
    finally:
        beat.stop()
    assert sp["complete"] is False and sp["working_agents"] == 1
    assert sp["unpriced_calls"] == 3 and sp["unpriced_tokens"] == 3600
    assert sp["recorded_usd"] == 0.0


# ------------------------------------------------------------- activity

# Activity rows name roles in words ("Security reviewer", "blocked the change"), mark
# masking as mechanics, and avoid internal wording such as "the gate ruled".
def test_activity_reads_as_sentences_in_role_names_with_mechanics_marked(tmp_path):
    run = F.finished(tmp_path / "run-w", "escalated_round_cap",
                     events.Masking(ticket_id="T-1", round=1, branch="b", candidate_id="c", window=8,
                                    condense_calls=1, observations_masked=2, chars_elided=100),
                     F.verdict(candidate_id="candidate-a", role="security_reviewer",
                               verdict="block"))
    rows = reader.live_view(run)["activity"]
    blocked = next(r for r in rows if r["event"] == "verdict")
    assert blocked["who"] == "Security reviewer" and blocked["what"] == "blocked the change"
    assert next(r for r in rows if r["event"] == "masking")["mechanics"] is True
    assert not any(r["what"] in ("the gate ruled", "masked a candidate") for r in rows)


# ----------------------------------------------------- progress decides nothing

# No deciding module (harness/decide, publishing, the pipeline) names a progress record or
# event, and resume's replay (sdk_stages.origin_record) reads no Check record. Checked by name.
def test_progress_decides_nothing():
    progress = {"CheckStarted", "CheckEnded", "check_started", "check_ended", "heartbeat"}
    deciders = [*sorted((ROOT / "harness" / "decide").rglob("*.py")),
                *sorted((ROOT / "harness" / "checks").rglob("*.py")),
                ROOT / "harness/github/publish.py", ROOT / "harness/pipeline.py"]
    for path in deciders:
        names = {n.attr if isinstance(n, ast.Attribute) else n.id if isinstance(n, ast.Name)
                 else n.value if isinstance(n, ast.Constant) and isinstance(n.value, str) else None
                 for n in ast.walk(ast.parse(path.read_text()))}
        assert not (names & progress), f"{path.relative_to(ROOT)} reads progress: {names & progress}"
    origin = (ROOT / "harness/agents/sdk_stages.py").read_text()
    body = origin[origin.index("def origin_record("):origin.index("def recorded_activity(")]
    assert "Check" not in body, "resume's replay reads a progress record"
