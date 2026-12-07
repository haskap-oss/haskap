# tests/security/test_blind.py
# Purpose: Checks what a reviewer is shown: the review packet carries no builder identity, and
#   the reviewed diff withholds denylisted paths (harness.review.blind.diff_for_review).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest
from pydantic import ValidationError

from harness.models import ReviewPacket


# ReviewPacket carries exactly ticket, diff, test_results, withheld_paths and
# changed_tests: a whitelist, so any new field fails here and must be argued for.
def test_review_packet_carries_only_what_a_reviewer_may_see():
    assert set(ReviewPacket.model_fields) == {
        "ticket", "diff", "test_results", "withheld_paths", "changed_tests"}


# Boundary: attribution fields. Constructing a ReviewPacket with a builder_id
# raises ValidationError instead of leaking it.
def test_review_packet_rejects_attribution_fields(ticket, diff, build):
    with pytest.raises(ValidationError):
        ReviewPacket(
            ticket=ticket,
            diff=diff,
            test_results=build.test_results,
            builder_id="builder-a",
        )


# --- evidence-verified blocks ------------------------------------------------


# --------------------------------------------------------------------------
# Denylisted paths never reach a reviewer
# --------------------------------------------------------------------------

LOCK_PATCH = """diff --git a/src/paginate.py b/src/paginate.py
--- a/src/paginate.py
+++ b/src/paginate.py
@@ -1 +1 @@
-    end = n - 1
+    end = n
diff --git a/uv.lock b/uv.lock
new file mode 100644
--- /dev/null
+++ b/uv.lock
@@ -0,0 +1,3 @@
+resolver line one
+resolver line two
+resolver line three
"""


# split_patch_by_file splits a patch into its files, additions included.
def test_split_patch_by_file_handles_additions_and_deletions():
    from harness.review.blind import split_patch_by_file

    assert [p for p, _ in split_patch_by_file(LOCK_PATCH)] == [
        "src/paginate.py", "uv.lock"]


# A denylisted path is removed from the reviewed diff, listed as withheld, and
# the real change and line count remain.
def test_a_denylisted_path_is_removed_from_the_reviewed_diff():
    from harness.models import Diff
    from harness.review.blind import diff_for_review

    full = Diff(patch=LOCK_PATCH, files=("src/paginate.py", "uv.lock"),
                lines_changed=5)
    reviewed, withheld = diff_for_review(full, ["uv.lock"])
    assert withheld == ("uv.lock",)
    assert reviewed.files == ("src/paginate.py",)
    assert "resolver line" not in reviewed.patch
    assert "end = n" in reviewed.patch, "the real change was removed too"
    assert reviewed.lines_changed == 2


# A diff with nothing denylisted is returned unchanged, keeping its sha.
def test_a_clean_diff_is_returned_unchanged():
    from harness.models import Diff
    from harness.review.blind import diff_for_review

    full = Diff(patch=LOCK_PATCH, files=("src/paginate.py", "uv.lock"),
                lines_changed=5)
    same, withheld = diff_for_review(full, ["nothing/**"])
    assert withheld == ()
    assert same.sha256 == full.sha256
