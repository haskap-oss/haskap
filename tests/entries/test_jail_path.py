# tests/entries/test_jail_path.py
# Purpose: The PATH a jail gives its program on each platform (adapters._shared.jail_path):
#   the entry's own folders first, then the system's, with the platform's separator.

from __future__ import annotations

import os
import sys
from pathlib import Path

from adapters._shared import jail_path as jp


def test_its_own_folders_come_first_then_the_systems():
    got = jp.jail_path(Path("a"), "b").split(os.pathsep)
    assert got[:2] == ["a", "b"]
    assert got[2:] == jp.system_folders()


def test_the_system_folders_are_the_platforms_own():
    if sys.platform == "win32":
        from harness.runtime import toolchains

        root = os.environ.get("SystemRoot", r"C:\Windows")
        posix = toolchains.busybox_posix()
        first = [str(posix)] if posix is not None else []
        system = [os.path.join(root, "System32"),
                  os.path.join(root, "System32", "WindowsPowerShell", "v1.0")]
        assert jp.system_folders() == [*first, *system]
        with_git = jp.system_folders(git=True)
        assert with_git[-2:] == system
        assert [Path(p) for p in with_git[len(first):-2]] == jp.git_folder()
    else:
        assert jp.system_folders() == ["/usr/bin", "/bin"]
        assert jp.system_folders(git=True) == ["/usr/bin", "/bin"]
        assert jp.git_folder() == []
