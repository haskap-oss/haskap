# scripts/install_sizes.py
# Purpose: Writes config/install_sizes.json, the three install sizes (Light, Medium, Full) with
#   their parts, their catalog entries and their disk space, as harness.setup_sizes computes them
#   from harness.entries.sizes and harness.entries.stars. ./setup.sh check and the desktop app's
#   first start read it before Haskap's Python environment exists.
# Used by: a person or a release step, after config/entry-sizes.json or config/entry-stars.json
#   changes (scripts/entry_sizes.py, scripts/entry_stars.py) or the catalog does:
#   `python scripts/install_sizes.py` (--check: exit 1, writing nothing, when the file is out of
#   date). tests/installation/test_setup_sizes.py keeps the file matched.

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness import setup_sizes


# Returns: The file's text for ``data`` (sorted keys are not used: parts and sizes keep their
#   order, which is the order setup installs them in).
def text(data: dict) -> str:
    return json.dumps(data, indent=1) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Write config/install_sizes.json")
    ap.add_argument("--out", type=Path, default=setup_sizes.DATA)
    ap.add_argument("--check", action="store_true",
                    help="exit 1 when the file differs from what Haskap computes now")
    args = ap.parse_args(argv)
    want = text(setup_sizes.build())
    if args.check:
        have = args.out.read_text(encoding="utf-8") if args.out.exists() else ""
        if have != want:
            print(f"{args.out} is out of date: run python scripts/install_sizes.py")
            return 1
        print(f"{args.out} is up to date.")
        return 0
    args.out.write_text(want, encoding="utf-8")
    for size, row in json.loads(want)["sizes"].items():
        print(f"{size}: {len(row['entries'])} entries, {row['bytes'] / 1e9:.1f} GB "
              f"(needs {row['needs_bytes'] / 1e9:.1f} GB free)")
    print(f"Wrote {args.out}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
