# adapters/auto_editor_adapter/runner.py
# Purpose: How Haskap starts auto-editor as a catalog entry (its project's own pinned release
#   build, unmodified) and reads how it ended. Everything is set through its documented
#   options: the one video given, read-only; the edited video written to the outputs folder
#   as edited.mp4; nothing opened afterwards; no progress bar; only the settings the task
#   names (margin, edit, silent speed), each checked to be a value and never an option.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import re
from pathlib import Path

from adapters._shared import scanner
from harness.entries.contract import Outcome

OUTPUT = "edited.mp4"
VIDEO_SUFFIXES = frozenset({".mp4", ".mov", ".mkv", ".webm", ".m4v"})
# Each setting the task may name: its option, and the form its value must have (letters,
# digits and the punctuation its own syntax uses; never a leading "-", so never an option).
SETTINGS = {
    "margin": ("--margin", re.compile(r"[0-9][0-9.]*(?:s|sec|ms)?(?:,[0-9][0-9.]*(?:s|sec|ms)?)?")),
    "edit": ("--edit", re.compile(r"[a-z(][a-zA-Z0-9:=.,%()\- ]{0,120}")),
    "silent-speed": ("--when-inactive", re.compile(r"[0-9]+(?:\.[0-9]+)?")),
}


# Returns: [(option, value), ...] from the task's settings lines ("name: value"), in the
#   order given.
# Errors: ValueError naming a setting it does not take, or a value of the wrong form.
def settings(text: str) -> list[tuple[str, str]]:
    out = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, value = line.partition(":")
        name, value = name.strip().lower(), value.strip()
        if not sep or name not in SETTINGS:
            raise ValueError(f"auto-editor takes only the settings {', '.join(SETTINGS)} "
                             f"(one per line, as 'name: value'); not {line[:80]!r}")
        option, form = SETTINGS[name]
        if not form.fullmatch(value):
            raise ValueError(f"{name}: {value[:80]!r} is not a value it takes")
        out.append((option, f"speed:{value}" if name == "silent-speed" else value))
    return out


# Returns: The one video to edit: the media input (a file, or a folder holding exactly one
#   video), else the one video in the working copy.
# Errors: ValueError when there is none, or more than one.
def video(ctx) -> Path:
    given = ctx.inputs.get("media")
    if given is not None and Path(given).is_file():
        found = [Path(given)]
    else:
        folder = Path(given) if given is not None else ctx.workspace
        found = sorted(p for p in folder.rglob("*") if p.is_file()
                       and p.suffix.lower() in VIDEO_SUFFIXES and not p.is_symlink())
    found = [p for p in found if p.suffix.lower() in VIDEO_SUFFIXES]
    if len(found) != 1:
        raise ValueError("auto-editor edits one video (MP4, MOV, MKV or WebM); "
                         + (f"{len(found)} were given" if found else "none was given"))
    return found[0]


class _Runner:

    def prepare(self, ctx):
        src = video(ctx)
        task = ctx.inputs.get("task")
        chosen = settings(Path(task).read_text(encoding="utf-8")) if task is not None else []
        argv = [scanner.program(ctx), str(src), "--no-open", "--progress", "none",
                "-o", str(ctx.outputs_dir / OUTPUT)]
        for option, value in chosen:
            argv += [option, value]
        ro = [src] if not src.is_relative_to(ctx.workspace) else []
        return scanner.plan(ctx, argv, scanner.env(ctx), ro=ro, chdir=ctx.scratch)

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode != 0:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"auto-editor exited with status {returncode}.")
        if problems:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail="auto-editor ran but its edited video is not usable.")
        size = (ctx.outputs_dir / OUTPUT).stat().st_size
        return Outcome(status="completed", outputs=outputs,
                       detail=f"auto-editor wrote the edited video ({size:,} bytes).")


RUNNER = _Runner()
