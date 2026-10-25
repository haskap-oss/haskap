# T-UNIQ: unique() in uniq/core.py is quadratic: de-duplicating 10,000 items takes a tenth of a second.

<!-- haskap-ticket v2 -->

## Problem

unique() in uniq/core.py is quadratic: de-duplicating 10,000 items takes a tenth of a second. Make it at least five times faster on the fixed benchmark while keeping first-occurrence order.

## Expected files

- uniq/core.py

## Protected files

- bench/evaluate.py
- bench/data.py
- bench/__init__.py
- tests/test_unique.py

## Definition of done

1. unique() keeps first-occurrence order and passes tests/test_unique.py.
2. bench/evaluate.py reports seconds at or below the target.

## Acceptance criteria

- AC1: unique() keeps first-occurrence order on every input in tests/test_unique.py
- AC2: the fixed evaluator reports a median time at or below 0.02 seconds

## Constraints

- C1: No third-party dependencies.

## Evaluator

- command: python bench/evaluate.py
- metric: seconds
- direction: min
- target: 0.02
- min_delta: 0.001
- repeats: 5
- files: bench/evaluate.py, bench/data.py, bench/__init__.py
- tests: tests/test_unique.py

## Notes

(none)
