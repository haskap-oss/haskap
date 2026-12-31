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
import sys
from pathlib import Path

from adapters._shared import scanner
from adapters._shared.injail import plain_file
from harness.entries.contract import Outcome

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_mermaid_render.py"
# The system's python3, which runs the shim (standard library only); the broker allows a
# command from the system's binaries.
PYTHON = "/usr/bin/python3"
SUMMARY = "render.json"
FORMATS = ("svg", "png", "pdf")
# Its options a "mermaid:" line may not give: its input, output and browser; and the files its
# options name are the working copy's.
REFUSED = ("-i", "--input", "-o", "--output", "-p", "--puppeteerConfigFile", "-e",
           "--outputFormat", "-h", "--help", "-V", "--version")
FILE_OPTIONS = ("-c", "--configFile", "-C", "--cssFile")


# Returns: Its options from the task's "mermaid:" lines, each file one names made the working
#   copy's own (by its absolute path).
# Errors: ValueError for a refused option, a file outside the working copy, or a configuration
#   that would loosen its securityLevel (Haskap keeps it strict: no script of a diagram runs).
def task_options(ctx) -> list[str]:
    options = scanner.task_options(ctx, "mermaid", REFUSED)
    root = Path(ctx.workspace).resolve()
    out = []
    for i, a in enumerate(options):
        if i and options[i - 1] in FILE_OPTIONS:
            path = (root / a).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                raise ValueError(f"{a!r} is not a file of the working copy")
            if options[i - 1] in ("-c", "--configFile"):
                try:
                    level = json.loads(plain_file.read_text(path, within=root)).get("securityLevel")
                except (OSError, ValueError, AttributeError):
                    raise ValueError(f"{a} is not Mermaid's JSON configuration") from None
                if level not in (None, "strict"):
                    raise ValueError("its configuration's securityLevel stays strict here")
            a = str(path)
        out.append(a)
    return out
SUFFIXES = (".mmd", ".mermaid")
# The pinned Node and Chrome Headless Shell, in the installation (manifest install.extra
# and install.release).
# (On Windows each is laid out as its project lays it out there: node.exe at the top of its
# zip, chrome-headless-shell.exe.)
NODE = "node/node.exe" if sys.platform == "win32" else "node/bin/node"
BROWSER = ("browser/chrome-headless-shell.exe" if sys.platform == "win32"
           else "browser/chrome-headless-shell")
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


# Returns: Whether the task asks for its Markdown mode (a line "markdown: on": each Markdown
#   file with ```mermaid blocks drawn in place, as mmdc -i file.md -o file.md draws it).
def markdown_mode(ctx) -> bool:
    task = (getattr(ctx, "inputs", None) or {}).get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    return bool(re.search(r"^\s*markdown:\s*(on|yes|true)\s*$", text,
                          re.MULTILINE | re.IGNORECASE))


# Returns: The shim's arguments for its Markdown mode: ("--sources", folder), the ``sources``
#   input or the workspace, when it holds a Markdown file with a ```mermaid block.
# Errors: ValueError when it holds none.
def markdown_sources(ctx) -> tuple[str, ...]:
    # Returns: Whether file ``p`` has one.
    def drawn(p: Path) -> bool:
        try:
            return FENCE.search(plain_file.read_text(p, errors="replace", within=folder)) is not None
        except OSError:
            return False

    given = ctx.inputs.get("sources")
    folder = Path(given) if given is not None else ctx.workspace
    found = [p for p in folder.rglob("*.md") if p.is_file() and not p.is_symlink() and drawn(p)] \
        if folder.is_dir() else []
    if not found:
        raise ValueError(f"there is no Markdown file with a ```mermaid block in {folder}")
    return ("--sources", str(folder))


# Returns: Puppeteer's launch options for the run: the pinned browser of ``install_dir``
#   (not a browser Puppeteer would download), driven over a pipe rather than a debugging
#   port, and without Chrome's own sandbox. Chrome's sandbox needs a user namespace of its
#   own, which cannot be made inside Haskap's jail ("No usable sandbox!"); the jail confines
#   every Chrome process instead (no network but its public-web way out for the pictures a
#   diagram names, the installation and sources read-only, only
#   the outputs and scratch writable), as for the playwright-test entry (Playwright's
#   default) and Haskap's own Mermaid renderer. On Windows, in Windows' sandbox (an
#   AppContainer), Chrome never answers on the pipe Puppeteer hands it (its first command
#   times out), so there it is driven through its debugging port on the jail's own loopback.
def puppeteer_options(install_dir: Path) -> dict:
    return {"executablePath": str(Path(install_dir) / BROWSER),
            "pipe": sys.platform != "win32", "args": ["--no-sandbox"]}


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
        markdown = markdown_mode(ctx)
        what = markdown_sources(ctx) if markdown else what_to_draw(ctx)
        cli = scanner.program(ctx)
        node, browser = ctx.install_dir / NODE, ctx.install_dir / BROWSER
        for p, what_it_is in ((node, "Node"), (browser, "Chrome Headless Shell")):
            if not p.is_file():
                raise ValueError(f"Mermaid's pinned {what_it_is} is not in its installation")
        config = ctx.scratch / PUPPETEER
        config.write_text(json.dumps(puppeteer_options(ctx.install_dir), indent=2) + "\n",
                          encoding="utf-8")
        import re

        task = ctx.inputs.get("task")
        text = Path(task).read_text(encoding="utf-8") if task is not None else ""
        m = re.search(r"^\s*formats?:\s*(.+?)\s*$", text, re.MULTILINE | re.IGNORECASE)
        formats = [f.strip().lower() for f in m.group(1).split(",") if f.strip()] if m \
            else list(FORMATS)
        if any(f not in FORMATS for f in formats):
            raise ValueError(f"Mermaid draws {', '.join(FORMATS)}")
        argv = [PYTHON, "-I", str(SHIM), "--node", str(node), "--mmdc", str(cli),
                "--puppeteer", str(config), "--out", str(ctx.outputs_dir), *what,
                "--formats", ",".join(formats), "--timeout", str(PICTURE_TIMEOUT),
                *(f"--opt={o}" for o in task_options(ctx)),
                *(("--markdown",) if markdown else ())]
        given = Path(what[1])
        ro = [SHIM.parent, ctx.workspace, *((given,) if given != ctx.workspace else ())]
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
