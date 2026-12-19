# tests/documents/test_documents_runtime.py
# Purpose: Checks the document readers' pinned installation, declared licence policy and sandbox binding.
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
    pins = (ROOT / runtime.declared()["readers"]).read_text(encoding="utf-8")
    pinned = dict(re.findall(r"^([\w-]+)==([\d.]+) \\\n\s+--hash=sha256:[0-9a-f]{64}$", pins,
                             re.MULTILINE))
    assert pinned == {"pypdf": "7.1.1", "openpyxl": "3.1.5", "et-xmlfile": "2.0.0"}
    assert readers.versions == pinned
    assert install.scan(readers.home) == []
    kinds = {p.suffix for p in readers.readers.rglob("*") if p.is_file()}
    assert kinds <= {".py", ".typed", ".txt", ".rst", ".python", "", ".json"}, kinds
    assert runtime.preflight()["state"] == "ready"


# The scan refuses plain strong copyleft and compiled readers, while upstream LGPL and fonts pass.
def test_the_scan_enforces_the_declared_policy_and_pure_python_readers(readers, tmp_path):
    copy = tmp_path / "copy"
    shutil.copytree(readers.home, copy)
    site = copy / runtime.READERS
    bad = site / "gplthing-1.0.dist-info"
    bad.mkdir()
    (bad / "METADATA").write_text("Metadata-Version: 2.4\nName: gplthing\nVersion: 1.0\n"
                                  "License-Expression: GPL-3.0-only\n", encoding="utf-8")
    weak = site / "weak-1.0.dist-info"
    weak.mkdir()
    (weak / "METADATA").write_text("Metadata-Version: 2.4\nName: weak\nVersion: 1.0\n"
                                   "License-Expression: LGPL-2.1-or-later\n", encoding="utf-8")
    (weak / "LICENSE").write_text("GNU LESSER GENERAL PUBLIC LICENSE\n", encoding="utf-8")
    (site / "pypdf-7.1.1.dist-info" / "COPYING").write_text(
        "GNU GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007\n", encoding="utf-8")
    (site / "_speedups.cpython-312-x86_64-linux-gnu.so").write_bytes(b"\x7fELF")
    (site / "Lato.ttf").write_bytes(b"\0")
    said = " | ".join(install.scan(copy))
    assert "gplthing-1.0.dist-info declares the licence GPL-3.0-only" in said
    assert "COPYING holds a GNU GENERAL PUBLIC LICENSE text" in said
    assert "_speedups.cpython-312-x86_64-linux-gnu.so is a compiled library" in said
    assert "weak-1.0.dist-info" not in said and "Lato.ttf" not in said


# Writes a stand-in uv into folder: it records its arguments in uv-args.json and, for
# `pip install --target DIR`, copies source's files into DIR.
def _fake_uv(folder: Path, source: Path) -> Path:
    code = ("import json, shutil, sys\n"
            f"json.dump(sys.argv[1:], open({str(folder / 'uv-args.json')!r}, 'w'))\n"
            "target = sys.argv[sys.argv.index('--target') + 1]\n"
            f"shutil.copytree({str(source)!r}, target, dirs_exist_ok=True)\n")
    if sys.platform == "win32":
        # Windows runs no #! script: a .cmd file runs the script on this Python.
        (folder / "uv.py").write_text(code, encoding="utf-8")
        uv = folder / "uv.cmd"
        uv.write_text(f'@"{sys.executable}" "{folder / "uv.py"}" %*\n', encoding="utf-8")
        return uv
    uv = folder / "uv"
    uv.write_text(f"#!{sys.executable}\n{code}", encoding="utf-8")
    uv.chmod(uv.stat().st_mode | stat.S_IEXEC)
    return uv


# The installer asks uv for hash-checked wheels only, without dependencies; a part outside the
# declared policy refuses the whole install; a clean tree is marked and gets its notice index.
def test_the_installer_refuses_a_tree_outside_the_policy_and_installs_a_clean_one(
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
    (dirty / "pypdf-7.1.1.dist-info" / "COPYING").write_text("GNU AFFERO GENERAL PUBLIC LICENSE", encoding="utf-8")
    monkeypatch.setattr(toolchains, "uv", lambda: _fake_uv(tmp_path, dirty))
    with pytest.raises(InstallError, match="declared licence policy"):
        install.install_documents()
    args = json.loads((tmp_path / "uv-args.json").read_text(encoding="utf-8"))
    assert {"--require-hashes", "--no-deps", "--only-binary", ":all:", "--target"} <= set(args)
    assert Path(args[args.index("-r") + 1]).as_posix().endswith("config/documents/readers.txt")
    assert runtime.find() is None and not runtime.home_dir().exists()

    monkeypatch.setattr(toolchains, "uv", lambda: _fake_uv(tmp_path, clean))
    said = install.install_documents()
    assert "pypdf 7.1.1, openpyxl 3.1.5" in said and "licence scan clean" in said
    found = runtime.find()
    assert found is not None and found.home == runtime.home_dir()
    assert next(c for c in setup.components() if c.id == "documents").state == "ready"
    notices = json.loads((found.home / "licences" / "notices.json").read_text(encoding="utf-8"))
    assert notices["policy"] == "config/licences.yaml" and notices["components"]


# uv's cache for the readers' wheels is kept in the install's temporary folder (removed with it),
# never in the person's ~/.cache/uv.
def test_the_readers_install_keeps_uv_cache_in_its_own_folder(tmp_path, monkeypatch):
    from types import SimpleNamespace

    seen = {}

    def run(argv, **kw):
        seen.update(kw["env"])
        return SimpleNamespace(returncode=1, stdout="", stderr="error: Hash mismatch")

    monkeypatch.setattr(runtime, "declared", lambda: {"readers": "x.txt"})
    monkeypatch.setattr(runtime, "find", lambda: None)
    monkeypatch.setattr(runtime, "home_dir", lambda decl=None: tmp_path / "documents")
    monkeypatch.setattr(runtime, "digest", lambda decl=None: "d")
    monkeypatch.setattr(install.toolchains, "uv", lambda: Path("/uv"))
    monkeypatch.setattr(install.subprocess, "run", run)
    with pytest.raises(InstallError):
        install.install_documents()
    # The temporary folder the install makes beside the readers (.documents-*) holds the cache.
    assert seen["UV_CACHE_DIR"].startswith(str(tmp_path / ".documents-"))
    assert seen["UV_CACHE_DIR"].endswith("uv-cache")
