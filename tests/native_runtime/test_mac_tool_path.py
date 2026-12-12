# tests/native_runtime/test_mac_tool_path.py
# Purpose: Checks that on a Mac, where an app starts with only the system's PATH, the programs
#   Homebrew installs (node for a check's `node --test`) are found after the system's own
#   (harness.runtime.run_env.subprocess_env), and nowhere else.
# Used by: pytest. Offline.

from __future__ import annotations

import os
import sys

import pytest

from harness.runtime import run_env

# Mac or Linux only: Windows has none of it.
pytestmark = pytest.mark.skipif(sys.platform == "win32",
                                reason="a Mac's PATH, made with POSIX separators")


def test_homebrew_is_added_after_the_system_path_on_a_mac(monkeypatch):
    monkeypatch.setattr(run_env.sys, "platform", "darwin")
    real = os.path.isdir
    monkeypatch.setattr(run_env.os.path, "isdir",
                        lambda p: p == "/opt/homebrew/bin" or real(p))
    env = run_env.subprocess_env({"PATH": "/usr/bin:/bin"}, harness_tools=False)
    parts = env["PATH"].split(os.pathsep)
    assert parts[:2] == ["/usr/bin", "/bin"] and "/opt/homebrew/bin" in parts


def test_elsewhere_the_path_is_left_as_it_is(monkeypatch):
    monkeypatch.setattr(run_env.sys, "platform", "linux")
    env = run_env.subprocess_env({"PATH": "/usr/bin:/bin"}, harness_tools=False)
    assert "/opt/homebrew/bin" not in env["PATH"]
