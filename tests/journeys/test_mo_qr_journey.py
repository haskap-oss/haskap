# tests/journeys/test_mo_qr_journey.py
# Purpose: Runs Improve a measured result then Refine against a rubric, which keeps the fixed
#   evaluator, as a real sandboxed run on local stand-ins
#   (tests/support/mo_qr_journeys.py).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Simulated end to end: the models are scripted; the measurements, tests,
# review records and gate are real.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.runtime import sandbox
from tests.support import mo_qr_journeys as mq

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow, pytest.mark.browser,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")]


# Module-scoped fixture: the mo_qr_journeys.optimise_then_refine run; its world is
# closed after the module.
@pytest.fixture(scope="module")
def journey(tmp_path_factory):
    out = mq.optimise_then_refine(tmp_path_factory.mktemp("moqr") / "w")
    yield out
    out["world"].close()


# Returns: The audit rows of run_dir whose event is name.
def _events(run_dir: Path, name: str) -> list[dict]:
    return [r for r in (json.loads(x) for x in (Path(run_dir) / "audit.jsonl").read_text()
                        .splitlines() if x.strip()) if r.get("event") == name]


# The optimised candidate is handed on with the fixed evaluator as a required check; a
# slower revision misses the target and is sent back, and the version offered meets the
# target on all five repeats.
def test_the_optimised_candidate_is_refined_and_must_keep_its_speed(journey):
    run_dir = journey["run_dir"]
    ends = [(e["blueprint"], e["status"]) for e in _events(run_dir, "loop_outcome")]
    assert ends == [("measured-optimization", "handed_on"), ("quality-refinement", "awaiting_approval")]
    [h] = _events(run_dir, "loop_handoff")
    assert h["outcome"] == "handed" and h["carried"]["keeps"]["evaluator"]["target"] == 0.02
    assert h["words"].endswith("(it keeps the fixed evaluator as a required check)")
    # The slower revision: re-measured with the kept evaluator, missed the
    # target, blocked and sent back with what was measured.
    missed = [f for f in _events(run_dir, "ledger_finding")
              if f["detail"].startswith("The fixed evaluator kept from Improve a measured result")]
    assert missed and missed[0]["blocking"] and "misses the target 0.02" in missed[0]["detail"]
    assert len(journey["revisions"]) == 2
    assert "THE FIXED EVALUATOR STILL APPLIES" in journey["revisions"][0]
    # Re-measured on each judged refinement with the evaluator's own repeats
    # and its correctness tests; the version offered meets the target.
    ver = [m for m in _events(run_dir, "measurement") if m["purpose"] == "verification"
           and m["command_id"] == "evaluator"]
    by: dict[str, list[float]] = {}
    for m in ver:
        by.setdefault(m["candidate_id"], []).append(m["metrics"].get("seconds"))
    assert any(all(v is not None and v > 0.02 for v in vals) for vals in by.values()), by
    assert any(all(v is not None and v <= 0.02 for v in vals) and len(vals) == 5
               for vals in by.values()), by
    assert _events(run_dir, "gate")          # the final verdict's gate ran
    [o] = _events(run_dir, "ticket_outcome")
    assert o["status"] == "awaiting_approval"
