# tests/execution/test_run_endings.py
# Purpose: Checks how the run page reads the walkthrough's other run endings: a failed
#   publication, a one-builder change, a diff longer than the preview, and a delegated part.
# Used by: pytest (scripts/run_tests.py collects it).
# The runs are prepared once for the module through test_run_story.prepared, including the
# new-code run that no test here reads, so every run the demo prepares is prepared by a test.

from __future__ import annotations

import pytest

from harness.runtime import confine, sandbox
from tests.execution.test_run_story import prepared, view

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# Module-scoped: a walkthrough UI with the publish_failed, small, large, new_feature and
# delegated runs of scripts/demo_walkthrough.py prepared.
@pytest.fixture(scope="module")
def walkthrough(tmp_path_factory):
    yield from prepared(tmp_path_factory, ("publish_failed", "small", "large", "new_feature",
                                           "delegated"))


# The module's walkthrough, with its XDG directories set for this test: the suite gives
# every test its own state directories, and these runs' records are in the walkthrough's.
@pytest.fixture
def walk(walkthrough, monkeypatch):
    for k, v in walkthrough["env"].items():
        monkeypatch.setenv(k, v)
    return walkthrough


# A failed publication shows as a failed publish milestone, with a detail, after passed checks.
def test_a_failed_publication_is_its_own_milestone(walk):
    ms = {m["id"]: m for m in view(walk, "publish_failed")["milestones"]}
    assert ms["checks"]["state"] == "passed"
    assert ms["publish"]["state"] == "failed" and ms["publish"]["detail"]


# A one-builder run shows one selected candidate, and any coordinator rationale is the
# one-candidate wording.
def test_a_single_builder_is_never_called_one_of_two(walk):
    lv = view(walk, "small")
    assert len(lv["candidates"]) == 1 and lv["candidates"][0]["state"] == "selected"
    # No coordinator was needed for one eligible candidate; had one been asked, the
    # stand-in words its pick by how many candidates it was shown (its own text).
    assert lv["rounds"][0]["rationale"] in (
        "", "The change passes both reviews and its tests; taking it forward."), lv["rounds"][0]


# A diff longer than DIFF_CAP previews truncated and marked so, while the full patch is
# whole and starts with the preview.
def test_a_truncated_preview_says_so_and_the_patch_is_whole(walk):
    from harness.ui import server

    state = walk["state"]
    run_dir = state.runs_root / walk["runs"]["large"]
    preview = state.run_diff(run_dir)
    patch, why = state.full_patch(run_dir)
    assert not why and preview["truncated"] is True
    assert len(preview["patch"]) == server.DIFF_CAP < len(patch)
    assert patch.startswith(preview["patch"]), "the preview is the start of the same diff"
    # Approval still names the one exact commit the whole patch is of.
    assert preview["tip"] and preview["matches_run"] is True


# A delegated run lists each helper as done, integrated, with builder permissions and
# changed files, under a builder of the run.
def test_the_delegated_run_shows_its_helper_under_the_builder(walk):
    lv = view(walk, "delegated")
    # The builder runs as the Lead Builder: it hands parts of the work to helpers
    # and merges each.
    helpers = lv["delegation"]
    assert helpers, (helpers, lv["rounds"])
    builders = {c["builder_id"] for c in lv["candidates"]}
    # A careful builder guards per_page too: its change passes and is taken forward.
    assert any(c["state"] == "selected" for c in lv["candidates"]), lv["candidates"]
    for helper in helpers:
        assert helper["status"] == "done" and helper["integrated"], helper
        assert helper["permissions"] == "builder" and helper["changed_files"]
        assert helper["parent"] in builders, (helper, builders)
    assert any("test_paginate.py" in h["changed_files"] for h in helpers), helpers
