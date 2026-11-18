#!/usr/bin/env python3
# scripts/upstream_restore.py
# Purpose: Restores pinned upstream sources from their pin records: the catalog entries'
#   (catalog_upstream/<id>/), with --system those of the projects Haskap itself runs on
#   (system_upstream/<id>/), or with --non-free the catalog entries' under licences that are
#   not free (nonfree_upstream/<id>/).
#   The repository keeps only each entry's record (.haskap-upstream.json); this fetches the
#   recorded commit (and only its recorded paths, for a partial import) and puts it in place
#   only when its tree hash equals the record's. A source already unchanged is left alone.
# Used by: maintainers and CI after a checkout; `harness entries install` restores an
#   entry's source by the same code (harness.entries.upstream.restore).
#
#   .venv/bin/python scripts/upstream_restore.py [--system | --non-free] [ID ...]   # every one when none is named

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from harness.entries import upstream


def main(argv: list[str]) -> int:
    folder = upstream.CATALOG
    if argv[:1] == ["--system"]:
        folder, argv = upstream.SYSTEM, argv[1:]
    elif argv[:1] == ["--non-free"]:
        folder, argv = upstream.NONFREE, argv[1:]
    sources = ROOT / folder
    if not sources.is_dir():
        return 0
    ids = argv or sorted(p.name for p in sources.iterdir() if (p / upstream.RECORD).is_file())
    failed = 0
    for i in ids:
        try:
            print(upstream.restore(sources / i))
        except (ValueError, OSError, subprocess.CalledProcessError) as exc:
            failed += 1
            print(f"{i}: not restored: {exc}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
