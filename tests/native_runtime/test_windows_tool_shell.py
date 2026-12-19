# tests/native_runtime/test_windows_tool_shell.py
# Purpose: Haskap's tool shell (adapters/_shared/injail/tool_shell.py) on Windows, in a real
#   AppContainer of this PC: the command it starts gets none of the grants HASKAP_CLIENT_ONLY
#   names, and cannot open the tool shell, which still holds them, to read its memory
#   (confine.protect_process), as a process of the same container can by default (the premise:
#   tests/native_runtime/test_windows_grant_guard.py).
# Used by: pytest (scripts/run_tests.py collects it). Runs only on a Windows PC whose sandbox
#   passes its checks.

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
INJAIL = ROOT / "adapters" / "_shared" / "injail"

# The command the tool shell starts: whether it holds the grant, and whether it can open its
# parent (the tool shell) to read its memory (PROCESS_VM_READ | PROCESS_QUERY_INFORMATION).
CHILD = r'''
import ctypes, os, sys
from ctypes import wintypes
k = ctypes.WinDLL("kernel32", use_last_error=True)
k.OpenProcess.restype = wintypes.HANDLE
k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
h = k.OpenProcess(0x0010 | 0x0400, False, os.getppid())
print("grant=" + str("HX_GRANT" in os.environ), "open=" + str(bool(h)))
'''
# What the jail runs: the grant set as a run's agent holds it, then the tool shell with the child,
# both on the base interpreter (a virtual environment's python.exe would start it as a child of
# its own, and the child's parent would be that launcher, not the tool shell).
OUTER = r'''
import os, subprocess, sys
os.environ.update(HX_GRANT="hx-" + "g" * 32, HASKAP_CLIENT_ONLY="HX_GRANT")
py = getattr(sys, "_base_executable", "") or sys.executable
p = subprocess.run([py, "-I", sys.argv[1], py, "-I", sys.argv[2]],
                   capture_output=True, text=True)
print(p.stdout.strip() or p.stderr[-400:], "status=" + str(p.returncode))
'''


# Returns: Why Windows' sandbox cannot run here ("" when it can).
def _sandbox_problem() -> str:
    if sys.platform != "win32":
        return "not Windows"
    from harness.runtime import windows_jail

    return windows_jail.problem()


# The command runs without the grant, and cannot open the tool shell that started it.
@pytest.mark.skipif(bool(_sandbox_problem()), reason="Windows' sandbox does not pass its checks")
def test_the_command_cannot_read_the_tool_shell_that_holds_the_grant(tmp_path):
    from harness.runtime import confine

    progs = tmp_path / "prog"
    progs.mkdir()
    (progs / "child.py").write_text(CHILD, encoding="utf-8")
    (progs / "outer.py").write_text(OUTER, encoding="utf-8")
    work = tmp_path / "w"
    work.mkdir()
    argv = confine.command([sys.executable, "-I", str(progs / "outer.py"),
                            str(INJAIL / "tool_shell.py"), str(progs / "child.py")],
                           [str(work)], readable=[str(progs), str(INJAIL)])
    env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ}
    p = subprocess.run(argv, capture_output=True, text=True, timeout=300, env=env, cwd=work,
                       check=False)
    assert p.returncode == 0, p.stderr[-1500:]
    assert "grant=False open=False status=0" in p.stdout, (p.stdout, p.stderr[-1500:])
