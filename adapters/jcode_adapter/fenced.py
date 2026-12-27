# adapters/jcode_adapter/fenced.py
# Purpose: Keeps what jcode's own screen holds (the person's Nari Labs key, the word that opens this
#   computer's microphone) to the screen's process alone. jcode is two programs of the same file: the
#   screen, which hears the person, and its server, whose tools its model works with, one of which
#   reads any file, /proc too. So here:
#   * jcode's server, which the screen starts from jcode's own place for it (its "shared-server"
#     build channel, crates/jcode-build-support/src/paths.rs), is started there by Haskap's
#     shim/haskap_jcode_server.py: the pinned program, without the key, with a word of its own that opens
#     nothing but its Jev decisions, and in a Landlock domain in which it cannot read the screen's
#     memory or environment;
#   * every other program the screen starts by its name (git, a clipboard's, the shell of a line
#     typed after "!") is found in one folder, whose every program is Haskap's: it starts the real one
#     without the key and the words, in a domain of its own (injail/tool_shell.py).
#   Both folders are sealed: nothing in the run can change them.
# Used by: adapters/jcode_adapter/runner.py.

from __future__ import annotations

import os
import shlex
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHARED = HERE.parent / "_shared" / "injail"
PROGRAMS = "screen-bin"
KEY = "NARI_API_KEY"


# Writes both: in ``home`` (jcode's) what starts its server, the pinned ``program``; in ``tools`` the folder
# of the screen's programs, which finds the real ones on ``path`` (Haskap's own first, in ``own``, which
# keep the word).
# Returns: (the folder the screen finds its programs in, the folder of ``home`` to seal).
def write(home: Path, tools: Path, program: Path, path: str, own: Path) -> tuple[Path, Path]:
    from adapters._shared import host_agents
    from adapters._shared.injail import helper_bin

    said = "# Written by Haskap (adapters/jcode_adapter/fenced.py)."
    builds = Path(home) / "builds"
    server = builds / "shared-server" / "jcode"
    host_agents.safe_write_program(server, "\n".join([
        "#!/bin/sh", said,
        "exec " + shlex.join(["/usr/bin/python3", "-I", str(HERE / "shim" / "haskap_jcode_server.py"),
                              path, str(program)]) + ' "$@"']) + "\n")
    # (As old as the program it starts: jcode would take a newer one for an update of itself.)
    then = Path(program).stat().st_mtime_ns
    os.utime(server, ns=(then, then))
    for name in ("shared-server-version", "current-version"):
        (builds / name).write_text("haskap\n", encoding="utf-8")
    folder = Path(tools) / PROGRAMS
    starter = host_agents.safe_write_program(folder / "haskap-start", "\n".join([
        "#!/bin/sh", said,
        "name=${0##*/}",
        f"unset {KEY}",
        f"export PATH={shlex.quote(path)}",
        f'[ -x {shlex.quote(str(own))}/"$name" ] && exec {shlex.quote(str(own))}/"$name" "$@"',
        f'exec {helper_bin.command(SHARED / "tool_shell.py")} /usr/bin/env -- "$name" "$@"']) + "\n")
    names = {n for d in path.split(":") if os.path.isdir(d) for n in os.listdir(d)}
    for name in names - {starter.name}:
        (folder / name).symlink_to(starter.name)
    return folder, builds
