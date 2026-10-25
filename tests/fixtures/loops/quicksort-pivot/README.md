# quicksort-pivot (synthetic loop fixture: Computational scientific research)

A bounded, CPU-only, standard-library experiment for the `computational-research`
template. Everything here is synthetic and deterministic.

Question: does median-of-three pivoting reduce the number of comparisons
quicksort makes, against first-element pivoting?

* `experiment.py` runs one condition (`--pivot first|median3`) on one input
  distribution (`--dist nearly_sorted|random`) for a list of seeds and writes
  `metrics.json` (flat numbers) and `raw.json` (per-seed counts) to `$HASKAP_OUT`
  (or `--out`). Same seed, same numbers, on any machine.
* `analysis.py` reads the measurement directories of both conditions and applies the
  preregistered rule: H1 holds when the mean relative reduction in comparisons is at
  least 20% (`falsified_if: reduction < 0.20`).
* `preregistration-nearly-sorted.json` and `preregistration-random.json` are the two
  designs a stand-in investigator returns (`PreregistrationOut`). On nearly sorted
  lists H1 is supported (first-element pivoting is quadratic there); on uniformly
  random lists the reduction is small and H1 is not supported: a valid negative
  result.
* `expected.json` holds the outcome each variant must reach and the bounds the
  measured reduction falls in, for the tests.

Each full variant (baseline, both conditions, analysis, replication with seeds
+1000) runs in well under 60 seconds on one CPU.
