# tests/host/test_plain_copy.py
# Purpose: Folders that confined code could write are copied without following links, not even one put in the place of
#   a folder while it is copied; and a working copy with its modes, times and links.
# Used by: pytest (scripts/run_tests.py collects it).
from __future__ import annotations

import contextlib
import errno
import os
import platform
import shutil
import subprocess
import sys
import threading
from pathlib import Path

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


# Returns: How each adapter copies a project, or a plugin in it, that an agent may still be changing.
def _adapters_copies():
    from adapters._shared.project_copy import copy_project
    from adapters.copilot_cli_adapter.plugins import copied
    from adapters.opengrep_adapter.runner import copy_with_git
    from adapters.osv_scanner_adapter.runner import _build_copy

    return {"project": copy_project, "opengrep": copy_with_git, "osv": _build_copy,
            "copilot": lambda ws, to: copied(ws / "sub" / "plugin", ws, to)}


@pytest.mark.skipif(os.name == "nt", reason="there a folder is copied by its path")
@pytest.mark.parametrize("how", ["project", "opengrep", "osv", "copilot"])
def test_no_adapters_copy_of_a_project_is_led_out_of_it(tmp_path, how):
    src = _made_by_confined_code(tmp_path / "ws")
    for d, says in ((src / "sub", "a project"), (tmp_path / "person", "TOPSECRET")):
        for n in range(100):
            (d / "plugin").mkdir(parents=True, exist_ok=True)
            (d / f"{n}.txt").write_text(says, encoding="utf-8")
            (d / "plugin" / f"{n}.txt").write_text(says, encoding="utf-8")
    with swapping(src / "sub", tmp_path / "person"):
        for n in range(60):
            dest = tmp_path / "copies" / str(n)
            dest.parent.mkdir(exist_ok=True)
            with contextlib.suppress(OSError):
                _adapters_copies()[how](src, dest)
            for at, _folders, names in os.walk(dest):
                files = [Path(at, f) for f in names if not os.path.islink(os.path.join(at, f))]
                assert not [f for f in files if f.read_text(encoding="utf-8") == "TOPSECRET"]
            shutil.rmtree(dest, ignore_errors=True)


# What is left out of a copy: a folder beside a file of a name (Cargo's target), what is over the most it may hold; and
# a folder in the project is reached through no link.
def test_a_copy_leaves_out_what_it_is_told_to(tmp_path):
    src = _made_by_confined_code(tmp_path / "ws")
    for d in ("crate/target", "crate/src", "target", "sub/.venv"):
        (src / d).mkdir(parents=True)
        (src / d / "x").write_text("1234", encoding="utf-8")
    (src / "crate" / "Cargo.toml").write_text("", encoding="utf-8")
    os.symlink(src / "sub", src / "way")

    def held(name):
        return sorted(p.relative_to(tmp_path / name).as_posix() for p in (tmp_path / name).rglob("*"))

    assert plain_copy.copy_tree(src, tmp_path / "1", beside=[("Cargo.toml", "target")], links=False,
                                leave_out=[".venv"])
    assert held("1") == ["crate", "crate/Cargo.toml", "crate/src", "crate/src/x", "metrics.json", "sub", "sub/a.txt",
                         "target", "target/x"]
    assert plain_copy.copy_tree(src, tmp_path / "2", rel="crate/src", most=4) and held("2") == ["x"]
    assert not plain_copy.copy_tree(src, tmp_path / "3", rel="crate/src", most=3)
    for n, rel in enumerate(("way", "way/.venv", "../person", "none")):
        with pytest.raises((OSError, ValueError)):
            plain_copy.copy_tree(src, tmp_path / f"no{n}", rel=rel)
        assert not (tmp_path / f"no{n}").exists()


# A disk that fails while it is asked where a file's data is never leaves a copy with zeros in the data's place: the file is
# read whole, or the copy fails and says of which file. (The system is made to answer so in a process of its own.)
@pytest.mark.skipif(sys.platform != "linux" or platform.machine() not in ("x86_64", "aarch64"),
                    reason="makes the system fail as Linux on these processors can")
@pytest.mark.parametrize("later", [False, True])
def test_a_disk_error_is_never_copied_as_zeros(tmp_path, later):
    src = tmp_path / "src"
    src.mkdir()
    with open(src / "holes.bin", "wb") as f:
        f.write(b"a" * (1 << 20))
        f.seek(8 << 20)
        f.write(b"b" * (1 << 20))
    done = subprocess.run([sys.executable, "-c", _FAILING_DISK, str(src), str(tmp_path / "dest"), str(int(later))],
                          check=False, capture_output=True, text=True, timeout=60)
    if later:
        assert (done.returncode, done.stdout.strip()) == (1, f"{errno.EIO} {src / 'holes.bin'}"), done.stderr
    else:
        assert done.returncode == 0, done.stderr
        assert (tmp_path / "dest" / "holes.bin").read_bytes() == (src / "holes.bin").read_bytes()


# Has each question where data begins (lseek's SEEK_DATA; for argument 3 "1" those after a file's start) answered with a
# disk error, then copies argument 1 to argument 2.
_FAILING_DISK = """
import ctypes, platform, struct, sys
from pathlib import Path
from harness.runtime import plain_copy
number, later = {"x86_64": 8, "aarch64": 62}[platform.machine()], sys.argv[3] == "1"
rules = [(0x20, 0, 0, 0), (0x15, 0, 5, number), (0x20, 0, 0, 32), (0x15, 0, 3, 3), (0x20, 0, 0, 24),
         (0x15, 1 if later else 0, 0, 0), (0x06, 0, 0, 0x00050000 | 5), (0x06, 0, 0, 0x7FFF0000)]
kept = ctypes.create_string_buffer(b"".join(struct.pack("HBBI", *r) for r in rules))
program = ctypes.create_string_buffer(struct.pack("HxxxxxxP", len(rules), ctypes.addressof(kept)))
libc = ctypes.CDLL(None, use_errno=True)
assert libc.prctl(38, 1, 0, 0, 0) == 0
assert libc.prctl(22, 2, program, 0, 0) == 0
try:
    plain_copy.copy_tree(Path(sys.argv[1]), Path(sys.argv[2]))
except OSError as e:
    print(e.errno, e.filename)
    sys.exit(1)
"""


# However deep its folders go, a project is copied and looked at whole, with few files held open at once.
@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no path as long")
def test_folders_of_any_depth_are_copied_and_looked_at(tmp_path):
    import resource

    from harness.host import run_files

    src, want = tmp_path / "src", {}
    at = src
    for n in range(400):
        for name in ("a", "z"):
            (at / name).mkdir(parents=True)
            (at / name / "f").write_text(f"{name}{n}", encoding="utf-8")
            want[str((at / name / "f").relative_to(src))] = f"{name}{n}"
        at = at / "m"
        at.mkdir()
    was = resource.getrlimit(resource.RLIMIT_NOFILE)
    held = os.dup(0)
    os.close(held)
    resource.setrlimit(resource.RLIMIT_NOFILE, (max(held, *map(int, os.listdir("/dev/fd"))) + 64, was[1]))
    try:
        plain_copy.copy_tree(src, tmp_path / "dest")
        seen = run_files.snapshot(src)
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, was)
    assert {p: (tmp_path / "dest" / p).read_text(encoding="utf-8") for p in want} == want
    assert set(want) <= set(seen) and run_files.snapshot(tmp_path / "dest") == seen
