# tests/installation/test_toolchain_damaged_inputs.py
# Purpose: Checks how the toolchain code handles damaged inputs: a declaration file that is
#   not YAML, an empty PATH, a Node archive that unpacks under another name, and a Release
#   file whose SHA512 section follows the SHA256 one.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import io
import tarfile

import pytest

from harness.runtime import toolchain_install, toolchains


# A config/toolchains.yaml that is not valid YAML reads as no declarations.
def test_a_declaration_file_that_is_not_yaml_reads_as_empty(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    (tmp_path / toolchains.DECLARED).write_text("node: [unclosed\n")
    monkeypatch.setattr(toolchains, "harness_root", lambda: tmp_path)
    assert toolchains.declared() == {}


# An empty or missing PATH adds no empty entry (which would search the working directory).
def test_an_empty_path_adds_no_empty_entry(monkeypatch):
    monkeypatch.setattr(toolchains, "path_entries", lambda pnpm_too=False: ["/opt/node/bin"])
    for env in ({}, {"PATH": ""}):
        path = toolchains.on_path(env)["PATH"]
        assert "" not in path.split(":")
    assert toolchains.on_path({"PATH": "/usr/bin"})["PATH"] == "/opt/node/bin:/usr/bin"


# A Node archive with the pinned digest that unpacks under another folder name is refused
# with InstallError (not a FileNotFoundError read as an interrupted download).
def test_a_node_archive_with_another_folder_is_refused(tmp_path, monkeypatch):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        info = tarfile.TarInfo("elsewhere/bin/node")
        info.size = 2
        t.addfile(info, io.BytesIO(b"#!"))
    data = buf.getvalue()
    decl = {"version": "1.2.3", "url": "https://nodejs.invalid/node-v1.2.3-linux-x64.tar.gz",
            "sha256": hashlib.sha256(data).hexdigest()}
    monkeypatch.setattr(toolchains, "declared", lambda: {"node": decl})
    monkeypatch.setattr(toolchains, "install_root", lambda: tmp_path / "toolchains")
    monkeypatch.setattr(toolchain_install.urllib.request, "urlopen",
                        lambda url, timeout: io.BytesIO(data))
    with pytest.raises(toolchain_install.InstallError, match="does not unpack"):
        toolchain_install.install_node()


# The SHA256 entries are read from their own section; the SHA512 lines after it do not
# replace them.
def test_the_release_sha256_section_ends_at_the_sha512_one():
    index = ("Origin: Google LLC\nMD5Sum:\n 0123 10 main/binary-amd64/Packages.gz\n"
             "SHA256:\n " + "a" * 64 + " 42 main/binary-amd64/Packages.gz\n"
             "SHA512:\n " + "b" * 128 + " 42 main/binary-amd64/Packages.gz\n")
    assert toolchain_install._sha256_section(index) == {
        "main/binary-amd64/Packages.gz": ("a" * 64, 42)}
    assert toolchain_install._sha256_section("Origin: x\n") == {}
