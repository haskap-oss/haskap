# tests/installation/test_ffmpeg_toolchain.py
# Purpose: Checks Haskap's own FFmpeg install (harness.runtime.toolchain_install.install_ffmpeg,
#   config/toolchains.yaml ffmpeg): its pin is a PyPI wheel for each Linux machine, never a
#   dated build that can be pruned; the wheel is checked by size and sha256, its build archive
#   read from the pinned member, only the program, its licence and its source note taken, and
#   the program checked by its own sha256; a wheel or program that is not the pinned one, a
#   wheel without the build archive and a build whose ffmpeg is a link each install nothing.
#   VideoLingo pins the same wheel.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing is downloaded: the wheel is made here and served by tests/support/release_standin.py.

from __future__ import annotations

import hashlib
import io
import os
import tarfile
from pathlib import Path

import pytest
import yaml

from harness.entries import registry
from harness.runtime import toolchain_install, toolchains
from harness.runtime.toolchain_install import InstallError
from tests.support.release_standin import Releases, zip_bytes

PROGRAM = b"#!/bin/sh\necho ffmpeg 9\n"
MEMBER = "portable_ffmpeg_full/ffmpeg.tar.xz"
RAW = yaml.safe_load((Path(__file__).resolve().parents[2] / "config/toolchains.yaml")
                     .read_text(encoding="utf-8"))["ffmpeg"]


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


# Returns: A tar.xz of ``files`` ({name: bytes}) and ``links`` ({name: target}).
def _tar_xz(files: dict[str, bytes], links: dict[str, str] | None = None) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:xz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755
            tar.addfile(info, io.BytesIO(data))
        for name, target in (links or {}).items():
            info = tarfile.TarInfo(name)
            info.type, info.linkname = tarfile.SYMTYPE, target
            tar.addfile(info)
    return out.getvalue()


# Returns: A wheel like portable-ffmpeg-full's: the build archive at MEMBER, beside its own files.
def _wheel(build: bytes, member: str = MEMBER) -> bytes:
    return zip_bytes({member: (build, 0o100644),
                      "portable_ffmpeg_full/__init__.py": (b"", 0o100644),
                      "portable_ffmpeg_full-0.5.0.dist-info/RECORD": (b"", 0o100644)})


BUILD = {"ffmpeg": PROGRAM, "ffprobe": b"#!/bin/sh\n", "FFmpeg-GPL-3.0.txt": b"GPL-3.0\n",
         "SOURCE.txt": b"https://example.org/sources.zip\n", "THIRD_PARTY_NOTICES.txt": b"big\n",
         "PROVENANCE.json": b"{}\n"}


@pytest.fixture
def served(tmp_path, monkeypatch):
    monkeypatch.setattr(toolchains, "install_root", lambda: tmp_path / "toolchains")
    monkeypatch.setattr(toolchains, "is_darwin", lambda: False)
    monkeypatch.delenv("HASKAP_MIRROR", raising=False)
    with Releases(tmp_path / "served") as rel:
        def pin(wheel: bytes, **extra) -> dict:
            rel.put("/packages/ffmpeg.whl", wheel)
            decl = {"version": "9.0.2", "url": f"{rel.url}/packages/ffmpeg.whl",
                    "sha256": _sha(wheel), "size": len(wheel), "member": MEMBER,
                    "ffmpeg_sha256": _sha(PROGRAM), **extra}
            monkeypatch.setattr(toolchains, "ffmpeg_decl", lambda: dict(decl))
            return decl
        yield pin


def test_its_pin_is_a_pypi_wheel_on_every_linux_machine():
    raw = RAW
    for decl in (raw, {**raw, **raw["aarch64"]}):
        assert decl["url"].startswith("https://files.pythonhosted.org/packages/")
        assert decl["url"].endswith(".whl") and "FFmpeg-Builds" not in decl["url"]
        assert len(decl["sha256"]) == 64 and decl["size"] > 0
        assert len(decl["ffmpeg_sha256"]) == 64
    assert "x86_64" in raw["url"] and "aarch64" in raw["aarch64"]["url"]
    assert raw["member"] == MEMBER
    # VideoLingo fetches the same wheels' FFmpeg and FFprobe (its release download for each
    # platform).
    rel = registry.get("videolingo").manifest.install.release
    for key, want in (("linux-x64", raw), ("linux-arm64", raw["aarch64"])):
        ff = rel[key]
        assert ff.to == "ffmpeg/bin" and ff.member == MEMBER
        assert (ff.url, ff.sha256) == (want["url"], want["sha256"])


def test_installs_the_program_its_licence_and_source_note_only(served):
    decl = served(_wheel(_tar_xz(BUILD)))
    line = toolchain_install.install_ffmpeg()
    home = toolchains.ffmpeg_home_dir()
    assert "installed" in line and home.name == f"ffmpeg-9.0.2-{toolchains.machine()}"
    assert sorted(p.name for p in home.iterdir()) == sorted(
        ["ffmpeg", "FFmpeg-GPL-3.0.txt", "SOURCE.txt", toolchains.MARKER,
         toolchain_install.FETCHED_FROM])
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert (home / "ffmpeg").read_bytes() == PROGRAM and (home / "ffmpeg").stat().st_mode & 0o111
    assert (home / toolchains.MARKER).read_text(encoding="utf-8").strip() == decl["sha256"]
    assert toolchains.ffmpeg() == home / "ffmpeg"
    assert "is installed" in toolchain_install.install_ffmpeg()


@pytest.mark.parametrize("change,why", [
    (lambda d: d.update(sha256="0" * 64), "not the pinned build"),
    (lambda d: d.update(size=d["size"] - 1), "larger than its pinned size"),
    (lambda d: d.update(ffmpeg_sha256="0" * 64), "ffmpeg has sha256"),
    (lambda d: d.update(member="portable_ffmpeg_full/other.tar.xz"), "holds no build archive"),
], ids=["wheel-sha256", "wheel-size", "program-sha256", "no-member"])
def test_anything_but_the_pinned_build_installs_nothing(served, monkeypatch, change, why):
    decl = served(_wheel(_tar_xz(BUILD)))
    change(decl)
    monkeypatch.setattr(toolchains, "ffmpeg_decl", lambda: dict(decl))
    with pytest.raises(InstallError, match=why):
        toolchain_install.install_ffmpeg()
    assert not toolchains.ffmpeg_home_dir().exists() and toolchains.ffmpeg() is None


def test_a_build_whose_ffmpeg_is_a_link_installs_nothing(served):
    served(_wheel(_tar_xz({"SOURCE.txt": b"x\n"}, {"ffmpeg": "/usr/bin/ffmpeg"})))
    with pytest.raises(InstallError, match="holds no ffmpeg"):
        toolchain_install.install_ffmpeg()
    assert not toolchains.ffmpeg_home_dir().exists()
