# adapters/d2_adapter/shim/haskap_d2_check.py
# Purpose: D2's own `d2 validate` (each source compiled, nothing drawn) over every D2 source of
#   a folder, since it takes one file a run: each source valid or not, with d2's own words for
#   one that is not, written as OUT/validate.json.
# Used by: adapters/d2_adapter/runner.py (the validate entry point; run inside the entry's jail
#   with the system Python: python3 -I haskap_d2_check.py --d2 D2 --sources DIR --out OUT).
#
# Exit codes: 0 every source is valid; 2 some are not; 4 there is no source.

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from haskap_d2_render import _say, d2_words, sources_in  # noqa: E402

RECORD = "validate.json"


# Returns: {"source", "valid", "error"} for D2 source ``rel`` of ``root``.
def check(d2: str, root: Path, rel: str, timeout: int) -> dict:
    src = root / rel
    try:
        done = subprocess.run([d2, "validate", str(src)], cwd=str(src.parent),
                              capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return {"source": rel, "valid": False, "error": f"d2 did not finish within {timeout} s"}
    if done.returncode == 0:
        return {"source": rel, "valid": True, "error": ""}
    return {"source": rel, "valid": False, "error": d2_words(done.stderr + done.stdout, root)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Validate every D2 source of a folder.")
    ap.add_argument("--d2", required=True)
    ap.add_argument("--sources", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--timeout", type=int, default=120)
    args = ap.parse_args(argv)
    found = sources_in(args.sources)
    _say(f"D2 sources to check: {len(found)}")
    if found:
        _say("D2 compiles each one")
    rows = [check(args.d2, args.sources, rel, args.timeout) for rel in found]
    args.out.mkdir(parents=True, exist_ok=True)
    valid = sum(1 for r in rows if r["valid"])
    (args.out / RECORD).write_text(json.dumps({"sources": len(rows), "valid": valid,
                                               "results": rows}, indent=2) + "\n",
                                   encoding="utf-8")
    for r in rows:
        print(f"{r['source']}: {'valid' if r['valid'] else r['error']}")
    if not rows:
        return 4
    return 0 if valid == len(rows) else 2


if __name__ == "__main__":
    sys.exit(main())
