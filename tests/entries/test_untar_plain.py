# tests/entries/test_untar_plain.py
# Purpose: Checks how a tar is unpacked on Windows (harness/platform/shared/native/src/entries/unpack.rs; its Python
#   3.12 installers end at 3.12.10, whose tarfile filter has known bypasses): plain files and
#   folders written with the leading folders left out, links written as copies of what they lead
#   to inside the archive, and every name that is no plain place inside it refused.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import io
import tarfile
from pathlib import Path

import pytest

from harness.entries import install


# Returns: a tar archive at ``path`` of ``members`` ((name, kind, data or link target)).
def _tar(path: Path, members) -> Path:
    with tarfile.open(path, "w") as tar:
        for name, kind, value in members:
            info = tarfile.TarInfo(name)
            if kind == "dir":
                info.type = tarfile.DIRTYPE
                tar.addfile(info)
            elif kind == "file":
                info.size, info.mode = len(value), 0o755
                tar.addfile(info, io.BytesIO(value))
            else:
                info.type = tarfile.SYMTYPE if kind == "sym" else tarfile.LNKTYPE
                info.linkname = value
                tar.addfile(info)
    return path


# Unpacks ``archive`` into ``dest`` as on Windows.
def _unpack(archive: Path, dest: Path, strip: int = 0, only=(), skip=()) -> None:
    install._UNPACK.untar(archive, dest, "",
                          {**install._how(strip, only, skip, archive.name), "windows": True})


# Files and folders land with the first folder left out; a hard link and a symbolic link (to a
# file and, through ".", to a folder) are each a copy of what they lead to.
def test_files_folders_and_links_as_copies(tmp_path):
    archive = _tar(tmp_path / "a.tar", [
        ("pkg/", "dir", None),
        ("pkg/bin/", "dir", None),
        ("pkg/bin/tool", "file", b"run me"),
        ("pkg/lib/data.txt", "file", b"data"),
        ("pkg/bin/again", "hard", "pkg/bin/tool"),
        ("pkg/bin/alias", "sym", "tool"),
        ("pkg/share", "sym", "./lib"),
    ])
    out = tmp_path / "out"
    _unpack(archive, out, strip=1)
    assert (out / "bin" / "tool").read_bytes() == b"run me"
    assert (out / "lib" / "data.txt").read_bytes() == b"data"
    assert (out / "bin" / "again").read_bytes() == b"run me"
    assert (out / "bin" / "alias").read_bytes() == b"run me"
    assert (out / "share" / "data.txt").read_bytes() == b"data"
    assert not any(p.is_symlink() for p in out.rglob("*"))


# ``only`` keeps just the members named.
def test_only_keeps_what_it_names(tmp_path):
    archive = _tar(tmp_path / "a.tar", [("x/keep.txt", "file", b"k"), ("x/drop.txt", "file", b"d")])
    _unpack(archive, tmp_path / "out", only=("x/keep.txt",))
    assert sorted(p.name for p in (tmp_path / "out").rglob("*.txt")) == ["keep.txt"]


# Each name that is not a plain place inside the archive is refused, nothing written for it.
@pytest.mark.parametrize("name", ["../escape.txt", "/abs.txt", "a/../../b.txt", "c:drive.txt",
                                  "dir\\..\\..\\x.txt", "aux.txt", "sub/NUL", "trail.",
                                  "space ", "file.txt:stream"])
def test_a_name_outside_or_not_plain_is_refused(tmp_path, name):
    archive = _tar(tmp_path / "a.tar", [(name, "file", b"x")])
    with pytest.raises(install.InstallError):
        _unpack(archive, tmp_path / "out")
    assert not (tmp_path / "escape.txt").exists()


# A link that leads out of the archive, or a hard link to nothing written before it, is refused.
@pytest.mark.parametrize("member", [("up", "sym", "../../etc/passwd"), ("abs", "sym", "/etc/passwd"),
                                    ("hard", "hard", "missing.txt")])
def test_a_link_out_or_to_nothing_is_refused(tmp_path, member):
    archive = _tar(tmp_path / "a.tar", [member])
    with pytest.raises(install.InstallError):
        _unpack(archive, tmp_path / "out")


# A device or other special member is refused.
def test_a_special_member_is_refused(tmp_path):
    archive = tmp_path / "a.tar"
    with tarfile.open(archive, "w") as tar:
        info = tarfile.TarInfo("fifo")
        info.type = tarfile.FIFOTYPE
        tar.addfile(info)
    with pytest.raises(install.InstallError):
        _unpack(archive, tmp_path / "out")
