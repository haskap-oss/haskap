# tests/support/reviews.py
# Purpose: A stub reviewer's answer that is a review in the sense of harness.decide.review_quality.
# Used by: tests/execution/test_pipeline.py, tests/execution/test_repair_rounds.py,
#   tests/journeys/test_integration.py, tests/delegation/test_review_independence.py,
#   tests/planning/test_decision_policy.py and 12 other test modules.
# A bare "ok" or "r" is what the review contract exists to refuse, so a stub that is not testing
# the contract says something about the diff it was handed instead.

from __future__ import annotations


# A stub review's fields that name the files in `packet`'s diff.
# Returns: for "block", the reasoning only; otherwise reasoning, checked files, every acceptance
#   criterion of the packet's ticket as verified (when it has one), and an Exposure of the files
#   viewed.
def substantive(packet, verdict: str = "pass") -> dict:
    files = tuple(packet.diff.files)
    names = ", ".join(files) or "the diff"
    if verdict == "block":
        return {"reasoning": f"I read {names}: the change breaks the behaviour the ticket "
                             "describes, and the existing tests that cover it now fail."}
    from harness.decide.completeness import criteria_of
    from harness.models import Exposure

    return {"reasoning": f"I read {names} and the tests that exercise it; the change does "
                         "what the ticket asks and nothing I examined regresses.",
            "checked": files or ("the diff",),
            # A stub that read the change says it verified every acceptance
            # criterion: the reviewer's account, which the completeness check
            # labels as such (harness.decide.completeness).
            "criteria_verified": tuple(c.id for c in criteria_of(packet.ticket)[0])
            if getattr(packet, "ticket", None) is not None else (),
            # What the trace would have recorded: it opened the changed files.
            "exposure": Exposure(tool_calls=len(files), files_viewed=files)}


# How a stub world ends when its gate passes: its criteria are supported only
# by the stub reviewers' accounts (`criteria_verified` above), which never
# show a criterion met on their own (harness.decide.completeness),
# so the person decides; never "ready_for_pr" on a reviewer's word.
GATE_PASSED = "awaiting_approval"
