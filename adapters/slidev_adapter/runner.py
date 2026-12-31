# adapters/slidev_adapter/runner.py
# Purpose: How Haskap starts Slidev's own live server for the person (entry point "live"): the deck
#   in the working copy open in the run's live preview (Slidev's dev server: every change is shown
#   at once), with all Slidev has for a person at work: its side editor and its notes, which write
#   the deck's Markdown, drawings, clicks, the presenter view (/presenter) with its timer, the
#   overview, recording and export from the browser. More than one tab stays in step (a presenter
#   and an audience window). The deck is the one the task names ("deck: talk.md"), else slides.md,
#   else the only Markdown file; with none, Slidev's own starter deck, as Slidev offers to make one.
#   Slidev's other options go on a "slidev:" line ("slidev: --remote", "slidev: --theme seriph").
#   Slidev is read-only here, so a vite.config.mts that keeps Vite's cache in the run's scratch
#   stands beside the deck while it runs, unless the project has one of its own; what Slidev writes
#   for itself (node_modules/.slidev) goes to the scratch too, where the project has no node_modules.
#   Not here: --tunnel, which puts the deck on the internet through Cloudflare, and --bind to other
#   addresses: the page is reached from this computer only. Its deck-making entry point runs on a
#   host agent, not here.
# Used by: harness.entries.run (loaded from this file as RUNNER); tests/entries/test_slidev_pack.py.

from __future__ import annotations

import re
from pathlib import Path

from adapters._shared import page, scanner

# Slidev's usual port.
PORT = 3030
# What Haskap sets for the run.
REFUSED = ("--port", "-p", "--open", "-o", "--tunnel", "--bind", "--base", "-h", "--help",
           "--version", "-v")
# What the person may edit as text beside its own editor.
EDIT = ("*.md", "*.vue", "*.css", "*.ts", "*.mts", "*.js", "*.json", "*.yml", "*.yaml", "*.html",
        "*.txt", "*.svg")
CONFIG = """export default {{
  plugins: [{{
    name: 'installed-slidev', enforce: 'post',
    config: () => ({{ cacheDir: '{cache}', server: {{ fs: {{ allow: ['{modules}', '{own}'] }} }} }}),
  }}],
}}
"""


# Returns: The deck to open, in working copy ``ws``: the task's "deck:" line, slides.md, or the only
#   Markdown file there; slides.md when there is none.
# Errors: ValueError when the task names one that is not there, or several could be meant.
def deck(ws: Path, text: str) -> str:
    named = re.search(r"^\s*deck\s*:\s*(\S.*?)\s*$", text, re.MULTILINE | re.IGNORECASE)
    if named:
        at = (ws / named.group(1)).resolve()
        if ws.resolve() not in at.parents or not at.is_file():
            raise ValueError(f"there is no deck {named.group(1)} in the working copy")
        return at.relative_to(ws.resolve()).as_posix()
    if (ws / "slides.md").is_file():
        return "slides.md"
    found = sorted(p.name for p in ws.glob("*.md") if p.is_file()
                   and p.name.lower() not in ("readme.md", "changelog.md", "contributing.md"))
    if len(found) > 1:
        raise ValueError("the working copy has several decks: name one on a line of its own, such "
                         f"as deck: {found[0]} (there are {', '.join(found)})")
    return found[0] if found else "slides.md"


class _Runner:

    # Returns: The launch of Slidev's live server on the deck, its page in front of it.
    # Errors: ValueError off Linux, for a deck that is not there, or an option Haskap sets.
    def prepare(self, ctx):
        port = page.free(PORT)
        env = page.own_env(ctx)
        modules = ctx.install_dir.resolve() / "node_modules"
        task = ctx.inputs.get("task")
        name = deck(ctx.workspace, Path(task).read_text(encoding="utf-8") if task else "")
        at = ctx.workspace / name
        if not at.exists():
            page.first(ctx.workspace, name, (modules / "@slidev" / "cli" / "template.md").read_bytes())
        config = [at.parent / f"vite.config.{e}" for e in ("ts", "mts", "js", "mjs")]
        if not any(c.exists() for c in config):
            page.make(ctx, config[1], CONFIG.format(cache=ctx.scratch / "vite", modules=modules,
                                                    own=ctx.scratch / "own"))
        # (Slidev writes its own working files under the project's node_modules.)
        (ctx.scratch / "own").mkdir(exist_ok=True)
        page.make(ctx, ctx.workspace / "node_modules", to=ctx.scratch / "own")
        argv = [ctx.scratch / "tools" / "slidev", name, "--port", page.behind(port),
                *scanner.task_options(ctx, "slidev", REFUSED)]
        return page.plan(ctx, page.command(ctx, argv, port=port, name="Slidev", edit=EDIT),
                         env, hidden=(page.behind(port),))

    # Returns: Complete when the person pressed Done.
    def interpret(self, ctx, returncode, outputs, problems):
        return page.interpret(returncode, outputs, problems, "Slidev")

    # Takes away what stood beside the deck only for the run.
    def ended(self, ctx):
        page.ended(ctx)


RUNNER = _Runner()
