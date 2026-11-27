# adapters/_shared/injail/each_format.py
# Purpose: Standalone in-jail program (standard library only, run with the system Python and
#   -I) for a scanner that writes one report format a run (gitleaks's --report-format, ruff's
#   --output-format, Bandit's --format), when the task asks for its other reports beside its
#   SARIF findings: its command is run once for each report, in order, the first the
#   findings, as a person would run it for each, the pinned program unmodified each time. In
#   the command, an argument "{format}" is that run's format followed by its own arguments
#   (--with: gitleaks's --report-template, Bandit's --msg-template or -b), and "{report}" in
#   an argument is its file; a run given --stdout (Bandit's screen, which prints and writes no
#   file) has its standard output written to its file. Its placeholders are its own, so it
#   runs inside each_target.py, whose "{out}", "{target}" and "{tag}" are replaced first.
# Used by: adapters/gitleaks_adapter/runner.py (each_format), and through it
#   adapters/ruff_adapter/runner.py and adapters/bandit_adapter/runner.py (the launch each
#   prepares).
#
#   python3 -I each_format.py --ran 0,1 --each FORMAT=PATH [--with ARG ...] [--stdout 1]
#       [--each FORMAT=PATH ...] -- COMMAND ...
#
# Exit codes: the first run's own status (the findings'), unless it ran and a report's run did
#   not, then that run's status; 2 for a bad call.

from __future__ import annotations

import subprocess
import sys


# Returns: Its exit code (above).
def main(argv: list[str]) -> int:
    if "--" not in argv:
        print("usage: each_format.py --ran CODES --each FORMAT=PATH [--with ARG] ... "
              "-- COMMAND ...", file=sys.stderr)
        return 2
    opts, command = argv[:argv.index("--")], argv[argv.index("--") + 1:]
    ran: set[int] = {0}
    each: list[tuple[str, str, list[str], list[bool]]] = []
    for flag, value in zip(opts[::2], opts[1::2], strict=False):
        if flag == "--ran":
            ran = {int(c) for c in value.split(",") if c.strip()}
        elif flag == "--each" and "=" in value:
            fmt, path = value.split("=", 1)
            each.append((fmt, path, [], [False]))
        elif flag == "--with" and each:
            each[-1][2].append(value)
        elif flag == "--stdout" and each:
            each[-1][3][0] = True
        else:
            print(f"each_format.py: unknown option {flag!r}", file=sys.stderr)
            return 2
    if not each or not command or len(opts) % 2 or "{format}" not in command:
        print("each_format.py: no report, no command or no {format} in it",
              file=sys.stderr)
        return 2
    status = None
    for fmt, path, extra, stdout in each:
        run: list[str] = []
        for a in command:
            run += [fmt, *extra] if a == "{format}" else [a.replace("{report}", path)]
        if stdout[0]:
            done = subprocess.run(run, check=False, stdout=subprocess.PIPE)
            got = done.returncode
            with open(path, "wb") as f:
                f.write(done.stdout)
        else:
            got = subprocess.run(run, check=False).returncode
        if status is None:
            status = got
            if got not in ran:
                return got
        elif got not in ran:
            print(f"each_format.py: its {fmt} report did not finish (status {got})",
                  file=sys.stderr)
            return got
    return status or 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
