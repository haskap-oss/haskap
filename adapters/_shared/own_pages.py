# adapters/_shared/own_pages.py
# Purpose: What the coding agents' own web pages (OpenCode's, Qwen Code's Web Shell) share: the shell a terminal
#   in such a page opens.
# Used by: adapters/opencode_adapter/own_runs.py, adapters/qwen_code_adapter/own_runs.py;
#   tests/entries/test_opencode_web.py, test_qwen_web.py.

from __future__ import annotations

import shlex
from pathlib import Path


# Writes the shell a page's terminal opens in ``folder`` (to be sealed): bash, started by Haskap's checked
#   ``server``, so it holds no grant and every program typed there is checked as it starts. (Without job
#   control: that check stops each program for a moment, which bash takes for Ctrl-Z; bash turns it off
#   only once it has read its start file, so it is said at its prompt.) ``lines``: the
#   program a command line (-c) given to it goes to instead.
# Returns: The program.
def terminal_shell(folder: Path, server: Path, lines: Path | None = None) -> Path:
    from adapters._shared import host_agents

    start = Path(folder) / "page-terminal.rc"
    start.write_text("[ -r /etc/bash.bashrc ] && . /etc/bash.bashrc\n"
                     "PROMPT_COMMAND='set +m'\n", encoding="utf-8")
    line = shlex.join(["exec", "/bin/bash", "--rcfile", str(start), "-i"])
    given = f'for a in "$@"; do [ "$a" = -c ] && exec {shlex.quote(str(lines))} "$@"; done\n' if lines else ""
    return host_agents.safe_write_program(
        Path(folder) / "page-terminal",
        f"#!/bin/sh\n# Written by Haskap (adapters/_shared/own_pages.py).\n{given}"
        f"exec {shlex.join([str(server), '-c', line])}\n")
