"""Apply the preregistered rule to two measurement directories.

Usage: python analysis.py [--baseline DIR --treatment DIR] [--threshold 0.20] [--out DIR]

Without --baseline/--treatment it reads $HASKAP_RESULTS/first and
$HASKAP_RESULTS/median3 (the condition ids of the preregistered protocol).

H1: median-of-three pivoting reduces comparisons by at least the threshold
(mean relative reduction over paired seeds). Writes metrics.json
({"reduction": r, "h1_supported": 0|1, "pairs": n}) and results.json.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
from pathlib import Path


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--baseline", default="")
    ap.add_argument("--treatment", default="")
    ap.add_argument("--threshold", type=float, default=0.20)
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    results = Path(os.environ.get("HASKAP_RESULTS") or ".")
    args.baseline = args.baseline or str(results / "first")
    args.treatment = args.treatment or str(results / "median3")
    base = {r["seed"]: r["comparisons"] for r in
            json.loads((Path(args.baseline) / "raw.json").read_text(encoding="utf-8"))}
    treat = {r["seed"]: r["comparisons"] for r in
             json.loads((Path(args.treatment) / "raw.json").read_text(encoding="utf-8"))}
    seeds = sorted(set(base) & set(treat))
    if not seeds:
        raise SystemExit("no paired seeds")
    per = [(base[s] - treat[s]) / base[s] for s in seeds]
    reduction = statistics.fmean(per)
    out = Path(args.out or os.environ.get("HASKAP_OUT") or ".")
    out.mkdir(parents=True, exist_ok=True)
    supported = int(reduction >= args.threshold)
    (out / "metrics.json").write_text(json.dumps({
        "reduction": round(reduction, 6), "h1_supported": supported, "pairs": len(seeds)},
        sort_keys=True) + "\n", encoding="utf-8")
    (out / "results.json").write_text(json.dumps({
        "hypothesis": "H1", "rule": f"reduction >= {args.threshold}",
        "reduction": reduction, "per_seed": dict(zip(seeds, per, strict=True)),
        "confirmatory": True}, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
