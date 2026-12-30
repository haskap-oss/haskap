# adapters/playwright_test_adapter/runner.py
# Purpose: How Haskap opens Playwright's own UI mode for the person (entry point "ui"): `playwright
#   test --ui` on the project in the working copy, served as the web page it can be (--ui-host,
#   --ui-port), in the run's live preview: its tests in a list to run one by one or all, each step
#   with the page as it was, the locator picker, watch mode, the errors and the source. The app under
#   test is started by the project's own webServer setting, as in any run of its tests. With
#   "playwright: --headed" on a line of the task the tests' browser is visible too: it draws on the
#   run's own display, and the page that shows it (shim/window.mjs) is a second live preview. The
#   line takes Playwright Test's other options as well (a folder or file of tests, --project, --grep,
#   --config). "Edit files" beside it (adapters/_shared/page.py) edits the tests, and watch mode runs
#   them again. What a test run leaves (traces, screenshots) goes to the run's scratch, so the change
#   is the person's own. Its other entry point runs on a host agent, not here.
# Used by: harness.entries.run (loaded from this file as RUNNER);
#   tests/entries/test_playwright_test_window.py.

from __future__ import annotations

from pathlib import Path

from adapters._shared import page, scanner

SHIM = Path(__file__).resolve().parent / "shim"
# The port UI mode's page is shown on, and the one its visible browser is.
PORT = 9325
WINDOW = 7700
# What the person may edit as text beside it.
EDIT = ("*.ts", "*.tsx", "*.js", "*.jsx", "*.mjs", "*.cjs", "*.mts", "*.cts", "*.vue", "*.svelte",
        "*.html", "*.css", "*.json", "*.md", "*.yml", "*.yaml", "*.txt")
# What Haskap sets for the run, or what is not UI mode.
REFUSED = ("--ui", "--ui-host", "--ui-port", "--debug", "--list", "--output", "--help", "-h",
           "--version", "-V")


class _Runner:

    # Returns: The launch of UI mode on the project, its page in front of it.
    # Errors: ValueError off Linux, for a "playwright:" option Haskap sets, or without its
    #   installation.
    def prepare(self, ctx):
        port = page.free(PORT)
        env = page.own_env(ctx, HASKAP_WINDOW_PORT=str(page.free(WINDOW)))
        argv = [ctx.scratch / "tools" / "playwright", "test", "--ui", "--ui-host=127.0.0.1",
                f"--ui-port={page.behind(port)}", "--output", ctx.scratch / "test-results",
                *scanner.task_options(ctx, "playwright", REFUSED)]
        return page.plan(ctx, page.command(ctx, argv, port=port, name="Playwright", edit=EDIT), env,
                         ro=(SHIM,), hidden=(page.behind(port),))

    # Returns: Complete when the person pressed Done.
    def interpret(self, ctx, returncode, outputs, problems):
        return page.interpret(returncode, outputs, problems, "Playwright")


RUNNER = _Runner()
