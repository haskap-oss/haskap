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
from pathlib import Path

from harness.record import events
from harness.record.checks import checking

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


# ------------------------------------------------------------ what it was


# --------------------------------------------------------------- spend


# ------------------------------------------------------------- activity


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
