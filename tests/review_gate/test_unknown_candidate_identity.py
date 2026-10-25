# tests/review_gate/test_unknown_candidate_identity.py
# Purpose: Checks that a validation result binds a candidate only by what is known of it:
#   unknown identity fields on both sides are no match (harness.decide.integrity.state),
#   and that the secret scan reads every added line of a diff, one whose text starts with
#   "++ " included (harness.decide.checks.secrets).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.decide import integrity
from harness.decide.checks.secrets import scan_secrets
from harness.record import events
from tests.support import audit_fixture as af


# A run whose gate names no branch and records no build or working copy is validated with
# an empty binding; equal unknowns do not make it passed: it is indeterminate.
def test_a_binding_of_unknowns_applies_to_no_candidate(tmp_path):
    run = af.write(tmp_path / "runs" / "run-unknown", af.run_start(),
                   events.Gate(ticket_id="T-1", round=1, branch="", passed=True,
                               failures=[], findings=[]),
                   af.outcome("ready_for_pr"), af.run_end())
    af.validated(run)
    st = integrity.state(run)
    assert st["state"] == "indeterminate", st
    assert any("cannot be told" in r for r in st["reasons"]), st["reasons"]


# An added line whose own text starts with "++ " (written "+++ " in the diff, inside a
# hunk) is scanned, and the file it is reported in is still the hunk's file.
def test_an_added_line_starting_with_plus_plus_is_scanned():
    token = "ghp_" + "A1b2C3d4" * 5
    patch = ("diff --git a/notes.txt b/notes.txt\n"
             "--- a/notes.txt\n"
             "+++ b/notes.txt\n"
             "@@ -1,1 +1,3 @@\n"
             " kept\n"
             f"+++ {token}\n"
             "+-- also added\n")
    found = scan_secrets(patch)
    assert [(f.kind, f.file, f.line_no) for f in found] == [("github_token", "notes.txt", 2)]
