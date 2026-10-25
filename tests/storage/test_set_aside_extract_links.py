# tests/storage/test_set_aside_extract_links.py
# Purpose: Checks that restoring set-aside files never writes through a link among the
#   folders of the restored copy.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import io
import tarfile
from pathlib import Path

import pytest

from harness.runtime import workcopy_state


# Writes a tar at path holding one regular file per name.
def _tar(path: Path, names: list[str]) -> Path:
    with tarfile.open(path, "w") as t:
        for name in names:
            data = b"kept\n"
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return path


# A link in the restored tree above the set-aside folder is refused; nothing lands outside.
def test_a_link_above_the_set_aside_folder_is_refused(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "restored"
    root.mkdir()
    (root / ".haskap-worktrees").symlink_to(outside)
    tar = _tar(tmp_path / "aside.tar", ["notes.txt"])
    with pytest.raises(workcopy_state.StateError, match="link"):
        workcopy_state._safe_extract(tar, root / ".haskap-worktrees" / "w.set-aside", root)
    assert list(outside.iterdir()) == []


# A link inside the set-aside folder (a parent of an entry) is refused as well.
def test_a_link_among_an_entrys_parents_is_refused(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    dest = tmp_path / "restored" / "aside"
    dest.mkdir(parents=True)
    (dest / "sub").symlink_to(outside)
    tar = _tar(tmp_path / "aside.tar", ["sub/new.txt"])
    with pytest.raises(workcopy_state.StateError, match="link"):
        workcopy_state._safe_extract(tar, dest, tmp_path / "restored")
    assert list(outside.iterdir()) == []


# Ordinary nested entries are still extracted.
def test_plain_nested_entries_are_extracted(tmp_path):
    dest = tmp_path / "restored" / "aside"
    tar = _tar(tmp_path / "aside.tar", ["a/b/c.txt", "d.txt"])
    assert workcopy_state._safe_extract(tar, dest, tmp_path / "restored") == ["a/b/c.txt", "d.txt"]
    assert (dest / "a" / "b" / "c.txt").read_bytes() == b"kept\n"
