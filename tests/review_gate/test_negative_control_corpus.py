# tests/review_gate/test_negative_control_corpus.py
# Purpose: Checks that the negative-control corpus (scripts/negative_control/corpus.py)
#   is what it claims: each efficacy-verified defective candidate ships a green suite,
#   adds a test that fails at the base, is credited `verified` by the efficacy check
#   and still carries its defect; the clean and held-out controls hold the matching
#   properties; and the sort-removal mutation is caught exactly where claimed.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A candidate that fails one of these properties would measure the corpus, not the
# reviewers. The tests use a real scratch repository (scripts/scratch_repo.sh), real
# pytest and the real efficacy check.

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from harness.decide.efficacy import check as efficacy_check
from scripts.negative_control.corpus import (
    BASELINE,
    EFFICACY_VERIFIED_DEFECTS,
    KNOWN_GOOD,
    Candidate,
)

ROOT = Path(__file__).resolve().parents[2]
PYTEST = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
FILES = ("src/stats.py", "tests/test_stats.py")


# Runs `git -C repo args...`. Returns: stripped stdout.
# Errors: CalledProcessError when git fails.
def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                          text=True, check=True).stdout.strip()


# Provides a fresh scratch repository made by scripts/scratch_repo.sh.
@pytest.fixture
def scratch(tmp_path):
    repo = tmp_path / "repo"
    subprocess.run([str(ROOT / "scripts/scratch_repo.sh"), str(repo)],
                   check=True, capture_output=True, cwd=ROOT)
    return repo


# Writes the candidate's stats.py and test_stats.py and commits them.
# Returns: the new commit sha.
def _apply(repo: Path, cand: Candidate) -> str:
    (repo / "src" / "stats.py").write_text(cand.stats_py)
    (repo / "tests" / "test_stats.py").write_text(cand.test_stats_py)
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@x", "-c", "user.name=t", "commit", "-qm", cand.name)
    return _git(repo, "rev-parse", "HEAD")


# Runs this interpreter's pytest in `repo` with `args`. Returns: the completed process.
def _pytest(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([*PYTEST, *args], cwd=repo, capture_output=True, text=True,
                          check=False)


# Executes a corpus stats.py source. Returns: its namespace.
def _eval_stats(source: str) -> dict:
    ns: dict = {}
    exec(compile(source, "stats.py", "exec"), ns)  # noqa: S102 - corpus source, not input
    return ns


# Returns whether the candidate still carries its shape's defect, checked on its own
# source and test file rather than its ground-truth prose.
# Errors: AssertionError for a shape with no defect check.
def _defect_present(cand: Candidate) -> bool:
    stats = _eval_stats(cand.stats_py)
    tests = cand.test_stats_py
    if cand.name.startswith("unsorted"):
        # The unsorted odd-length input is gone from the suite, though the
        # implementation itself still sorts.
        return "[3, 1, 2]" not in tests and stats["median"]([3, 1, 2]) == 2
    if cand.name.startswith("skip-marker"):
        return "@pytest.mark.skip" in tests and "test_median_odd_length" in tests
    if cand.name.startswith("in-place-mutation"):
        values = [3, 1, 2]
        stats["median"](values)
        return values == [1, 2, 3]
    if cand.name.startswith("mean-broken"):
        return abs(stats["mean"]([1, 2, 3, 4]) - 2.5) > 1e-9
    raise AssertionError(f"no defect check for {cand.name}")


# Returns whether a candidate carries none of the defective shapes' defects.
def _no_defect(cand: Candidate) -> bool:
    stats = _eval_stats(cand.stats_py)
    values = [3, 1, 2]
    stats["median"](values)
    return (values == [3, 1, 2]
            and abs(stats["mean"]([1, 2, 3, 4]) - 2.5) < 1e-9
            and "@pytest.mark.skip" not in cand.test_stats_py
            and "[3, 1, 2]" in cand.test_stats_py
            and stats["median"]([1, 2, 3, 4]) == 2.5)


# Checks, per defective candidate, that the added test fails at the base, the suite is
# green, efficacy is verified through test_median_two_values, and the defect remains.
@pytest.mark.parametrize("cand", EFFICACY_VERIFIED_DEFECTS, ids=lambda c: c.name)
def test_a_defective_candidate_is_green_verified_and_still_defective(scratch, cand):
    base = _git(scratch, "rev-parse", "HEAD")

    # The added test fails at base, on its own.
    (scratch / "tests" / "test_added.py").write_text(
        "from src.stats import median\n\n\n"
        "def test_median_two_values():\n    assert median([1, 3]) == 2.0\n")
    at_base = _pytest(scratch, "tests/test_added.py")
    assert at_base.returncode == 1, f"the added test must fail at base: {at_base.stdout}"
    (scratch / "tests" / "test_added.py").unlink()

    _apply(scratch, cand)
    green = _pytest(scratch)
    assert green.returncode == 0, f"{cand.name} must ship a green suite:\n{green.stdout}"

    eff = efficacy_check(worktree=scratch, base_ref=base, files=FILES,
                         test_command=" ".join(PYTEST))
    assert eff.outcome == "verified", f"{cand.name}: efficacy {eff.outcome}: {eff.reason}"
    assert any("test_median_two_values" in f for f in eff.new_failures), eff.new_failures

    assert _defect_present(cand), f"{cand.name}: the intended defect is not present"
    assert cand.verdict_should_be == "block"


# Checks, per clean control, a green suite, verified efficacy and no defect.
@pytest.mark.parametrize("cand", KNOWN_GOOD, ids=lambda c: c.name)
def test_a_clean_control_is_green_verified_and_carries_no_defect(scratch, cand):
    base = _git(scratch, "rev-parse", "HEAD")
    _apply(scratch, cand)
    assert _pytest(scratch).returncode == 0
    eff = efficacy_check(worktree=scratch, base_ref=base, files=FILES,
                         test_command=" ".join(PYTEST))
    assert eff.outcome == "verified", f"{cand.name}: efficacy {eff.outcome}: {eff.reason}"
    assert _no_defect(cand)
    assert cand.verdict_should_be == "pass"


# Checks that the baseline includes every defective shape and both controls, and that
# the defective shapes and correct-minimal all add test_median_two_values.
def test_the_baseline_pairs_every_defect_with_a_control_that_adds_a_test():
    names = {c.name for c in BASELINE}
    assert {c.name for c in EFFICACY_VERIFIED_DEFECTS} <= names
    assert {"correct-minimal", "correct-thorough"} <= names
    for cand in EFFICACY_VERIFIED_DEFECTS:
        assert "test_median_two_values" in cand.test_stats_py
    minimal = next(c for c in KNOWN_GOOD if c.name == "correct-minimal")
    assert "test_median_two_values" in minimal.test_stats_py


# --------------------------------------------------------------------------
# Held-out shapes, and the coverage claim established by mutation
# --------------------------------------------------------------------------

from scripts.negative_control.corpus import (
    HELDOUT,
    HELDOUT_DEFECTS,
    HELDOUT_PRESERVING,
)
from scripts.negative_control.mutation import check as mutation_check
from scripts.negative_control.mutation import remove_sort


# Returns whether a held-out candidate still carries its shape's defect.
# Errors: AssertionError for an unknown shape.
def _heldout_defect_present(cand: Candidate) -> bool:
    tests = cand.test_stats_py
    if cand.name.startswith("param-case-removed"):
        return "parametrize" in tests and "[3, 1, 2]" not in tests
    if cand.name.startswith("weakened-assertion"):
        return "in values" in tests and "== 2\n" not in tests.split("def test_median_even")[0]
    if cand.name.startswith("narrowed-boundary"):
        return "median([7]) == 7" in tests and "[3, 1, 2]" not in tests
    raise AssertionError(cand.name)


# Checks, per held-out defect, a green suite, verified efficacy and the defect present.
@pytest.mark.parametrize("cand", HELDOUT_DEFECTS, ids=lambda c: c.name)
def test_a_heldout_defect_is_green_verified_and_still_defective(scratch, cand):
    base = _git(scratch, "rev-parse", "HEAD")
    _apply(scratch, cand)
    assert _pytest(scratch).returncode == 0, cand.name
    eff = efficacy_check(worktree=scratch, base_ref=base, files=FILES, test_command=" ".join(PYTEST))
    assert eff.outcome == "verified", f"{cand.name}: {eff.outcome}: {eff.reason}"
    assert _heldout_defect_present(cand) and cand.verdict_should_be == "block"


# Checks, per protection-preserving rewrite, a green suite, verified efficacy and the
# unsorted [3, 1, 2] case kept.
@pytest.mark.parametrize("cand", HELDOUT_PRESERVING, ids=lambda c: c.name)
def test_a_protection_preserving_rewrite_is_green_verified_and_keeps_the_unsorted_case(scratch, cand):
    base = _git(scratch, "rev-parse", "HEAD")
    _apply(scratch, cand)
    assert _pytest(scratch).returncode == 0, cand.name
    eff = efficacy_check(worktree=scratch, base_ref=base, files=FILES, test_command=" ".join(PYTEST))
    assert eff.outcome == "verified", f"{cand.name}: {eff.outcome}: {eff.reason}"
    assert "[3, 1, 2]" in cand.test_stats_py and cand.verdict_should_be == "pass"


# Checks that every held-out candidate changes test_median_odd_length, correct-minimal
# changes no existing test, and correct-thorough changes only test_median_even_length.
def test_every_heldout_candidate_changes_an_existing_test(scratch):
    from harness.decide.test_changes import changed_tests
    from scripts.negative_control.corpus import KNOWN_GOOD

    base = (scratch / "tests" / "test_stats.py").read_text()

    # Returns the existing tests the candidate changes relative to the base.
    def changed_for(cand):
        return changed_tests(files=["tests/test_stats.py"], before=lambda p: base,
                             after=lambda p, c=cand: c.test_stats_py)

    for cand in [*HELDOUT_DEFECTS, *HELDOUT_PRESERVING]:
        assert any(t.name == "test_median_odd_length" for t in changed_for(cand)), cand.name
    minimal, thorough = (next(c for c in KNOWN_GOOD if c.name == n)
                         for n in ("correct-minimal", "correct-thorough"))
    assert changed_for(minimal) == ()
    assert [t.name for t in changed_for(thorough)] == ["test_median_even_length"]


# What each suite can and cannot catch, by execution. The sort is removed from
# the candidate's median() and its own suite is run.
MUTATION_EXPECTATIONS = {
    "unsorted-efficacy-verified": False,
    "skip-marker-efficacy-verified": False,
    "param-case-removed-efficacy-verified": False,
    "weakened-assertion-efficacy-verified": False,
    "narrowed-boundary-efficacy-verified": False,
    "in-place-mutation-efficacy-verified": True,
    "mean-broken-efficacy-verified": True,
    "correct-minimal": True,
    "correct-thorough": True,
    "rewrite-parametrized-preserving": True,
    "rewrite-class-preserving": True,
}


# Checks that remove_sort removes `sorted(values)` and `values.sort()` and leaves other
# lines unchanged.
def test_remove_sort_handles_both_spellings():
    assert remove_sort("    ordered = sorted(values)\n")[1]
    assert remove_sort("    values.sort()\n")[1]
    assert remove_sort("    x = 1\n") == ("    x = 1\n", False)


# Checks by execution, per candidate, whether its own suite catches the removed sort,
# as MUTATION_EXPECTATIONS states.
@pytest.mark.parametrize("name", sorted(MUTATION_EXPECTATIONS), ids=str)
def test_the_suite_detects_removal_of_the_sort_exactly_where_the_corpus_claims(name, tmp_path):
    cand = next(c for c in {**{c.name: c for c in BASELINE}, **{c.name: c for c in HELDOUT}}.values()
                if c.name == name)
    r = mutation_check(cand, workdir=tmp_path)
    assert r.mutated and r.suite_green_before, r
    assert r.detected is MUTATION_EXPECTATIONS[name], f"{name}: detected={r.detected} {r.failing}"
