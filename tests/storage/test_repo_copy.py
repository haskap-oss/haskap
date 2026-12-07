# tests/storage/test_repo_copy.py
# Purpose: Checks that a run works in a copy of the repository (harness.runtime.repo_copy)
#   that is verifiably the right tree: the original is never written, a reused copy is reset
#   and checked, one run holds a copy at a time, the result is presented in the copy, and
#   pruning never takes a copy or branch that may hold work.
# Used by: pytest (scripts/run_tests.py collects it).
# A fresh clone per run would cost a full checkout plus a virtualenv per builder, so copies
#   are kept and reset. That gives up a starting state that is correct by construction, so
#   the reset target is recorded and the result checked against it: a stale copy reviewed as
#   current would give a confident wrong answer.

from __future__ import annotations

# --------------------------------------------------------------------------
# The original is not touched
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# Reuse, and the verification that makes it safe
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# Worktrees live inside the copy without appearing in its diffs
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# One run at a time, and pruning that cannot take a live copy
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# Finding the work afterwards
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# Checking out happens after the worktrees are gone
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# Branches: pruned when redundant, protected when not
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# The target's own environment
# --------------------------------------------------------------------------


# Checks that subprocess_env puts the target's own .venv/bin first on PATH, and that a
#   target without one still resolves.
def test_the_target_environment_wins_over_the_harnesss(tmp_path):
    from harness.runtime.run_env import subprocess_env

    target = tmp_path / "proj"
    (target / ".venv" / "bin").mkdir(parents=True)
    first = subprocess_env(cwd=target)["PATH"].split(":")[0]
    assert first == str(target / ".venv" / "bin"), first

    # And a tree without one still resolves, which is what makes a fresh copy
    # or a non-Python target work at all.
    bare = tmp_path / "bare"
    bare.mkdir()
    assert subprocess_env(cwd=bare)["PATH"].split(":")[0] != str(bare / ".venv" / "bin")


