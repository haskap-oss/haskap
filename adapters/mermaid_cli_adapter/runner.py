# adapters/mermaid_cli_adapter/runner.py
# Purpose: How Haskap starts Mermaid CLI as a catalog entry (its pinned npm release on the
#   pinned Node, drawing in the pinned Chrome Headless Shell, all unmodified) and reads how
#   it ended. The sources are the *.mmd and *.mermaid files of the ``sources`` folder (else
#   of the workspace), or when there are none the ```mermaid blocks of the task. mmdc
#   writes one file per run, so a small program of the adapter's
#   (shim/haskap_mermaid_render.py, on the system's python3) runs it once per source and
#   format and writes a summary. Everything mmdc is given is its documented command line:
#   the source, the output file, and Puppeteer's launch options (the pinned browser, by its
#   documented --puppeteerConfigFile); no Mermaid configuration of the person's or the
#   sources' folder is passed, so Mermaid runs at its default, strict security level.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import re
from pathlib import Path

from adapters._shared import scanner
from harness.entries.contract import Outcome

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_mermaid_render.py"
# The system's python3, which runs the shim (standard library only); the broker allows a
# command from the system's binaries.
PYTHON = "/usr/bin/python3"
SUMMARY = "render.json"
FORMATS = ("svg", "png", "pdf")
SUFFIXES = (".mmd", ".mermaid")
# The pinned Node and Chrome Headless Shell, in the installation (manifest install.extra
# and install.release).
NODE = "node/bin/node"
BROWSER = "browser/chrome-headless-shell"
# Puppeteer's launch options, written to the run's scratch (mmdc adds headless "shell").
PUPPETEER = "puppeteer.json"
# The longest one picture may take (the shim's time limit for each mmdc, browser included).
PICTURE_TIMEOUT = 120
# The shim's exit codes: 0 every source drawn, 2 some, 3 none, 4 nothing to draw.
SOME, NONE, NOTHING = 2, 3, 4
# A ```mermaid block in Markdown (the same rule as the shim's).
FENCE = re.compile(r"^[ \t]*```[ \t]*mermaid[ \t]*\n(.*?)^[ \t]*```[ \t]*$",
                   re.MULTILINE | re.DOTALL)


# Returns: The Mermaid sources under ``folder`` (no hidden folder, no link), relative,
#   sorted.
def sources_in(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*")
                  if p.suffix.lower() in SUFFIXES and p.is_file() and not p.is_symlink()
                  and not any(s.startswith(".") for s in p.relative_to(folder).parts))


# Returns: Whether the task at ``task`` holds a ```mermaid block with something in it.
def task_has_mermaid(task: Path | None) -> bool:
    if task is None or not Path(task).is_file():
        return False
    text = Path(task).read_text(encoding="utf-8", errors="replace")
    return any(b.strip() for b in FENCE.findall(text))


# Returns: The shim's arguments naming what to draw: ("--sources", folder) for the
#   ``sources`` input or the workspace when it holds Mermaid files, else ("--task", file,
#   "--work", folder in the scratch) when the task holds ```mermaid blocks.
# Errors: ValueError when there is nothing to draw, or ``sources`` is not a folder.
def what_to_draw(ctx) -> tuple[str, ...]:
    given = ctx.inputs.get("sources")
    folder = Path(given) if given is not None else ctx.workspace
    if given is not None and not folder.is_dir():
        raise ValueError(f"its sources must be a folder: {folder}")
    if folder.is_dir() and sources_in(folder):
        return ("--sources", str(folder))
    task = ctx.inputs.get("task")
    if task_has_mermaid(task):
        return ("--task", str(task), "--work", str(ctx.scratch / "task-diagrams"))
    raise ValueError(f"there is nothing to draw: no Mermaid file (*.mmd, *.mermaid) in "
                     f"{folder}, and no ```mermaid block in the task")


# Returns: Puppeteer's launch options for the run: the pinned browser of ``install_dir``
#   (not a browser Puppeteer would download), driven over a pipe rather than a debugging
#   port, and without Chrome's own sandbox. Chrome's sandbox needs a user namespace of its
#   own, which cannot be made inside Haskap's jail ("No usable sandbox!"); the jail confines
#   every Chrome process instead (no network, the installation and sources read-only, only
#   the outputs and scratch writable), as for the playwright-test entry (Playwright's
#   default) and Haskap's own Mermaid renderer.
def puppeteer_options(install_dir: Path) -> dict:
    return {"executablePath": str(Path(install_dir) / BROWSER), "pipe": True,
            "args": ["--no-sandbox"]}


# Returns: The summary the shim wrote among ``outputs``, or None when there is none usable.
def _summary(outputs) -> dict | None:
    found = [o for o in outputs if o.path.name == SUMMARY]
    try:
        data = json.loads(found[0].path.read_text(encoding="utf-8")) if found else None
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("diagrams"), list) else None


class _Runner:

    # Returns: The launch of the shim over what to draw: the pinned mmdc its program, on
    #   the pinned Node, drawing in the pinned browser.
    # Errors: ValueError when there is nothing to draw or something pinned is not in the
    #   installation.
    def prepare(self, ctx):
        what = what_to_draw(ctx)
        cli = scanner.program(ctx)
        node, browser = ctx.install_dir / NODE, ctx.install_dir / BROWSER
        for p, what_it_is in ((node, "Node"), (browser, "Chrome Headless Shell")):
            if not p.is_file():
                raise ValueError(f"Mermaid's pinned {what_it_is} is not in its installation")
        config = ctx.scratch / PUPPETEER
        config.write_text(json.dumps(puppeteer_options(ctx.install_dir), indent=2) + "\n",
                          encoding="utf-8")
        argv = [PYTHON, "-I", str(SHIM), "--node", str(node), "--mmdc", str(cli),
                "--puppeteer", str(config), "--out", str(ctx.outputs_dir), *what,
                "--formats", ",".join(FORMATS), "--timeout", str(PICTURE_TIMEOUT)]
        given = Path(what[1])
        ro = [SHIM.parent, *((given,) if given != ctx.workspace else ())]
        return scanner.plan(ctx, argv, scanner.env(ctx), ro=ro, chdir=ctx.scratch)

    # Returns: Completed when every source was drawn (or some, the rest named as problems
    #   with mmdc's own words) and the summary says so; failed when none could be, or it
    #   exited otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        summary = _summary(outputs)
        if returncode not in (0, SOME) or summary is None:
            why = {NONE: "Mermaid could not draw any of the sources",
                   NOTHING: "there was nothing for Mermaid to draw"}.get(
                       returncode, f"Mermaid exited with status {returncode}")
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
                           detail="Mermaid ran but its pictures are not usable.")
        n, total = summary.get("rendered", 0), summary.get("sources", 0)
        return Outcome(status="completed", outputs=outputs, problems=failed,
                       detail=f"Mermaid drew {n} of {total} diagrams as SVG, PNG and PDF.")


RUNNER = _Runner()
