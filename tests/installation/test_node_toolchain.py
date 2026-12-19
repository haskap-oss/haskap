# tests/installation/test_node_toolchain.py
# Purpose: Checks the declared toolchains: Node counts as installed only when its marker holds
#   the declared sha256, and a host uv that is not the pinned one is used by its own path.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import sys

# ------------------------------------------------------------------ the toolchain

# Checks that a Node folder counts as installed only with a marker holding the
# declared sha256.
def test_only_the_declared_and_checked_node_counts_as_installed(tmp_path, monkeypatch):
    from harness.runtime import toolchains

    monkeypatch.delenv("HASKAP_TOOLCHAINS", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert toolchains.node() is None
    home = toolchains.node_home()
    # bin/node, or node.exe at the top on Windows.
    (home / toolchains.NODE_PROGRAM).parent.mkdir(parents=True, exist_ok=True)
    (home / toolchains.NODE_PROGRAM).write_text("", encoding="utf-8")
    assert toolchains.node() is None, "no checked marker"
    (home / ".haskap-sha256").write_text("0" * 64, encoding="utf-8")
    assert toolchains.node() is None, "a marker for other bytes"
    (home / ".haskap-sha256").write_text(toolchains.declared()["node"]["sha256"], encoding="utf-8")
    assert toolchains.node()["version"] == toolchains.declared()["node"]["version"]


# Checks that a host uv that is not the pinned one is used by its own path.
def test_a_uv_found_on_the_hosts_path_is_used_by_its_own_path(tmp_path, monkeypatch):
    from harness.runtime import toolchains

    monkeypatch.delenv("HASKAP_TOOLCHAINS", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    host_bin = tmp_path / "host-bin"
    host_bin.mkdir()
    # Windows finds a program on PATH by its extension (PATHEXT).
    exe = ".exe" if sys.platform == "win32" else ""
    (host_bin / f"uv{exe}").write_text("#!/bin/sh\n", encoding="utf-8")
    (host_bin / f"uv{exe}").chmod(0o755)
    (host_bin / f"python3{exe}").write_text("#!/bin/sh\n", encoding="utf-8")
    (host_bin / f"python3{exe}").chmod(0o755)
    monkeypatch.setenv("PATH", os.pathsep.join(["/usr/bin", "/bin", str(host_bin)]))
    assert toolchains.pinned_uv() is None
    assert toolchains.uv() == host_bin / f"uv{exe}"
