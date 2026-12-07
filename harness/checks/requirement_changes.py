# harness/checks/requirement_changes.py
# Purpose: Applies approved requirement changes that excuse lost test protection or a removal's unverified efficacy.
# Used by: harness.checks.candidate.
# A ticket can change what the code must do, and then an existing test that enforces the
# old behaviour is wrong, not protective; a reviewer that says so files an inconsistent
# pass, which cannot approve. This module is the exception, and its limits. Declared in
# the ticket (`## Requirement changes`, one line per test id: the requirement it enforces
# today and the one replacing it, or `removed`); declaring grants nothing. Approved per id
# by the person starting the run, on the run's command line, bound to the ticket file's
# SHA-256 (`approve` refuses an undeclared id, a missing SHA-256 or another file version).
# It excuses lost protection on the approved ids only; every other check applies
# unchanged. Within the test, what is mechanical: the change matches its declaration (a
# changed requirement keeps the test, still asserting something; only a removal may
# delete it) and file- or module-level entries are never covered; what is the reviewer's
# judgement: its analysis must set only_approved_requirement_lost, which is false unless
# set. Anything short of both and the loss counts.
# A changed requirement gets no efficacy exception. A removed requirement waives
# efficacy (recorded as `efficacy_exempted`, reason `approved_removal`) only when the
# efficacy outcome is unverified, the candidate removed an approved-removal test, changed no
# test outside the approved ids, and its non-test change only deletes (established from
# git's change list and blobs: BuildResult.production_deletes_only). An unrelated deletion
# in the same candidate cannot be told apart; the reviewers judge it. Deterministic.

from __future__ import annotations

from collections.abc import Sequence

from harness.checks.test_changes import normalise_test_id
from harness.models import (
    BuildResult,
    RequirementChange,
)


# Returns: The normalized test ids of the approved changes.
def approved_ids(changes: Sequence[RequirementChange]) -> frozenset[str]:
    return frozenset(normalise_test_id(c.test_id) for c in changes)


# Returns: The exemption text when an approved removal excuses this candidate's unverified
#   efficacy (all conditions in the module comment hold), or "" when it does not.
def removal_waives_efficacy(build: BuildResult,
                            changes: Sequence[RequirementChange]) -> str:
    if build.efficacy_outcome != "unverified":
        return ""
    removals = {normalise_test_id(c.test_id) for c in changes if c.removal}
    if not removals:
        return ""
    touched = {normalise_test_id(t.id) for t in build.changed_tests}
    removed = {normalise_test_id(t.id) for t in build.changed_tests if t.status == "removed"}
    if not (removed & removals) or not touched <= approved_ids(changes):
        return ""
    # Established from the frozen commit's structured changes and blobs
    # (git_ops.deletes_only), not from the patch text: a binary modification
    # has no `+` lines and is not a deletion.
    if not build.production_deletes_only:
        return ""
    return ("exempted: the ticket's approved requirement change removes "
            + ", ".join(sorted(removed & removals))
            + " and the production change only deletes; with the behaviour gone "
              "there is no new contract to test")
