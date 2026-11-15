# adapters/lighthouse_ci_adapter/runner.py
# Purpose: How Haskap starts Lighthouse CI as a catalog entry (its pinned npm release with
#   Lighthouse 13.6.0, unmodified, on the pinned Node, in the pinned Chrome Headless Shell)
#   and reads how it ended. The site is the ``site`` folder, else the working copy; the
#   adapter's program (shim/haskap_lhci.py, on the system's python3) runs `lhci collect` and
#   `lhci assert` (its documented commands; its own static server on the jail's loopback, its
#   recommended preset, never `lhci upload`) in a working folder of its own in the scratch,
#   and writes the scores and the failed assertions as SARIF.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

from pathlib import Path

from adapters._shared import scanner

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_lhci.py"
PYTHON = "/usr/bin/python3"
NODE = "node/bin/node"
BROWSER = "browser/chrome-headless-shell"
LHCI = "node_modules/@lhci/cli/src/cli.js"
# The most pages it checks (Lighthouse runs once per page).
MAX_PAGES = 10
NONE, NOTHING = 3, 4


class _Runner:

    # Returns: The launch of the program over the site, everything pinned read from the
    #   installation.
    # Errors: ValueError when there is no page, or something pinned is missing.
    def prepare(self, ctx):
        given = ctx.inputs.get("site")
        site = Path(given) if given is not None else ctx.workspace
        if not site.is_dir():
            raise ValueError(f"its site must be a folder: {site}")
        # The public pages the task names ("url: https://…", one a line), read through the
        # entry's public-web way out; else the pages of its site folder.
        from adapters.axe_core_adapter.runner import web_pages

        urls = web_pages(ctx)
        if not urls and not any(p.suffix.lower() == ".html" for p in site.rglob("*")
                                if p.is_file()):
            raise ValueError(f"there is no page to check: no HTML file in {site}")
        for rel, what in ((NODE, "Node"), (BROWSER, "Chrome Headless Shell"),
                          (LHCI, "Lighthouse CI")):
            if not (ctx.install_dir / rel).is_file():
                raise ValueError(f"its pinned {what} is not in its installation")
        argv = [PYTHON, "-I", str(SHIM), "--node", str(ctx.install_dir / NODE),
                "--lhci", str(ctx.install_dir / LHCI),
                "--browser", str(ctx.install_dir / BROWSER), "--site", str(site),
                "--pages", str(MAX_PAGES), "--work", str(ctx.scratch / "lhci"),
                "--out", str(ctx.outputs_dir),
                "--timeout", str(max(60, ctx.entry_point.timeout_s - 120)),
                *(a for u in urls[:MAX_PAGES] for a in ("--url", u))]
        # Lighthouse CI starts Lighthouse as `node` from PATH: the pinned one, first.
        env = scanner.env(ctx, CHROME_PATH=str(ctx.install_dir / BROWSER),
                          PATH=f"{(ctx.install_dir / NODE).parent}:/usr/bin:/bin")
        ro = [SHIM.parent, *((site,) if site != ctx.workspace else ())]
        return scanner.plan(ctx, argv, env, ro=ro, chdir=ctx.scratch)

    # Returns: Completed when it collected and asserted and its findings are SARIF; failed
    #   otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        return scanner.interpret(ctx, returncode, outputs, problems, name="Lighthouse CI",
                                 noun="failed assertions",
                                 failed_why={NONE: "Lighthouse could not check any page",
                                             NOTHING: "there was no page to check"})


RUNNER = _Runner()
