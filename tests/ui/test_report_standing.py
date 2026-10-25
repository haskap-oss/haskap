# tests/ui/test_report_standing.py
# Purpose: Checks that an investigation's report is said as a success only when every
#   inspection it records completed and passed.
# Used by: pytest (scripts/run_tests.py collects it).
#
# No inspection completed (the application did not start): the run's label, its phase on
# the page and its graph say so, amber, never a green "Report ready".
# Some did not complete: how many, of how many.
# Every inspection passed: "Report ready".
# The records are written by the real writers (tests/support/audit_fixture.py); no agent
# ran.

from __future__ import annotations

from harness.record import events
from harness.ui import reader, run_graph
from tests.support import audit_fixture as F


# Builds an advisory SpecialistChecked record for one inspection stage and role with the
# given outcome and classification.
def _checked(stage: str, role: str, outcome: str, classification: str = "") -> events.SpecialistChecked:
    return events.SpecialistChecked(ticket_id="T-1", round=0, stage=stage, role=role,
                                    profile=f"{role}@1", revision="a" * 40, outcome=outcome,
                                    authority="advisory", blocking=False, summary="s",
                                    classification=classification)


# Writes run `name` under tmp_path/runs whose outcome is report_ready, with the given
# inspection records.
# Returns: the run folder.
def _report(tmp_path, name: str, *checked) -> object:
    return F.write(tmp_path / "runs" / name, F.run_start(), *checked,
                   F.outcome("report_ready", rounds_used=0), F.run_end())


# With no inspection completed, the phase and the graph read "Report ready: no
# inspection completed", the phase is marked short, Activity's entry is a warning and
# the graph's phase is not completed.
def test_a_report_with_no_completed_inspection_is_not_a_success(tmp_path):
    run = _report(tmp_path, "run-none",
                  _checked("inspection", "visual_inspector", "incomplete", "launch"),
                  _checked("acceptance", "browser_acceptance", "inconclusive"))
    lv = reader.live_view(run)
    phase = lv["phase"]
    assert phase["label"] == "Report ready: no inspection completed"
    assert phase["report_short"] is True
    # Its Activity entry is a warning too, never a plain "done".
    ended = [x for x in lv["timeline"] if x.get("status") == "report_ready"]
    assert [x["state"] for x in ended] == ["warning"], ended
    g = run_graph.build(run)
    assert g["run"]["label"] == "Report ready: no inspection completed"
    assert g["run"]["phase"] != "completed"


# With one of two inspections inconclusive, the phase reads "Report ready: 1 of 2
# inspections did not complete".
def test_a_report_says_how_many_inspections_did_not_complete(tmp_path):
    run = _report(tmp_path, "run-some",
                  _checked("inspection", "visual_inspector", "passed"),
                  _checked("acceptance", "browser_acceptance", "inconclusive"))
    assert reader.live_view(run)["phase"]["label"] == (
        "Report ready: 1 of 2 inspections did not complete")


# With every inspection passed, the phase is not marked short and the graph reads
# "Report ready".
def test_a_report_whose_inspections_all_passed_is_ready(tmp_path):
    run = _report(tmp_path, "run-all", _checked("inspection", "visual_inspector", "passed"))
    phase = reader.live_view(run)["phase"]
    assert "report_short" not in phase
    assert run_graph.build(run)["run"]["label"] == "Report ready"


# The page's script (harness/ui/index.html) gives a short report_ready phase the warn
# tone.
def test_the_page_draws_a_short_report_amber():
    from pathlib import Path

    page = (Path(reader.__file__).with_name("index.html")).read_text(encoding="utf-8")
    assert ("if (d.status === 'report_ready' && ph.report_short && ph.label) "
            "return {tone: 'warn'") in page
