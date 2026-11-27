# adapters/trivy_adapter/shim/haskap_trivy_reports.py
# Purpose: Runs inside Trivy's jail (with the system's python3, standard library only) when the
#   task asks for reports beside its findings: runs Trivy's scan once with its JSON report
#   (--format json, the COMMAND given), then Trivy's own `trivy convert` on that report, once
#   for the SARIF findings and once for each report asked for (a format of its: cyclonedx,
#   spdx, spdx-json, github, cosign-vuln, table; or a template: its bundled html.tpl,
#   junit.tpl, gitlab.tpl, gitlab-codequality.tpl, asff.tpl, or the person's own), as Trivy's
#   documentation says to turn one scan into several reports. Every program is the pinned,
#   unmodified Trivy. A report Trivy wrote empty (a table of nothing) is removed, and said.
# Used by: adapters/trivy_adapter/runner.py (the launch it prepares, alone or through
#   adapters/_shared/injail/each_target.py, one target a run).
#
#   python3 -I haskap_trivy_reports.py --trivy PROGRAM --report JSON --sarif OUT
#       [--convert-option OPT ...] [--each FORMAT|TEMPLATE|SCANNERS|PATH ...] -- COMMAND ...
#
# Exit codes: the scan's own status when it failed; else the first nonzero status of its
#   conversions (0 when every one ran); 3 when the scan wrote no JSON report.

from __future__ import annotations

import os
import subprocess
import sys


# Returns: (options, the scan's command), or raises ValueError for arguments it cannot read.
def parse(argv: list[str]) -> tuple[dict, list[str]]:
    if "--" not in argv:
        raise ValueError("no -- before the scan's command")
    opts, command = argv[:argv.index("--")], argv[argv.index("--") + 1:]
    got: dict = {"trivy": "", "report": "", "sarif": "", "convert": [], "each": []}
    i = 0
    while i < len(opts):
        name = opts[i].removeprefix("--")
        if i + 1 >= len(opts) or name not in ("trivy", "report", "sarif", "convert-option",
                                              "each"):
            raise ValueError(f"unknown option {opts[i]!r}")
        value = opts[i + 1]
        if name == "convert-option":
            got["convert"].append(value)
        elif name == "each":
            parts = value.split("|")
            if len(parts) != 4 or not parts[0] or not parts[3]:
                raise ValueError(f"--each takes FORMAT|TEMPLATE|SCANNERS|PATH, not {value!r}")
            got["each"].append(parts)
        else:
            got[name] = value
        i += 2
    if not (got["trivy"] and got["report"] and got["sarif"] and command):
        raise ValueError("--trivy, --report, --sarif and the scan's command are needed")
    return got, command


# Returns: The status of `trivy convert` writing ``report`` as ``fmt`` (with ``template`` and
#   ``scanners`` when given) to ``path``.
def convert(opts: dict, fmt: str, template: str, scanners: str, path: str) -> int:
    run = [opts["trivy"], "convert", *opts["convert"], "--format", fmt,
           *(("--template", "@" + template) if template else ()),
           *(("--scanners", scanners) if scanners else ()), "--output", path, opts["report"]]
    return subprocess.run(run, check=False).returncode


# Returns: Its exit code (above).
def main(argv: list[str]) -> int:
    try:
        opts, command = parse(argv)
    except ValueError as exc:
        print(f"haskap_trivy_reports.py: {exc}", file=sys.stderr)
        return 2
    got = subprocess.run(command, check=False).returncode
    if got != 0:
        return got
    if not os.path.isfile(opts["report"]):
        print("haskap_trivy_reports.py: Trivy's scan wrote no JSON report", file=sys.stderr)
        return 3
    status = convert(opts, "sarif", "", "", opts["sarif"])
    for fmt, template, scanners, path in opts["each"]:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        done = convert(opts, fmt, template, scanners, path)
        status = status or done
        if done == 0 and os.path.isfile(path) and os.path.getsize(path) == 0:
            os.unlink(path)
            print(f"haskap_trivy_reports.py: Trivy's {os.path.basename(path)} was empty "
                  "(nothing to report), so it is left out", file=sys.stderr)
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
