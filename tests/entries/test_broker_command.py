# tests/entries/test_broker_command.py
# Purpose: Checks which command a run may start (harness.entries.broker._command_allowed): a
#   full path inside what it is given, or a system program named as on Linux, on every platform
#   (on Windows "/usr/bin/python3" has no drive, and the Windows jail gives it its own form),
#   and on Windows Windows' own system programs (System32);
#   and how a pack's programs are found on Windows (a Windows build by its .exe name, each
#   tool's own folder on PATH, after the pack's own Python); and that a command whose caller
#   starts its jail is given what its pack's programs need on Windows (their pipes by name).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from harness.entries import broker


# Checks that a program inside what the run is given, and a system program, may be started,
# and that a relative name or a program anywhere else may not.
def test_a_run_starts_a_program_it_is_given_or_a_system_one_only(tmp_path):
    given = [(tmp_path / "inst").resolve()]
    (tmp_path / "inst" / "bin").mkdir(parents=True)
    assert broker._command_allowed(str(tmp_path / "inst" / "bin" / "tool"), given)
    assert broker._command_allowed("/usr/bin/python3", given)
    assert broker._command_allowed("/bin/sh", given)
    assert not broker._command_allowed("python3", given)
    assert not broker._command_allowed("bin/tool", given)
    assert not broker._command_allowed(str(tmp_path / "elsewhere" / "tool"), given)
    assert not broker._command_allowed("/opt/tool/run", given)
    assert not broker._command_allowed(str(Path(tmp_path, "inst", "..", "x", "tool")), given)


# Checks that on Windows a program in Windows' own System32 folder is a system program a run
# may start, as /usr/bin's are on Linux, and a program beside it (System32's subfolders,
# Windows' own folder) is not.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' system programs")
def test_a_windows_run_starts_windows_own_system_programs(tmp_path):
    system32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    given = [(tmp_path / "inst").resolve()]
    assert broker._command_allowed(str(system32 / "whoami.exe"), given)
    assert broker._command_allowed(str(system32).upper() + "\\WHOAMI.EXE", given)
    assert not broker._command_allowed(str(system32 / "drivers" / "x.exe"), given)
    assert not broker._command_allowed(str(system32.parent / "notepad.exe"), given)


# On Windows a pack's setting or tool that names a program of its installation finds the
# program's Windows build (its name with .exe) when the installation has only that; on Linux
# and macOS the path stays as named. And the folders its tools are linked in for its PATH:
# Linux's one folder of links, or on Windows (no links) each tool's own folder.
def test_a_windows_build_is_found_by_its_name_with_exe(tmp_path, monkeypatch):
    from harness.entries import broker as b

    (tmp_path / "engine.exe").write_bytes(b"MZ")
    (tmp_path / "data").write_text("x", encoding="utf-8")
    plain = str(tmp_path / "engine")
    monkeypatch.setattr(b.sys, "platform", "win32")
    assert b._windows_build(plain) == plain + ".exe"
    assert b._windows_build(str(tmp_path / "data")) == str(tmp_path / "data")
    assert b._windows_build(str(tmp_path / "none")) == str(tmp_path / "none")
    links = [("--symlink", os.path.join("C:", "a", "typst.exe"), "/run/haskap-pack-tools/typst"),
             ("--symlink", os.path.join("C:", "a", "x.exe"), "/run/haskap-pack-tools/x"),
             ("--symlink", os.path.join("C:", "b", "node.exe"), "/run/haskap-pack-tools/node"),
             ("--ro-bind", "C:/c", "C:/c")]
    assert b._tools_path(links) == [os.path.join("C:", "a"), os.path.join("C:", "b")]
    monkeypatch.setattr(b.sys, "platform", "linux")
    assert b._windows_build(plain) == plain
    assert b._tools_path(links) == ["/run/haskap-pack-tools"]


# On Windows a tool's own folder on PATH holds every program beside it (LibreOffice's program
# folder its own python.exe, with none of the pack's packages): it comes after the pack's own
# Python, so `python` is the pack's as on Linux, unless a tool of it is named like a program of
# that Python (a tool comes first, as on Linux). Elsewhere the tools' folder is first.
def test_on_windows_a_tools_folder_never_stands_in_for_the_packs_python(tmp_path, monkeypatch):
    from harness.entries import broker as b

    lo, pybin, other = tmp_path / "lo", tmp_path / "venv", tmp_path / "other"
    for folder, names in ((lo, ("soffice.exe", "python.exe")),
                          (pybin, ("python.exe", "markitdown.exe")), (other, ("markitdown.exe",))):
        folder.mkdir()
        for n in names:
            (folder / n).write_bytes(b"MZ")
    links = [("--symlink", str(lo / "soffice.exe"), "/run/haskap-pack-tools/soffice"),
             ("--symlink", str(other / "markitdown.exe"), "/run/haskap-pack-tools/markitdown"),
             ("--symlink", str(pybin / "python.exe"), "/run/haskap-pack-tools/python")]
    path = ["C:/gpu", str(pybin), "/usr/bin"]
    monkeypatch.setattr(b.sys, "platform", "win32")
    assert b._with_tools(path, links, str(pybin)) == [
        str(other), "C:/gpu", str(pybin), str(lo), "/usr/bin"]
    # (A pack without a Python of its own: its tools first, as before.)
    assert b._with_tools(["/usr/bin"], links, None)[-1] == "/usr/bin"
    monkeypatch.setattr(b.sys, "platform", "linux")
    assert b._with_tools(path, links, str(pybin)) == ["/run/haskap-pack-tools", *path]


# A command whose caller starts its jail itself (Broker.command) is given on Windows what its
# entry's or its pack's manifest says its programs need there, as a launch over the broker's
# socket is (_exec_guard): their pipes by their own names and the folders above its places
# listed. Without them LibreOffice waits for its pipe without end.
def test_a_command_its_caller_starts_gets_the_windows_needs_of_its_pack(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from harness.entries import broker as b

    def manifest(pipes: bool, above: bool):
        sandbox = SimpleNamespace(windows_pipes=pipes, windows_lists_above=above)
        return SimpleNamespace(manifest=SimpleNamespace(sandbox=sandbox))

    class Win:
        def __init__(self):
            self.plan, self.aliases, self.listed, self.written = {}, [], 0, None

        def lists_above(self):
            self.listed += 1

        def write_plan(self, handle):
            self.written = dict(self.plan)

    win = Win()
    got = SimpleNamespace(win=win, mac=None, entry=manifest(False, False), env={}, tokens={},
                          cmd=lambda: ["launcher"], program_env=lambda env: env)
    packs = {"skills": manifest(True, True)}
    monkeypatch.setattr(b.registry, "get", lambda name, base=None: packs.get(name))
    monkeypatch.setattr(b.sys, "platform", "win32")
    ptmp = tmp_path / "ptmp"
    ptmp.mkdir()
    brk = b.Broker(tmp_path / "b.sock", private_tmp=ptmp, writable=[tmp_path])
    monkeypatch.setattr(brk, "_launch", lambda req, **kw: got)
    assert brk.command({"entry": "codex", "pack": "skills"})[0] == ["launcher"]
    assert win.written["pipe_names"] is True and win.listed == 1
    # Neither for an entry and pack that do not ask, nor off Windows.
    win2 = Win()
    brk._windows_needs(SimpleNamespace(win=win2, entry=manifest(False, False)), {})
    monkeypatch.setattr(b.sys, "platform", "linux")
    brk._windows_needs(SimpleNamespace(win=win2, entry=manifest(True, True)), {})
    assert win2.plan == {} and win2.listed == 0
