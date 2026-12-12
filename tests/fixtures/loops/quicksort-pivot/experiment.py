"""Count the comparisons quicksort makes with a given pivot rule.

Usage: python experiment.py --pivot first|median3 --dist nearly_sorted|random
       [--n 2000] [--seeds 0-19] [--out DIR]

Writes DIR/metrics.json ({"comparisons_mean": ..., "comparisons_median": ...,
"runs": ...}) and DIR/raw.json (one row per seed). DIR is --out, else
$HASKAP_OUT, else the current directory. Standard library only; deterministic.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import statistics
from pathlib import Path


def make_input(dist: str, n: int, seed: int) -> list[int]:
    rng = random.Random(seed)
    if dist == "random":
        return [rng.randrange(10 * n) for _ in range(n)]
    if dist == "nearly_sorted":
        xs = list(range(n))
        for _ in range(n // 100):          # 1% of positions swapped with a neighbour
            i = rng.randrange(n - 1)
            xs[i], xs[i + 1] = xs[i + 1], xs[i]
        return xs
    raise SystemExit(f"unknown distribution {dist!r}")


def quicksort_comparisons(xs: list[int], pivot: str) -> int:
    """Sort a copy with Lomuto partitioning and an explicit stack (no recursion
    limit); return the number of element comparisons."""
    a = list(xs)
    count = 0
    stack = [(0, len(a) - 1)]
    while stack:
        lo, hi = stack.pop()
        if lo >= hi:
            continue
        if pivot == "median3":
            mid = (lo + hi) // 2
            trio = sorted([(a[lo], lo), (a[mid], mid), (a[hi], hi)])
            count += 3
            p = trio[1][1]
            a[p], a[hi] = a[hi], a[p]
        elif pivot == "first":
            a[lo], a[hi] = a[hi], a[lo]
        else:
            raise SystemExit(f"unknown pivot rule {pivot!r}")
        pv = a[hi]
        i = lo
        for j in range(lo, hi):
            count += 1
            if a[j] < pv:
                a[i], a[j] = a[j], a[i]
                i += 1
        a[i], a[hi] = a[hi], a[i]
        stack.append((lo, i - 1))
        stack.append((i + 1, hi))
    assert a == sorted(xs)
    return count


def seeds_of(spec: str) -> list[int]:
    if "-" in spec:
        lo, hi = spec.split("-", 1)
        return list(range(int(lo), int(hi) + 1))
    return [int(x) for x in spec.split(",") if x.strip()]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pivot", required=True)
    ap.add_argument("--dist", required=True)
    ap.add_argument("--n", type=int, default=2000)
    ap.add_argument("--seeds", default="0-19")
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    out = Path(args.out or os.environ.get("HASKAP_OUT") or ".")
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for seed in seeds_of(args.seeds):
        rows.append({"seed": seed, "pivot": args.pivot, "dist": args.dist, "n": args.n,
                     "comparisons": quicksort_comparisons(make_input(args.dist, args.n, seed),
                                                          args.pivot)})
    counts = [r["comparisons"] for r in rows]
    (out / "raw.json").write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")
    (out / "metrics.json").write_text(json.dumps({
        "comparisons_mean": statistics.fmean(counts),
        "comparisons_median": statistics.median(counts),
        "runs": len(counts)}, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
