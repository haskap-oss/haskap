# tests/native_runtime/test_windows_terminal.py
# Purpose: A Windows jail's own terminal (harness.runtime.windows_terminal, the mount
#   windows_jail.TERMINAL_MOUNT): its program has a real console, what is sent to the launcher is
#   typed there and never shown back, and what it draws is read as the lines a person would see;
#   with the internet a vendor's sign-in has (INTERNET_MOUNT) its container holds that one
#   capability, and no jail has both it and Haskap's way out.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness.runtime import windows_terminal as wt

windows = pytest.mark.skipif(sys.platform != "win32", reason="a Windows console")


def test_what_a_console_draws_is_read_as_lines():
    w = wt.Words()
    assert w.take(b"\x1b[?25l\x1b[2J\x1b[m\x1b[HOne\x1b[4Ctwo\x1b[3;1Hthree\x1b[K\r\nfour") == \
        "One    two\nthree\r\nfour"
    # A move to the row it is on is no new line; a title is never shown.
    assert w.take(b"\x1b]0;a title\x07\x1b[4;5H five") == " five"
    # A sequence or a character cut in two waits for its other part.
    assert w.take(b"six\x1b[") == "six" and w.take(b"7;1H") == "\n"
    assert w.take("é".encode()[:1]) == "" and w.take("é".encode()[1:]) == "é"


ASKS = r'''
import ctypes, sys
from ctypes import wintypes as w
k, a = ctypes.WinDLL("kernel32"), ctypes.WinDLL("advapi32")
k.GetCurrentProcess.restype = w.HANDLE
token, size = w.HANDLE(), w.DWORD()
a.OpenProcessToken(w.HANDLE(k.GetCurrentProcess()), 8, ctypes.byref(token))
held = ctypes.create_string_buffer(4096)
a.GetTokenInformation(token, 30, held, 4096, ctypes.byref(size))
print("terminal", sys.stdin.isatty(), sys.stdout.isatty(), flush=True)
print("capabilities", int.from_bytes(held.raw[:4], "little"), flush=True)
print("https://vendor.example/device?" + "c" * 200, flush=True)
got = input("Your code: ")
print("length", len(got), flush=True)
sys.exit(7)
'''


# Returns: (what the program of a jail given ``more`` printed as lines, its exit code), the
#   answer "hunter2" typed at its question.
def _asked(work: Path, more) -> tuple[list[str], int]:
    from harness.runtime import jail, windows_jail

    if windows_jail.problem():
        pytest.skip(windows_jail.problem())
    exe = getattr(sys, "_base_executable", None) or sys.executable
    (work / "asks.py").write_text(ASKS, encoding="utf-8")
    spec = jail.JailSpec(chdir=work, mounts=(jail.rw(work), jail.ro(Path(sys.base_prefix)),
                                             jail.ro(Path(exe).parent), *more))
    argv = jail.argv(spec, [exe, "-I", str(work / "asks.py")], missing=OSError("no sandbox"))
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
    words, text, answered = wt.Words(), "", False
    while data := proc.stdout.read1(4096):
        text += words.take(data)
        if "Your code:" in text and not answered:
            answered = True
            proc.stdin.write(b"hunter2\r")
            proc.stdin.flush()
    proc.stdin.close()
    return [line.strip() for line in text.replace("\r", "\n").splitlines()], proc.wait()


@windows
def test_a_jails_program_has_a_terminal_whose_answers_are_never_shown(tmp_path):
    from harness.runtime import windows_jail

    lines, code = _asked(tmp_path, [(windows_jail.TERMINAL_MOUNT,), (windows_jail.INTERNET_MOUNT,)])
    assert code == 7, lines
    assert "terminal True True" in lines and "capabilities 1" in lines, lines
    # A web address is never broken over two lines.
    assert "https://vendor.example/device?" + "c" * 200 in lines, lines
    assert any(line.endswith("length 7") for line in lines), lines
    assert "hunter2" not in "\n".join(lines)


@windows
def test_no_jail_has_the_internet_beside_haskaps_way_out(tmp_path):
    from harness.runtime import jail, windows_jail
    from harness.runtime.confine_check import ConfinementRefused

    if windows_jail.problem():
        pytest.skip(windows_jail.problem())
    made = windows_jail.build(jail.JailSpec(chdir=tmp_path, mounts=(
        jail.rw(tmp_path), (windows_jail.INTERNET_MOUNT,))), [sys.executable])
    try:
        assert made.plan["capabilities"] == ["internet"] and "terminal" not in made.plan
        for bad in ({"forward": {"port": 1}}, {"serves": [{"port": 1}]},
                    {"capabilities": ["internet", "camera"]}):
            with pytest.raises(ConfinementRefused, match="internet|capabilities"):
                windows_jail.checked(made.argv, {**made.plan, **bad}, str(Path.home()),
                                     made.scratch)
    finally:
        made.close()


# A program on a terminal of its own: it has a screen and keys, its working folder and only the
# environment given, and what it printed last is read before its screen ends.
@windows
def test_a_program_is_started_on_a_terminal_of_its_own(tmp_path):
    code = ("import os, sys; print(sys.stdin.isatty(), sys.stdout.isatty(), os.getcwd(), "
            "os.environ['GIVEN'], 'HASKAP_NOT_GIVEN' in os.environ); print('got', input()); "
            "sys.exit(7)")
    env = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "PATH")}
    program = wt.Program([sys.executable, "-I", "-c", code], cwd=str(tmp_path),
                                       env={**env, "GIVEN": "mine"}, columns=400)
    os.write(program.typed, b"typed\r")
    screen = b""
    while data := _read(program.shown):
        screen += data
    said = wt.Words().take(screen)
    assert f"True True {tmp_path} mine False" in said and "got typed" in said
    assert program.wait(10) == 7 and program.returncode == 7


@windows
def test_a_program_windows_cannot_start_is_said_to_be(tmp_path):
    with pytest.raises(OSError):
        wt.Program([str(tmp_path / "none.exe")], cwd=str(tmp_path),
                                 env=dict(os.environ))


# Returns: What is read next from ``fd``, b"" at its end.
def _read(fd: int) -> bytes:
    try:
        return os.read(fd, 4096)
    except OSError:
        return b""
