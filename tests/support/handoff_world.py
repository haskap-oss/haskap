# tests/support/handoff_world.py
# Purpose: A composed plan's world (Long-horizon project hands its verified candidate to Quality refinement).
# Used by: tests/loops/test_loop_handoff.py, tests/loops/test_loop_compose.py,
#   tests/execution/test_dep_handoff.py, tests/review_gate/test_candidate_identity.py,
#   tests/ui/test_loop_handoff_ui.py and 6 other test modules.
# SIMULATED and synthetic. The repository is the notes-cli fixture (tests/fixtures/loops/notes-cli:
# a note-taking command line built in three milestones, with its acceptance tests) plus a one-line
# README and a protected rubric: one mechanical criterion (every command is documented, measured
# by Haskap) and one judged one (clarity, scored by the Evaluator). The task's acceptance criteria
# are the command line's behaviour; the rubric belongs to Quality refinement only.
# `phases(ids)` compiles the plan's phases as a run definition records them (blueprints.phases),
# so the hand-off, the final verdict and the task inputs each loop uses come from the compiler.

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from harness.loop import engine as le
from harness.workflow import blueprints

ROOT = Path(__file__).resolve().parents[2]
NOTES = ROOT / "tests" / "fixtures" / "loops" / "notes-cli"
SLOTS = [{"id": "builder-a", "profile": "builder"}, {"id": "builder-b", "profile": "builder"},
         {"id": "research", "profile": "research"}, {"id": "evaluator", "profile": "evaluator"}]

RUBRIC = """# The protected rubric for README.md (synthetic).
artifact: document
criteria:
  - id: commands
    description: "Every command of the notes command line (add, list, search) is documented."
    check: mechanical
    command: "python rubric/commands_documented.py"
    threshold: 10
    weight: 1
  - id: clarity
    description: "A new user can tell what notes does and how to use each command."
    check: judged
    threshold: 7
    weight: 2
"""
COMMANDS_DOCUMENTED = '''"""Mechanical criterion `commands`: README.md names `notes add`, `notes list`
and `notes search`. Writes {"commands": 0..10} to $HASKAP_OUT/metrics.json."""

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
readme = (ROOT / "README.md").read_text()
names = ["notes add", "notes list", "notes search"]
done = [n for n in names if n in readme]
out = Path(os.environ.get("HASKAP_OUT") or ".")
out.mkdir(parents=True, exist_ok=True)
(out / "metrics.json").write_text(json.dumps({"commands": round(10 * len(done) / 3, 2)}) + "\\n")
'''
README_V1 = "# notes\n\nA tool.\n"
README_V2 = """# notes

Keeps short notes in a JSON Lines file ($NOTES_FILE).

- `notes add <text>` stores a note.
- `notes list` prints every note, numbered.
- `notes search <word>` prints the notes that contain the word, ignoring case.
"""
TICKET = """# T-NOTES: notes/cli.py is a skeleton, and README.md says only 'A tool.'.

<!-- haskap-ticket v2 -->

## Problem

notes/cli.py is a skeleton. Build a small note-taking command line in three increments: add a note, list the notes, search them. Then make README.md a page a new user can follow.

## Expected files

- notes/cli.py
- README.md

## Protected files

- tests/test_acceptance.py
- rubric/rubric.yaml
- rubric/commands_documented.py

## Definition of done

1. `notes add <text>` stores a note.
2. `notes list` prints every note, numbered.
3. `notes search <word>` prints the matching notes, case-insensitively.

## Acceptance criteria

- AC1: `notes add <text>` appends the note to the store (tests/test_acceptance.py::test_ac1_add_appends_a_note)
- AC2: `notes list` prints every note as '<n>. <text>' in the order added (tests/test_acceptance.py::test_ac2_list_prints_every_note_numbered)
- AC3: `notes search <word>` prints the matching notes with their numbers, case-insensitively (tests/test_acceptance.py::test_ac3_search_prints_matching_notes_case_insensitively)

## Constraints

- C1: No third-party dependencies: pyproject.toml's dependencies stay empty.
- C2: Storage stays JSON Lines: one JSON object per line in $NOTES_FILE.

## Rubric

rubric/rubric.yaml

## Notes

(none)
"""


# An Evaluator answer scoring the clarity criterion; failing examples are listed below a score of 7.
def evaluation(clarity: float, ref: str = "README.md:1") -> dict:
    return {"criteria": [{"id": "clarity", "score": clarity, "evidence": [{"ref": ref, "quote": "notes"}],
                          "failing_examples": [] if clarity >= 7 else ["the commands are not explained"]}],
            "generic_flags": [],
            "completion": {"claims_done": [], "evidence": [ref], "uncertainties": [], "unresolved": []}}


# The fixture repository's files plus README_V1, the rubric and its mechanical criterion script.
# Returns: relative path to text.
def repo_files() -> dict[str, str]:
    src = NOTES / "repo"
    files = {str(p.relative_to(src)): p.read_text() for p in sorted(src.rglob("*"))
             if p.is_file() and "__pycache__" not in p.parts}
    return {**files, "README.md": README_V1, "rubric/rubric.yaml": RUBRIC,
            "rubric/commands_documented.py": COMMANDS_DOCUMENTED}


# The fixture's milestone plan (tests/fixtures/loops/notes-cli/milestones.json).
def milestones() -> dict:
    return json.loads((NOTES / "milestones.json").read_text())


# Returns a stand-in builder edit that applies the patch file `diff` to the working tree.
def apply(diff: Path):
    # Applies the diff with `git apply`; `req` is unused.
    # Errors: subprocess.CalledProcessError when the patch does not apply.
    def edit(wt: Path, req):
        subprocess.run(["git", "-C", str(wt), "apply", "--whitespace=nowarn", str(diff)],
                       check=True, capture_output=True)
    return edit


# A stand-in builder edit that applies the increment for the milestone named in the brief
# ("Milestone: M<n>"; M1 when none is named).
# Errors: KeyError for a milestone other than 1 to 3; CalledProcessError through apply.
def by_milestone(wt: Path, req) -> None:
    m = re.search(r"Milestone: M(\d)", req.brief)
    n = int(m.group(1)) if m else 1
    inc = NOTES / "increments"
    apply(inc / {1: "m1-add.diff", 2: "m2-list.diff", 3: "m3-search.diff"}[n])(wt, req)


# Returns a stand-in builder edit that writes `text` as README.md.
def readme(text: str):
    # Writes README.md in the working tree; `req` is unused.
    def edit(wt: Path, req):
        (wt / "README.md").write_text(text)
    return edit


# The plan's loop phases for the blueprint ids, compiled as a run definition records them.
def phases(ids: list[str]) -> list[le.Phase]:
    raw = [p for p in blueprints.phases(ids, {}, SLOTS) if p.get("loop")]
    return [le.phase_from(i, p) for i, p in enumerate(raw)]


# The run-wide bounds the compiler gives the blueprint ids.
def run_bounds(ids: list[str]) -> dict:
    return blueprints._run_bounds(ids, {})


# The plan's research phase (Research and preparation before the loops), or None.
def research_phase(ids: list[str]) -> dict | None:
    return next((p for p in blueprints.phases(ids, {}, SLOTS) if p.get("hands")), None)


APPROACHES = [("A1", "Store notes as JSON Lines and add one subcommand per milestone",
               "simple; one file", "concurrent writers"),
              ("A2", "Keep an index file beside the store", "fast search", "two files to keep in step"),
              ("A3", "Use sqlite3 from the standard library", "queries", "breaks constraint C2")]


# Returns a stand-in for Research and preparation's answer that counts its calls.
# Inputs: calls receives one item per call.
def research(calls: list):
    from harness.models import Approach

    # Records the call and returns the three APPROACHES as Approach models.
    async def fn():
        calls.append(1)
        return [Approach(id=i, summary=s, tradeoffs=t, risks=r) for i, s, t, r in APPROACHES]
    return fn
