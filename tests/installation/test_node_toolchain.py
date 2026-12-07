# tests/installation/test_node_toolchain.py
# Purpose: Checks the declared toolchains: Node counts as installed only when its marker holds
#   the declared sha256, and a host uv that is not the pinned one is used by its own path.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

# ------------------------------------------------------------------ the toolchain

# Checks that a Node folder counts as installed only with a marker holding the
# declared sha256.
def test_only_the_declared_and_checked_node_counts_as_installed(tmp_path, monkeypatch):
    from harness.runtime import toolchains

    monkeypatch.delenv("HASKAP_TOOLCHAINS", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert toolchains.node() is None and toolchains.path_entries() == []
    home = toolchains.node_home()
    (home / "bin").mkdir(parents=True)
    (home / "bin" / "node").write_text("")
    assert toolchains.node() is None, "no checked marker"
    (home / ".haskap-sha256").write_text("0" * 64)
    assert toolchains.node() is None, "a marker for other bytes"
    (home / ".haskap-sha256").write_text(toolchains.declared()["node"]["sha256"])
    assert toolchains.node()["version"] == toolchains.declared()["node"]["version"]


# Checks that a host uv that is not the pinned one is used by its own path, and its
# folder is not put ahead of PATH.
def test_a_uv_found_on_the_hosts_path_is_used_but_never_put_first_on_path(tmp_path, monkeypatch):
    from harness.runtime import toolchains

    monkeypatch.delenv("HASKAP_TOOLCHAINS", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    host_bin = tmp_path / "host-bin"
    host_bin.mkdir()
    (host_bin / "uv").write_text("#!/bin/sh\n")
    (host_bin / "uv").chmod(0o755)
    (host_bin / "python3").write_text("#!/bin/sh\n")
    (host_bin / "python3").chmod(0o755)
    monkeypatch.setenv("PATH", f"/usr/bin:/bin:{host_bin}")
    assert toolchains.pinned_uv() is None
    assert toolchains.uv() == host_bin / "uv"
    assert toolchains.path_entries() == []
    assert toolchains.on_path({"PATH": "/usr/bin"})["PATH"].split(":")[0] == "/usr/bin"
