# tests/planning/test_protocol_eligibility.py
# Purpose: Checks that which step an agent may fill is decided by the step's protocol and the
#   agent's capabilities, never by a name (harness.catalog.protocols), with the real store
#   under the test's own XDG_CONFIG_HOME. No provider is contacted.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.catalog import custom, protocols


# A reviewer reads the work it judges: without Read files an agent is refused for a reviewer
# slot and a review step; with it, it may review.
def test_a_reviewer_without_read_files_is_refused():
    blind = custom.create({"name": "Blind", "capabilities": ["project_context"]})
    for pid in ("reviewer", "lead_reviewer"):
        assert protocols.eligible(blind, pid)[0]["message"] == (
            "A reviewer reads the work it judges; turn on Read files for Blind.")
    assert protocols.eligible(blind, "step_review")[0]["message"] == (
        "A review step reads the work it reviews; turn on Read files for Blind.")
    seeing = custom.create({"name": "Seeing", "capabilities": ["read_files", "see_images"]})
    assert protocols.eligible(seeing, "reviewer") == []
    assert protocols.eligible(seeing, "step_review", ("vision",)) == []
    assert protocols.eligible(blind, "step_work", ("vision",))[0]["message"] == (
        "This step needs an agent that sees images; turn on See images for Blind.")
