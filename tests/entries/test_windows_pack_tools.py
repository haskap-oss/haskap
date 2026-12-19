# tests/entries/test_windows_pack_tools.py
# Purpose: A skill pack's tools on Windows, where a host runs only an .exe by name: each tool that
#   is a #! script (or a program of another name) is given a program of the tool's name that runs
#   it with its interpreter (harness.entries.packs.windows_command; broker._windows_tool_programs,
#   from harness/runtime/windows_launcher.py; a Ruby script on the pack's own Ruby), and that
#   program runs by name, in a real AppContainer of this PC too.
# Used by: pytest (scripts/run_tests.py collects it). What is decided runs anywhere; the programs
#   run only on Windows with the launcher and BusyBox installed.

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import broker, packs
from harness.runtime import toolchains


def _pack(root: Path, python: str = ""):
    return SimpleNamespace(id="toolpack", manifest=SimpleNamespace(
        name="Tool Pack", pack=SimpleNamespace(python=python)), adapter_dir=root)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_each_script_runs_on_the_interpreter_its_line_names(tmp_path, monkeypatch):
    monkeypatch.setattr(toolchains, "busybox", lambda: Path("C:/bb/busybox.exe"))
    monkeypatch.setattr(toolchains, "node", lambda: {"bin": Path("C:/node")})
    pack = _pack(tmp_path)
    py = _write(tmp_path / "bin" / "tool", "#!/usr/bin/env python3\nprint(1)\n")
    assert packs.windows_command(pack, tmp_path, py) == [sys.executable, str(py)]
    sh = _write(tmp_path / "bin" / "run.sh", "#!/bin/bash -e\necho hi\n")
    assert packs.windows_command(pack, tmp_path, sh) == [
        str(Path("C:/bb/busybox.exe")), "sh", "-e", str(sh)]
    js = _write(tmp_path / "dist" / "main.js", "#!/usr/bin/env node\n")
    own_node = tmp_path / "node" / "node.exe"
    assert packs.windows_command(pack, tmp_path, js, (("node", own_node),)) == [
        str(own_node), str(js)]
    assert packs.windows_command(pack, tmp_path, js) == [str(Path("C:/node/node.exe")), str(js)]
    # No #! line: its extension.
    bare = _write(tmp_path / "x.py", "print(2)\n")
    assert packs.windows_command(pack, tmp_path, bare) == [sys.executable, str(bare)]
    # A Windows program is itself.
    exe = _write(tmp_path / "t.exe", "MZ")
    assert packs.windows_command(pack, tmp_path, exe) == [str(exe)]
    # A Ruby script (RubyGems' gem, Bundler's bundle): the pack's own Ruby, which it must give.
    gem = _write(tmp_path / "ruby" / "bin" / "gem", "#!/usr/bin/env ruby\n")
    own_ruby = tmp_path / "ruby" / "bin" / "ruby.exe"
    assert packs.windows_command(pack, tmp_path, gem, (("ruby", own_ruby),)) == [
        str(own_ruby), str(gem)]
    rb = _write(tmp_path / "check.rb", "puts 1\n")
    assert packs.windows_command(pack, tmp_path, rb, (("ruby", own_ruby),)) == [
        str(own_ruby), str(rb)]
    with pytest.raises(ValueError, match="runs on Ruby, which the pack does not give"):
        packs.windows_command(pack, tmp_path, gem)
    other = _write(tmp_path / "r", "#!/usr/bin/env perl\n")
    with pytest.raises(ValueError, match="no Windows form"):
        packs.windows_command(pack, tmp_path, other)


def test_a_pack_with_its_own_python_runs_its_scripts_there(tmp_path):
    from harness.entries import install

    py = install.venv_python(tmp_path / "venv")
    _write(py, "")
    tool = _write(tmp_path / "t", "#!/usr/bin/python3 -u\n")
    assert packs.windows_command(_pack(tmp_path, "venv"), tmp_path, tool) == [
        str(py), "-u", str(tool)]


def _ready() -> str:
    if sys.platform != "win32":
        return "Windows programs"
    if toolchains.windows_launcher() is None or toolchains.busybox() is None:
        return "the Windows launcher or BusyBox is not installed here"
    return ""


@pytest.mark.skipif(bool(_ready()), reason=_ready() or "ready")
def test_a_script_tool_gets_a_program_of_its_name_that_runs_in_the_jail(tmp_path, monkeypatch):
    from harness.entries import install
    from harness.runtime import confine, windows_jail

    if windows_jail.problem():
        pytest.skip("Windows' sandbox does not pass its checks here")
    root = tmp_path / "inst"
    tool = _write(root / "scripts" / "greet", "#!/usr/bin/env python3\nimport sys\n"
                  "print('hello', *sys.argv[1:])\n")
    shell = _write(root / "scripts" / "count.sh", '#!/bin/sh\necho "n=$#"\n')
    monkeypatch.setattr(install, "installed", lambda _p: root)
    mounts = [("--ro-bind", str(root), str(root)),
              ("--symlink", str(tool), f"{packs.TOOLS_INSIDE}/greet"),
              ("--symlink", str(shell), f"{packs.TOOLS_INSIDE}/count")]
    made: dict[str, str] = {}
    got = broker._windows_tool_programs(_pack(root), mounts, tmp_path / "ptmp", made)
    folder = tmp_path / "ptmp.pack-tools" / "toolpack"
    assert ("--symlink", str(folder / "greet.exe"), f"{packs.TOOLS_INSIDE}/greet") in got
    # Each by its tool's own file, for a setting of the pack's that names that file
    # (Agent Skills' CHROME_TEST_PATH, its bin/chrome script).
    assert made == {broker._program_key(str(tool)): str(folder / "greet.exe"),
                    broker._program_key(str(shell)): str(folder / "count.exe")}
    assert ("--ro-bind", str(folder), str(folder)) in got
    assert broker._tools_path(got) == [str(folder)]
    work = tmp_path / "w"
    work.mkdir()
    readable = [str(root), str(folder), str(toolchains.busybox().parent)]
    env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ}
    # Each by its name, as a host finds it on PATH (BusyBox's sh here), in one jail. (The line
    # ends in its own exit: when the sh that is a Windows jail's first program would end by
    # running a program in its place, as its last command, what that program writes is lost,
    # whatever the program (cmd.exe too): BusyBox's exec, which Windows has not, in the jail.)
    argv = confine.command([str(toolchains.busybox()), "sh", "-c",
                            "greet you && count a b; exit $?"],
                           [str(work)], readable=readable)
    env["PATH"] = str(folder)
    # (A jail's start and end change access lists one at a time, behind every other launch on
    # this PC: on a busy one that takes minutes.)
    p = subprocess.run(argv, input="", capture_output=True, text=True, timeout=2400, env=env,
                       cwd=work, check=False)
    assert p.returncode == 0, (p.stdout, p.stderr[-1500:])
    assert p.stdout.split() == ["hello", "you", "n=2"], (p.stdout, p.stderr[-1500:])


# A brief's Windows sections are given only on Windows and its others only elsewhere, each
# marker's line left out (Game Dev Skills' brief says how its engines' commands differ there).
def test_a_brief_gives_each_platform_its_own_sections():
    text = ("# Here\n<!-- not windows -->\n- `ln -sfn a b`\n<!-- /not windows -->\n"
            "<!-- windows -->\n- a preset's `custom_template/release`\n- PowerShell\n"
            "<!-- /windows -->\nThe end.\n")
    assert packs.platform_sections(text, windows=True) == (
        "# Here\n- a preset's `custom_template/release`\n- PowerShell\nThe end.\n")
    assert packs.platform_sections(text, windows=False) == "# Here\n- `ln -sfn a b`\nThe end.\n"
    plain = "# No sections\n"
    assert packs.platform_sections(plain, True) == packs.platform_sections(plain, False) == plain
