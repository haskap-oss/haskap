# harness/checks/requirement_changes.py
# Purpose: Applies approved requirement changes that excuse lost test protection or a removal's unverified efficacy.
# Used by: harness.cli, harness.pipeline, harness.record.resume_preview, harness.review.blind,
#   harness.runtime.newer_base, harness.ui.server.
#   Also harness.checks.candidate.
#   Moved from harness.decide.requirement_changes, kept there as a re-export of this module for the old
#   system until it is deleted.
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

import ast
import hashlib
import textwrap
from collections.abc import Iterable, Sequence

from harness.checks.test_changes import FILE_ENTRY, MODULE_ENTRY, normalise_test_id
from harness.models import (
    BuildResult,
    ChangedTest,
    RequirementChange,
    TestChangeAnalysis,
    Ticket,
)


# Returns: The SHA-256 hex digest of the ticket file's bytes.
def ticket_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# Applies the person's approval of requirement changes to the ticket.
# Inputs: data is the ticket file's bytes; approved_ids are the approved test ids;
#   approved_sha256 is the digest the approval names.
# Returns: (ticket, "") with only the approved declarations, once each, when the approval
#   holds; with no approved ids, (ticket without any declarations, "") and no digest
#   check (the caller records the drop); otherwise (unchanged ticket, reason the run must
#   refuse): no SHA-256 given, a SHA-256 that does not match `data`, or an approved id the
#   ticket does not declare.
def approve(ticket: Ticket, *, data: bytes, approved_ids: Iterable[str],
            approved_sha256: str) -> tuple[Ticket, str]:
    ids = [normalise_test_id(i) for i in approved_ids]
    if not ids:
        return ticket.model_copy(update={"requirement_changes": ()}), ""
    actual = ticket_sha256(data)
    if not approved_sha256:
        return ticket, ("a requirement change was approved without the ticket's sha256; "
                        f"this ticket file's is {actual}: pass --ticket-sha256 {actual} "
                        "to confirm it is the version you approved")
    if approved_sha256 != actual:
        return ticket, (f"the ticket file is not the version approved: its sha256 is {actual}, "
                        f"the approval names {approved_sha256}")
    declared = {normalise_test_id(c.test_id): c for c in ticket.requirement_changes}
    undeclared = [i for i in ids if i not in declared]
    if undeclared:
        return ticket, ("approved requirement change(s) the ticket does not declare: "
                        + ", ".join(undeclared))
    kept = tuple(declared[i] for i in dict.fromkeys(ids))
    return ticket.model_copy(update={"requirement_changes": kept}), ""


# Returns: The normalized test ids of the approved changes.
def approved_ids(changes: Sequence[RequirementChange]) -> frozenset[str]:
    return frozenset(normalise_test_id(c.test_id) for c in changes)


# Returns: True when a test's source still checks anything: an assert statement, or a call
#   named assert*, raises, warns or fail. Unparseable source counts as not.
def asserts_something(source: str) -> bool:
    try:
        tree = ast.parse(textwrap.dedent(source))
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert):
            return True
        if isinstance(node, ast.Call):
            name = getattr(node.func, "attr", "") or getattr(node.func, "id", "")
            if name.startswith("assert") or name in ("raises", "warns", "fail"):
                return True
    return False


# Returns: Why the approval cannot excuse this test's lost protection, or "": not among the
#   candidate's changed tests, a file- or module-level entry, deleted while the approved
#   change keeps the requirement, modified so it no longer asserts anything, or the
#   reviewer's analysis does not set only_approved_requirement_lost.
def not_excused(test_id: str, change: RequirementChange,
                changed: Sequence[ChangedTest],
                analyses: Sequence[TestChangeAnalysis]) -> str:
    tid = normalise_test_id(test_id)
    entry = next((c for c in changed if normalise_test_id(c.id) == tid), None)
    if entry is None:
        return "the candidate's changed tests do not include it"
    if entry.name in (FILE_ENTRY, MODULE_ENTRY):
        return "a file- or module-level change is never covered by a test's approval"
    if entry.status == "removed" and not change.removal:
        return ("the test was deleted, but the approved change keeps the requirement "
                "(only a removal may delete its test)")
    if entry.status == "modified" and not asserts_something(entry.after):
        return "the modified test no longer asserts anything"
    analysis = next((a for a in analyses if normalise_test_id(a.test_id) == tid), None)
    if analysis is None or not analysis.only_approved_requirement_lost:
        return ("the reviewer did not state that the approved requirement is all it "
                "lost (only_approved_requirement_lost)")
    return ""


# Splits lost-protection test ids by the approval.
# Returns: (still counted, excused by the approval, "<id>: <why>" for approved tests it
#   could not excuse).
def split_lost(lost: Sequence[str], changes: Sequence[RequirementChange], *,
               changed: Sequence[ChangedTest] = (),
               analyses: Sequence[TestChangeAnalysis] = (),
               ) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    by_id = {normalise_test_id(c.test_id): c for c in changes}
    counted, excused, refused = [], [], []
    for t in lost:
        change = by_id.get(normalise_test_id(t))
        if change is None:
            counted.append(t)
            continue
        why = not_excused(t, change, changed, analyses)
        if why:
            counted.append(t)
            refused.append(f"{t}: {why}")
        else:
            excused.append(t)
    return tuple(counted), tuple(excused), tuple(refused)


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
