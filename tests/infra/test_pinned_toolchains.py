# tests/infra/test_pinned_toolchains.py
# Purpose: Checks that the suite takes its runtimes from the pinned installation only
#   (tests/support/pinned.py): a toolchains folder in another program's install, named by
#   HASKAP_TOOLCHAINS or reached through a link, is refused even when its files pass the
#   pin's checks.
# Used by: pytest (scripts/run_tests.py collects it).
# The installs here are synthetic: a dummy binary with the pinned marker, under the test's
#   own folder.

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from harness.runtime import toolchains
from tests.support import pinned

ROOT = Path(__file__).resolve().parents[2]
DECL = toolchains.declared().get("claude_code") or {}


# Creates a Claude Code install under root that passes the pin's checks (its marker holds
#   the declared sha256), with a dummy binary.
# Returns: the install's home directory.
def _install(root: Path) -> Path:
    home = root / f"claude-code-{DECL['version']}-{toolchains.platform_tag()}"
    binary = home / DECL["binary"]
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    (home / toolchains.MARKER).write_text(DECL["sha256"], encoding="utf-8")
    return home


_RESOLVE = """
from tests.support import claude_fixture
found = claude_fixture.real_claude()
print("ROOT", claude_fixture._ROOT)
print("FOUND", found and found["binary"])
"""


# Runs the suite's own toolchain resolution (claude_fixture.real_claude) in a child Python
#   process with env added, outside any test run's folder.
# Returns: the completed process; stdout carries the "ROOT" and "FOUND" lines.
def _resolve(tmp_path: Path, **env: str) -> subprocess.CompletedProcess:
    clean = {k: v for k, v in os.environ.items()
             if k not in ("HASKAP_TOOLCHAINS", pinned.ISOLATED_ENV, "HASKAP_TEST_ROOT")}
    clean.update(HASKAP_LAYOUT="xdg", HASKAP_HOME=str(tmp_path / "scratch-home"),
                 XDG_DATA_HOME=str(tmp_path / "xdg-data"), **env)
    return subprocess.run([sys.executable, "-c", _RESOLVE], cwd=ROOT, env=clean, capture_output=True,
                          text=True, timeout=120, check=False)


# Checks that HASKAP_TOOLCHAINS naming a folder inside a VS Code extension makes resolution
#   fail with "is not in the pinned installation".
def test_a_toolchains_folder_in_another_programs_install_is_refused(tmp_path):
    other = tmp_path / ".vscode" / "extensions" / "anthropic.claude-code-2.1.296-linux-x64" / "toolchains"
    _install(other)
    proc = _resolve(tmp_path, HASKAP_TOOLCHAINS=str(other))
    assert proc.returncode != 0, proc.stdout
    assert "is not in the pinned installation" in proc.stderr, proc.stderr[-2000:]


# Checks that resolution fails when the folder is named as the isolated test dependency but
#   its Claude Code is a link into a VS Code extension, and that the refusal names the
#   .vscode path.
def test_a_link_from_an_allowed_folder_to_another_install_is_refused(tmp_path):
    other = tmp_path / ".vscode" / "extensions" / "anthropic.claude-code-2.1.296-linux-x64" / "toolchains"
    home = _install(other)
    isolated = tmp_path / "isolated-toolchains"
    isolated.mkdir()
    (isolated / home.name).symlink_to(home)
    proc = _resolve(tmp_path, HASKAP_TOOLCHAINS=str(isolated), **{pinned.ISOLATED_ENV: str(isolated)})
    assert proc.returncode != 0, proc.stdout
    assert "is not in the pinned installation" in proc.stderr, proc.stderr[-2000:]
    assert ".vscode" in proc.stderr


# Checks that a folder named as the isolated test dependency is used as the root and its
#   Claude Code binary is found.
def test_an_isolated_test_dependency_named_for_the_purpose_is_used(tmp_path):
    isolated = tmp_path / "isolated-toolchains"
    home = _install(isolated)
    proc = _resolve(tmp_path, HASKAP_TOOLCHAINS=str(isolated), **{pinned.ISOLATED_ENV: str(isolated)})
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert f"ROOT {isolated}" in proc.stdout and f"FOUND {home / DECL['binary']}" in proc.stdout


# Checks that this session's own toolchains folder is an allowed pinned folder and that
#   every runtime found there (Claude Code, Codex, Kimi Code) lies inside it.
def test_this_session_uses_the_pinned_installation():
    from tests.support import claude_fixture

    assert pinned.refusal(claude_fixture._ROOT) == ""
    for found in (claude_fixture.real_claude(), toolchains.codex(), toolchains.kimi_code()):
        if found:
            pinned.check_found(found, claude_fixture._ROOT, "runtime")


# Checks that, without the isolated or test-root variables, the pinned folders are the
#   checkout's haskap-data/toolchains and the two home data defaults, and that only paths in
#   them are allowed.
def test_the_pinned_folders_are_the_checkouts_and_the_earlier_defaults(tmp_path, monkeypatch):
    monkeypatch.delenv(pinned.ISOLATED_ENV, raising=False)
    monkeypatch.delenv("HASKAP_TEST_ROOT", raising=False)
    got = pinned.roots(checkout=tmp_path / "co", home=tmp_path / "h")
    assert got[0] == str(tmp_path / "co" / "haskap-data" / "toolchains")
    assert all(r.startswith(str(tmp_path)) for r in got) and len(got) == 3
    assert pinned.refusal(tmp_path / "h" / ".vscode" / "extensions" / "x", allowed=got)
    assert pinned.refusal(tmp_path / "co" / "haskap-data" / "toolchains" / "x", allowed=got) == ""
