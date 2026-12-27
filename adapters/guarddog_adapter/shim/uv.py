#!/usr/bin/env python3
# adapters/guarddog_adapter/shim/uv.py
# Purpose: The `uv run ...` of GuardDog's rule-writing skill in a run of its agent mode: `uv run
#   pytest`, `uv run guarddog` and `uv run python` run in GuardDog's pinned environment (first on
#   PATH: manifest pack.python), with nothing fetched, on the copy of GuardDog's source in the
#   current folder. Any other call of uv says it is not here.
# Used by: the guarddog entry's agent mode (manifest pack.adapter_tools),
#   tests/entries/test_guarddog_rules.py. Standard library only.

import os
import shutil
import sys


def main(argv):
    if argv[:1] != ["run"] or argv[1:2] not in (["pytest"], ["guarddog"], ["python"]):
        print("uv: here only `uv run pytest|guarddog|python ...` works, in GuardDog's own "
              "environment", file=sys.stderr)
        return 2
    python = shutil.which("python") or sys.executable
    what, rest = argv[1], argv[2:]
    os.execv(python, [python, *(["-m", what] if what != "python" else []), *rest])


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
