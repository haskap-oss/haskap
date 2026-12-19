# tests/support/completeness_world.py
# Purpose: A finished run whose acceptance criteria are not all covered.
# Used by: tests/ui/test_completeness_ui.py, tests/ui/test_evidence_page.py, tests/ui/test_run_tabs.py,
#   tests/ui/test_unmet_criteria.py, tests/github/test_completeness_publish.py and 3 other test modules.
# The GitHub world's run awaiting approval (tests/support/github_world.py), with the completeness
# record a run writes before its gate, and its integrity result bound again. SIMULATED records:
# written here, not by a run.

from __future__ import annotations

import json
from pathlib import Path

from harness.record import events
from tests.support import audit_fixture as af

CRITERIA = [
    {"id": "AC1", "text": "total() returns the plain sum of the numbers", "status": "covered",
     "basis": "test", "notes": [],
     "evidence": [{"kind": "test", "test": "tests/test_app.py::test_plain_sum",
                   "origin": "acceptance", "result": "passed"}]},
    {"id": "AC2", "text": "an empty list totals 0", "status": "covered", "basis": "test",
     "notes": [], "evidence": [{"kind": "test", "test": "tests/test_app.py::test_ac2_empty",
                                "origin": "candidate", "result": "passed"}]},
    {"id": "AC3", "text": "negative numbers are summed as given", "status": "covered",
     "basis": "test", "notes": [],
     "evidence": [{"kind": "test", "test": "tests/test_app.py::test_ac3_negative",
                   "origin": "acceptance", "result": "passed"}]},
    {"id": "AC4", "text": "the README documents total()", "status": "uncovered", "basis": "",
     "notes": [], "evidence": []},
]


# Inserts the completeness record for `criteria` before the run's gate and validates the run again,
# as the run would have (the earlier postrun_result is dropped).
# Returns: the completeness record.
# Errors: StopIteration when the log has no gate or no build on the gate's branch.
# Side effects: rewrites the run's audit.jsonl.
def make_incomplete(run_dir: Path, criteria=CRITERIA) -> dict:
    lines = [json.loads(x) for x in (Path(run_dir) / "audit.jsonl").read_text(encoding="utf-8").splitlines()]
    gate = next(e for e in lines if e["event"] == "gate")
    build = next(e for e in lines if e["event"] == "build" and e["branch"] == gate["branch"])
    incomplete = [c["id"] for c in criteria if c["status"] != "covered"]
    rec = events.Completeness(
        ticket_id=gate["ticket_id"], round=gate["round"], branch=gate["branch"],
        candidate_id=build.get("candidate_id") or "candidate-a", criteria_source="listed",
        criteria=criteria, covered=len(criteria) - len(incomplete), total=len(criteria),
        incomplete=incomplete, complete=not incomplete, tests_ran=True,
    ).to_record(Path(run_dir).name)
    kept = [e for e in lines if e["event"] != "postrun_result"]
    at = kept.index(gate)
    kept.insert(at, {**rec, "ts": gate["ts"]})
    (Path(run_dir) / "audit.jsonl").write_text("".join(json.dumps(e) + "\n" for e in kept), encoding="utf-8")
    af.validated(run_dir)
    return rec
