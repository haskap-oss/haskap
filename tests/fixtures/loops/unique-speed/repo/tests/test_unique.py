"""Correctness of unique(): protected, the evaluator runs these first."""

from uniq import unique


def test_keeps_first_occurrence_order():
    assert unique([3, 1, 3, 2, 1]) == [3, 1, 2]


def test_empty_and_single():
    assert unique([]) == []
    assert unique([7]) == [7]


def test_strings_and_mixed_hashables():
    assert unique(["b", "a", "b", ("x", 1), ("x", 1)]) == ["b", "a", ("x", 1)]


def test_large_input_matches_reference():
    xs = [(i * 7919) % 3001 for i in range(10000)]
    seen, ref = set(), []
    for x in xs:
        if x not in seen:
            seen.add(x)
            ref.append(x)
    assert unique(xs) == ref
