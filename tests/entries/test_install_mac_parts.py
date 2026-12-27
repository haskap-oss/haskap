# tests/entries/test_install_mac_parts.py
# Purpose: What an installation unpacks for a Mac: a conda package (a zip whose pkg-….tar.zst
#   holds its files, a download's ``member``) and a macOS disk image (``unpack: dmg``), which is
#   opened by macOS's own hdiutil on a Mac alone. Off a Mac a stand-in takes hdiutil's place: a
#   folder copied where the image would be opened.
# Used by: scripts/run_tests.py.

from __future__ import annotations

import io
import os
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from harness.entries import install, manifest
from harness.entries.install import InstallError

URL = "https://example.org/App.dmg"


# Returns: A conda package at ``path`` whose files are ``files`` (path: bytes, or a link's target).
def _conda(path: Path, files: dict[str, bytes | str]) -> Path:
    import zstandard

    plain = io.BytesIO()
    with tarfile.open(fileobj=plain, mode="w") as tar:
        for name, body in files.items():
            info = tarfile.TarInfo(name)
            if isinstance(body, str):
                info.type, info.linkname = tarfile.SYMTYPE, body
                tar.addfile(info)
            else:
                info.size, info.mode = len(body), 0o755 if name.startswith("bin/") else 0o644
                tar.addfile(info, io.BytesIO(body))
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("metadata.json", "{}")
        z.writestr("pkg-tool-1.0-0.tar.zst", zstandard.ZstdCompressor().compress(plain.getvalue()))
    return path


# A conda package's own files are placed as an archive's are: those ``only`` names, its links and
# its programs' permission to run kept.
@pytest.mark.skipif(sys.platform == "win32", reason="its files hold a link, for Linux and a Mac")
def test_a_conda_packages_files_are_placed(tmp_path):
    got = _conda(tmp_path / "got", {"bin/tool": b"program", "lib/libt.1.0.dylib": b"library",
                                    "lib/libt.1.dylib": "libt.1.0.dylib",
                                    "include/t.h": b"header"})
    d = manifest.Download(url="https://example.org/tool-1.0-0.conda", sha256="a" * 64,
                          unpack="zip", member="pkg-tool-1.0-0.tar.zst", to="tool",
                          only=("bin/tool", "lib"))
    work = tmp_path / "work"
    work.mkdir()
    install._place(d, got, work)
    assert (work / "tool/lib/libt.1.dylib").read_bytes() == b"library"
    assert os.access(work / "tool/bin/tool", os.X_OK)
    assert not (work / "tool/include").exists()


# A disk image is pinned for a Mac alone, and has no member.
def test_a_disk_image_is_pinned_for_a_mac_alone():
    release = {"url": URL, "sha256": "a" * 64, "unpack": "dmg", "to": "app"}
    kept = manifest.Install(method="release", program="app/App.app/Contents/MacOS/app",
                            release={"darwin-arm64": release})
    assert kept.release["darwin-arm64"].unpack == "dmg"
    for plat in ("linux-x64", "windows-x64"):
        with pytest.raises(ValueError, match="darwin-\\* platform only"):
            manifest.Install(method="release", program="app/x", release={plat: release})
    with pytest.raises(ValueError, match="no 'member'"):
        manifest.Download(url=URL, sha256="a" * 64, unpack="dmg", member="x.tar.gz")


# Off a Mac a disk image is refused, not opened.
def test_off_a_mac_a_disk_image_is_never_opened(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    got = tmp_path / "got"
    got.write_bytes(b"koly")
    with pytest.raises(InstallError, match="on a Mac only"):
        install._place(manifest.Download(url=URL, sha256="a" * 64, unpack="dmg", to="app"),
                       got, tmp_path / "work")


# Stands in for hdiutil: "attach" copies the folder ``volume`` to where the image would be opened
#   (or fails as an image that cannot be opened does, when there is none), "detach" is noted.
# Returns: The list its commands are kept in.
def _hdiutil(monkeypatch, volume: Path | None) -> list[list[str]]:
    import shutil

    calls: list[list[str]] = []

    def run(argv, **kw):
        assert argv[0] == install.HDIUTIL and kw["stdin"] == subprocess.DEVNULL
        calls.append(argv)
        if argv[1] == "attach":
            if volume is None:
                return subprocess.CompletedProcess(argv, 1, "", "hdiutil: attach failed")
            at = Path(argv[argv.index("-mountpoint") + 1])
            shutil.copytree(volume, at, symlinks=True, dirs_exist_ok=True)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(install.subprocess, "run", run)
    return calls


# On a Mac the image is opened read-only, the app copied with its own links and its programs'
# permission to run, and the image closed again; what is beside the app (a link to
# /Applications) is not taken.
@pytest.mark.skipif(sys.platform == "win32", reason="an app's own links, for a Mac")
def test_an_apps_files_are_copied_out_of_the_opened_image(tmp_path, monkeypatch):
    volume = tmp_path / "volume"
    frame = volume / "App.app/Contents/Frameworks/F.framework/Versions"
    (frame / "A").mkdir(parents=True)
    (frame / "A/F").write_bytes(b"library")
    os.symlink("A", frame / "Current")
    program = volume / "App.app/Contents/MacOS/app"
    program.parent.mkdir()
    program.write_bytes(b"program")
    program.chmod(0o755)
    os.symlink("/Applications", volume / "Applications")
    calls = _hdiutil(monkeypatch, volume)
    d = manifest.Download(url=URL, sha256="a" * 64, unpack="dmg", to="app", only=("App.app",))
    work = tmp_path / "work"
    install._place(d, tmp_path / "got", work)
    at = work / "app/App.app/Contents"
    assert os.access(at / "MacOS/app", os.X_OK)
    assert os.readlink(at / "Frameworks/F.framework/Versions/Current") == "A"
    assert (at / "Frameworks/F.framework/Versions/Current/F").read_bytes() == b"library"
    assert sorted(p.name for p in (work / "app").iterdir()) == ["App.app"]
    assert [c[1] for c in calls] == ["attach", "detach"] and "-readonly" in calls[0]


# A link that leads out of what is copied is refused, and the image is still closed; so is an
# image that cannot be opened, or that holds none of what is asked for.
@pytest.mark.skipif(sys.platform == "win32", reason="an app's own links, for a Mac")
@pytest.mark.parametrize("to", ["/etc/passwd", "../../../outside"])
def test_a_link_leading_out_of_the_image_is_refused(to, tmp_path, monkeypatch):
    volume = tmp_path / "volume"
    (volume / "App.app/Contents").mkdir(parents=True)
    os.symlink(to, volume / "App.app/Contents/out")
    calls = _hdiutil(monkeypatch, volume)
    d = manifest.Download(url=URL, sha256="a" * 64, unpack="dmg", to="app", only=("App.app",))
    with pytest.raises(InstallError, match="leading out"):
        install._place(d, tmp_path / "got", tmp_path / "work")
    assert calls[-1][1] == "detach"
    with pytest.raises(InstallError, match="holds none of"):
        install._place(manifest.Download(url=URL, sha256="a" * 64, unpack="dmg", to="b",
                                         only=("Other.app",)), tmp_path / "got", tmp_path / "work")
    _hdiutil(monkeypatch, None)
    with pytest.raises(InstallError, match="could not open"):
        install._place(d, tmp_path / "got", tmp_path / "work")
