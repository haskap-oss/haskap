# tests/review_gate/test_dependency_notes.py
# Purpose: Checks which parts of the dependency check's answer block and which are
#   only information: `unverified` makes it incomplete, `notes` are recorded and
#   shown as information, and `findings` are risks.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A recorded dependency_check's `unknown_packages` (what `unverified` named) means "could
# not complete". Synthetic records only; nothing is sent.

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from harness.agents import sdk_stages
from harness.agents.schemas import DependencyOut
from harness.ui import dependency_view
from tests.review_gate import test_dependency_policy as dep_policy

CAVEATS = ["No advisory names acme-slugs; that is a reasonable negative, not proof.",
           "Upgrade note: 3.x to 4.x requires Python 3.10+."]


# Checks that DependencyOut's JSON schema has exactly risk, findings, unverified and
# notes, and that the field descriptions say which block and which do not.
def test_the_schema_offers_unverified_and_notes_not_the_old_list():
    props = DependencyOut.model_json_schema()["properties"]
    assert {"risk", "findings", "unverified", "notes"} == set(props)
    assert "could not complete" in props["unverified"]["description"]
    assert "do not block" in props["notes"]["description"]


# Checks that notes alone leave the assessment approved, unverified packages make it
# incomplete, and high risk with findings makes it refused.
def test_only_unverified_makes_it_incomplete():
    noted = sdk_stages.dependency_assessment(DependencyOut(risk="low", notes=CAVEATS))
    assert (noted.approved, noted.incomplete, noted.outcome) == (True, False, "approved")
    assert noted.notes == tuple(CAVEATS) and noted.unknown_packages == ()
    open_ = sdk_stages.dependency_assessment(DependencyOut(
        risk="low", unverified=["acme-slugs==4.2.0 (no such release on the index)"],
        notes=CAVEATS))
    assert (open_.approved, open_.outcome) == (False, "incomplete")
    risky = sdk_stages.dependency_assessment(DependencyOut(risk="high", findings=["CVE-0000"],
                                                           notes=CAVEATS))
    assert risky.outcome == "refused"


# Checks that an answer carrying only the removed `unknown_packages` list is not read as
# unverified (nothing is converted), and that a recorded dependency_check naming packages
# it could not assess reads as incomplete in dependency_view.
def test_unknown_packages_is_not_an_answer_field_and_a_recorded_one_is_incomplete():
    got = DependencyOut.model_validate({"risk": "low", "findings": [],
                                        "unknown_packages": CAVEATS})
    assert got.unverified == [] and not hasattr(got, "unknown_packages")
    view = {"event": "dependency_check", "risk": "low", "approved": False,
            "unknown_packages": CAVEATS}
    assert dependency_view.outcome_of(view) == "incomplete"


# Checks through the real pipeline that a low-risk check with notes is recorded as
# approved with its notes and does not fail the dependency_scan required check.
def test_the_gate_passes_a_check_with_notes_and_records_them(config, ticket, tmp_path):
    stages, _seen, _asked = dep_policy._stages(fixes=False)

    # Stand-in dependency check: a low-risk answer carrying only notes.
    async def dependency_check(diff):
        return sdk_stages.dependency_assessment(DependencyOut(risk="low", notes=CAVEATS))

    outcome, entries = dep_policy._go(config, ticket, replace(stages, dependency_check=dependency_check),
                               tmp_path)
    deps = [e for e in entries if e["event"] == "dependency_check"]
    assert deps and all(d["outcome"] == "approved" and d["notes"] == CAVEATS for d in deps)
    assert all(d["unknown_packages"] == [] for d in deps)
    gate = [e for e in entries if e["event"] == "gate"][-1]
    assert "required_check:dependency_scan" not in gate["failures"]
    assert outcome.status in ("awaiting_approval", "ready_for_pr"), outcome.status


# Checks that dependency_view's summary, reasons, notes and per-candidate view show
# the notes as information, not as reasons.
def test_notes_show_as_information():
    rec = {"event": "dependency_check", "risk": "low", "approved": True, "outcome": "approved",
           "round": 1, "candidate_id": "candidate-a", "notes": CAVEATS, "unknown_packages": []}
    line = dependency_view.summary(rec, "Candidate A")
    assert line.startswith("The dependency check approved") and "2 notes for information" in line
    assert dependency_view.reasons(rec) == [] and dependency_view.notes(rec) == CAVEATS
    got = dependency_view.for_candidate([rec], 1, "candidate-a")
    assert got["outcome"] == "approved" and got["notes"] == CAVEATS
    assert "for information (not blocking)" in got["line"]


# Checks in harness/ui/index.html that the dependency-notes part is drawn with the
# 'dim' style and that no "warn" text appears in the code around it.
def test_the_activity_page_shows_notes_as_information_not_a_warning():
    html = (Path(__file__).resolve().parents[2] / "harness/ui/index.html").read_text()
    i = html.index("nd.dataset.part = 'dependency-notes'")
    block = html[html.rindex("\n", 0, i - 120):i + 300]
    assert "el('div', 'dim')" in block and "warn" not in block


# Checks that escalation facts list the notes as not blocking and that the reader's
# role output keeps unverified and notes apart.
def test_the_escalation_and_the_answer_view_carry_the_notes(tmp_path):
    from harness.record import escalation_facts
    from harness.ui import reader

    run = tmp_path / "run"
    run.mkdir()
    (run / "audit.jsonl").write_text(json.dumps(
        {"event": "dependency_check", "round": 1, "risk": "low", "approved": True,
         "outcome": "approved", "unknown_packages": [], "notes": CAVEATS}) + "\n")
    [d] = escalation_facts.facts(run / "audit.jsonl")["dependency_checks"]
    assert d["notes_not_blocking"] == CAVEATS and d["could_not_verify"] == []
    out = reader.role_output("dependency_check", json.dumps(
        {"risk": "low", "findings": [], "unverified": ["x==1"], "notes": CAVEATS}))
    assert out["unknown"] == ["x==1"] and out["notes"] == CAVEATS
