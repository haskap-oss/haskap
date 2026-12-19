# harness/runtime/windows_launcher.py
# Purpose: Windows programs Haskap writes for a run, where a program found by name must be an
#   .exe: a #! script is not one, and a batch file is never a jail's program (CVE-2024-24576).
#   Each is distlib's launcher (t64.exe, pinned in config/toolchains.yaml windows_launcher and
#   installed with BusyBox: harness.runtime.toolchains.windows_launcher) followed by a #! line
#   naming a Python and a zip archive whose __main__.py that Python runs, the program's own path
#   as sys.argv[0] and the arguments it was given after it, as pip's console scripts are made:
#   * write_program(): a program that runs the given Python source;
#   * write_command(): a program that runs a fixed command line followed by its own arguments,
#     with its standard streams, and exits with that command's status (a #! script's
#     interpreter and the script: BusyBox's sh and a wrapper host_agents wrote); with
#     ``private``, first closed to every other program of its jail but for watching it
#     (confine.protect_process, carried in its archive), as one holding the run's grant in its
#     environment must be: a Windows process of a container may otherwise read every other's
#     memory.
#   The launcher waits for the Python it starts and exits with its status; its job object ends
#   that Python (and what it started) when the launcher itself is ended.
# Used by: adapters/_shared/host_agents.py (an orchestrator's host agents on Windows),
#   adapters/codex_security_adapter/runner.py (CODEX_CLI_PATH), harness.entries.packs (a pack
#   tool that is a #! script); tests/native_runtime/test_windows_launcher_programs.py.

from __future__ import annotations

import io
import os
import zipfile
from pathlib import Path

# The longest #! line distlib's launcher reads (its buffer is 256 bytes with the "#!" and the line
# end; a longer one fails at start).
MAX_SHEBANG = 250


class LauncherMissing(RuntimeError):
    """The pinned Windows launcher is not installed (setup installs it with BusyBox)."""


# Returns: The pinned launcher's bytes.
# Errors: LauncherMissing when it is not installed as pinned.
def launcher_bytes() -> bytes:
    from harness.runtime import toolchains

    exe = toolchains.windows_launcher()
    if exe is None:
        raise LauncherMissing("Haskap's Windows launcher (distlib's t64.exe) is not installed: "
                              ".\\setup.ps1 install busybox installs it")
    return exe.read_bytes()


# Returns: ``source`` as the zip archive a launcher's Python runs (its __main__.py), with
#   ``modules`` ({file name: text}) beside it, which it imports from there (Python puts the
#   archive it runs first on its path, -I or not).
def _archive(source: str, modules: dict[str, str] | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        z.writestr("__main__.py", source)
        for name, text in (modules or {}).items():
            z.writestr(name, text)
    return buf.getvalue()


# Writes ``exe`` (its folder made; an earlier file replaced): the launcher, a #! line running
# ``python`` with -I (and ``options``), and ``source`` as its __main__.py. Written to a file of its
# own first, then renamed into place, so a program running from the old one is never half-changed.
# ``modules`` are carried beside it (_archive).
# Returns: ``exe``.
# Errors: ValueError for a #! line longer than the launcher reads; LauncherMissing; OSError.
def write_program(exe: Path, python: str, source: str, options: tuple[str, ...] = (),
                  modules: dict[str, str] | None = None) -> Path:
    import subprocess

    shebang = "#!" + subprocess.list2cmdline([str(python), "-I", *options])
    if len(shebang) > MAX_SHEBANG:
        raise ValueError(f"{python} is too long a path for a Windows launcher's #! line "
                         f"({len(shebang)} of at most {MAX_SHEBANG} characters)")
    exe = Path(exe)
    exe.parent.mkdir(parents=True, exist_ok=True)
    tmp = exe.with_name(f".{exe.name}.haskap-new")
    tmp.unlink(missing_ok=True)
    tmp.write_bytes(launcher_bytes() + shebang.encode("utf-8") + b"\r\n"
                    + _archive(source, modules))
    os.replace(tmp, exe)
    return exe


# The __main__.py of write_command: COMMAND, then the program's own arguments.
_COMMAND_MAIN = '''\
# Written by Haskap (harness/runtime/windows_launcher.py): runs its command with this program's
# arguments after it, and exits with the command's status.
import subprocess
import sys

COMMAND = {command!r}
{protect}try:
    sys.exit(subprocess.call([*COMMAND, *sys.argv[1:]]))
except KeyboardInterrupt:
    sys.exit(130)
'''


# What a ``private`` command program does first: closes itself to every other program of its
# jail, or ends without running its command. They may still watch it, none read it
# (``observable``): BusyBox's sh, a wrapper's command, waits at its exec for the program it runs
# only while it can ask about its parent, and else ends at once, leaving that program running.
_PROTECT = '''\
import confine

if not confine.protect_process(observable=True):
    sys.exit("Haskap could not close this program to the other programs of its jail, which "
             "could read what it holds; nothing was run.")
'''
# The module that does it (adapters/_shared/injail/confine.py), carried in the program's archive.
CONFINE = Path(__file__).resolve().parents[2] / "adapters" / "_shared" / "injail" / "confine.py"


# Writes ``exe``: a program that runs ``command`` followed by its own arguments (on ``python``),
# and exits with its status; with ``private``, closed to its jail's other programs first.
# Returns: ``exe``.
# Errors: as write_program; ValueError for an empty command.
def write_command(exe: Path, command: list[str], python: str, *, private: bool = False) -> Path:
    if not command:
        raise ValueError("a launcher needs a command to run")
    source = _COMMAND_MAIN.format(command=[str(c) for c in command],
                                  protect=_PROTECT if private else "")
    modules = {"confine.py": CONFINE.read_text(encoding="utf-8")} if private else None
    return write_program(exe, python, source, modules=modules)
