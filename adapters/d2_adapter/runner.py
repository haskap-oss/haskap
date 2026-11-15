# adapters/d2_adapter/runner.py
# Purpose: How Haskap starts D2 as a catalog entry (its project's own pinned release build,
#   unmodified) and reads how it ended. The sources are the *.d2 files of the ``sources``
#   folder (else of the workspace), or when there are none the ```d2 blocks of the task.
#   d2 draws one picture per run, so a small program of the adapter's
#   (shim/haskap_d2_render.py, on the system's python3) runs it once per source and format
#   and writes a summary. Everything d2 is given is its documented command line: the source,
#   the picture, a time limit; it reads no environment of the person's (its D2_* settings
#   are not passed), so a diagram's look is what its source says (its d2-config vars).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import re
from pathlib import Path

from adapters._shared import scanner
from harness.entries.contract import Outcome

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_d2_render.py"
# The system's python3, which runs the shim (standard library only); the broker allows a
# command from the system's binaries.
PYTHON = "/usr/bin/python3"
SUMMARY = "render.json"
FORMATS = ("svg", "png")
# The longest one picture may take (d2's own --timeout).
PICTURE_TIMEOUT = 120
# The shim's exit codes: 0 every source drawn, 2 some, 3 none, 4 nothing to draw.
SOME, NONE, NOTHING = 2, 3, 4
# A ```d2 block in Markdown (the same rule as the shim's).
FENCE = re.compile(r"^[ \t]*```[ \t]*d2[ \t]*\n(.*?)^[ \t]*```[ \t]*$", re.MULTILINE | re.DOTALL)


# Returns: The D2 sources under ``folder`` (no hidden folder, no link), relative, sorted.
def sources_in(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*.d2")
                  if p.is_file() and not p.is_symlink()
                  and not any(s.startswith(".") for s in p.relative_to(folder).parts))


# Returns: Whether the task at ``task`` holds a ```d2 block with something in it.
def task_has_d2(task: Path | None) -> bool:
    if task is None or not Path(task).is_file():
        return False
    text = Path(task).read_text(encoding="utf-8", errors="replace")
    return any(b.strip() for b in FENCE.findall(text))


# Returns: The shim's arguments naming what to draw: ("--sources", folder) for the
#   ``sources`` input or the workspace when it holds D2 files, else ("--task", file,
#   "--work", folder in the scratch) when the task holds ```d2 blocks.
# Errors: ValueError when there is nothing to draw, or ``sources`` is not a folder.
def what_to_draw(ctx) -> tuple[str, ...]:
    given = ctx.inputs.get("sources")
    folder = Path(given) if given is not None else ctx.workspace
    if given is not None and not folder.is_dir():
        raise ValueError(f"its sources must be a folder: {folder}")
    if folder.is_dir() and sources_in(folder):
        return ("--sources", str(folder))
    task = ctx.inputs.get("task")
    if task_has_d2(task):
        return ("--task", str(task), "--work", str(ctx.scratch / "task-diagrams"))
    raise ValueError(f"there is nothing to draw: no D2 file (*.d2) in {folder}, and no "
                     "```d2 block in the task")


# Returns: The summary the shim wrote among ``outputs``, or None when there is none usable.
def _summary(outputs) -> dict | None:
    found = [o for o in outputs if o.path.name == SUMMARY]
    try:
        data = json.loads(found[0].path.read_text(encoding="utf-8")) if found else None
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("diagrams"), list) else None


class _Runner:

    # Returns: The launch of the shim over what to draw, the pinned d2 its program.
    # Errors: ValueError when there is nothing to draw or d2 is not in its installation.
    def prepare(self, ctx):
        what = what_to_draw(ctx)
        argv = [PYTHON, "-I", str(SHIM), "--d2", str(scanner.program(ctx)),
                "--out", str(ctx.outputs_dir), *what, "--formats", ",".join(FORMATS),
                "--timeout", str(PICTURE_TIMEOUT)]
        given = Path(what[1])
        ro = [SHIM.parent, *((given,) if given != ctx.workspace else ())]
        return scanner.plan(ctx, argv, scanner.env(ctx), ro=ro, chdir=ctx.scratch)

    # Returns: Completed when every source was drawn (or some, the rest named as problems
    #   with d2's own words) and the summary says so; failed when none could be, or it
    #   exited otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        summary = _summary(outputs)
        if returncode not in (0, SOME) or summary is None:
            why = {NONE: "D2 could not draw any of the sources",
                   NOTHING: "there was nothing for D2 to draw"}.get(
                       returncode, f"D2 exited with status {returncode}")
            failed = tuple(f"{r.get('source')}: {r.get('error')}"
                           for r in (summary or {}).get("diagrams", [])
                           if r.get("status") != "rendered")
            return Outcome(status="failed", outputs=outputs,
                           problems=problems + failed or ((f"{SUMMARY}: not usable",)
                                                          if summary is None else ()),
                           detail=why + ".")
        failed = tuple(f"{r.get('source')}: not drawn ({r.get('error')})"
                       for r in summary["diagrams"] if r.get("status") != "rendered")
        if problems:
            return Outcome(status="failed", outputs=outputs, problems=problems + failed,
                           detail="D2 ran but its pictures are not usable.")
        n, total = summary.get("rendered", 0), summary.get("sources", 0)
        return Outcome(status="completed", outputs=outputs, problems=failed,
                       detail=f"D2 drew {n} of {total} diagrams as SVG and PNG.")


RUNNER = _Runner()
