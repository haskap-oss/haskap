# adapters/strudel_adapter/runner.py
# Purpose: How Haskap starts Strudel's own live editor for the person (entry point "play"): a
#   pattern of the working copy open in the run's live preview (play.mjs: the published
#   @strudel/repl component), played in their own browser and changed while it plays, with its
#   visuals, sliders and MIDI; what is written is saved to the pattern's file. The pattern is the
#   one the task names ("pattern: bass.js"), else pattern.js (the name this entry's agent gives
#   it), else the only .js or .strudel file there; with none, a new pattern.js with one line in it.
#   Its music-making entry point runs on a host agent, not here.
# Used by: harness.entries.run (loaded from this file as RUNNER);
#   tests/entries/test_strudel_pack.py.

from __future__ import annotations

import json
import re
from pathlib import Path

from adapters._shared import page

HERE = Path(__file__).resolve().parent
# The port Strudel's own site is served on when it is run by hand.
PORT = 4321
EDIT = ("*.js", "*.mjs", "*.strudel", "*.txt", "*.md", "*.json", "*.orc", "*.csd")
FIRST = 's("bd hh sd hh")\n'


# Returns: The pattern to open in working copy ``ws``, relative to it (made when there is none).
# Errors: ValueError when the task names one that is not there, or several could be meant.
def pattern(ws: Path, text: str) -> str:
    named = re.search(r"^\s*pattern\s*:\s*(\S.*?)\s*$", text, re.MULTILINE | re.IGNORECASE)
    if named:
        at = (ws / named.group(1)).resolve()
        if ws.resolve() not in at.parents or not at.is_file():
            raise ValueError(f"there is no pattern {named.group(1)} in the working copy")
        return at.relative_to(ws.resolve()).as_posix()
    if (ws / "pattern.js").is_file():
        return "pattern.js"
    found = sorted(p.name for p in ws.iterdir() if p.is_file() and p.suffix in (".js", ".strudel"))
    if len(found) > 1:
        raise ValueError("the working copy has several patterns: name one on a line of its own, "
                         f"such as pattern: {found[0]} (there are {', '.join(found)})")
    if not found:
        (ws / "pattern.js").write_text(FIRST, encoding="utf-8")
    return found[0] if found else "pattern.js"


class _Runner:

    # Returns: The launch of the editor's page server on the pattern, the page in front of it.
    # Errors: ValueError off Linux, or for a pattern that is not there.
    def prepare(self, ctx):
        from harness.ui.words import tr

        port = page.free(PORT)
        env = page.own_env(ctx)
        task = ctx.inputs.get("task")
        name = pattern(ctx.workspace, Path(task).read_text(encoding="utf-8") if task else "")
        words = ctx.scratch / "strudel-words.json"
        words.write_text(json.dumps({**page.words(), "play": tr("Play"), "stop": tr("Stop")}),
                         encoding="utf-8")
        argv = [ctx.scratch / "tools" / "node", HERE / "play.mjs", "--port", page.behind(port),
                "--modules", ctx.install_dir.resolve() / "node_modules", "--pattern", name,
                "--words", words]
        return page.plan(ctx, page.command(ctx, argv, port=port, name="Strudel", edit=EDIT), env,
                         ro=(HERE,), hidden=(page.behind(port),))

    # Returns: Complete when the person pressed Done.
    def interpret(self, ctx, returncode, outputs, problems):
        return page.interpret(returncode, outputs, problems, "Strudel")


RUNNER = _Runner()
