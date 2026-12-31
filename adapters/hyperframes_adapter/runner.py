# adapters/hyperframes_adapter/runner.py
# Purpose: How Haskap starts HyperFrames' own Studio for the person (entry point "studio"): the
#   composition in the working copy open in the run's live preview (`hyperframes preview`, the
#   Studio its CLI carries), with its timeline, inspector and code editor, which write the
#   composition's files, and its own render, whose videos stand in the project's renders/. The
#   project is the folder the task names ("project: video"), else the one that holds an index.html;
#   with none, HyperFrames' own blank composition (`hyperframes init`) in video/. More options of
#   `hyperframes preview` go on a "hyperframes:" line. Its video-making entry point runs on a host
#   agent, not here.
# Used by: harness.entries.run (loaded from this file as RUNNER);
#   tests/entries/test_hyperframes_pack.py.

from __future__ import annotations

import re
from pathlib import Path

from adapters._shared import page, scanner
from adapters._shared.injail import plain_file

# The Studio's usual port.
PORT = 3002
# What Haskap sets for the run, and the options that do something other than show the Studio.
REFUSED = ("--port", "--open", "--no-open", "--foreground", "--background", "--status", "--stop",
           "--list", "--kill-all", "--selection", "--context", "--json", "--browser-path",
           "--user-data-dir", "--remote-debugging-port", "--force-new", "--help")
# Starts a blank composition in the folder $2 with the program $1, then the Studio.
BLANK = '"$1" init "$2" --non-interactive --example blank --skip-skills && shift 2 && exec "$@"'


# Returns: The project's folder in working copy ``ws``: the task's "project:" line, or the one that
#   holds an index.html (the working copy itself first); "" when there is none.
# Errors: ValueError when the task names one that is not there, or several could be meant.
def project(ws: Path, text: str) -> str:
    # Returns: Whether file ``p`` is a composition.
    def composed(p: Path) -> bool:
        try:
            return "data-composition-id" in plain_file.read_text(p, errors="replace", within=ws)
        except OSError:
            return False

    named = re.search(r"^\s*project\s*:\s*(\S.*?)\s*$", text, re.MULTILINE | re.IGNORECASE)
    if named:
        at = (ws / named.group(1)).resolve()
        if ws.resolve() not in (at, *at.parents) or not (at / "index.html").is_file():
            raise ValueError(f"there is no composition (index.html) in {named.group(1)}")
        return at.relative_to(ws.resolve()).as_posix()
    if (ws / "index.html").is_file():
        return "."
    found = sorted(p.parent.relative_to(ws).as_posix() for d in ("*", "*/*")
                   for p in ws.glob(f"{d}/index.html") if "node_modules" not in p.parts and composed(p))
    if len(found) > 1:
        raise ValueError("the working copy has several compositions: name one on a line of its "
                         f"own, such as project: {found[0]} (there are {', '.join(found)})")
    return found[0] if found else ""


class _Runner:

    # Returns: The launch of the Studio on the project, its page in front of it.
    # Errors: ValueError off Linux, for a project that is not there, or an option Haskap sets.
    def prepare(self, ctx):
        port = page.free(PORT)
        env = page.own_env(ctx)
        tools = ctx.scratch / "tools"
        for name, program in (("BROWSER", "chromium"), ("FFMPEG", "ffmpeg"),
                              ("FFPROBE", "ffprobe")):
            env[f"HYPERFRAMES_{name}_PATH"] = str((tools / program).resolve())
        task = ctx.inputs.get("task")
        at = project(ctx.workspace, Path(task).read_text(encoding="utf-8") if task else "")
        # (What the Studio draws for itself: its thumbnails and the pages it previews.)
        for own in (".thumbnails", ".hyperframes/preview", ".hyperframes/video-state-lock"):
            page.passing(ctx, ctx.workspace / (at or "video") / own)
        argv = [tools / "hyperframes", "preview", at or "video", "--port", page.behind(port),
                "--foreground", "--no-open",
                *scanner.task_options(ctx, "hyperframes", REFUSED)]
        if not at:
            argv = ["/bin/sh", "-c", BLANK, "sh", tools / "hyperframes", "video", *argv]
        return page.plan(ctx, page.command(ctx, argv, port=port, name="HyperFrames"), env,
                         hidden=(page.behind(port),))

    # Returns: Complete when the person pressed Done.
    def interpret(self, ctx, returncode, outputs, problems):
        return page.interpret(returncode, outputs, problems, "HyperFrames")

    # Takes away what the Studio drew only for itself.
    def ended(self, ctx):
        page.ended(ctx)


RUNNER = _Runner()
