# tests/documents/test_documents_runtime.py
# Purpose: Checks the document readers' installation: pinned by hash, permissive in every installed file, refused whole when a part is not, listed and repaired by setup, bound into sandboxes.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The licence scan runs on the real installed folder (the `readers` fixture) and on copies
# changed to hold what must be refused. The installer runs with a stand-in uv that records its
# arguments and installs what the test gives it, in this run's own toolchains folder; nothing
# is downloaded.

from __future__ import annotations

import json
import re
import shutil
import stat
import sys
from pathlib import Path

import pytest

from harness.documents import install, runtime
from harness.runtime.toolchain_install import InstallError
from tests.support.documents_world import readers_fixture  # noqa: F401 - a fixture

ROOT = Path(__file__).resolve().parents[2]


# The pins: each reader by exact version and sha256; the installed folder holds those
# versions, only pure Python and licence files, and the scan finds nothing to refuse.
def test_the_installed_readers_are_the_pinned_permissive_ones(readers):
    pins = (ROOT / runtime.declared()["readers"]).read_text()
    pinned = dict(re.findall(r"^([\w-]+)==([\d.]+) \\\n\s+--hash=sha256:[0-9a-f]{64}$", pins,
                             re.MULTILINE))
    assert pinned == {"pypdf": "6.16.1", "openpyxl": "3.1.5", "et-xmlfile": "2.0.0"}
    assert readers.versions == pinned
    assert install.scan(readers.home) == []
    kinds = {p.suffix for p in readers.readers.rglob("*") if p.is_file()}
    assert kinds <= {".py", ".typed", ".txt", ".rst", ".python", "", ".json"}, kinds
    assert runtime.preflight()["state"] == "ready"


# The scan refuses what is not permissive: a distribution declaring a GPL-family licence, a
# GPL or LGPL licence text, a compiled library and a font.
def test_the_scan_refuses_parts_that_are_not_permissive(readers, tmp_path):
    copy = tmp_path / "copy"
    shutil.copytree(readers.home, copy)
    site = copy / runtime.READERS
    bad = site / "lgplthing-1.0.dist-info"
    bad.mkdir()
    (bad / "METADATA").write_text("Metadata-Version: 2.4\nName: lgplthing\nVersion: 1.0\n"
                                  "License-Expression: LGPL-2.1-or-later\n")
    (site / "pypdf-6.16.1.dist-info" / "COPYING").write_text(
        "GNU GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007\n")
    (site / "_speedups.cpython-312-x86_64-linux-gnu.so").write_bytes(b"\x7fELF")
    (site / "Lato.ttf").write_bytes(b"\0")
    said = " | ".join(install.scan(copy))
    assert "lgplthing-1.0.dist-info declares the licence LGPL-2.1-or-later" in said
    assert "COPYING holds a GNU GENERAL PUBLIC LICENSE text" in said
    assert "_speedups.cpython-312-x86_64-linux-gnu.so is a compiled library" in said
    assert "Lato.ttf is a font file" in said


# Writes a stand-in uv into folder: it records its arguments in uv-args.json and, for
# `pip install --target DIR`, copies source's files into DIR.
def _fake_uv(folder: Path, source: Path) -> Path:
    uv = folder / "uv"
    uv.write_text(f"#!{sys.executable}\nimport json, shutil, sys\n"
                  f"json.dump(sys.argv[1:], open({str(folder / 'uv-args.json')!r}, 'w'))\n"
                  "target = sys.argv[sys.argv.index('--target') + 1]\n"
                  f"shutil.copytree({str(source)!r}, target, dirs_exist_ok=True)\n")
    uv.chmod(uv.stat().st_mode | stat.S_IEXEC)
    return uv


# The installer asks uv for hash-checked wheels only, without dependencies; when the result
# holds a part that is not permissive it installs nothing; when it is clean the folder counts
# (marker last) and setup lists the component ready, with a sandbox binding its folder.
def test_the_installer_refuses_a_non_permissive_tree_and_installs_a_clean_one(
        readers, tmp_path, monkeypatch):
    from harness import install as setup
    from harness.runtime import toolchains

    clean = readers.readers
    tc = tmp_path / "toolchains"
    tc.mkdir()
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tc))
    runtime._PROBED.clear()
    assert runtime.preflight()["state"] == "not_installed"
    assert "Run ./setup.sh to repair" in runtime.preflight()["detail"]
    assert next(c for c in setup.components() if c.id == "documents").state == "missing"
    assert "documents" in setup.INSTALLABLE

    dirty = tmp_path / "dirty"
    shutil.copytree(clean, dirty)
    (dirty / "pypdf-6.16.1.dist-info" / "COPYING").write_text("GNU LESSER GENERAL PUBLIC LICENSE")
    monkeypatch.setattr(toolchains, "uv", lambda: _fake_uv(tmp_path, dirty))
    with pytest.raises(InstallError, match="not permissive"):
        install.install_documents()
    args = json.loads((tmp_path / "uv-args.json").read_text())
    assert {"--require-hashes", "--no-deps", "--only-binary", ":all:", "--target"} <= set(args)
    assert args[args.index("-r") + 1].endswith("config/documents/readers.txt")
    assert runtime.find() is None and not runtime.home_dir().exists()

    monkeypatch.setattr(toolchains, "uv", lambda: _fake_uv(tmp_path, clean))
    said = install.install_documents()
    assert "pypdf 6.16.1, openpyxl 3.1.5" in said and "licence scan clean" in said
    found = runtime.find()
    assert found is not None and found.home == runtime.home_dir()
    assert next(c for c in setup.components() if c.id == "documents").state == "ready"

    class Binds:
        def __init__(self):
            self.ro = []

        def add_ro(self, p):
            self.ro.append(Path(p))

    binds = Binds()
    toolchains.bind(binds)
    assert found.home in binds.ro
