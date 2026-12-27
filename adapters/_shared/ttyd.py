# adapters/_shared/ttyd.py
# Purpose: The pinned ttyd (tsl0922/ttyd, a terminal served over a WebSocket) as a program a
#   jail can run: on Linux a copy of an installation's pinned file in the run's scratch,
#   executable (a downloaded file is kept as a plain one); on Windows, where a file needs no such
#   mark, the pinned file itself. Its Windows build names the pipes of each session's
#   pseudo-console \\.\pipe\ttyd-term-..., which an entry that runs it asks for in its manifest
#   (sandbox.windows_pipes), and cuts the command line it starts at 255 characters, so there it
#   is given one short program (windows_command).
# Used by: adapters/_shared/terminal.py (Linux); on Windows, where that terminal does not open,
#   adapters/mini_swe_agent_adapter/runner.py (its inspector) and adapters/mutmut_adapter/runner.py
#   (its browse entry point); tests/entries/test_ttyd.py.

from __future__ import annotations

import shutil
import sys
from pathlib import Path


# Returns: The program's name on this platform (ttyd.exe on Windows).
def name() -> str:
    return "ttyd.exe" if sys.platform == "win32" else "ttyd"


# Returns: ``pinned`` (an installation's ttyd) as a program a jail can run: copied to ``dest``,
#   executable; on Windows ``pinned``.
def runnable(pinned: Path, dest: Path) -> Path:
    if sys.platform == "win32":
        return pinned
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(pinned, dest)
    dest.chmod(0o755)
    return dest


# Returns: On Windows the program ``exe`` (written from Haskap's launcher,
#   harness/platform/windows/windows_launcher.py) that runs Python module or script ``target`` under
#   ``python`` as ``args`` (its sys.argv[1:]; sys.argv[0] is ``target``, or ``called``).
def windows_command(exe: Path, python: Path, target: str, args: tuple[str, ...],
                    called: str = "") -> Path:
    from harness.platform.windows import windows_launcher

    run = "run_path" if target.endswith(".py") else "run_module"
    extra = "" if run == "run_path" else ", alter_sys=True"
    # (The launcher runs Python isolated; the places PYTHONPATH names are put back.)
    source = ("import os, runpy, sys\n"
              "sys.path[:0] = [p for p in os.environ.get('PYTHONPATH', '').split(os.pathsep) if p]\n"
              f"sys.argv = {[called or target, *args]!r}\n"
              f"runpy.{run}({target!r}, run_name='__main__'{extra})\n")
    return windows_launcher.write_program(exe, str(python), source, ("-X", "utf8"))
