# tests/review_gate/test_dependency_notes.py
# Purpose: Checks which parts of the dependency check's answer block and which are
#   only information: `unverified` makes it incomplete, `notes` are recorded and
#   shown as information, and `findings` are risks.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A recorded dependency_check's `unknown_packages` (what `unverified` named) means "could
# not complete". Synthetic records only; nothing is sent.

from __future__ import annotations

from dataclasses import replace

from harness.agents import sdk_stages
from harness.agents.schemas import DependencyOut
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


