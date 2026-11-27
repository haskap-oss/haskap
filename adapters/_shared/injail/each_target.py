# adapters/_shared/injail/each_target.py
# Purpose: Standalone in-jail program (standard library only, run with the system Python and
#   -I) for a scanner that takes one target a run (gitleaks, Trivy, Syft): it runs the scanner's
#   command once for each target given, in order, and
#   * with --sarif OUT, gives each run its own SARIF file ({out} in the command) and writes OUT
#     as one SARIF 2.1.0 log holding every run's runs, in order (a SARIF log may hold several);
#   * without it, leaves each run's own files as its command names them ({tag}: "" for the
#     first target, "-<name>" for each other, so the working copy's files keep their names).
#   {target} in the command is the target's path, {name} its name. Its status is the first
#   nonzero status of its runs (0 when all are 0); a run that wrote no SARIF file ends it with
#   that run's status, or 3.
# Used by: adapters/gitleaks_adapter/runner.py, adapters/trivy_adapter/runner.py,
#   adapters/syft_adapter/runner.py.
#
#   python3 -I each_target.py [--sarif OUT] --target NAME=PATH [--target ...] -- COMMAND ...

from __future__ import annotations

import json
import os
import subprocess
import sys


def main(argv: list[str]) -> int:
    if "--" not in argv:
        print("usage: each_target.py [--sarif OUT] --target NAME=PATH ... -- COMMAND ...",
              file=sys.stderr)
        return 2
    opts, command = argv[:argv.index("--")], argv[argv.index("--") + 1:]
    sarif, targets = "", []
    i = 0
    while i < len(opts):
        if opts[i] == "--sarif" and i + 1 < len(opts):
            sarif = opts[i + 1]
        elif opts[i] == "--target" and i + 1 < len(opts) and "=" in opts[i + 1]:
            targets.append(tuple(opts[i + 1].split("=", 1)))
        else:
            print(f"each_target.py: unknown option {opts[i]!r}", file=sys.stderr)
            return 2
        i += 2
    if not targets or not command:
        print("each_target.py: no target or no command", file=sys.stderr)
        return 2
    status, logs = 0, []
    for n, (name, path) in enumerate(targets):
        out = f"{sarif}.{n}" if sarif else ""
        tag = "" if n == 0 else f"-{name}"
        run = [a.replace("{target}", path).replace("{out}", out).replace("{tag}", tag)
               .replace("{name}", name) for a in command]
        got = subprocess.run(run, check=False).returncode
        status = status or got
        if sarif:
            try:
                with open(out, encoding="utf-8") as f:
                    logs.append(json.load(f))
            except (OSError, ValueError):
                print(f"each_target.py: its scan of {name} wrote no SARIF log",
                      file=sys.stderr)
                return got or 3
            os.unlink(out)
    if sarif:
        merged = dict(logs[0])
        merged["runs"] = [r for log in logs for r in (log.get("runs") or [])]
        with open(sarif, "w", encoding="utf-8") as f:
            json.dump(merged, f)
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
