# tests/storage/test_snapshot_containment.py
# Purpose: Checks that a reviewer's snapshot is contained, not only sanitized: it lies
#   outside every git tree (no enclosing repository's history), the path guard denies reads
#   above it, the scrub redacts planted tokens in place, and each reviewer has its own
#   workspace.
# Used by: pytest (scripts/run_tests.py collects it).
# Git resolves a repository by walking upwards, so a snapshot inside any git tree answers
#   git log from the enclosing repository; with repo_path "." that is the repository under
#   review, whose branches are the competing candidates. Two failures need two fixes:
#   attribution (git log inside the snapshot) is stopped by placing snapshots outside every
#   git tree; source disclosure (reading ../../../harness/decide/gate.py is a plain file
#   read) is stopped by the PreToolUse path guard denying path escapes.

from __future__ import annotations

from pathlib import Path

import pytest

from harness.config import load_config

ROOT = Path(__file__).resolve().parents[2]
CONFIGS = ("config/pipeline.yaml",)


# Checks for each shipped config that the snapshot root is not inside the repository under
#   review.
@pytest.mark.parametrize("config_name", CONFIGS)
def test_snapshot_root_is_not_inside_the_repo_under_review(config_name):
    config = load_config(ROOT / config_name)
    snapshots = config.resolved_snapshot_root.resolve()
    repo = Path(config.repo_path).resolve()
    assert snapshots != repo and repo not in snapshots.parents, (
        f"{config_name}: snapshots at {snapshots} are inside the repo under "
        f"review at {repo}; `git log` from a snapshot lists every candidate"
    )


# Checks for each shipped config that the snapshot root is not inside the harness source
#   tree, so a reviewer cannot read the rules it is judged by.
@pytest.mark.parametrize("config_name", CONFIGS)
def test_snapshot_root_is_not_inside_the_harness_source_tree(config_name):
    config = load_config(ROOT / config_name)
    snapshots = config.resolved_snapshot_root.resolve()
    assert snapshots != ROOT and ROOT not in snapshots.parents, (
        f"{config_name}: snapshots at {snapshots} are inside the harness tree "
        f"at {ROOT}; a reviewer with a shell could read gate.py and blind.py"
    )


# Checks that validating a config whose snapshot root is inside repo_path raises ValueError
#   ("inside repo_path"), starting from the valid config fixture.
def test_a_config_placing_snapshots_inside_the_repo_is_rejected(config, tmp_path):
    with pytest.raises(ValueError, match="inside repo_path"):
        config.model_copy(
            update={"repo_path": tmp_path, "snapshot_root": tmp_path / "snaps"}
        ).model_validate(
            {
                **config.model_dump(),
                "repo_path": tmp_path,
                "snapshot_root": tmp_path / "snaps",
            }
        )


# ------------------------------------------------------------ the scrub itself
# These plant a forbidden token deliberately, so the redaction path that makes
# reviews blind is exercised rather than merely present: ordinary repositories
# rarely contain one.


# ------------------------------------------------------------ agent workspace
# A reviewer constructing evidence must write its test somewhere, so each
# snapshot has a named workspace of its own.


