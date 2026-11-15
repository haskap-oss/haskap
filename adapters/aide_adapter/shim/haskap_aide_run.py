# adapters/aide_adapter/shim/haskap_aide_run.py
# Purpose: Runs AIDE inside its jail exactly as its `aide` command does (its console script,
#   aide.run:run, unmodified, from the pinned source on PYTHONPATH, given its documented
#   OmegaConf options as its command line), then puts the best solution AIDE kept
#   (<log_dir>/<experiment>/best_solution.py, AIDE's own file) into the run's workspace as
#   best_solution.py, the entry's code change. Nothing else is changed or added.
# Used by: adapters/aide_adapter/runner.py (its argv: python -m haskap_aide_run).
#
#   python -m haskap_aide_run --workspace DIR -- data_dir=... desc_file=... log_dir=... ...

from __future__ import annotations

import shutil
import sys
from pathlib import Path


# Returns: (the workspace folder, AIDE's own options) from ``argv``.
# Errors: SystemExit(2) when they are not given as above.
def _args(argv: list[str]) -> tuple[Path, list[str]]:
    if len(argv) < 3 or argv[0] != "--workspace" or "--" not in argv:
        print("usage: haskap_aide_run --workspace DIR -- AIDE_OPTION=VALUE ...",
              file=sys.stderr)
        raise SystemExit(2)
    split = argv.index("--")
    return Path(argv[1]), argv[split + 1:]


# Returns: The log_dir option's value among AIDE's ``options`` (its top log folder).
def _log_dir(options: list[str]) -> Path:
    for opt in options:
        if opt.startswith("log_dir="):
            return Path(opt.split("=", 1)[1])
    raise SystemExit("haskap_aide_run: log_dir must be given")


# Runs AIDE's command, then copies its best solution into the workspace.
# Returns: 0 when AIDE finished and kept a best solution; 4 when it finished without one.
def main(argv: list[str]) -> int:
    workspace, options = _args(argv)
    # OmegaConf.from_cli reads sys.argv[1:], as when started as `aide ...`.
    sys.argv = ["aide", *options]
    from aide.run import run

    run()
    found = sorted(_log_dir(options).glob("*/best_solution.py"))
    if not found:
        print("haskap_aide_run: AIDE kept no best solution", file=sys.stderr)
        return 4
    shutil.copyfile(found[-1], workspace / "best_solution.py")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
