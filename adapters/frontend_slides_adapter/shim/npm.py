#!/usr/bin/env python3
# adapters/frontend_slides_adapter/shim/npm.py
# Purpose: `npm` for Frontend Slides' own scripts/export-pdf.sh in a run: `npm install playwright`
#   puts the pinned Playwright of this entry's installation in the folder it is run in, and
#   nothing is fetched. Any other package is refused in plain words.
# Used by: the frontend-slides entry's runs (manifest pack.adapter_tools).

import re
import shutil
import sys
from pathlib import Path

PINNED = Path(sys.prefix).parent / "playwright" / "node_modules"


def main(args):
    words = [re.sub(r"(?<=.)@.*$", "", a) for a in args if not a.startswith("-")]
    if words[:1] not in (["install"], ["i"], ["add"]) or set(words[1:]) != {"playwright"}:
        print("Here `npm` installs playwright only (the pinned one); a deck is one HTML file with "
              "no dependencies.", file=sys.stderr)
        return 1
    where = Path("node_modules")
    where.mkdir(exist_ok=True)
    for name in ("playwright", "playwright-core"):
        to = where / name
        if to.exists():
            continue
        try:
            to.symlink_to(PINNED / name, target_is_directory=True)
        except OSError:    # (Windows without the right to make links)
            shutil.copytree(PINNED / name, to)
    print("playwright is here (the pinned one)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
