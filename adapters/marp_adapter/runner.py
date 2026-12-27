# adapters/marp_adapter/runner.py
# Purpose: How Haskap starts Marp CLI's own server for the person (entry point "server"): its server
#   mode (`marp -s <folder>`) on the working copy, which lists its decks, converts each as it is
#   opened (the HTML deck with Marp's presenter view; ?pdf, ?pptx, ?png, ?jpg and ?notes for its
#   other forms) and shows a deck again whenever its Markdown is saved, its watch mode. It opens in
#   the run's live preview, so its --preview window is the person's own browser. Marp has no editor
#   of its own: "Edit files" beside it (adapters/_shared/page.py) edits the decks, their themes and
#   configuration. The task may give more of Marp CLI's own options on a "marp:" line
#   ("marp: --theme-set themes --html"). Its deck-making entry point runs on a host agent, not here.
# Used by: harness.entries.run (loaded from this file as RUNNER); tests/entries/test_marp_pack.py.

from __future__ import annotations

from adapters._shared import page, scanner

# Its server's usual port, and the one its own watcher signals its pages on (behind that server).
PORT = 8080
NOTIFIER = 37717
# What the person may edit as text beside it: decks, themes, Marp's own configuration.
EDIT = ("*.md", "*.markdown", "*.css", "*.scss", "*.svg", ".marprc*", "marp.config.*", "*.txt",
        "*.json", "*.yml", "*.yaml")
# What Haskap sets for the run, or has no meaning in its server.
REFUSED = ("-s", "--server", "-w", "--watch", "-p", "--preview", "-I", "--input-dir", "-o",
           "--output", "-v", "--version", "-h", "--help", "--browser-path")


class _Runner:

    # Returns: The launch of Marp's server on the working copy, its page in front of it.
    # Errors: ValueError off Linux, for a "marp:" option Haskap sets, or without its installation.
    def prepare(self, ctx):
        port = page.free(PORT)
        env = page.own_env(ctx, PORT=str(page.behind(port)))
        argv = ["marp", "--server", str(ctx.workspace), "--allow-local-files",
                *scanner.task_options(ctx, "marp", REFUSED)]
        argv[0] = str(ctx.scratch / "tools" / "marp")
        return page.plan(ctx, page.command(ctx, argv, port=port, name="Marp", edit=EDIT), env,
                         hidden=(page.behind(port), NOTIFIER))

    # Returns: Complete when the person pressed Done.
    def interpret(self, ctx, returncode, outputs, problems):
        return page.interpret(returncode, outputs, problems, "Marp")


RUNNER = _Runner()
