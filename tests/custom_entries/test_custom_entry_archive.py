# tests/custom_entries/test_custom_entry_archive.py
# Purpose: Checks a custom entry as one file: the same files come out as went in and nothing of
#   this computer goes with them, and a hostile archive is refused with nothing written outside
#   its new folder.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import io
import stat
import zipfile

import pytest

from harness.custom_entries import archive, folder
from harness.custom_entries.refusals import CustomRefused
from tests.support.custom_entries_world import EXAMPLE


# An archive of ``rows``: (name, bytes, mode) or a ZipInfo with its bytes.
def zipped(*rows) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data, mode in rows:
            i = zipfile.ZipInfo(name)
            i.create_system, i.external_attr = 3, mode << 16
            i.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(i, data)
    return out.getvalue()


def test_what_comes_out_is_what_went_in_and_nothing_else_is_said(tmp_path):
    data = archive.pack(EXAMPLE)
    archive.unpack(data, tmp_path / "entry")
    assert folder.digest(tmp_path / "entry") == folder.digest(EXAMPLE)
    assert archive.pack(tmp_path / "entry") == data
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert z.comment == b"" and all(
            i.date_time[0] == 1980 and not i.extra and not i.comment for i in z.infolist())


REG, LINK, DEVICE, DIR = (stat.S_IFREG | 0o644, stat.S_IFLNK | 0o777, stat.S_IFCHR | 0o666,
                          stat.S_IFDIR | 0o755)


@pytest.mark.parametrize("row", [
    ("../out.md", b"x", REG), ("tool/../../out.md", b"x", REG), ("/etc/out.md", b"x", REG),
    ("tool\\..\\out.md", b"x", REG), ("C:/out.md", b"x", REG), ("tool//x.py", b"x", REG),
    ("tool/link", b"/etc/passwd", LINK), ("tool/device", b"", DEVICE), ("tool/", b"", DIR),
    ("tool/CON.py", b"x", REG), ("tool/a\u202eb.py", b"x", REG), ("tool/a\nb", b"x", REG),
    ("tool/__pycache__/x.pyc", b"x", REG), (".git/config", b"x", REG),
    ("adapter/sender.py", b"x", REG), ("setup.py", b"x", REG),
    ("/".join(["tool", *"abcdefghijklmn", "x.py"]), b"x", REG),
])
def test_a_file_that_may_not_be_there_refuses_the_whole_archive(tmp_path, row):
    with pytest.raises(CustomRefused):
        archive.unpack(zipped(("README.md", b"x", REG), row), tmp_path / "in" / "entry")
    assert not list(tmp_path.glob("*.md")) and not (tmp_path / "in" / "out.md").exists()
    assert not [p for p in tmp_path.rglob("*") if p.is_symlink()]


def test_two_names_that_are_one_file_somewhere_are_refused(tmp_path):
    with pytest.raises(CustomRefused):
        archive.unpack(zipped(("tool/a.py", b"1", REG), ("tool/A.py", b"2", REG)),
                       tmp_path / "entry")


def test_what_it_unpacks_to_is_counted_not_what_it_claims(tmp_path, monkeypatch):
    monkeypatch.setattr(folder, "MAX_FILE", 1 << 16)
    monkeypatch.setattr(folder, "MAX_BYTES", 1 << 17)
    bomb = zipped(("tool/big", b"\0" * (1 << 20), REG))
    assert len(bomb) < 4000
    with pytest.raises(CustomRefused, match="too large"):
        archive.unpack(bomb, tmp_path / "one")
    # (The size the directory gives is the archive's own word.)
    lying = bytearray(bomb)
    at = lying.rindex(b"PK\x01\x02")
    lying[at + 24:at + 28] = (10).to_bytes(4, "little")
    with pytest.raises(CustomRefused):
        archive.unpack(bytes(lying), tmp_path / "two")
    many = zipped(*[(f"tool/{n}", b"\0" * (1 << 16), REG) for n in range(3)])
    with pytest.raises(CustomRefused, match="too large"):
        archive.unpack(many, tmp_path / "three")
    monkeypatch.setattr(folder, "MAX_FILES", 2)
    with pytest.raises(CustomRefused, match="too large"):
        archive.unpack(zipped(*[(f"tool/{n}", b"", REG) for n in range(3)]), tmp_path / "four")


@pytest.mark.parametrize("data", [b"", b"PK", b"not a zip" * 100, b"PK\x05\x06" + b"\0" * 18])
def test_a_file_that_is_no_archive_is_refused(tmp_path, data):
    try:
        archive.unpack(data, tmp_path / "entry")
    except CustomRefused:
        return
    # (An empty archive unpacks to an empty folder, which is no entry.)
    from harness.custom_entries import store

    assert store.examined(tmp_path / "entry")[3] is not None
