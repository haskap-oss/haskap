#!/usr/bin/env python3
# adapters/frontend_slides_adapter/shim/npx.py
# Purpose: `npx` for Frontend Slides' own scripts and skill in a run: `npx playwright install
#   chromium` finds the pinned browser there already, any other `npx playwright ...` is the pinned
#   Playwright's own command, and `npx vercel ...` is vercel.py beside this file.
# Used by: the frontend-slides entry's runs (manifest pack.adapter_tools).

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
INSTALL = Path(sys.prefix).parent


def main(args):
    while args and args[0].startswith("-"):    # (npx's own --yes)
        args = args[1:]
    if args[:1] == ["vercel"]:
        return subprocess.run([sys.executable, str(HERE / "vercel.py"), *args[1:]],
                              check=False).returncode
    if args[:1] == ["playwright"]:
        if args[1:2] == ["install"]:
            print("The pinned headless Chromium is here already.")
            return 0
        return subprocess.run(["node", str(INSTALL / "playwright/node_modules/playwright/cli.js"),
                               *args[1:]], check=False).returncode
    print("Here `npx` runs playwright and vercel only.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
