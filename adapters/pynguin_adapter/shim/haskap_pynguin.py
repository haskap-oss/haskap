# adapters/pynguin_adapter/shim/haskap_pynguin.py
# Purpose: Runs Pynguin's own command line once for each module its adapter chose, inside the
#   entry's jail, on the copy of the project in the scratch (so the code it runs to test is the
#   copy's): its default search (DYNAMOSA) for at most the given seconds, a fixed seed, its
#   statistics as CSV. Then puts the test files it wrote into the working copy, under
#   tests/pynguin/ (a code change, checked like any other), and writes pynguin.json: each
#   module's coverage as Pynguin measured it, and the modules it could not test.
#   With HASKAP_PYNGUIN_MODEL (the run's model; its client already at Haskap's proxy by
#   OPENAI_BASE_URL and the grant token), Pynguin's own model-assisted search is used
#   (LLDYNAMOSA, its default search with the model) with its options on: the model asked
#   for the targets still uncovered before the search, and when the search stalls (its
#   recommended integration), at most MODEL_CALLS times a module.
# Used by: adapters/pynguin_adapter/runner.py (argv: python -m haskap_pynguin).
#
#   python -m haskap_pynguin PROJECT WORKSPACE OUT_DIR SECONDS MODULE...

from __future__ import annotations

import csv
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

FOLDER = Path("tests") / "pynguin"
# How its steps' lines (haskap_pynguin_steps.py) begin in Pynguin's output.
MARK = "Haskap step: "
# The most stall-triggered model requests for one module's search.
MODEL_CALLS = 3


# Returns: Pynguin's own options for its model-assisted search on ``model`` ("" for none).
def model_options(model: str) -> list[str]:
    if not model:
        return []
    return ["--algorithm", "LLDYNAMOSA", "--model_name", model,
            "--call-llm-for-uncovered-targets", "True",
            "--call_llm_on_stall_detection", "True", "--stall_detection_window_seconds", "10",
            "--max-llm-interventions", str(MODEL_CALLS),
            "--min-remaining-budget-for-llm", "5"]


# Runs Pynguin with ``args`` in ``cwd``, its steps' lines (MARK) said on this program's output as
#   they come.
# Returns: (its exit status, the rest of what it printed).
def run(args: list[str], cwd: Path) -> tuple[int, str]:
    said = []
    with subprocess.Popen([sys.executable, "-m", "haskap_pynguin_steps", *args], cwd=cwd,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          errors="replace") as proc:
        for line in proc.stdout:
            if line.startswith(MARK):
                print(line[len(MARK):].rstrip(), flush=True)
            else:
                said.append(line)
    return proc.returncode, "".join(said)


def main(argv: list[str]) -> int:
    project, workspace, out = Path(argv[0]), Path(argv[1]), Path(argv[2])
    seconds, modules = argv[3], argv[4:]
    generated = out.parent / "pynguin-tests"
    # Its own reports (its statistics, and its coverage reports when asked for), kept.
    report = out / "pynguin-report"
    rows, failed = [], {}
    model = os.environ.get("HASKAP_PYNGUIN_MODEL", "")
    # The task's own options ("pynguin:" lines, checked by its adapter).
    options = json.loads(os.environ.get("HASKAP_PYNGUIN_OPTIONS") or "[]")
    for module in modules:
        code, said = run(
            ["--project-path", str(project),
             "--module-name", module, "--output-path", str(generated),
             "--maximum-search-time", seconds, "--seed", "20261115",
             "--report-dir", str(report), "--no-rich", *model_options(model), *options], project)
        test = generated / f"test_{module.replace('.', '_')}.py"
        if code != 0 or not test.is_file():
            failed[module] = said.strip().splitlines()[-1:] or [f"status {code}"]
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
        {"modules": rows, "not_generated": failed, "seconds_per_module": int(seconds),
         "model": model or None},
        indent=1), encoding="utf-8")
    return 0 if rows else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
