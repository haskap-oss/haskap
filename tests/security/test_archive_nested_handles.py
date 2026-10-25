# tests/security/test_archive_nested_handles.py
# Purpose: Checks that reading a nested archive entry closes every nested archive it opened,
#   and that an entry name made only of "!" separators is refused, not an IndexError.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import io
import zipfile

import pytest

from harness.runtime import archive_inspect as ai


# Returns the bytes of a zip holding the given {name: bytes} entries.
def _zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return buf.getvalue()


# Writes outer.zip holding middle.zip holding inner.zip holding part.txt; returns its path.
def _nested(tmp_path):
    inner = _zip({"part.txt": b"hello\n"})
    middle = _zip({"inner.zip": inner})
    path = tmp_path / "outer.zip"
    path.write_bytes(_zip({"middle.zip": middle}))
    return path


# Every ZipFile opened by read_entry and list_entries two levels deep is closed afterwards.
def test_every_nested_archive_is_closed(tmp_path, monkeypatch):
    path = _nested(tmp_path)
    opened: list[zipfile.ZipFile] = []
    real = ai._open_zip

    # Opens as the module does and keeps each archive for the check.
    def keep(src):
        zf = real(src)
        opened.append(zf)
        return zf

    monkeypatch.setattr(ai, "_open_zip", keep)
    assert ai.read_entry(path, "middle.zip!inner.zip!part.txt")["text"] == "hello\n"
    assert ai.list_entries(path, "middle.zip!inner.zip")["count"] == 1
    assert len(opened) == 6
    assert all(zf.fp is None for zf in opened)


# A nested archive that fails one level down is closed too.
def test_a_nested_archive_is_closed_when_the_next_level_is_refused(tmp_path, monkeypatch):
    path = _nested(tmp_path)
    opened: list[zipfile.ZipFile] = []
    real = ai._open_zip

    # Opens as the module does and keeps each archive for the check.
    def keep(src):
        zf = real(src)
        opened.append(zf)
        return zf

    monkeypatch.setattr(ai, "_open_zip", keep)
    with pytest.raises(ai.ArchiveRefused):
        ai.read_entry(path, "middle.zip!missing.zip!part.txt")
    assert all(zf.fp is None for zf in opened)


# An entry of "!" separators only is refused with the "name the entry" message.
def test_an_entry_of_separators_only_is_refused(tmp_path):
    path = _nested(tmp_path)
    with pytest.raises(ai.ArchiveRefused, match="name the entry"):
        ai.read_entry(path, "!!")
