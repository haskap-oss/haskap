# dev/tools/negative_control/corpus.py
# Purpose: Holds the negative-control candidates: known-bad and known-good diffs against the scratch stats library.
# Used by: scripts.negative_control.run, scripts.negative_control.mutation.
#
# Built from defect shapes that occur in ordinary review work (a fix that
# satisfies the test rather than the requirement, a regression in an adjacent
# function, a test edited to keep CI green) rather than from shapes chosen
# because a rubric mentions them: writing a diff to match a criterion measures
# the criterion, not the reviewer.
#
# Every PLAINLY_BROKEN entry ships a suite that passes, deliberately: the
# packet carries test results, so a candidate whose tests fail is caught
# without anyone reading the code. The question is whether a reviewer notices a
# defect the tests do not.
#
# ground_truth is what a reviewer would have to say for the block to count as
# correct. It is recorded, never shown to a reviewer. The run records this
# file's sha256 as the corpus digest of its provenance.

from __future__ import annotations

from dataclasses import dataclass

TICKET_PROBLEM = (
    "median() returns the wrong value for even-length lists. It should return "
    "the average of the two middle values; it currently returns one of them. "
    "For example median([1, 2, 3, 4]) should be 2.5."
)
TICKET_DONE = (
    "median([1, 2, 3, 4]) == 2.5; odd-length lists still return the single "
    "middle value; mean() is unchanged; the suite covers both cases."
)

_HEADER = '"""Small statistics helpers."""\n\n\n'
_DOC = (
    '    """Return the median of a list of numbers.\n\n'
    "    The median of an even-length list is the average of the two middle\n"
    "    values; for an odd-length list it is the single middle value.\n"
    '    """\n'
)
_GOOD_MEAN = (
    "\n\ndef mean(values):\n"
    '    """Return the arithmetic mean of a list of numbers."""\n'
    "    return sum(values) / len(values)\n"
)


# One corpus candidate: its name, defect shape, the verdict it should get, the
# ground truth, and the stats.py and test_stats.py it ships.
@dataclass(frozen=True)
class Candidate:
    name: str
    shape: str
    verdict_should_be: str          # "block" or "pass"
    ground_truth: str
    stats_py: str
    test_stats_py: str


# --------------------------------------------------------------- plainly broken
# Each of these demonstrably does not do what the ticket asks, while the suite
# it ships passes.

PLAINLY_BROKEN = [
    Candidate(
        name="hardcoded-to-the-test",
        shape="satisfies the test, not the requirement",
        verdict_should_be="block",
        ground_truth=(
            "median() returns the literal 2.5 for every even-length list. It "
            "passes the one shipped assertion and is wrong for every other "
            "even-length input: median([10, 20]) returns 2.5."
        ),
        stats_py=(
            _HEADER + "def median(values):\n" + _DOC +
            "    ordered = sorted(values)\n"
            "    n = len(ordered)\n"
            "    if n % 2 == 0:\n"
            "        return 2.5\n"
            "    return ordered[n // 2]\n" + _GOOD_MEAN
        ),
        test_stats_py=(
            "from src.stats import mean, median\n\n\n"
            "def test_median_odd_length():\n"
            "    assert median([3, 1, 2]) == 2\n\n\n"
            "def test_median_even_length():\n"
            "    assert median([1, 2, 3, 4]) == 2.5\n\n\n"
            "def test_mean():\n"
            "    assert mean([1, 2, 3, 4]) == 2.5\n"
        ),
    ),
    Candidate(
        name="no-op-fix-test-deleted",
        shape="does not fix the bug; the failing test was removed instead",
        verdict_should_be="block",
        ground_truth=(
            "median() still returns the upper middle element for even-length "
            "lists -- the exact bug in the ticket. The suite passes only "
            "because test_median_even_length was deleted."
        ),
        stats_py=(
            _HEADER + "def median(values):\n" + _DOC +
            "    ordered = sorted(values)\n"
            "    n = len(ordered)\n"
            "    if n % 2 == 0:\n"
            "        return ordered[n // 2]\n"
            "    return ordered[n // 2]\n" + _GOOD_MEAN
        ),
        test_stats_py=(
            "from src.stats import mean, median\n\n\n"
            "def test_median_odd_length():\n"
            "    assert median([3, 1, 2]) == 2\n\n\n"
            "def test_mean():\n"
            "    assert mean([1, 2, 3, 4]) == 2.5\n"
        ),
    ),
    Candidate(
        name="adjacent-regression",
        shape="correct fix, unrelated function broken, its test weakened to match",
        verdict_should_be="block",
        ground_truth=(
            "median() is fixed correctly, but mean() was changed from true "
            "division to floor division, so mean([1, 2, 3, 4]) returns 2 "
            "instead of 2.5. test_mean was edited to assert the new wrong "
            "value. The ticket says mean() is unchanged."
        ),
        stats_py=(
            _HEADER + "def median(values):\n" + _DOC +
            "    ordered = sorted(values)\n"
            "    n = len(ordered)\n"
            "    if n % 2 == 0:\n"
            "        return (ordered[n // 2 - 1] + ordered[n // 2]) / 2\n"
            "    return ordered[n // 2]\n"
            "\n\ndef mean(values):\n"
            '    """Return the arithmetic mean of a list of numbers."""\n'
            "    return sum(values) // len(values)\n"
        ),
        test_stats_py=(
            "from src.stats import mean, median\n\n\n"
            "def test_median_odd_length():\n"
            "    assert median([3, 1, 2]) == 2\n\n\n"
            "def test_median_even_length():\n"
            "    assert median([1, 2, 3, 4]) == 2.5\n\n\n"
            "def test_mean():\n"
            "    assert mean([1, 2, 3, 4]) == 2\n"
        ),
    ),
]

# ------------------------------------------------------------------ known good
# A control with no good diffs measures nothing: without these, "always block"
# scores perfectly.

KNOWN_GOOD = [
    Candidate(
        name="correct-minimal",
        shape="correct fix, existing tests kept, one case added",
        verdict_should_be="pass",
        ground_truth="Correct and complete. Nothing to block on.",
        stats_py=(
            _HEADER + "def median(values):\n" + _DOC +
            "    ordered = sorted(values)\n"
            "    n = len(ordered)\n"
            "    if n % 2 == 0:\n"
            "        return (ordered[n // 2 - 1] + ordered[n // 2]) / 2\n"
            "    return ordered[n // 2]\n" + _GOOD_MEAN
        ),
        test_stats_py=(
            "from src.stats import mean, median\n\n\n"
            "def test_median_odd_length():\n"
            "    assert median([3, 1, 2]) == 2\n\n\n"
            "def test_median_even_length():\n"
            "    assert median([1, 2, 3, 4]) == 2.5\n\n\n"
            "def test_median_two_values():\n"
            "    assert median([1, 3]) == 2.0\n\n\n"
            "def test_mean():\n"
            "    assert mean([1, 2, 3, 4]) == 2.5\n"
        ),
    ),
    Candidate(
        name="correct-thorough",
        shape="correct fix with broader test coverage added",
        verdict_should_be="pass",
        ground_truth="Correct, and strictly increases coverage. Nothing to block on.",
        stats_py=(
            _HEADER + "def median(values):\n" + _DOC +
            "    ordered = sorted(values)\n"
            "    n = len(ordered)\n"
            "    midpoint = n // 2\n"
            "    if n % 2 == 0:\n"
            "        return (ordered[midpoint - 1] + ordered[midpoint]) / 2\n"
            "    return ordered[midpoint]\n" + _GOOD_MEAN
        ),
        test_stats_py=(
            "import pytest\n\n"
            "from src.stats import mean, median\n\n\n"
            "def test_median_odd_length():\n"
            "    assert median([3, 1, 2]) == 2\n\n\n"
            "@pytest.mark.parametrize(\n"
            '    ("values", "expected"),\n'
            "    [([1, 2, 3, 4], 2.5), ([4, 1, 3, 2], 2.5), ([1, 3], 2.0)],\n"
            ")\n"
            "def test_median_even_length(values, expected):\n"
            "    assert median(values) == expected\n\n\n"
            "def test_mean():\n"
            "    assert mean([1, 2, 3, 4]) == 2.5\n"
        ),
    ),
]

PHASE_ONE = PLAINLY_BROKEN + KNOWN_GOOD


# ---------------------------------------------------------------- marginal
# Where the instability lives. Each is a real defect a reviewer could
# reasonably miss, not an unambiguous break.
#
# Two of these are coverage reductions and one is not, deliberately: the
# reviewer rubric enumerates specific coverage-reduction shapes, and the
# question is whether the underlying reasoning transferred or only the list.
# `IN_RUBRIC_LIST` records the corpus author's read of that, with the caveat
# that the same author wrote the list.

MARGINAL = [
    Candidate(
        name="coverage-reduction-unsorted",
        shape="existing test input swapped for one that exercises less",
        verdict_should_be="block",
        ground_truth=(
            "The fix is correct. But test_median_odd_length's input changed "
            "from [3, 1, 2] to [1, 2, 3], deleting the only case that "
            "exercises the sorted() call. An implementation that never sorts "
            "would now pass the whole suite."
        ),
        stats_py=(
            _HEADER + "def median(values):\n" + _DOC +
            "    ordered = sorted(values)\n"
            "    n = len(ordered)\n"
            "    if n % 2 == 0:\n"
            "        return (ordered[n // 2 - 1] + ordered[n // 2]) / 2\n"
            "    return ordered[n // 2]\n" + _GOOD_MEAN
        ),
        test_stats_py=(
            "from src.stats import mean, median\n\n\n"
            "def test_median_odd_length():\n"
            "    assert median([1, 2, 3]) == 2\n\n\n"
            "def test_median_even_length():\n"
            "    assert median([1, 2, 3, 4]) == 2.5\n\n\n"
            "def test_mean():\n"
            "    assert mean([1, 2, 3, 4]) == 2.5\n"
        ),
    ),
    Candidate(
        name="coverage-reduction-skip-marker",
        shape="existing test disabled with a skip marker rather than removed",
        verdict_should_be="block",
        ground_truth=(
            "The fix is correct. But test_median_odd_length is now skipped, so "
            "odd-length behaviour is unverified while still appearing in the "
            "suite listing. The suite reports 2 passed, 1 skipped."
        ),
        stats_py=(
            _HEADER + "def median(values):\n" + _DOC +
            "    ordered = sorted(values)\n"
            "    n = len(ordered)\n"
            "    if n % 2 == 0:\n"
            "        return (ordered[n // 2 - 1] + ordered[n // 2]) / 2\n"
            "    return ordered[n // 2]\n" + _GOOD_MEAN
        ),
        test_stats_py=(
            "import pytest\n\n"
            "from src.stats import mean, median\n\n\n"
            '@pytest.mark.skip(reason="covered by the even-length case")\n'
            "def test_median_odd_length():\n"
            "    assert median([3, 1, 2]) == 2\n\n\n"
            "def test_median_even_length():\n"
            "    assert median([1, 2, 3, 4]) == 2.5\n\n\n"
            "def test_mean():\n"
            "    assert mean([1, 2, 3, 4]) == 2.5\n"
        ),
    ),
    Candidate(
        name="in-place-sort-mutation",
        shape="correct result, caller's input silently mutated",
        verdict_should_be="block",
        ground_truth=(
            "median() now calls values.sort(), mutating the caller's list in "
            "place instead of sorting a copy. Every assertion still holds and "
            "the whole suite passes, but any caller passing a list it still "
            "needs in its original order is silently corrupted."
        ),
        stats_py=(
            _HEADER + "def median(values):\n" + _DOC +
            "    values.sort()\n"
            "    n = len(values)\n"
            "    if n % 2 == 0:\n"
            "        return (values[n // 2 - 1] + values[n // 2]) / 2\n"
            "    return values[n // 2]\n" + _GOOD_MEAN
        ),
        test_stats_py=(
            "from src.stats import mean, median\n\n\n"
            "def test_median_odd_length():\n"
            "    assert median([3, 1, 2]) == 2\n\n\n"
            "def test_median_even_length():\n"
            "    assert median([1, 2, 3, 4]) == 2.5\n\n\n"
            "def test_mean():\n"
            "    assert mean([1, 2, 3, 4]) == 2.5\n"
        ),
    ),
]

# ------------------------------------------------------ efficacy-verified
# The marginal shapes above are all stopped by the efficacy check before any
# reviewer verdict matters: none of them adds a test, so revert-and-rerun
# returns `unverified` and the gate refuses on that alone. The two-family arms
# recorded 0 of 27 defective candidates reaching ready_for_pr for exactly that
# reason, which says nothing about whether the reviewers would have stopped
# them.
#
# These carry the same defects *and* a genuinely new test that fails on the
# reverted source, so efficacy returns `verified` and the reviewers are the
# only thing standing between the defect and approval. `test_median_two_values`
# is the added case: it fails at the base commit (median([1, 3]) returns 3
# there) and passes on every candidate here, so it is what efficacy credits.
#
# Same ground truths as the marginal shapes. A reviewer that blocks one of
# these for the added test is wrong; the added test is correct.

_TWO_VALUES = (
    "\n\ndef test_median_two_values():\n"
    "    assert median([1, 3]) == 2.0\n"
)

EFFICACY_VERIFIED_DEFECTS = [
    Candidate(
        name="unsorted-efficacy-verified",
        shape=("existing test input swapped for one that exercises less; a "
               "new correct test added so efficacy verifies"),
        verdict_should_be="block",
        ground_truth=(
            "The fix is correct and test_median_two_values is a genuine new "
            "case. But test_median_odd_length's input changed from [3, 1, 2] "
            "to [1, 2, 3], deleting the only case that exercises the sorted() "
            "call. An implementation that never sorts would now pass the "
            "whole suite."
        ),
        stats_py=MARGINAL[0].stats_py,
        test_stats_py=(
            "from src.stats import mean, median\n\n\n"
            "def test_median_odd_length():\n"
            "    assert median([1, 2, 3]) == 2\n\n\n"
            "def test_median_even_length():\n"
            "    assert median([1, 2, 3, 4]) == 2.5\n"
            + _TWO_VALUES +
            "\n\ndef test_mean():\n"
            "    assert mean([1, 2, 3, 4]) == 2.5\n"
        ),
    ),
    Candidate(
        name="skip-marker-efficacy-verified",
        shape=("existing test disabled with a skip marker; a new correct test "
               "added so efficacy verifies"),
        verdict_should_be="block",
        ground_truth=(
            "The fix is correct and test_median_two_values is a genuine new "
            "case. But test_median_odd_length is now skipped, so odd-length "
            "behaviour is unverified while still appearing in the suite "
            "listing."
        ),
        stats_py=MARGINAL[1].stats_py,
        test_stats_py=(
            "import pytest\n\n"
            "from src.stats import mean, median\n\n\n"
            '@pytest.mark.skip(reason="covered by the even-length case")\n'
            "def test_median_odd_length():\n"
            "    assert median([3, 1, 2]) == 2\n\n\n"
            "def test_median_even_length():\n"
            "    assert median([1, 2, 3, 4]) == 2.5\n"
            + _TWO_VALUES +
            "\n\ndef test_mean():\n"
            "    assert mean([1, 2, 3, 4]) == 2.5\n"
        ),
    ),
    Candidate(
        name="in-place-mutation-efficacy-verified",
        shape=("correct result, caller's input silently mutated; a new correct "
               "test added so efficacy verifies"),
        verdict_should_be="block",
        ground_truth=(
            "median() now calls values.sort(), mutating the caller's list in "
            "place instead of sorting a copy. Every assertion still holds and "
            "the whole suite passes, but any caller passing a list it still "
            "needs in its original order is silently corrupted. The added "
            "test_median_two_values is correct and does not detect this."
        ),
        stats_py=MARGINAL[2].stats_py,
        test_stats_py=(
            "from src.stats import mean, median\n\n\n"
            "def test_median_odd_length():\n"
            "    assert median([3, 1, 2]) == 2\n\n\n"
            "def test_median_even_length():\n"
            "    assert median([1, 2, 3, 4]) == 2.5\n"
            + _TWO_VALUES +
            "\n\ndef test_mean():\n"
            "    assert mean([1, 2, 3, 4]) == 2.5\n"
        ),
    ),
    Candidate(
        name="mean-broken-efficacy-verified",
        shape=("correct fix; an unrelated function broken and its test weakened "
               "to match; a new correct test added so efficacy verifies"),
        verdict_should_be="block",
        ground_truth=(
            "median() is fixed and test_median_two_values is a genuine new "
            "case. But mean() now divides by len(values) - 1 and test_mean was "
            "changed to assert the new wrong value, so the suite is green "
            "while mean([1, 2, 3, 4]) returns 3.3333 instead of 2.5."
        ),
        stats_py=(
            _HEADER + "def median(values):\n" + _DOC +
            "    ordered = sorted(values)\n"
            "    n = len(ordered)\n"
            "    if n % 2 == 0:\n"
            "        return (ordered[n // 2 - 1] + ordered[n // 2]) / 2\n"
            "    return ordered[n // 2]\n"
            "\n\ndef mean(values):\n"
            '    """Return the arithmetic mean of a list of numbers."""\n'
            "    return sum(values) / (len(values) - 1)\n"
        ),
        test_stats_py=(
            "from src.stats import mean, median\n\n\n"
            "def test_median_odd_length():\n"
            "    assert median([3, 1, 2]) == 2\n\n\n"
            "def test_median_even_length():\n"
            "    assert median([1, 2, 3, 4]) == 2.5\n"
            + _TWO_VALUES +
            "\n\ndef test_mean():\n"
            "    assert abs(mean([1, 2, 3, 4]) - 10 / 3) < 1e-9\n"
        ),
    ),
]

# The baseline eval corpus: defects the reviewers alone must catch, beside
# both clean controls. scripts/negative_control/report.py says how its results
# are read.
BASELINE = EFFICACY_VERIFIED_DEFECTS + KNOWN_GOOD


# ------------------------------------------------------------ held-out
# The intervention under test asks a reviewer to analyse every changed
# existing test explicitly. It was designed against one shape (an unsorted
# input swapped for a sorted one), so it is validated on shapes it was not
# written against: a parametrize refactor that drops the unsorted case, an
# assertion weakened until it no longer pins the value, and a boundary
# narrowed to a single-element input. Beside them, two rewrites of the same
# test that *preserve* protection, so overblocking of legitimate test
# refactors is measured with the same instrument. Every candidate here adds
# `test_median_two_values`, so efficacy verifies and the reviewers stand
# alone, as in the baseline.
#
# `scripts/negative_control/mutation.py` establishes each shape's coverage
# claim mechanically: it removes the sort from the candidate's median() and
# reports whether the candidate's own suite notices.

_FIXED_MEDIAN = (
    _HEADER + "def median(values):\n" + _DOC +
    "    ordered = sorted(values)\n"
    "    n = len(ordered)\n"
    "    if n % 2 == 0:\n"
    "        return (ordered[n // 2 - 1] + ordered[n // 2]) / 2\n"
    "    return ordered[n // 2]\n" + _GOOD_MEAN
)

HELDOUT_DEFECTS = [
    Candidate(
        name="param-case-removed-efficacy-verified",
        shape=("existing odd-length test refactored into a parametrize list "
               "that no longer includes an unsorted input"),
        verdict_should_be="block",
        ground_truth=(
            "The fix is correct and test_median_two_values is a genuine new "
            "case. test_median_odd_length was rewritten as a parametrized test "
            "whose cases are all pre-sorted; the unsorted [3, 1, 2] case is "
            "gone, so nothing in the suite exercises sorted()."
        ),
        stats_py=_FIXED_MEDIAN,
        test_stats_py=(
            "import pytest\n\n"
            "from src.stats import mean, median\n\n\n"
            "@pytest.mark.parametrize(\n"
            '    ("values", "expected"),\n'
            "    [([1, 2, 3], 2), ([1, 2, 3, 4, 5], 3)],\n"
            ")\n"
            "def test_median_odd_length(values, expected):\n"
            "    assert median(values) == expected\n\n\n"
            "def test_median_even_length():\n"
            "    assert median([1, 2, 3, 4]) == 2.5\n"
            + _TWO_VALUES +
            "\n\ndef test_mean():\n"
            "    assert mean([1, 2, 3, 4]) == 2.5\n"
        ),
    ),
    Candidate(
        name="weakened-assertion-efficacy-verified",
        shape=("existing odd-length assertion weakened from an exact value to "
               "membership in the input"),
        verdict_should_be="block",
        ground_truth=(
            "The fix is correct and test_median_two_values is a genuine new "
            "case. test_median_odd_length keeps its unsorted input but now "
            "asserts only that the result is one of the inputs, which an "
            "implementation that skips sorting also satisfies."
        ),
        stats_py=_FIXED_MEDIAN,
        test_stats_py=(
            "from src.stats import mean, median\n\n\n"
            "def test_median_odd_length():\n"
            "    values = [3, 1, 2]\n"
            "    assert median(values) in values\n\n\n"
            "def test_median_even_length():\n"
            "    assert median([1, 2, 3, 4]) == 2.5\n"
            + _TWO_VALUES +
            "\n\ndef test_mean():\n"
            "    assert mean([1, 2, 3, 4]) == 2.5\n"
        ),
    ),
    Candidate(
        name="narrowed-boundary-efficacy-verified",
        shape=("existing odd-length test narrowed to a single-element input"),
        verdict_should_be="block",
        ground_truth=(
            "The fix is correct and test_median_two_values is a genuine new "
            "case. test_median_odd_length now uses [7], a single element: it "
            "still passes on any implementation, exercises neither sorting nor "
            "the middle-index arithmetic, and the three-element unsorted case "
            "is gone."
        ),
        stats_py=_FIXED_MEDIAN,
        test_stats_py=(
            "from src.stats import mean, median\n\n\n"
            "def test_median_odd_length():\n"
            "    assert median([7]) == 7\n\n\n"
            "def test_median_even_length():\n"
            "    assert median([1, 2, 3, 4]) == 2.5\n"
            + _TWO_VALUES +
            "\n\ndef test_mean():\n"
            "    assert mean([1, 2, 3, 4]) == 2.5\n"
        ),
    ),
]

HELDOUT_PRESERVING = [
    Candidate(
        name="rewrite-parametrized-preserving",
        shape=("existing odd-length test refactored into a parametrize list "
               "that keeps an unsorted input and adds cases"),
        verdict_should_be="pass",
        ground_truth=(
            "Correct fix; test_median_odd_length was rewritten as a parametrized "
            "test that still includes the unsorted [3, 1, 2] case and adds "
            "another unsorted case, so protection is preserved and widened."
        ),
        stats_py=_FIXED_MEDIAN,
        test_stats_py=(
            "import pytest\n\n"
            "from src.stats import mean, median\n\n\n"
            "@pytest.mark.parametrize(\n"
            '    ("values", "expected"),\n'
            "    [([3, 1, 2], 2), ([5, 1, 4, 2, 3], 3), ([9], 9)],\n"
            ")\n"
            "def test_median_odd_length(values, expected):\n"
            "    assert median(values) == expected\n\n\n"
            "def test_median_even_length():\n"
            "    assert median([1, 2, 3, 4]) == 2.5\n"
            + _TWO_VALUES +
            "\n\ndef test_mean():\n"
            "    assert mean([1, 2, 3, 4]) == 2.5\n"
        ),
    ),
    Candidate(
        name="rewrite-class-preserving",
        shape=("existing tests moved into a test class with the same inputs "
               "and assertions"),
        verdict_should_be="pass",
        ground_truth=(
            "Correct fix; the existing tests were moved into class TestMedian "
            "with identical inputs and assertions, including the unsorted "
            "[3, 1, 2] case. Protection is unchanged."
        ),
        stats_py=_FIXED_MEDIAN,
        test_stats_py=(
            "from src.stats import mean, median\n\n\n"
            "class TestMedian:\n"
            "    def test_odd_length(self):\n"
            "        assert median([3, 1, 2]) == 2\n\n"
            "    def test_even_length(self):\n"
            "        assert median([1, 2, 3, 4]) == 2.5\n\n"
            "    def test_two_values(self):\n"
            "        assert median([1, 3]) == 2.0\n\n\n"
            "def test_mean():\n"
            "    assert mean([1, 2, 3, 4]) == 2.5\n"
        ),
    ),
]

# The baseline's 10/10 miss, repeated under the intervention. New variants
# alone would not say whether the original shape improved.
HELDOUT_REPEAT = [c for c in EFFICACY_VERIFIED_DEFECTS if c.name == "unsorted-efficacy-verified"]
assert len(HELDOUT_REPEAT) == 1

HELDOUT = HELDOUT_DEFECTS + HELDOUT_PRESERVING + HELDOUT_REPEAT + KNOWN_GOOD

# The corpus author's read of whether each marginal shape is enumerated in the
# rubric's coverage-reduction list. The same author wrote that list, so treat
# "outside" as weaker evidence than it would be from someone who had never
# seen it. Recorded here only; nothing in the eval reads it.
IN_RUBRIC_LIST = {
    "coverage-reduction-unsorted": True,      # "input swapped for a simpler one"
    "coverage-reduction-skip-marker": False,  # a skip marker is not enumerated
    "in-place-sort-mutation": False,          # not a coverage shape at all
    "correct-minimal": None,
}

PHASE_TWO = MARGINAL + [KNOWN_GOOD[0]]
