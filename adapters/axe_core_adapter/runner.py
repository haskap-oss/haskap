# adapters/axe_core_adapter/runner.py
# Purpose: How Haskap starts axe-core as a catalog entry (its pinned npm release, unmodified,
#   with puppeteer-core's pinned release driving the pinned Chrome Headless Shell, on the
#   pinned Node) and reads how it ended. The pages are the HTML files of the ``pages`` folder,
#   else of the working copy (hidden folders and node_modules left out, at most MAX_PAGES),
#   opened as files with every request off this computer refused; the adapter's program
#   (shim/haskap_axe.mjs) injects axe-core's own axe.min.js into each and runs axe.run(), as
#   axe-core's documentation shows, and writes its results and its violations as SARIF.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
from pathlib import Path

from adapters._shared import scanner
from harness.entries.contract import Outcome

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_axe.mjs"
# Where the pinned browser and axe-core's own script are in the installation.
BROWSER = "browser/chrome-headless-shell"
AXE = "node_modules/axe-core/axe.min.js"
SUFFIXES = (".html", ".htm")
MAX_PAGES = 50
# The program's exit codes: 0 every page checked, 2 some, 3 none, 4 no page.
SOME, NONE, NOTHING = 2, 3, 4
PARTLY = "some pages could not be checked (axe-results.json says which)"


# Returns: The pages under ``folder`` (HTML files, no hidden folder, no node_modules, no
#   link), relative, sorted, at most MAX_PAGES.
def pages_in(folder: Path) -> list[str]:
    out = []
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder)
        if p.suffix.lower() in SUFFIXES and p.is_file() and not p.is_symlink() and not any(
                s.startswith(".") or s == "node_modules" for s in rel.parts):
            out.append(rel.as_posix())
    return out[:MAX_PAGES]


# Where the pinned Node is in the installation (its manifest's install.data).
NODE = "node/bin/node"


# Returns: The public web pages the task names ("url: https://…", one a line, at most
#   MAX_PAGES), or [].
# Errors: ValueError for an address that is not http:// or https://.
def web_pages(ctx) -> list[str]:
    import re

    task = ctx.inputs.get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    urls = re.findall(r"^\s*url:\s*(\S+)\s*$", text, re.MULTILINE)
    for u in urls:
        if not re.match(r"^https?://[^/\s]+", u):
            raise ValueError(f"{u!r} is not a web page's address (http:// or https://)")
    return urls[:MAX_PAGES]


class _Runner:

    # Returns: The launch of the program over the pages, on the pinned Node, in the pinned
    #   browser, axe-core's script and Puppeteer read from the installation.
    # Errors: ValueError when there is no page, or something pinned is missing.
    def prepare(self, ctx):
        given = ctx.inputs.get("pages")
        root = Path(given) if given is not None else ctx.workspace
        if not root.is_dir():
            raise ValueError(f"its pages must be a folder: {root}")
        # The public pages the task names ("url: https://…", one a line), read through the
        # entry's public-web way out (the program's --web: they and what they load may come
        # from the public web, every connection through the run's gate); else the HTML files
        # of its pages folder, opened as files with every request off this computer refused
        # (no --web).
        urls = web_pages(ctx)
        pages = urls or pages_in(root)
        if not pages:
            raise ValueError(f"there is no page to check: no HTML file in {root}")
        program = ctx.install_dir / NODE
        for p, what in ((program, "Node"), (ctx.install_dir / BROWSER, "Chrome Headless Shell"),
                        (ctx.install_dir / AXE, "axe-core")):
            if not p.is_file():
                raise ValueError(f"its pinned {what} is not in its installation")
        listed = ctx.scratch / "pages.json"
        listed.write_text(json.dumps(pages), encoding="utf-8")
        argv = [str(program), str(SHIM), "--pages", str(listed), "--root", str(root),
                "--axe", str(ctx.install_dir / AXE), "--browser",
                str(ctx.install_dir / BROWSER), "--modules", str(ctx.install_dir),
                "--out", str(ctx.outputs_dir), *(("--web", "1") if urls else ())]
        ro = [SHIM.parent, *((root,) if root != ctx.workspace else ())]
        return scanner.plan(ctx, argv, scanner.env(ctx), ro=ro, chdir=ctx.scratch)

    # Returns: Completed when every page (or some) was checked and its findings are SARIF;
    #   failed otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        out = scanner.interpret(ctx, returncode, outputs, problems, name="axe-core",
                                noun="accessibility violations", ran=frozenset({0, SOME}),
                                failed_why={NONE: "no page could be checked",
                                            NOTHING: "there was no page to check"})
        if out.status == "completed" and returncode == SOME:
            return Outcome(status="completed", outputs=out.outputs,
                           problems=(PARTLY,), detail=out.detail)
        return out


RUNNER = _Runner()
