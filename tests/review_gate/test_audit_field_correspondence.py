# tests/review_gate/test_audit_field_correspondence.py
# Purpose: Checks that every field of an audited domain model (BuildResult,
#   ReviewVerdict) is declared on the event class that records it, or is listed in
#   NOT_AUDITED with a reason, and that key fields are required on the events.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The audit log's shapes are classes in harness.record.events, and a class with a
# required field cannot be constructed without it, so the correspondence is checked
# between the two classes. A field that does not belong in the log goes in NOT_AUDITED
# with its reason, which makes the omission a recorded decision.

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from pydantic import BaseModel

from harness.models import BuildResult, ReviewVerdict
from harness.record import events

PIPELINE = Path(__file__).resolve().parents[2] / "harness" / "pipeline.py"

# The domain models whose fields must reach the log, and the event class that
# carries them.
AUDITED: dict[str, tuple[type[BaseModel], type[events.AuditEvent]]] = {
    "build": (BuildResult, events.Build),
    "verdict": (ReviewVerdict, events.Verdict),
}

# Fields deliberately absent from the event, or recorded under another name,
# each with the reason.
NOT_AUDITED: dict[str, dict[str, str]] = {
    "build": {
        "diff": (
            "recorded in derived form -- files, lines_changed, diff_sha256 -- "
            "because the full patch would put customer source in the audit log"
        ),
        "test_results": (
            "recorded in derived form as tests_passed, failing_tests and "
            "flaky_suspected"
        ),
        "worktree_path": (
            "a local filesystem path; meaningless outside the machine that ran "
            "it and removed when the run ends"
        ),
        "commit_sha": (
            "the branch name already identifies the tree, and the sha maps a "
            "candidate to a worktree the reader must not need"
        ),
        "approach_id": "recorded as 'approach'",
        "no_change_needed": "an abstention is its own event, build_abstained",
        "abstain_reason": "carried by build_abstained",
        "finished_at": "is the event's `ts`",
    },
    "verdict": {
        "evidence_outcome": (
            "what the harness did with the verdict, not what the reviewer "
            "said: recorded once, on `evidence_rerun` as `outcome`"
        ),
        "rerun_detail": "carried by `evidence_rerun`",
        "finished_at": "is the event's `ts`",
    },
}


# Checks that each model field is declared on its event or excused in NOT_AUDITED.
@pytest.mark.parametrize("event", sorted(AUDITED))
def test_every_field_is_audited_or_excused(event):
    model, record = AUDITED[event]
    missing = [
        f for f in model.model_fields
        if f not in record.model_fields and f not in NOT_AUDITED[event]
    ]
    assert not missing, (
        f"these {model.__name__} fields are not declared on "
        f"events.{record.__name__} and are not listed in NOT_AUDITED[{event!r}]: "
        f"{missing}. A field that drives behaviour but leaves no trace cannot "
        "be counted afterwards -- declare it on the event, or name it in "
        "NOT_AUDITED with the reason."
    )


# Checks that NOT_AUDITED names only fields the model still has, so a stale excuse
# cannot hide the next omission.
@pytest.mark.parametrize("event", sorted(AUDITED))
def test_the_excuse_list_has_no_stale_entries(event):
    model, _ = AUDITED[event]
    stale = [f for f in NOT_AUDITED[event] if f not in model.model_fields]
    assert not stale, (
        f"NOT_AUDITED[{event!r}] names fields {model.__name__} no longer has: {stale}"
    )


# Checks that efficacy_outcome and efficacy_already_failing are required on the Build
# event: the gate reads four efficacy outcomes (verified, unverified, could_not_run,
# new_code), so the log must carry them.
def test_the_efficacy_signal_reaches_the_log_in_full():
    fields = events.Build.model_fields
    for field in ("efficacy_outcome", "efficacy_already_failing"):
        assert fields[field].is_required(), field


# Checks that diff_sha256 and presented_sha256 are both required on the Verdict event.
def test_both_verdict_shas_reach_the_log():
    fields = events.Verdict.model_fields
    assert fields["diff_sha256"].is_required()
    assert fields["presented_sha256"].is_required()


# Checks, from harness/pipeline.py's AST, that run_ticket builds no events.Verdict
# itself and calls _verdict_event once with partial_set=False and once with True, so
# partial-set and complete-set verdicts are recorded through one function.
def test_a_verdict_in_a_partial_set_is_logged_as_fully_as_any_other():
    tree = ast.parse(PIPELINE.read_text(encoding="utf-8"))
    run_ticket = next(n for n in ast.walk(tree)
                      if isinstance(n, ast.AsyncFunctionDef) and n.name == "run_ticket")
    direct = [n for n in ast.walk(run_ticket)
              if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "Verdict"
              and getattr(getattr(n.func, "value", None), "id", "") == "events"]
    assert not direct, "run_ticket constructs verdict events directly"
    shared = [n for n in ast.walk(run_ticket)
              if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "_verdict_event"]
    flags = sorted(
        kw.value.value for n in shared for kw in n.keywords
        if kw.arg == "partial_set" and isinstance(kw.value, ast.Constant))
    assert flags == [False, True], (
        f"expected one partial and one complete call to _verdict_event, found {flags}")


# Checks that BuildResult refuses an undeclared field (efficacy_verified) instead of
# dropping it silently.
def test_a_result_given_a_field_it_does_not_have_refuses_it():
    from harness.models import Diff, SuiteResults

    with pytest.raises(ValueError, match="efficacy_verified"):
        BuildResult(builder_id="b", approach_id="A", branch="br", model="m",
                    family="f", diff=Diff(patch="", files=(), lines_changed=0),
                    test_results=SuiteResults(passed=True, command="", summary=""),
                    worktree_path="", efficacy_verified=True)
