# adapters/pynguin_adapter/shim/haskap_pynguin.py
# Purpose: Runs Pynguin's own command line once for each module its adapter chose, inside the
#   entry's jail, on the copy of the project in the scratch (so the code it runs to test is the
#   copy's): its default search (DYNAMOSA) for at most the given seconds, a fixed seed, its
#   statistics as CSV. Then puts the test files it wrote into the working copy, under
#   tests/pynguin/ (a code change, checked like any other), and writes pynguin.json: each
#   module's coverage as Pynguin measured it, and the modules it could not test.
# Used by: adapters/pynguin_adapter/runner.py (argv: python -m haskap_pynguin).
#
#   python -m haskap_pynguin PROJECT WORKSPACE OUT_DIR SECONDS MODULE...

from __future__ import annotations

import csv
import json
import shutil
import subprocess
import sys
from pathlib import Path

FOLDER = Path("tests") / "pynguin"


def main(argv: list[str]) -> int:
    project, workspace, out = Path(argv[0]), Path(argv[1]), Path(argv[2])
    seconds, modules = argv[3], argv[4:]
    generated = out.parent / "pynguin-tests"
    report = out.parent / "pynguin-report"
    rows, failed = [], {}
    for module in modules:
        proc = subprocess.run(
            [sys.executable, "-m", "pynguin", "--project-path", str(project),
             "--module-name", module, "--output-path", str(generated),
             "--maximum-search-time", seconds, "--seed", "20261115",
             "--report-dir", str(report), "--no-rich"],
            capture_output=True, text=True, cwd=project, check=False)
        test = generated / f"test_{module.replace('.', '_')}.py"
        if proc.returncode != 0 or not test.is_file():
            failed[module] = (proc.stdout + proc.stderr).strip().splitlines()[-1:] or [
                f"status {proc.returncode}"]
            continue
        dest = workspace / FOLDER / test.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(test, dest)
        rows.append({"module": module, "tests": (FOLDER / test.name).as_posix()})
    coverage = {}
    stats = report / "statistics.csv"
    if stats.is_file():
        for r in csv.DictReader(stats.read_text(encoding="utf-8").splitlines()):
            if r.get("TargetModule"):
                coverage[r["TargetModule"]] = r.get("Coverage")
    for r in rows:
        r["coverage"] = float(coverage[r["module"]]) if coverage.get(r["module"]) else None
    (out / "pynguin.json").write_text(json.dumps(
        {"modules": rows, "not_generated": failed, "seconds_per_module": int(seconds)},
        indent=1), encoding="utf-8")
    return 0 if rows else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
