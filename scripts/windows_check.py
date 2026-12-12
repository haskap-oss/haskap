# scripts/windows_check.py
# Purpose: The native Windows check, run by a person on a real Windows 10 (1809+) or 11 PC from
#   a Haskap checkout: the sandbox's readiness controls (harness.runtime.windows_sandbox
#   .available: an AppContainer that reads nothing it was not given, writes nothing it may only
#   read, reaches no network, and whose job ends everything it started), then one real jail
#   built from a JailSpec (harness.runtime.windows_jail) and started by Haskap's launcher
#   (harness.runtime.windows_launch): a program that reads a granted folder, writes its own
#   home, and fails to read this user's real home. Needs no administrator and changes nothing
#   it does not undo. Prints one line per check and exits 0 only when all pass.
# Used by: a person (TO-DO.md, section 8, "Windows").
#
#   py -3.12 scripts\windows_check.py

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PROGRAM = r"""
import os, sys, pathlib
home = os.environ["USERPROFILE"]
pathlib.Path(home, "w.txt").write_text("ok")
print("granted:", pathlib.Path(sys.argv[1], "in.txt").read_text())
try:
    os.listdir(sys.argv[2])
    print("REAL HOME READABLE")
except OSError:
    print("real home hidden")
"""


def main() -> int:
    if sys.platform != "win32":
        print("Run this on Windows.")
        return 2
    from harness.runtime import jail, windows_jail, windows_sandbox

    ok, why = windows_sandbox.available()
    print(f"[{'ok' if ok else 'FAIL'}] readiness controls" + ("" if ok else f": {why}"))
    with tempfile.TemporaryDirectory() as d:
        src = Path(d) / "src"
        src.mkdir()
        (src / "in.txt").write_text("hello", encoding="utf-8")
        (src / "p.py").write_text(PROGRAM, encoding="utf-8")
        layout = jail.JailSpec(chdir=src, mounts=(jail.ro(src),))
        made = windows_jail.build(layout, [sys.executable, "-I", str(src / "p.py"), str(src),
                                           os.path.expanduser("~")])
        try:
            made.write_plan(None)
            # The launcher needs only Windows' own names; nothing of this shell's environment.
            env = {k: os.environ[k] for k in ("SystemRoot", "windir", "LOCALAPPDATA", "TEMP",
                                               "TMP") if k in os.environ}
            got = subprocess.run(made.argv, capture_output=True, text=True, timeout=120,
                                 check=False, env=env)
            out = got.stdout + got.stderr
            good = (got.returncode == 0 and "granted: hello" in out
                    and "real home hidden" in out)
            print(f"[{'ok' if good else 'FAIL'}] a jail from a JailSpec (exit "
                  f"{got.returncode}):\n{out.strip()}")
        finally:
            made.close()
    return 0 if ok and good else 1


if __name__ == "__main__":
    sys.exit(main())
