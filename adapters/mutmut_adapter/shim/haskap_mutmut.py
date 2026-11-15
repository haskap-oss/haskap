# adapters/mutmut_adapter/shim/haskap_mutmut.py
# Purpose: Runs mutmut's own commands, in one process inside the entry's jail, in the copy of
#   the project its adapter made: `mutmut run` (with at most two test workers; its progress
#   goes to the run's log), then
#   `mutmut export-cicd-stats`, `mutmut results --all true` and `mutmut show` for each mutant
#   the tests did not catch; and writes what they said: mutation.json (its counts, the score
#   its own badge command computes, each mutant's status) and mutation-report.md (the score
#   and each surviving mutant's diff).
# Used by: adapters/mutmut_adapter/runner.py (argv: python -m haskap_mutmut).
#
#   python -m haskap_mutmut PROJECT OUT_DIR

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
from pathlib import Path

# The most surviving mutants whose diffs the report shows.
MAX_SHOWN = 50


def _cli(*args: str) -> tuple[int, str]:
    from mutmut.__main__ import cli

    buf = io.StringIO()
    code = 0
    with contextlib.redirect_stdout(buf):
        try:
            cli.main(list(args), prog_name="mutmut", standalone_mode=False)
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
    return code, buf.getvalue()


def main(argv: list[str]) -> int:
    project, out = Path(argv[0]), Path(argv[1])
    os.chdir(project)
    # Its progress is printed as it runs (to the run's log), not captured here.
    code, _ran = _cli("run", "--max-children", "2")
    if code != 0:
        return code
    _cli("export-cicd-stats")
    stats = json.loads((project / "mutants" / "mutmut-cicd-stats.json").read_text())
    _code, listed = _cli("results", "--all", "true")
    mutants = {}
    for line in listed.splitlines():
        name, sep, status = line.strip().rpartition(": ")
        if sep and name:
            mutants[name] = status
    tested = int(stats.get("total", 0)) - int(stats.get("skipped", 0))
    score = None if tested <= 0 else round(
        (int(stats.get("killed", 0)) + int(stats.get("timeout", 0))) / tested * 100, 1)
    (out / "mutation.json").write_text(json.dumps(
        {"score_percent": score, "stats": stats, "mutants": mutants}, indent=1),
        encoding="utf-8")
    survived = [n for n, s in sorted(mutants.items()) if s in ("survived", "no tests")]
    lines = ["# Mutation testing (mutmut)", "",
             f"**Score: {score}%** of {tested} mutants caught by the tests"
             if score is not None else "**No mutant was tested.**", "",
             (f"Killed {stats.get('killed', 0)}, survived {stats.get('survived', 0)}, "
              f"no tests {stats.get('no_tests', 0)}, timeout {stats.get('timeout', 0)}, "
              f"suspicious {stats.get('suspicious', 0)}, skipped {stats.get('skipped', 0)}."),
             ""]
    if survived:
        lines += ["## Mutants the tests did not catch", "",
                  ("Each is a small change to the code that every test still passed with: a "
                   "test that fails on it is a test worth writing."), ""]
        for name in survived[:MAX_SHOWN]:
            _c, shown = _cli("show", name)
            lines += [f"### {name} ({mutants[name]})", "", "```diff", shown.strip(), "```", ""]
        if len(survived) > MAX_SHOWN:
            lines.append(f"And {len(survived) - MAX_SHOWN} more, in mutation.json.")
    (out / "mutation-report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
