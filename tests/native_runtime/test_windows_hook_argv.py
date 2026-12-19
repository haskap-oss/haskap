# tests/native_runtime/test_windows_hook_argv.py
# Purpose: Checks that a hook Haskap gives in PowerShell on Windows (adapters/_shared/injail/
#   claude_settings.windows_hook: a project's own Claude Code hooks, a plugin's) reaches its
#   program with every argument whole, in Windows PowerShell 5.1 and in the pinned PowerShell 7:
#   an argument holding a double quote (a hook's own shell line), an empty one, or one ending in
#   a backslash after a space goes through windows_argv.py (that argument alone encoded), which
#   starts the program with them, its input and exit status passed through; the rest are given
#   to the program directly.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from adapters._shared.injail import claude_settings, windows_argv

# Arguments every PowerShell passes whole, and ones Windows PowerShell 5.1 would not.
WHOLE = ["plain", r"C:\a b", "line1\nline2", "it's"]
SPLIT = ["""sh -c 'SECRET="${X:-$Y}"; BODY=$(cat); printf "%s" "$BODY" | awk "{print \\$2}"'""",
         "", '"', 'a\\"b', 'C:\\a b\\', 'q"x y"']
# A program that prints its arguments and input as JSON, and exits 3.
ECHO = ("import json, sys; print(json.dumps([sys.argv[1:], sys.stdin.read()])); sys.exit(3)")


# Its arguments are given to the program directly when every PowerShell passes them whole, else
# through windows_argv.py, started by the program when it is Python: only the arguments
# PowerShell would change are words it decodes, so the hook still names what it runs.
def test_only_arguments_powershell_would_change_go_through_windows_argv():
    direct = claude_settings.windows_hook(["C:/bin/busybox.exe", "sh", "-c", "echo it's"])
    assert "windows_argv" not in direct and "'echo it''s'" in direct
    for arg in SPLIT:
        line = claude_settings.windows_hook(["C:/py/python.exe", "-I", "x.py", arg])
        word = line.split("'")[-2]
        assert (f"'C:/py/python.exe' '-I' '{claude_settings.WINDOWS_ARGV}' '3' "
                f"'C:/py/python.exe' '-I' 'x.py' '{word}'") in line
        assert windows_argv.decode(["3", "C:/py/python.exe", "-I", "x.py", word]) == [
            "C:/py/python.exe", "-I", "x.py", arg]
    shell = claude_settings.windows_hook(["C:/bin/bash.exe", "-c", 'echo "hi"'])
    assert f"'{sys.executable}' '-I' '{claude_settings.WINDOWS_ARGV}' '2' 'C:/bin/bash.exe' '-c'" \
        in shell


# A place that holds no word of its own, or no program at all, is refused, exiting 2 as a hook
# that failed.
def test_windows_argv_refuses_what_it_did_not_write(capsys):
    assert windows_argv.main(["1", "prog", "plain"]) == 2
    assert windows_argv.main(["5", "prog", windows_argv.encode("x")]) == 2
    assert windows_argv.main(["0"]) == 2
    assert windows_argv.main([]) == 2
    assert "windows_argv" in capsys.readouterr().err


# Each PowerShell a hook runs in on Windows: Windows PowerShell 5.1 and the pinned PowerShell 7.
def _powershells() -> list[str]:
    from harness.runtime import toolchains

    root = os.environ.get("SystemRoot") or r"C:\Windows"
    found = [os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")]
    pinned = toolchains.pwsh()
    return found + ([str(pinned)] if pinned is not None else [])


# In every PowerShell the program gets each argument whole, the hook's input, and its exit status
# is the hook's, whether its arguments go to it directly or through windows_argv.py.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' PowerShell")
@pytest.mark.parametrize("args", [WHOLE, SPLIT, WHOLE + SPLIT])
def test_every_powershell_gives_the_hooks_program_its_arguments_whole(args):
    line = claude_settings.windows_hook([sys.executable, "-c", ECHO, *args])
    for shell in _powershells():
        out = subprocess.run([shell, "-NoProfile", "-Command", line], check=False, input='{"hook": "in"}',
                             capture_output=True, text=True, timeout=120)
        assert out.returncode == 3, (shell, out.stderr)
        assert json.loads(out.stdout) == [args, '{"hook": "in"}'], (shell, out.stderr)
