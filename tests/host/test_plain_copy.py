# tests/host/test_plain_copy.py
# Purpose: Folders that confined code could write are copied without following links.
from __future__ import annotations

import os

from harness.host import graph
from harness.runtime.plain_copy import copy_plain


def _made_by_confined_code(root):
    root.mkdir()
    (root / "metrics.json").write_text("{}", encoding="utf-8")
    (root / "sub").mkdir()
    (root / "sub" / "a.txt").write_text("a", encoding="utf-8")
    return root


def test_a_link_is_left_out_and_never_followed(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("TOPSECRET", encoding="utf-8")
    src = _made_by_confined_code(tmp_path / "out")
    os.symlink(secret, src / "leak")
    os.symlink(tmp_path, src / "dir_leak")
    dest = tmp_path / "kept"
    copy_plain(src, dest)
    assert (dest / "metrics.json").read_text(encoding="utf-8") == "{}"
    assert (dest / "sub" / "a.txt").read_text(encoding="utf-8") == "a"
    assert not os.path.lexists(dest / "leak")
    assert not os.path.lexists(dest / "dir_leak")


def test_a_dangling_link_does_not_fail_the_copy(tmp_path):
    src = _made_by_confined_code(tmp_path / "out")
    os.symlink(tmp_path / "nowhere", src / "dangling")
    dest = tmp_path / "kept"
    dest.mkdir()
    copy_plain(src, dest, dirs_exist_ok=True)
    assert (dest / "metrics.json").is_file()
    assert not os.path.lexists(dest / "dangling")


def test_graph_copy_folder_does_not_follow_links(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("TOPSECRET", encoding="utf-8")
    src = _made_by_confined_code(tmp_path / "documents")
    os.symlink(secret, src / "leak")
    graph.copy_folder(src, tmp_path / "again")
    assert (tmp_path / "again" / "sub" / "a.txt").is_file()
    assert not os.path.lexists(tmp_path / "again" / "leak")
