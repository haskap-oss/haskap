# tests/entries/test_install_macos.py
# Purpose: Checks what installing a catalog entry does differently on a Mac (an installation
#   for a darwin-* platform_key; harness.entries.install's macOS section), run on Linux by
#   pointing platform_key at a Mac: a release's program that macOS would not run (a Linux ELF
#   program, a Mach-O one for another processor without Rosetta, an unsigned one on Apple
#   silicon) is refused with nothing installed, one it would run is installed; a build from
#   source is refused before anything is downloaded (and by source_build and py_source_build
#   themselves on macOS); on Linux none of it applies. A .pkg's link is never made through
#   another link. The tests marked darwin check codesign and the quarantine mark on a real Mac.
# Used by: pytest (scripts/run_tests.py collects it).

# ruff: noqa: F811 - ``world`` is a pytest fixture, imported to be used as one.
from __future__ import annotations

import hashlib
import struct
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import install, pkg_unpack, py_source_build, source_build
from harness.runtime.toolchain_install import InstallError
from tests.entries.test_pkg_unpack import _newc, _xar
from tests.entries.test_release_install import (  # noqa: F401 - the fixture
    BASE,
    DATA,
    world,
)
from tests.support.release_standin import tar_gz

ARM64, X64 = 0x0100000C, 0x01000007


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


# A thin 64-bit Mach-O header for ``cpu`` (the rest of the file is padding).
def _thin(cpu: int) -> bytes:
    return struct.pack("<II", 0xFEEDFACF, cpu) + b"\0" * 64


# A universal Mach-O header holding ``cpus``.
def _fat(*cpus: int) -> bytes:
    out = struct.pack(">II", 0xCAFEBABE, len(cpus))
    for c in cpus:
        out += struct.pack(">IIIII", c, 0, 4096, 64, 12)
    return out + b"\0" * 64


ELF = b"\x7fELF\x02\x01\x01" + b"\0" * 64


@pytest.fixture
def mac(monkeypatch):
    monkeypatch.setattr(install, "platform_key", lambda: "darwin-arm64")
    monkeypatch.setattr(install, "_rosetta", lambda: False)
    monkeypatch.setattr(install, "_codesign_problem", lambda prog: "")
    return monkeypatch


# Writes ``world``'s release entry for this platform with ``program`` as its program, served.
def _entry(world, program: bytes):
    archive = tar_gz({"tool-1.0/tool": (program, 0o644)})
    world["rel"].put("/tool/releases/download/v1/tool-mac.tar.gz", archive)
    return world["write"]({
        "method": "release", "program": "tool-1.0/tool",
        "release": {install.platform_key(): {"url": f"{BASE}/tool-mac.tar.gz",
                                             "sha256": _sha(archive), "unpack": "tar.gz"}},
        "data": [{"url": f"{BASE}/rules.json", "sha256": _sha(DATA), "unpack": "file",
                  "to": "data/rules.json"}]})


def test_a_linux_program_pinned_for_a_mac_is_refused_and_nothing_is_installed(world, mac):
    entry = _entry(world, ELF)
    with pytest.raises(InstallError, match=r"Linux program \(ELF\)"):
        install.install(entry, index_url=world["rel"].url)
    assert install.installed(entry) is None
    assert not install.install_dir(entry).exists()


@pytest.mark.parametrize("program", [_thin(ARM64), _fat(X64, ARM64), b"#!/bin/sh\necho hi\n"])
def test_a_program_this_mac_runs_is_installed(world, mac, program):
    entry = _entry(world, program)
    install.install(entry, index_url=world["rel"].url)
    dest = install.installed(entry)
    assert dest is not None and install.program(entry, dest).read_bytes() == program


def test_an_intel_program_on_apple_silicon_needs_rosetta(world, mac):
    entry = _entry(world, _thin(X64))
    with pytest.raises(InstallError, match="built for x64, not this Mac's arm64.*Rosetta"):
        install.install(entry, index_url=world["rel"].url)
    assert install.installed(entry) is None
    mac.setattr(install, "_rosetta", lambda: True)
    install.install(entry, index_url=world["rel"].url)
    assert install.installed(entry) is not None


def test_an_apple_silicon_program_on_an_intel_mac_is_refused(world, mac):
    mac.setattr(install, "platform_key", lambda: "darwin-x64")
    entry = _entry(world, _thin(ARM64))
    with pytest.raises(InstallError, match="built for arm64, not this Mac's x64"):
        install.install(entry, index_url=world["rel"].url)


def test_an_unsigned_program_on_apple_silicon_is_refused(world, mac):
    mac.setattr(install, "_codesign_problem", lambda prog: "code object is not signed at all")
    entry = _entry(world, _thin(ARM64))
    with pytest.raises(InstallError, match="not validly code-signed.*not signed at all"):
        install.install(entry, index_url=world["rel"].url)
    assert install.installed(entry) is None


def test_on_linux_a_program_is_not_checked(world, monkeypatch):
    monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    called = []
    monkeypatch.setattr(install, "_check_mac_program", lambda *a: called.append(a))
    monkeypatch.setattr(install, "_clear_quarantine", lambda *a: called.append(a))
    entry = _entry(world, ELF)
    install.install(entry, index_url=world["rel"].url)
    assert install.installed(entry) is not None and called == []
    assert install.mac_refusal(entry) == ""


def test_mach_o_processors_reads_thin_and_universal_headers_only():
    assert install.mach_o_processors(_thin(ARM64)) == {"arm64"}
    assert install.mach_o_processors(_fat(X64, ARM64)) == {"x64", "arm64"}
    assert install.mach_o_processors(_thin(7)) == set()          # i386
    assert install.mach_o_processors(ELF) is None
    assert install.mach_o_processors(b"#!/bin/sh\n") is None
    # A Java class file starts with CAFEBABE too; its "count" is its version.
    assert install.mach_o_processors(struct.pack(">II", 0xCAFEBABE, 0x34) + b"\0" * 8) is None


# A stand-in entry for mac_refusal: ``builds`` for darwin-arm64, ``archives`` a builds file.
def _fake(tmp_path, *, method="release", builds=(), archives=None):
    adapter = tmp_path / "adapter"
    adapter.mkdir(exist_ok=True)
    source_builds = ""
    if archives is not None:
        (adapter / "builds.txt").write_text("".join(
            f"https://example.org/{a} --hash=sha256:{'a' * 64}\n" for a in archives))
        source_builds = "builds.txt"
    inst = SimpleNamespace(method=method, source_builds=source_builds, environments={},
                           builds={"darwin-arm64": tuple(SimpleNamespace(name=b) for b in builds)})
    return SimpleNamespace(manifest=SimpleNamespace(name="Tool", install=inst),
                           adapter_dir=adapter)


def test_a_build_from_source_is_refused_on_a_mac(tmp_path, mac):
    why = install.mac_refusal(_fake(tmp_path, builds=["AFL++ 5.03c"]))
    assert "builds AFL++ 5.03c from source" in why and "Nothing was downloaded" in why
    why = install.mac_refusal(_fake(tmp_path, method="pip-venv",
                                    archives=["pkg-1.0.tar.gz", "other-1.0-py3-none-any.whl"]))
    assert "pkg-1.0.tar.gz" in why and ".whl" not in why
    # A vendor's wheel is installed as it is: nothing is built.
    assert install.mac_refusal(_fake(tmp_path, method="pip-venv",
                                     archives=["other-1.0-py3-none-any.whl"])) == ""
    assert install.mac_refusal(_fake(tmp_path)) == ""


def test_the_builders_refuse_on_macos_themselves(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    b = SimpleNamespace(name="AFL++", source="src")
    with pytest.raises(InstallError, match="not built unconfined"):
        source_build.build(SimpleNamespace(), b, tmp_path, tmp_path, tmp_path)
    archive = py_source_build.Archive("https://example.org/pkg-1.0.tar.gz", "a" * 64)
    with pytest.raises(py_source_build.BuildError, match="not built unconfined"):
        py_source_build.build_into(tmp_path, [archive], tmp_path, uv=Path("uv"),
                                   interpreter=None, tmp=tmp_path)


# A package whose link "d/l" leads to its own top, and whose second link "d/l/m" is placed
# through the first: it lands at the top and leads out from there.
def test_a_pkg_link_made_through_another_link_is_refused(tmp_path):
    pkg = tmp_path / "x.pkg"
    pkg.write_bytes(_xar([gzip_bytes(_newc([
        ("d", 0o040755, b"", 1, 2),
        ("d/l", 0o120777, b"..", 2, 1),
        ("d/l/m", 0o120777, b"../x", 3, 1)]))]))
    out = tmp_path / "out"
    with pytest.raises(pkg_unpack.PkgError, match="through another link|leads outside"):
        pkg_unpack.unpack(pkg, out)
    assert not (tmp_path / "x").exists()


def test_a_pkg_keeps_a_framework_link_made_after_its_files(tmp_path):
    pkg = tmp_path / "x.pkg"
    pkg.write_bytes(_xar([gzip_bytes(_newc([
        ("F.framework/Versions/Current", 0o120777, b"A", 1, 1),
        ("F.framework/Versions/A/F", 0o100755, b"bin", 2, 1)]))]))
    out = tmp_path / "out"
    pkg_unpack.unpack(pkg, out)
    assert (out / "F.framework/Versions/Current").is_symlink()
    assert (out / "F.framework/Versions/Current/F").read_bytes() == b"bin"


def gzip_bytes(b: bytes) -> bytes:
    import gzip

    return gzip.compress(b)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS only: codesign and xattrs")
def test_on_a_real_mac_codesign_and_quarantine(tmp_path):
    assert install._codesign_problem(Path("/bin/ls")) == ""
    f = tmp_path / "tool"
    f.write_bytes(_thin(ARM64))
    assert install._codesign_problem(f) != ""                   # not signed at all
    subprocess.run(["/usr/bin/xattr", "-w", install.QUARANTINE, "0081;0;test;", str(f)],
                   check=True)
    install._clear_quarantine(tmp_path)
    got = subprocess.run(["/usr/bin/xattr", str(f)], capture_output=True, text=True,
                         check=False).stdout
    assert install.QUARANTINE not in got
