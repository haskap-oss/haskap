# tests/subscriptions/test_search_gate_command.py
# Purpose: Checks the command a runtime runs Haskap's search hook with
#   (search_gate_check.hook_command) and how the start check runs it (run_argv): POSIX
#   quoting, the cmd.exe form the Kimi Code CLI runs on Windows, and the PowerShell form the
#   pinned Codex runs there.
# Used by: pytest (scripts/run_tests.py collects it).
# On Windows both forms are run for real (outside any sandbox): the hook's input reaches the
# program byte for byte, its exit code is the command's, and a program that cannot start fails
# the command rather than letting it pass. The cmd.exe form finds its program on the PATH
# ``cmd_env`` gives, never in the working folder.

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from harness.subscription import search_gate_check as g

ARGS = ["/opt/a b/python3", "-I", "/x/it's here/hook.py", "/g"]


# Checks that every form reads back as the arguments it was made from.
def test_the_command_reads_back_as_its_arguments():
    if sys.platform != "win32":
        assert g.run_argv(g.hook_command(ARGS)) == ARGS
    if sys.platform == "win32":
        # cmd.exe's form: the program by its file name (found on cmd_env's PATH), run as
        # cmd.exe /d /c reads it.
        shell, *flags = g.run_argv(g.hook_command(ARGS, windows_shell="cmd"))
        assert shell.lower().endswith("\\system32\\cmd.exe") and flags[:2] == ["/d", "/c"]
        assert flags[2:] == ["python3", *ARGS[1:]]
        assert g.run_argv(g.hook_command(ARGS)) == g.run_argv(g.hook_command(ARGS, windows_shell="cmd"))
        shell, *flags, command = g.run_argv(g.hook_command(ARGS, windows_shell="powershell"))
        assert shell.lower().endswith("powershell.exe") and flags == ["-NoProfile", "-Command"]
        assert "& '/opt/a b/python3' '-I' '/x/it''s here/hook.py' '/g'" in command
    else:
        # Off Windows the shell named does not matter: a POSIX shell runs it.
        assert g.hook_command(ARGS, windows_shell="powershell") == g.hook_command(ARGS)
    assert g.run_argv("") == []


# Checks the PowerShell form as Codex runs it: stdin passed on unchanged (non-ASCII too),
# the program's exit code kept, and a program that cannot start ending it with 1, not 0.
@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell runs hooks on Windows alone")
def test_the_powershell_form_passes_input_and_exit_codes_and_fails_when_it_cannot_start(tmp_path):
    code = ("import sys; d = sys.stdin.buffer.read(); sys.stdout.write(d.hex()); "
            "sys.exit(int(sys.argv[1]))")
    data = '{"q": "haskap ü"}'.encode()
    for rc in (0, 2, 7):
        argv = g.run_argv(g.hook_command((sys.executable, "-c", code, str(rc)),
                                          windows_shell="powershell"))
        p = subprocess.run(argv, check=False, input=data, capture_output=True, timeout=60, cwd=tmp_path)
        assert p.returncode == rc and bytes.fromhex(p.stdout.decode().strip()) == data
    missing = os.path.join(str(tmp_path), "nonexistent", "python.exe")
    p = subprocess.run(g.run_argv(g.hook_command((missing, "-c", "0"),
                                                 windows_shell="powershell")),
                       check=False, input=data, capture_output=True, timeout=60, cwd=tmp_path)
    assert p.returncode == 1


# Checks the cmd.exe form as the Kimi Code CLI runs it: its program found on cmd_env's PATH,
# stdin passed on unchanged, the exit code kept, a program that cannot be found ending it with
# 1, and a program of that name in the working folder (which the agent can write) never run.
@pytest.mark.skipif(sys.platform != "win32", reason="cmd.exe runs Kimi's hooks on Windows alone")
def test_the_cmd_form_finds_its_program_on_its_path_only_and_passes_input_and_exit_codes(
        tmp_path):
    base = getattr(sys, "_base_executable", "") or sys.executable
    env = {**os.environ, **g.cmd_env(base)}
    assert env["PATH"].split(os.pathsep)[0] == os.path.dirname(base)
    code = ("import sys; d = sys.stdin.buffer.read(); sys.stdout.write(d.hex()); "
            "sys.exit(int(sys.argv[1]))")
    data = '{"q": "haskap ü"}'.encode()
    # A planted program of the hook's name, where cmd.exe would otherwise look first.
    (tmp_path / "python.bat").write_text("@echo planted\r\n@exit /b 0\r\n")
    (tmp_path / "python.cmd").write_text("@echo planted\r\n@exit /b 0\r\n")
    for rc in (0, 2, 7):
        argv = g.run_argv(g.hook_command((base, "-c", code, str(rc))))
        p = subprocess.run(argv, check=False, input=data, capture_output=True, timeout=60,
                           cwd=tmp_path, env=env)
        assert p.returncode == rc and bytes.fromhex(p.stdout.decode().strip()) == data, p
    missing = os.path.join(str(tmp_path), "nonexistent", "python9.exe")
    p = subprocess.run(g.run_argv(g.hook_command((missing, "-c", "0"))), check=False,
                       input=data, capture_output=True, timeout=60, cwd=tmp_path,
                       env={**os.environ, **g.cmd_env(missing)})
    assert p.returncode == 1 and b"planted" not in p.stdout
    planted = os.path.join(str(tmp_path), "elsewhere", "python")
    p = subprocess.run(g.run_argv(g.hook_command((planted, "-c", "0"))), check=False,
                       capture_output=True, timeout=60, cwd=tmp_path,
                       env={**os.environ, **g.cmd_env(planted)})
    assert b"planted" not in p.stdout and p.returncode != 0
