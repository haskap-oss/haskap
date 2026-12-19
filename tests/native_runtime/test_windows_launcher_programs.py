# tests/native_runtime/test_windows_launcher_programs.py
# Purpose: The programs Haskap writes on Windows from distlib's pinned launcher
#   (harness/runtime/windows_launcher.py): its pins (config/toolchains.yaml windows_launcher), and
#   a program that runs a command with its own arguments (a #! script's interpreter: BusyBox's sh)
#   or Python source, found by name, its arguments, standard streams and exit status kept, here and
#   in a real AppContainer of this PC; a private one closed to the other programs of its jail.
# Used by: pytest (scripts/run_tests.py collects it). The programs run only on Windows with the
#   launcher and BusyBox installed (setup installs both).

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from harness.runtime import toolchains, windows_launcher

ROOT = Path(__file__).resolve().parents[2]


def _ready() -> str:
    if sys.platform != "win32":
        return "Windows programs"
    if toolchains.windows_launcher() is None or toolchains.busybox() is None:
        return "the Windows launcher or BusyBox is not installed here"
    return ""


ready = pytest.mark.skipif(bool(_ready()), reason=_ready() or "ready")


def test_the_launcher_is_pinned_by_its_wheel_and_its_own_digest():
    decl = yaml.safe_load((ROOT / "config" / "toolchains.yaml").read_text(encoding="utf-8"))
    pin = decl["windows_launcher"]
    assert pin["url"].endswith("/distlib-0.4.5-py2.py3-none-any.whl")
    assert pin["sha256"] == "5ecb9de421959c555a9c322614685c4584c5875030047663ae54042ffca80a61"
    assert pin["size"] == 474094
    assert pin["win32-x64"]["binary"] == "distlib/t64.exe"
    assert pin["win32-x64"]["binary_sha256"] == (
        "81a618f21cb87db9076134e70388b6e9cb7c2106739011b6a51772d22cae06b7")
    assert pin["win32-x64"]["binary_size"] == 108032
    assert pin["win32-arm64"]["binary"] == "distlib/t64-arm.exe"
    assert pin["win32-arm64"]["binary_sha256"] == (
        "ebc4c06b7d95e74e315419ee7e88e1d0f71e9e9477538c00a93a9ff8c66a6cfc")
    assert pin["win32-arm64"]["binary_size"] == 182784
    # Linux and macOS have none: a #! script runs by name there.
    assert toolchains.resolve(pin, "linux-x64")["unavailable"]


def test_a_python_too_long_for_the_launchers_line_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(windows_launcher, "launcher_bytes", lambda: b"MZ")
    with pytest.raises(ValueError, match="too long"):
        windows_launcher.write_program(tmp_path / "x.exe", "C:\\" + "p" * 300 + "\\python.exe",
                                       "pass")
    with pytest.raises(ValueError, match="needs a command"):
        windows_launcher.write_command(tmp_path / "x.exe", [], sys.executable)


def _script(folder: Path) -> Path:
    script = folder / "hello"
    script.write_text('echo "args: $#"; for a do echo "[$a]"; done; read line; echo "in: $line"; '
                      "exit 7\n", encoding="utf-8")
    return script


@ready
def test_a_command_program_runs_by_name_with_its_arguments_and_status(tmp_path):
    script = _script(tmp_path)
    bin_dir = tmp_path / "bin"
    windows_launcher.write_command(bin_dir / "hello.exe",
                                   [str(toolchains.busybox()), "sh", str(script)],
                                   sys._base_executable)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"}
    # (Found as an orchestrator finds it, shutil.which: CreateProcess looks in its caller's PATH.)
    found = shutil.which("hello", path=env["PATH"])
    assert found.lower().endswith("hello.exe")
    p = subprocess.run([found, "a b", 'c"d', ""], input="typed\n", capture_output=True,
                       text=True, timeout=120, env=env, check=False)
    assert p.returncode == 7, p.stderr
    assert p.stdout.splitlines() == ["args: 3", "[a b]", '[c"d]', "[]", "in: typed"]


@pytest.mark.skipif(bool(_ready()), reason=_ready() or "ready")
def test_a_command_program_runs_in_the_jail(tmp_path):
    from harness.runtime import confine, windows_jail

    if windows_jail.problem():
        pytest.skip("Windows' sandbox does not pass its checks here")
    tools = tmp_path / "tools"
    tools.mkdir()
    script = _script(tools)
    exe = windows_launcher.write_command(tools / "hello.exe",
                                         [str(toolchains.busybox()), "sh", str(script)],
                                         sys.executable)
    work = tmp_path / "w"
    work.mkdir()
    argv = confine.command([str(exe), "x y"], [str(work)],
                           readable=[str(tools), str(toolchains.busybox().parent)])
    env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ}
    p = subprocess.run(argv, input="in jail\n", capture_output=True, text=True, timeout=300,
                       env=env, cwd=work, check=False)
    assert p.returncode == 7, (p.stdout, p.stderr[-1500:])
    assert p.stdout.splitlines() == ["args: 1", "[x y]", "in: in jail"], p.stderr[-1500:]


@ready
def test_a_python_program_runs_its_source_as_main(tmp_path):
    exe = windows_launcher.write_program(
        tmp_path / "py.exe", sys._base_executable,
        "import sys\nprint(sys.flags.isolated, sys.argv[0].lower().endswith('py.exe'), "
        "sys.argv[1:])\nsys.exit(3)\n")
    p = subprocess.run([str(exe), "q"], capture_output=True, text=True, timeout=120, check=False)
    assert p.returncode == 3, p.stderr
    assert p.stdout.strip() == "1 True ['q']"


# What a command program's command prints: whether it can open the process that started it (the
# program's own Python) to read its memory, then whether it can to watch it (whether it runs, ask
# about it, wait for it, end it), as another program of the same jail would.
OPENS_PARENT = (
    "import ctypes, os\n"
    "k = ctypes.WinDLL('kernel32', use_last_error=True)\n"
    "k.OpenProcess.restype = ctypes.c_void_p\n"
    "for want in (0x0010 | 0x1000, 0x0001 | 0x0400 | 0x1000 | 0x100000):\n"
    "    print('opened' if k.OpenProcess(want, False, os.getppid()) else 'denied')\n")


# A private command program (one running a hosted agent's wrapper, which holds the run's grant in
# its environment) is closed to the other programs of its jail before it runs its command: in a
# real AppContainer its command cannot open it to read its memory, as it can a plain one's, only
# watch it; it still runs its command with its arguments and status, and BusyBox's sh run by one
# (a wrapper's) still waits at its exec for the program it runs, which it does only while it can
# watch its parent.
@pytest.mark.skipif(bool(_ready()), reason=_ready() or "ready")
def test_a_private_command_program_is_closed_to_its_jails_other_programs(tmp_path):
    from harness.runtime import confine, windows_jail
    from harness.subscription import codex_runtime

    if windows_jail.problem():
        pytest.skip("Windows' sandbox does not pass its checks here")
    # (The interpreter itself, never a virtual environment's python.exe, which only starts it as
    # a child: the process the program's command opens is then the one that closed itself.)
    python = windows_jail.relay_python(codex_runtime.system_python())
    tools = tmp_path / "tools"
    work = tmp_path / "w"
    work.mkdir()
    env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ}

    # Returns: the CompletedProcess of program ``name`` running ``command`` in a real jail.
    def run(name: str, command: list[str], private: bool) -> subprocess.CompletedProcess:
        exe = windows_launcher.write_command(tools / f"{name}.exe", command, python,
                                             private=private)
        argv = confine.command([str(exe)], [str(work)],
                               readable=[str(tools), str(Path(python).parent),
                                         str(toolchains.busybox().parent)])
        return subprocess.run(argv, capture_output=True, text=True, timeout=300, env=env,
                              cwd=work, check=False)

    seen = {}
    for private in (False, True):
        p = run(f"p{int(private)}", [python, "-I", "-c", OPENS_PARENT], private)
        assert p.returncode == 0, (p.stdout, p.stderr[-1500:])
        seen[private] = p.stdout.split()
    assert seen == {False: ["opened", "opened"], True: ["denied", "opened"]}
    p = run("sh", [str(toolchains.busybox()), "sh", "-c",
                   'exec "$0" -I -c "import time; time.sleep(2); print(5); raise SystemExit(5)"',
                   python], True)
    assert (p.returncode, p.stdout.strip()) == (5, "5"), p.stderr[-1500:]
