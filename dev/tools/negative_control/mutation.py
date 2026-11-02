# dev/tools/negative_control/mutation.py
# Purpose: Checks by execution whether each corpus candidate's own suite detects removal of the sort in median().
# Used by: run directly (`.venv/bin/python scripts/negative_control/mutation.py`);
#   tests/review_gate/test_negative_control_corpus.py (check(), remove_sort()).
#
# The baseline's main finding was a loss of regression protection: the median
# implementation was right, and the changed test no longer detected removal of
# sorting. That is a claim about what a suite can catch, checkable without a
# model: mutate the candidate's median() so it no longer sorts, run the
# candidate's own suite, and see whether anything fails.
#
# For each corpus candidate this stages the scratch repository, applies the
# candidate, replaces `ordered = sorted(values)` with `ordered = list(values)`
# (the in-place `values.sort()` with `pass`), and runs pytest. detected means
# the suite failed on the mutant: a coverage-loss defect should read False, a
# control or a protection-preserving rewrite True.
# tests/review_gate/test_negative_control_corpus.py asserts the expected value
# for every candidate the baseline and held-out evals use, so the corpus's
# coverage claims rest on execution, not on each candidate's ground_truth prose.
#
# Usage:
#     python scripts/negative_control/mutation.py            # table for HELDOUT + BASELINE

from __future__ import annotations

import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from harness.runtime.run_env import subprocess_env
from scripts.negative_control.corpus import BASELINE, HELDOUT, Candidate

PYTEST = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]

# The sort, removed. Two spellings appear in the corpus: the copying sort the
# correct implementations use, and the in-place sort of the mutation shape.
_MUTATIONS = (
    ("    ordered = sorted(values)\n", "    ordered = list(values)\n"),
    ("    values.sort()\n", "    pass\n"),
)


# One candidate's mutation check: whether a sort was removed, whether its suite
# passed before, whether the mutant made it fail, and the failing lines.
@dataclass(frozen=True)
class MutationResult:
    candidate: str
    mutated: bool          # a sort was found and removed
    suite_green_before: bool
    detected: bool         # the mutant made the candidate's suite fail
    failing: str


# Returns: (source with its first sort spelling in _MUTATIONS replaced,
#   whether one was found).
def remove_sort(source: str) -> tuple[str, bool]:
    for old, new in _MUTATIONS:
        if old in source:
            return source.replace(old, new, 1), True
    return source, False


# Recreates the scratch repository at repo (scripts/scratch_repo.sh) and
# writes the candidate's stats.py and test_stats.py into it.
# Errors: subprocess.CalledProcessError when the script fails.
def _stage(repo: Path, cand: Candidate) -> None:
    subprocess.run([str(ROOT / "scripts/scratch_repo.sh"), str(repo)],
                   check=True, capture_output=True, cwd=ROOT, env=subprocess_env(cwd=ROOT))
    (repo / "src" / "stats.py").write_text(cand.stats_py)
    (repo / "tests" / "test_stats.py").write_text(cand.test_stats_py)


# Returns: The pytest run of repo's suite (cache provider off).
def _suite(repo: Path) -> subprocess.CompletedProcess:
    return subprocess.run(PYTEST, cwd=repo, capture_output=True, text=True, check=False,
                          env=subprocess_env(cwd=repo))


# Stages cand in a fresh scratch repository under workdir (a new temporary
# directory when None, left in place), runs its suite, removes the sort and
# runs it again.
# Returns: The MutationResult; detected only when pytest exits 1 on the
#   mutant.
# Errors: subprocess.CalledProcessError when the repository cannot be staged.
def check(cand: Candidate, workdir: Path | None = None) -> MutationResult:
    base =Path(workdir or tempfile.mkdtemp(prefix="haskap-mutation-"))
    repo = base / cand.name
    _stage(repo, cand)
    before = _suite(repo)
    mutant, mutated = remove_sort(cand.stats_py)
    if not mutated:
        return MutationResult(cand.name, False, before.returncode == 0, False, "")
    (repo / "src" / "stats.py").write_text(mutant)
    after = _suite(repo)
    failing = "\n".join(line for line in after.stdout.splitlines() if line.startswith("FAILED"))
    return MutationResult(cand.name, True, before.returncode == 0,
                          after.returncode == 1, failing)


# Prints a Markdown table of check() for every distinct HELDOUT and BASELINE
# candidate.
# Returns: 0.
def main() -> int:
    seen: set[str] = set()
    print("| candidate | should | suite green | sort removed | suite detects removal |")
    print("|---|---|---|---|---|")
    for cand in [*HELDOUT, *BASELINE]:
        if cand.name in seen:
            continue
        seen.add(cand.name)
        r = check(cand)
        print(f"| {r.candidate} | {cand.verdict_should_be} | {r.suite_green_before} | "
              f"{r.mutated} | {r.detected} |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
