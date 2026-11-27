# adapters/osv_scanner_adapter/shim/haskap_osv_reports.py
# Purpose: Runs inside OSV-Scanner's jail (with the system's python3, standard library only)
#   when the task asks for its other reports beside its SARIF findings: OSV-Scanner writes one
#   format a run (--format), so its scan command is run once for the findings and then once
#   for each report asked for (table, html, vertical, json, markdown, gh-annotations,
#   cyclonedx-1-4 to 1-7, spdx-2-3), as a person would run it for each, the pinned program
#   unmodified each time. "{format}" and "{out}" in the command are each run's format and file.
#   With --rewrite COPY=REAL (its Rust call analysis scanned COPY, a copy of REAL it could
#   build in), each file it wrote names REAL where it named COPY, as a scan of REAL itself
#   would.
# Used by: adapters/osv_scanner_adapter/runner.py (the launch it prepares).
#
#   python3 -I haskap_osv_reports.py --ran 0,1 [--rewrite COPY=REAL ...] --each FORMAT=PATH
#       [--each ...] -- COMMAND ...
#
# Exit codes: the first run's own status (the findings'), unless it ran and a report's run did
#   not, then that run's status.

from __future__ import annotations

import os
import subprocess
import sys


# Writes ``path`` again with each (copy, real) of ``rewrite`` as real, when it is there.
def _rewrite(path: str, rewrite: list[tuple[str, str]]) -> None:
    if not rewrite or not os.path.isfile(path):
        return
    with open(path, "rb") as f:
        data = f.read()
    new = data
    for copy, real in rewrite:
        new = new.replace(copy.encode(), real.encode())
    if new != data:
        with open(path, "wb") as f:
            f.write(new)


# Returns: Its exit code (above).
def main(argv: list[str]) -> int:
    if "--" not in argv:
        print("usage: haskap_osv_reports.py --ran CODES --each FORMAT=PATH ... -- COMMAND ...",
              file=sys.stderr)
        return 2
    opts, command = argv[:argv.index("--")], argv[argv.index("--") + 1:]
    ran, each, rewrite = {0}, [], []
    for flag, value in zip(opts[::2], opts[1::2], strict=False):
        if flag == "--ran":
            ran = {int(c) for c in value.split(",") if c.strip()}
        elif flag == "--each" and "=" in value:
            each.append(tuple(value.split("=", 1)))
        elif flag == "--rewrite" and "=" in value:
            rewrite.append(tuple(value.split("=", 1)))
        else:
            print(f"haskap_osv_reports.py: unknown option {flag!r}", file=sys.stderr)
            return 2
    if not each or not command or len(opts) % 2:
        print("haskap_osv_reports.py: no report or no command", file=sys.stderr)
        return 2
    status = None
    for fmt, path in each:
        run = [a.replace("{format}", fmt).replace("{out}", path) for a in command]
        got = subprocess.run(run, check=False).returncode
        _rewrite(path, rewrite)
        if status is None:
            status = got
            if got not in ran:
                return got
        elif got not in ran:
            print(f"haskap_osv_reports.py: its {fmt} report did not finish (status {got})",
                  file=sys.stderr)
            return got
    return status or 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
