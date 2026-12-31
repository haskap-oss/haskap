# tests/host/test_plain_copy.py
# Purpose: Folders that confined code could write are copied without following links, not even one put in the place of
#   a folder while it is copied; and a working copy with its modes, times and links.
# Used by: pytest (scripts/run_tests.py collects it).
from __future__ import annotations

import contextlib
import os
import shutil
import threading

import pytest

from harness.host import graph, route_copies
from harness.runtime import plain_copy
from harness.runtime.plain_copy import copy_plain
from tests.host.host_world import swapping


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


@pytest.mark.skipif(os.name == "nt", reason="there a folder is copied by its path")
def test_a_folder_swapped_for_a_link_while_it_is_copied_leads_nowhere(tmp_path):
    (tmp_path / "person").mkdir()
    src = _made_by_confined_code(tmp_path / "out")
    for n in range(100):
        (tmp_path / "person" / f"{n}.txt").write_text("TOPSECRET", encoding="utf-8")
        (src / "sub" / f"{n}.txt").write_text("a project", encoding="utf-8")
    with swapping(src / "sub", tmp_path / "person"):
        for n in range(40):
            dest = tmp_path / "kept" / str(n)
            with contextlib.suppress(OSError):
                copy_plain(src, dest)
            assert not [p for p in dest.rglob("*") if p.is_file() and p.read_text(encoding="utf-8") == "TOPSECRET"]
            assert (dest / "metrics.json").is_file()
            shutil.rmtree(dest)


@pytest.mark.skipif(os.name == "nt", reason="there are no such files")
def test_a_pipe_is_left_out_and_never_waited_for(tmp_path):
    src = _made_by_confined_code(tmp_path / "out")
    os.mkfifo(src / "sub" / "pipe")
    done = threading.Thread(target=copy_plain, args=(src, tmp_path / "kept"), daemon=True)
    done.start()
    done.join(20)
    assert not done.is_alive()
    assert sorted(os.listdir(tmp_path / "kept" / "sub")) == ["a.txt"]
    route_copies.copy_tree(src, tmp_path / "whole")
    assert sorted(os.listdir(tmp_path / "whole" / "sub")) == ["a.txt"]


# Returns: Everything in folder ``d``: {path: (mode, time, content or what a link names or None)}.
def _all(d):
    out = {}
    for p in [d, *d.rglob("*")]:
        about = p.lstat()
        out[p.relative_to(d).as_posix()] = (about.st_mode, about.st_mtime_ns, os.readlink(p) if p.is_symlink()
                                            else None if p.is_dir() else p.read_bytes())
    return out


def test_a_working_copy_is_copied_as_it_is(tmp_path):
    src = _made_by_confined_code(tmp_path / "ws")
    os.symlink("sub/a.txt", src / "in")
    os.symlink("/nowhere", src / "out")
    os.link(src / "sub" / "a.txt", src / "same")
    (src / "tool").write_bytes(b"#!/bin/sh\n")
    os.chmod(src / "tool", 0o755)
    (src / "empty").mkdir()
    with open(src / "holes", "wb") as f:
        f.seek(5_000_000)
        f.write(b"end")
        f.truncate(9_000_000)
    os.utime(src / "tool", ns=(1_700_000_000_123_456_789, 1_700_000_000_123_456_789))
    os.chmod(src / "sub", 0o555)
    os.utime(src / "sub", ns=(1_600_000_000_000_000_000, 1_600_000_000_000_000_000))
    try:
        route_copies.copy_tree(src, tmp_path / "copy")
        assert _all(tmp_path / "copy") == _all(src)
        assert os.path.samefile(tmp_path / "copy" / "same", tmp_path / "copy" / "sub" / "a.txt")
        if os.name != "nt":
            assert (tmp_path / "copy" / "holes").stat().st_blocks <= (src / "holes").stat().st_blocks + 64
        with pytest.raises(route_copies.CopiesError):
            route_copies.copy_tree(tmp_path / "none", tmp_path / "other")
        assert not (tmp_path / "other").exists()
    finally:
        for d in (src, tmp_path / "copy"):
            os.chmod(d / "sub", 0o755)


def test_one_file_or_folder_is_taken_only_where_no_link_leads(tmp_path):
    src = _made_by_confined_code(tmp_path / "ws")
    person = _made_by_confined_code(tmp_path / "person")
    os.symlink(person, src / "way")
    assert plain_copy.copy_file(src, "sub/a.txt", tmp_path / "to" / "a.txt")
    assert (tmp_path / "to" / "a.txt").read_text(encoding="utf-8") == "a"
    for rel, most in (("way/metrics.json", None), ("way/sub/a.txt", None), ("../person/metrics.json", None), ("sub", None),
                      ("none", None), ("sub/a.txt/x", None), ("metrics.json", 1)):
        assert not plain_copy.copy_file(src, rel, tmp_path / "no" / "x", most=most), rel
    assert not plain_copy.move_folder(src, "way/sub", tmp_path / "no" / "x")
    assert not plain_copy.move_folder(src, "metrics.json", tmp_path / "no" / "x")
    assert not (tmp_path / "no").exists() and (person / "sub" / "a.txt").is_file()
    assert plain_copy.move_folder(src, "sub", tmp_path / "moved" / "sub")
    assert (tmp_path / "moved" / "sub" / "a.txt").is_file() and not (src / "sub").exists()
