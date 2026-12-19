# tests/native_runtime/test_shell_argv.py
# Purpose: Checks how a person's command line is started (harness.runtime.untrusted.shell_argv):
#   on Linux and macOS by /bin/sh; on Windows by cmd.exe, except a command that is only a program
#   named by its full path and its arguments, which is started directly (cmd.exe in Windows'
#   sandbox starts no program named by a full path), and that one really runs in the sandbox.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import sys

import pytest

from harness.runtime import untrusted

WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="Windows' cmd.exe")


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX shell")
def test_a_command_is_the_posix_shells_elsewhere():
    assert untrusted.shell_argv("pytest -q && echo ok") == ["/bin/sh", "-c", "pytest -q && echo ok"]


@WINDOWS
def test_a_program_named_by_its_full_path_is_started_directly_and_anything_else_by_cmd(tmp_path):
    py = sys.executable
    assert untrusted.shell_argv(f'"{py}" -m pytest -k "a or b"') == [py, "-m", "pytest", "-k",
                                                                      "a or b"]
    batch = tmp_path / "t.cmd"
    batch.write_text("@echo hi\r\n", encoding="utf-8")
    for line in ("pytest -q",                                # found on PATH by cmd.exe
                 f'"{py}" -m pytest && echo done',           # cmd.exe's own operator
                 f'"{py}" -c "print(1)" > out.txt',          # its redirection
                 f'"{py}" -c "import os; print(os.environ[%PATH%])"',
                 f'"{batch}"',                               # a batch file is cmd.exe's
                 f'"{tmp_path / "missing.exe"}" -q'):        # no such program
        argv = untrusted.shell_argv(line)
        assert os.path.basename(argv[0]).lower() == "cmd.exe" and argv[1:4] == ["/d", "/s", "/c"]
        assert argv[4] == line


@WINDOWS
def test_a_program_named_by_its_full_path_runs_in_the_sandbox(tmp_path):
    from harness.runtime import windows_jail

    if windows_jail.problem():
        pytest.skip(f"Windows' sandbox does not work here: {windows_jail.problem()}")
    done = untrusted.run(f'"{sys.executable}" -c "print(6 * 7)"', kind=untrusted.PROBES,
                         cwd=tmp_path, timeout=120)
    assert done.returncode == 0 and done.stdout.strip() == "42", (done.stdout, done.stderr)
