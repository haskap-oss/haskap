"""The fixed evaluator (protected): correctness first, then the median CPU time
of 7 timed rounds over the fixed inputs. Writes $HASKAP_OUT/metrics.json."""

from __future__ import annotations

import importlib.util
import json
import os
import statistics
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def correctness_failures() -> list[str]:
    """Run every ``test_*`` function of tests/test_*.py (standard library only:
    the evaluator needs nothing installed)."""
    failed = []
    for f in sorted((ROOT / "tests").glob("test_*.py")):
        spec = importlib.util.spec_from_file_location(f"_eval_{f.stem}", f)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for name in sorted(n for n in dir(mod) if n.startswith("test_")):
            try:
                getattr(mod, name)()
            except Exception:  # noqa: BLE001 - a failing test is a result
                failed.append(f"{f.name}::{name}\n{traceback.format_exc(limit=2)}")
    return failed


def main() -> int:
    out = Path(os.environ.get("HASKAP_OUT") or ".")
    out.mkdir(parents=True, exist_ok=True)
    failed = correctness_failures()
    if failed:
        (out / "metrics.json").write_text(json.dumps({"correct": 0}) + "\n", encoding="utf-8")
        sys.stdout.write("\n".join(failed)[-2000:])
        return 1
    from bench.data import inputs
    from uniq import unique

    data = inputs()
    rounds = []
    for _ in range(7):
        t0 = time.process_time()
        for xs in data:
            unique(xs)
        rounds.append(time.process_time() - t0)
    (out / "metrics.json").write_text(json.dumps({"seconds": statistics.median(rounds),
                                                  "correct": 1}, sort_keys=True) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
