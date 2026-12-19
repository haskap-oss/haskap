# tests/installation/test_busybox.py
# Purpose: Checks BusyBox, the shell of workspace commands on Windows: it is pinned only for
#   Windows, counts as installed only with its checked marker, its python3 and its copies named sh
#   and bash (the folder a Windows jail's PATH gives as a POSIX /bin), installs only the pinned
#   bytes, and the workspace driver runs a command in the shell its request names.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import io
import sys

import pytest
import yaml

from harness.haskap_agents import workspace_driver
from harness.runtime import toolchain_install, toolchains


# Pinned for Windows x64 and ARM64 only, by URL and sha256; Linux and macOS run workspace
# commands in their own /bin/sh, and say so.
def test_busybox_is_pinned_only_for_windows():
    raw = yaml.safe_load((toolchains.harness_root() / toolchains.DECLARED).read_text(encoding="utf-8"))
    for tag in ("linux-x64", "linux-arm64", "darwin-arm64", "darwin-x64"):
        assert toolchains.unavailable(toolchains.resolve(raw["busybox"], tag)), tag
    for tag, name in (("win32-x64", "busybox-w64-"), ("win32-arm64", "busybox-w64a-")):
        decl = toolchains.resolve(raw["busybox"], tag)
        assert not toolchains.unavailable(decl), tag
        assert decl["url"].startswith(f"https://frippery.org/files/busybox/{name}")
        assert decl["url"].endswith(f"{decl['version']}.exe")
        assert len(decl["sha256"]) == 64 and int(decl["sha256"], 16) >= 0


@pytest.fixture
def windows(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "toolchains"))
    program = b"MZ not really busybox"
    decl = {"version": "FRP-1-gtest", "url": "https://frippery.org/files/busybox/busybox-w64-FRP-1-gtest.exe",
            "sha256": hashlib.sha256(program).hexdigest()}
    real = toolchains.declared
    monkeypatch.setattr(toolchains, "declared", lambda: {**real(), "busybox": decl})
    monkeypatch.setattr(toolchains, "platform_tag", lambda: "win32-x64")
    return decl, program


# Counts as installed only with its program, its python3, its POSIX names and a marker holding the
# pinned sha256.
def test_busybox_counts_only_with_its_python3_and_a_checked_marker(windows):
    decl, _program = windows
    home = toolchains.busybox_home_dir()
    home.mkdir(parents=True)
    (home / "busybox.exe").write_bytes(b"x")
    (home / toolchains.MARKER).write_text("0" * 64, encoding="utf-8")
    assert toolchains.busybox() is None, "a marker for other bytes"
    (home / toolchains.MARKER).write_text(decl["sha256"], encoding="utf-8")
    assert toolchains.busybox() is None, "no python3"
    (home / "python3").write_text(toolchains.PYTHON3_SHIM, encoding="utf-8")
    assert toolchains.busybox() is None and toolchains.busybox_posix() is None, "no sh or bash"
    (home / toolchains.POSIX_FOLDER).mkdir()
    for name in toolchains.POSIX_NAMES:
        (home / toolchains.POSIX_FOLDER / f"{name}.exe").write_bytes(b"x")
    assert toolchains.busybox() == home / "busybox.exe"
    assert toolchains.busybox_posix() == home / toolchains.POSIX_FOLDER


# Installs the pinned bytes, with its python3 and marker; other bytes are refused and nothing is
# installed.
def test_busybox_installs_only_the_pinned_program(windows, monkeypatch):
    _decl, program = windows
    served = {"bytes": b"something else"}
    monkeypatch.setattr(toolchain_install.urllib.request, "urlopen",
                        lambda url, timeout=0: io.BytesIO(served["bytes"]))
    monkeypatch.setattr(toolchain_install.mirror, "file_url", lambda sha: "")
    with pytest.raises(toolchain_install.InstallError, match="not the pinned"):
        toolchain_install.install_busybox()
    assert toolchains.busybox() is None and not toolchains.busybox_home_dir().exists()
    served["bytes"] = program
    assert "sha256 checked" in toolchain_install.install_busybox()
    exe = toolchains.busybox()
    assert exe is not None and exe.read_bytes() == program
    assert (exe.parent / "python3").read_text(encoding="utf-8") == toolchains.PYTHON3_SHIM
    # sh and bash: copies of the same program (BusyBox acts as the applet it is named), not links.
    for name in ("sh", "bash"):
        copy = toolchains.busybox_posix() / f"{name}.exe"
        assert copy.read_bytes() == program and not copy.samefile(exe)


# Where it is not pinned nothing is downloaded.
def test_busybox_is_refused_where_it_is_not_pinned(windows, monkeypatch):
    monkeypatch.setattr(toolchains, "declared", lambda: {"busybox": {
        "version": "x", "unavailable": "Linux and macOS run workspace commands in their own /bin/sh"}})
    monkeypatch.setattr(toolchain_install.urllib.request, "urlopen",
                        lambda *a, **k: pytest.fail("downloaded"))
    with pytest.raises(toolchain_install.InstallError, match="nothing was downloaded"):
        toolchain_install.install_busybox()


# The driver runs the command in the shell the request names (BusyBox's sh on Windows).
def test_the_driver_runs_a_command_in_the_shell_its_request_names(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace_driver, "__file__", str(tmp_path / "workspace_driver.py"))
    out = workspace_driver.run({"command": "import sys; print('from', sys.argv[0])",
                                "shell": [sys.executable, "-c"], "cwd": str(tmp_path),
                                "seconds": 30, "path_env": ""})
    assert out["ok"] and out["code"] == 0 and out["stdout"].strip() == "from -c", out
