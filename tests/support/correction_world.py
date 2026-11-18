# tests/support/correction_world.py
# Purpose: A scripted Task Planner on the stand-in Anthropic for the task-correction journeys.
# Used by: tests/planning/test_planner_repository_and_change_task.py, tests/ui/test_change_task_ui.py,
#   tests/ui/test_planner_activity.py.
# It behaves like a real planner session that was observed: a repository with two input archives,
# a person who says "do not change the source files ... the first ticket should cover full
# implementation", a planner whose first task lists the archives under the files it changes while
# promising they stay unchanged, and who corrects it when the task check sends it back; then a
# "Change task" correction it revises the task from.
# Everything the planner "does" is decided from what the request carries (the conversation
# replayed, the tool results), never from the test's own state: the pinned Claude Code, Haskap's
# tools and the task check are the real ones.

from __future__ import annotations

import io
import re
import subprocess
import zipfile
from pathlib import Path

from tests.support.claude_standin import answer_schema
from tests.support.plan_standin import fill
from tests.support.planner_world import human_part, own_words

ZIPS = ("sample_276_step.zip", "sample_harder_40_step.zip")
STEP = ("ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('aerospace bracket'),'2;1');\n"
        "FILE_NAME('bracket_A12.step','2026-01-01T00:00:00',('stand-in'),(''),'','','');\n"
        "FILE_SCHEMA(('AP214'));\nENDSEC;\nDATA;\n#1=CARTESIAN_POINT('',(0.,0.,0.));\nENDSEC;\n"
        "END-ISO-10303-21;\n")
OPENING = ("I want to produce realistic defects for CAD files. There are two zip files with good "
           "CAD to generate defects from, through a simple localhost UI.")
QUESTION = "Which defect families matter most to you, and how should the outputs be named?"
ANSWER = ("I want this one-shotted. Pick the most aerospace-like parts and inject realistic "
          "defects (DO not change source files). The first ticket should cover full "
          "implementation.")
CORRECTION = "Also write a manifest.csv beside the outputs, one row per generated file."
CREATES = ["defectgen/__init__.py", "defectgen/sources.py", "defectgen/defects.py",
           "defectgen/app.py", "tests/test_defects.py"]
PROBLEM = ("The repository holds two archives of known-good STEP models, sample_276_step.zip "
           "and sample_harder_40_step.zip. Build a local web tool that writes realistic "
           "defective copies of the most aerospace-like models in them.")
DONE = ("1. Each generated STEP file carries the defect its name and the manifest record. "
        "2. The page asks for the number of variants and generates a zip. 3. The suite passes.")
CRITERIA = ["Each generated STEP file carries the defect its name and the manifest record",
            "The page asks for the number of variants and generates a zip",
            "The suite passes"]


# Writes and commits the two input archives (each holding two small STEP files) in `repo`.
# Errors: subprocess.CalledProcessError from git.
def add_inputs(repo: Path) -> None:
    for name in ZIPS:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("bracket_A12.step", STEP)
            z.writestr("rib_B07.step", STEP.replace("bracket", "rib"))
        (repo / name).write_bytes(buf.getvalue())
    subprocess.run(["git", "-C", str(repo), "add", *ZIPS], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.org",
                    "commit", "-qm", "inputs"], check=True, capture_output=True)


# The task's ticket, with `kw` overriding its fields.
def _ticket(**kw) -> dict:
    return {"id": "T-1", "problem": PROBLEM, "expected_files": [], "new_files": list(CREATES),
            "definition_of_done": DONE, "acceptance_criteria": list(CRITERIA),
            "new_symbols": [], "external_names": [],
            "protected_files": [], "limitations": [], **kw}


# The task's setup with the given verification items.
def _setup(*verification: str) -> dict:
    return {"builders": 1, "rounds": 2, "delegation": False,
            "verification": list(verification), "explanation": "One builder, tests first."}


CONTRADICTORY = {"ready": True, "reply": "One ticket for the whole tool.",
                 "ticket": _ticket(expected_files=list(ZIPS)),
                 "setup": _setup("a test that the source zips are byte-for-byte unchanged after "
                                 "a run"), "notes": "", "refusal": ""}
CORRECTED = {"ready": True, "reply": "One ticket for the whole tool; the two archives are "
                                     "protected inputs.",
             "ticket": _ticket(protected_files=list(ZIPS)),
             "setup": _setup("a test that the source zips are byte-for-byte unchanged after a "
                             "run"), "notes": "", "refusal": ""}
REVISED = {"ready": True, "reply": "Revised: the tool also writes manifest.csv.",
           "ticket": _ticket(protected_files=list(ZIPS),
                             new_files=[*CREATES, "defectgen/manifest.py"],
                             definition_of_done=DONE + " 4. A manifest.csv beside the outputs "
                             "has one row per generated file.",
                             acceptance_criteria=[*CRITERIA, ("A manifest.csv beside the outputs "
                                                             "has one row per generated file")]),
           "setup": _setup("a test that the source zips are byte-for-byte unchanged after a "
                           "run", "a test that manifest.csv lists every output"),
           "notes": "", "refusal": ""}


# The planner's answer for the conversation so far; the latest thing it is answering decides: a
# change request gives REVISED, the task check's feedback CORRECTED, the person's answer
# CONTRADICTORY, else the question.
def journey_fields(conversation: str) -> dict:
    at = {k: conversation.rfind(m) for k, m in (
        ("change", "CHANGE REQUESTED"), ("feedback", "did not pass validation"),
        ("answer", "one-shotted"))}
    if at["change"] >= 0 and at["change"] > at["feedback"]:
        return REVISED
    if at["feedback"] >= 0 and at["feedback"] > at["answer"]:
        return CORRECTED
    if at["answer"] >= 0:
        return CONTRADICTORY
    return {"ready": False, "reply": QUESTION, "notes": "", "refusal": ""}


# The stand-in's structured answer to request `body`, filled to the request's answer schema
# (`n`, the request number, is unused).
def journey_answer(body: dict, n: int):
    schema = answer_schema(body)
    # Chosen by the conversation's own words, not its PROJECT CONTEXT block.
    return {"structured": fill(journey_fields(own_words(human_part(body))), schema)}


# ------------------------------------------------------------------ the repository journey

# Each tool result the request carries, in order, as {"text", "error"}.
def tool_results(body: dict) -> list[dict]:
    out = []
    for m in body.get("messages") or []:
        for c in m.get("content") or [] if isinstance(m.get("content"), list) else []:
            if isinstance(c, dict) and c.get("type") == "tool_result":
                content = c.get("content")
                text = (" ".join(str(x.get("text") or "") for x in content if isinstance(x, dict))
                        if isinstance(content, list) else str(content or ""))
                out.append({"text": text, "error": bool(c.get("is_error"))})
    return out


# The working directory Claude Code told the model it has, or "".
def runtime_dir(body: dict) -> str:
    from tests.support.claude_standin import text_of

    m = re.search(r"Primary working directory: (\S+)", text_of(body))
    return m.group(1) if m else ""


# Claude Code's own work directory (under HASKAP_CLAUDE_CODE_HOME, set by the test), where its
# sessions ran before they ran at the repository's path; a path that does not exist when unset.
def private_dir() -> str:
    import os

    home = os.environ.get("HASKAP_CLAUDE_CODE_HOME") or ""
    return f"{home}/work" if home else "/nonexistent-runtime-dir"


# What a planner does first: lists ".", reads a file by a relative path, tries Claude Code's own
# directory by its absolute path (refused), reads inside an input archive; then asks its question.
# Returns: the next tool call, then the structured answer.
def repository_answer(body: dict, n: int):
    from tests.support.planner_world import spec_fields

    done = len(tool_results(body))
    calls = [{"command": "view", "path": "."},
             {"command": "view", "path": "src/paginate.py"},
             {"command": "view", "path": private_dir()}]
    if done < len(calls):
        return {"tool": "mcp__haskap__file_editor", "input": calls[done]}
    if done == len(calls):
        return {"tool": "mcp__haskap__inspect_archive",
                "input": {"command": "read", "path": ZIPS[0], "entry": "bracket_A12.step",
                          "max_kb": 1}}
    return {"structured": fill(spec_fields(human_part(body)), answer_schema(body))}
