# adapters/vhs_adapter/runner.py
# Purpose: How Haskap starts `vhs record` for the person (entry point "record"): a shell in a
#   terminal of the run's page (adapters/_shared/terminal.py), in the working copy, where what they
#   type, and how long they wait, becomes a tape. When they leave the shell (exit), VHS writes it to
#   the working copy: the change waiting for their decision, to be played by this entry's agent or
#   edited. The tape is named by the task ("tape: demo.tape", else recording.tape, never over one
#   that is there), its shell by "shell:" (bash, zsh, fish and the others VHS knows, when this
#   computer has it). Linux only: VHS records a pseudo-terminal, and so does the page. Its
#   recording entry point runs on a host agent, not here.
# Used by: harness.entries.run (loaded from this file as RUNNER); tests/entries/test_vhs_pack.py.

from __future__ import annotations

import re
from pathlib import Path

from adapters._shared import page, said, terminal
from harness.entries.contract import Outcome

# `vhs record` writes the tape to its output when the shell ends, and shows the shell on the
# terminal by its other two: $1 is vhs, $2 the shell, $3 the tape. An empty tape is no tape.
RECORD = ('"$1" record --shell "$2" > "$3.new"; code=$?; '
          'if [ -s "$3.new" ]; then mv "$3.new" "$3"; else rm -f "$3.new"; code=${code#0}; '
          'code=${code:-1}; fi; exit "$code"')


# Returns: The value of the task's line ``name``: ("tape: demo.tape"), or ``other``.
def named_in(text: str, name: str, other: str) -> str:
    got = re.search(rf"^\s*{name}\s*:\s*(\S.*?)\s*$", text, re.MULTILINE | re.IGNORECASE)
    return got.group(1) if got else other


# Returns: The tape to write in working copy ``ws``: ``named``, or recording.tape, recording-2.tape...
# Errors: ValueError for a name that is not one of a tape in the working copy, or is taken.
def tape(ws: Path, named: str) -> Path:
    if not named:
        n = 1
        while (at := ws / ("recording.tape" if n == 1 else f"recording-{n}.tape")).exists():
            n += 1
        return at
    at = (ws / named).resolve()
    if ws.resolve() not in at.parents or at.suffix != ".tape" or not at.parent.is_dir():
        raise ValueError(f"the tape is a .tape file of the working copy, not {named}")
    if at.exists():
        raise ValueError(f"there is a tape {named} already: name another")
    return at


class _Runner:

    # Returns: The launch of `vhs record` in a terminal of the run's page.
    # Errors: ValueError off Linux, or for a tape's name that cannot be used.
    def prepare(self, ctx):
        env = page.own_env(ctx)
        task = ctx.inputs.get("task")
        text = Path(task).read_text(encoding="utf-8") if task else ""
        at = tape(ctx.workspace, named_in(text, "tape", ""))
        # (VHS's own program: the `vhs` of its host's PATH only adds its publishing, shim/vhs.py.)
        argv = ["/bin/sh", "-c", RECORD, "sh", ctx.install_dir / "vhs",
                named_in(text, "shell", "bash"), at]
        return said.plan(page.plan(ctx, terminal.command(ctx, argv, "VHS"), env),
                         ["VHS records what you type"], ["VHS wrote the tape"])

    # Returns: Complete when a tape was written.
    def interpret(self, ctx, returncode, outputs, problems):
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs,
                           detail="VHS wrote what you typed to a tape in the working copy.")
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"vhs record exited with status {returncode}.")


RUNNER = _Runner()
