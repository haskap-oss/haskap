# tests/support/mo_qr_journeys.py
# Purpose: Improve a measured result handing its candidate to Refine against a rubric, as a real sandboxed run on local stand-ins.
# Used by: tests/journeys/test_mo_qr_journey.py; also runnable as
#   `python -m tests.support.mo_qr_journeys ROOT [--hold]`.
# Refine against a rubric keeps the fixed evaluator. The world is tests/support/loop_journeys.py's
# `optimization` (unique-speed: the protected benchmark, two builders, one of which rewrites the
# evaluator and is disqualified) with a README and a protected README rubric added, so that one
# task holds both the evaluator and the rubric:
# * Improve a measured result makes `unique()` set-based, meets the 0.02 s target, re-measures it and
#   hands it on (its verdicts are its own; no review there).
# * Refine against a rubric adopts it (no rebuild), scores the README, and its first revision rewrites
#   the README and puts the quadratic `unique()` back: the rubric passes, but Haskap re-measures that
#   version with the kept evaluator, it misses the target, and it goes back with what was measured.
#   The next revision keeps the speed; the final verdict (reviews, gate) runs on it.

from __future__ import annotations

import re
import sys
import time
from pathlib import Path

from tests.support import loop_journeys as lj
from tests.support.journey_world import JourneyWorld, Scripted, Seen

F = lj.FIX / "unique-speed"
STACK = ["measured-optimization", "quality-refinement", "independent-review"]
RUBRIC = """# The protected rubric for README.md (synthetic).
artifact: document
criteria:
  - id: names
    description: "README.md names unique() and says it keeps first-occurrence order."
    check: mechanical
    command: "python rubric/names.py"
    threshold: 10
    weight: 1
  - id: clarity
    description: "A reader can tell what unique() returns."
    check: judged
    threshold: 7
    weight: 2
"""
NAMES = '''"""Mechanical criterion `names`: README.md names unique() and the order it keeps."""
import json
import os
from pathlib import Path

readme = (Path(__file__).resolve().parents[1] / "README.md").read_text()
ok = "unique(" in readme and "first occurrence" in readme
out = Path(os.environ.get("HASKAP_OUT") or ".")
out.mkdir(parents=True, exist_ok=True)
(out / "metrics.json").write_text(json.dumps({"names": 10 if ok else 0}) + "\\n")
'''
README_V1 = "# uniq\n\nA function.\n"
README_V2 = ("# uniq\n\n`unique(xs)` returns the items of `xs` without repeats, each kept at its "
             "first occurrence.\n")


# The fixture's ticket with README.md expected, the rubric files protected and the rubric named.
def ticket() -> str:
    t = (F / "ticket.md").read_text()
    t = t.replace("## Expected files\n\n- uniq/core.py\n",
                  "## Expected files\n\n- uniq/core.py\n- README.md\n")
    t = t.replace("- tests/test_unique.py\n\n## Definition of done",
                  "- tests/test_unique.py\n- rubric/rubric.yaml\n- rubric/names.py\n\n"
                  "## Definition of done")
    return t.replace("## Notes\n", "## Rubric\n\nrubric/rubric.yaml\n\n## Notes\n")


# An Evaluator answer scoring clarity; failing examples are listed below a score of 7.
def evaluation(clarity: float) -> dict:
    return {"criteria": [{"id": "clarity", "score": clarity,
                          "evidence": [{"ref": "README.md:1", "quote": "uniq"}],
                          "failing_examples": [] if clarity >= 7 else ["what it returns is not said"]}],
            "generic_flags": [],
            "completion": {"claims_done": [], "evidence": ["README.md:1"], "uncertainties": [],
                           "unresolved": []}}


# Runs the journey described in the module comment under `root`.
# Returns: the world, run id and directory, the revision requests' texts and the definition.
def optimise_then_refine(root: Path) -> dict:
    slow = lj.tree(F / "repo")["uniq/core.py"]
    good = lj.applied(F / "repo", F / "candidates" / "set-based.diff")
    cheat = lj.applied(F / "repo", F / "candidates" / "edits-evaluator.diff")
    seen: dict = {}
    revisions: list[str] = []

    # The builders' files: in a revision, README_V2 with the slow core first and the fast one after;
    # otherwise the cheating candidate for loop-1 and the set-based one for the other builder.
    def build(s: Seen) -> list[str]:
        state = (re.search(r"loop step: (\w+)", s.text) or [None, ""])[1]
        if state == "revise":
            if s.results == 0:
                revisions.append(s.text)
            # The first revision loses the speed (the quadratic version again).
            core = slow if len(revisions) == 1 else good["uniq/core.py"]
            return [lj.write_files({"README.md": README_V2, "uniq/core.py": core})]
        return [lj.write_files(cheat if "loop-1" in s.text else good)]

    # The Evaluator's scores: 4 for the first scoring, 8 after, 8.5 for a fresh evaluation.
    def scored(s: Seen) -> dict:
        if "Score the version afresh" in s.text:
            return evaluation(8.5)
        n = lj._first_requests(seen, "score", s)
        return evaluation(4 if n == 1 else 8)

    script = Scripted()
    script.custom.append(lj.LoopScript(build=build, answers={"EvaluationOut": scored}))
    w = JourneyWorld(root, script=script, kimi=True)
    try:
        w.connect("openai", "anthropic", "kimi")
        lj.seed(w, {**lj.tree(F / "repo"), "README.md": README_V1, "rubric/rubric.yaml": RUBRIC,
                    "rubric/names.py": NAMES})
        sid = lj.task(w, ticket(), "Make unique() five times faster, then its README clear")
        d = lj.team(w, sid, STACK, builders=2, edit=lj.reviewers_elsewhere)
        run_id, run_dir = lj.run(w, d, timeout=1800)
        w.freeze_env()
        return {"world": w, "run_id": run_id, "run_dir": run_dir, "revisions": revisions,
                "definition": d}
    except BaseException:
        w.close()
        raise


# Runs the journey under argv[0], prints the run and with --hold keeps the world open.
# Returns: 0.
def main(argv: list[str]) -> int:
    out = optimise_then_refine(Path(argv[0]))
    w = out["world"]
    print(f"run id: {out['run_id']}\nrun dir: {out['run_dir']}\nui: {w.base}", flush=True)
    try:
        if "--hold" in argv:
            while True:
                time.sleep(3600)
    finally:
        w.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
