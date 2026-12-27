# adapters/d2_adapter/runner.py
# Purpose: How Haskap starts D2 as a catalog entry (its project's own pinned release build,
#   unmodified) and reads how it ended. The sources are the *.d2 files of the ``sources``
#   folder (else of the workspace), or when there are none the ```d2 blocks of the task.
#   d2 draws one picture per run, so a small program of the adapter's
#   (shim/haskap_d2_render.py, on the system's python3) runs it once per source and format
#   and writes a summary. Everything d2 is given is its documented command line: the source,
#   the picture, a time limit; it reads no environment of the person's (its D2_* settings
#   are not passed), so a diagram's look is what its source says (its d2-config vars), and
#   the task's: a "formats:" line (svg, png by default; pdf, pptx, gif, and txt for its ASCII
#   art) and "d2:" lines its other options (--layout elk, --theme, --dark-theme, --sketch,
#   --pad, --center, --scale, --target, --animate-interval, --font-regular, --salt...).
#   Its other two commands: "fmt" (`d2 fmt` on every source of the working copy, rewriting
#   them as its formatter lays them out: the change is the result) and "validate"
#   (`d2 validate` on each source, shim/haskap_d2_check.py, each one's d2 words kept).
#   Its watch mode ("watch", `d2 --watch`) is for the person: one source ("file: <name>.d2" in the
#   task, else the only one there) drawn in the run's live preview and again at each save, with the
#   working copy's sources as text beside it (adapters/_shared/page.py: "Edit files"); the last
#   drawing is among the run's outputs.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import re
from pathlib import Path

from adapters._shared import page, said, scanner
from harness.entries.contract import Outcome

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_d2_render.py"
CHECK = HERE / "shim" / "haskap_d2_check.py"
VALIDATED = "validate.json"
# The system's python3, which runs the shim (standard library only); the broker allows a
# command from the system's binaries.
PYTHON = "/usr/bin/python3"
SUMMARY = "render.json"
FORMATS = ("svg", "png")
# Every format it draws (by its picture's extension): its ASCII art as txt.
ALL_FORMATS = ("svg", "png", "pdf", "pptx", "gif", "txt")
# Its options a "d2:" line may not give: its watch mode, which is an entry point of its own, and its
# browser.
REFUSED = ("--watch", "-w", "--browser", "--host", "--port", "-h", "--help", "--version")
# The port its watch page is served on (d2 itself takes any free one), and what the person may edit.
WATCH_PORT = 4000
EDIT = ("*.d2", "*.md", "*.txt", "*.svg")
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


# Returns: The id of the entry point ``ctx`` runs ("render" when it names none).
def _point(ctx) -> str:
    return getattr(getattr(ctx, "entry_point", None), "id", "") or "render"


# Returns: The one source ``d2 --watch`` shows, in working copy ``ws``: the task's "file:" line, else
#   the only source there; a new diagram.d2 with a first line in it when there is none.
# Errors: ValueError when the task names one that is not there, or several could be meant.
def watched(ws: Path, text: str) -> str:
    found = sources_in(ws)
    named = re.search(r"^\s*file\s*:\s*(\S.*?)\s*$", text, re.MULTILINE | re.IGNORECASE)
    if named:
        if named.group(1) not in found:
            raise ValueError(f"there is no D2 file {named.group(1)} in the working copy")
        return named.group(1)
    if len(found) > 1:
        raise ValueError("D2 shows one source at a time: name it on a line of its own, such as "
                         f"file: {found[0]} (there are {', '.join(found)})")
    if not found:
        (ws / "diagram.d2").write_text("x -> y: hello\n", encoding="utf-8")
    return found[0] if found else "diagram.d2"


class _Runner:

    # Returns: D2's own watch mode on one source, its page in front of it.
    # Errors: ValueError off Linux, or when no one source is meant.
    def _watch(self, ctx):
        page.ready()
        port = page.free(WATCH_PORT)
        task = ctx.inputs.get("task")
        name = watched(ctx.workspace, Path(task).read_text(encoding="utf-8") if task else "")
        drawn = ctx.outputs_dir / "diagrams" / Path(name).with_suffix(".svg").name
        drawn.parent.mkdir(parents=True, exist_ok=True)
        argv = [scanner.program(ctx), "--watch", "--host", "127.0.0.1", "--port",
                page.behind(port), "--browser", "0", "--timeout", PICTURE_TIMEOUT,
                *scanner.task_options(ctx, "d2", REFUSED), name, drawn]
        return page.plan(ctx, page.command(ctx, argv, port=port, name="D2", edit=EDIT),
                         scanner.env(ctx), hidden=(page.behind(port),))

    # Returns: `d2 fmt` on every source of the working copy, which it rewrites in place.
    # Errors: ValueError when it holds no D2 source.
    def _fmt(self, ctx):
        found = sources_in(ctx.workspace)
        if not found:
            raise ValueError(f"there is nothing to format: no D2 file (*.d2) in {ctx.workspace}")
        argv = [scanner.program(ctx), "fmt", *found]
        return said.plan(scanner.plan(ctx, argv, scanner.env(ctx), writes=True),
                         [f"D2 sources to format: {len(found)}"], ["D2 formatted each one"])

    # Returns: The launch of the validation shim over the sources folder (else the working
    #   copy's sources).
    # Errors: ValueError when there is no D2 source.
    def _validate(self, ctx):
        given = ctx.inputs.get("sources")
        folder = Path(given) if given is not None else ctx.workspace
        if not folder.is_dir() or not sources_in(folder):
            raise ValueError(f"there is nothing to validate: no D2 file (*.d2) in {folder}")
        argv = [PYTHON, "-I", str(CHECK), "--d2", str(scanner.program(ctx)),
                "--sources", str(folder), "--out", str(ctx.outputs_dir),
                "--timeout", str(PICTURE_TIMEOUT)]
        ro = [CHECK.parent, *((folder,) if folder != ctx.workspace else ())]
        return scanner.plan(ctx, argv, scanner.env(ctx), ro=ro, chdir=ctx.scratch)

    # Returns: The launch of the shim over what to draw, the pinned d2 its program.
    # Errors: ValueError when there is nothing to draw or d2 is not in its installation.
    def prepare(self, ctx):
        if _point(ctx) == "fmt":
            return self._fmt(ctx)
        if _point(ctx) == "validate":
            return self._validate(ctx)
        if _point(ctx) == "watch":
            return self._watch(ctx)
        what = what_to_draw(ctx)
        task = ctx.inputs.get("task")
        text = Path(task).read_text(encoding="utf-8") if task is not None else ""
        m = re.search(r"^\s*formats?:\s*(.+?)\s*$", text, re.MULTILINE | re.IGNORECASE)
        formats = [f.strip().lower() for f in m.group(1).split(",") if f.strip()] if m \
            else list(FORMATS)
        bad = [f for f in formats if f not in ALL_FORMATS]
        if bad:
            raise ValueError(f"D2 draws {', '.join(ALL_FORMATS)}, not {', '.join(bad)}")
        options = scanner.task_options(ctx, "d2", REFUSED)
        argv = [PYTHON, "-I", str(SHIM), "--d2", str(scanner.program(ctx)),
                "--out", str(ctx.outputs_dir), *what, "--formats", ",".join(formats),
                "--timeout", str(PICTURE_TIMEOUT), *(f"--opt={o}" for o in options)]
        given = Path(what[1])
        ro = [SHIM.parent, *((given,) if given != ctx.workspace else ())]
        return scanner.plan(ctx, argv, scanner.env(ctx), ro=ro, chdir=ctx.scratch)

    # Returns: Completed when every source was drawn (or some, the rest named as problems
    #   with d2's own words) and the summary says so; failed when none could be, or it
    #   exited otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        if _point(ctx) == "fmt":
            if returncode == 0 and not problems:
                return Outcome(status="completed", outputs=outputs,
                               detail="D2 formatted the working copy's D2 sources.")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"d2 fmt exited with status {returncode}.")
        if _point(ctx) == "watch":
            return page.interpret(returncode, outputs, problems, "D2")
        if _point(ctx) == "validate":
            try:
                record = json.loads((ctx.outputs_dir / VALIDATED).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                record = {}
            bad = tuple(f"{r.get('source')}: {r.get('error')}"
                        for r in record.get("results") or [] if not r.get("valid"))
            if returncode == 0 and record and not problems:
                return Outcome(status="completed", outputs=outputs,
                               detail=f"D2 found all {record.get('sources')} sources valid.")
            return Outcome(status="failed", outputs=outputs, problems=problems + bad,
                           detail=(f"D2 found {len(bad)} of {record.get('sources')} sources "
                                   "invalid." if record else
                                   f"d2 validate exited with status {returncode}."))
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
