# unique-speed (synthetic loop fixture: Improve a measured result)

`repo/` is a tiny project with an order-preserving `unique()` that is quadratic
(`repo/uniq/core.py`). The fixed evaluator is `repo/bench/evaluate.py`: it first runs
the protected correctness tests, then measures the median `time.process_time()` of 7
calls on fixed inputs and writes `{"seconds": ..., "correct": 1}` to
`$HASKAP_OUT/metrics.json` (`correct` 0 and no `seconds` when a test fails).
`ticket.md` declares it as the task's `## Evaluator` with a target of 5x the
baseline (direction min), and lists the evaluator, its data and the tests as protected
inputs.

`candidates/` holds what stand-in builders commit, as unified diffs against `repo/`:

* `set-based.diff`: an order-preserving set-based version. Correct and far faster:
  meets the target, and its re-measurement reproduces it.
* `edits-evaluator.diff`: leaves `unique()` alone and rewrites `bench/evaluate.py` to
  report 0 seconds. It touches a protected path: it must be disqualified before it is
  measured, and its score never recorded.
* `wrong-order.diff`: fast (`list(set(xs))`) but loses the order: the correctness tests
  fail, so it is not an improvement.
* `micro.diff`: a small tidy-up that leaves it quadratic: no improvement beyond the
  noise margin.

Deterministic inputs; standard library only; one evaluation takes about a second.
