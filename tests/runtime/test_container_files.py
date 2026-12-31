# tests/runtime/test_container_files.py
# Purpose: harness.runtime.container_files: files copied into and out of a container's own
#   layer never reach anything outside it, whatever links the container's programs made there,
#   also while they are changing them.
#   * a plain copy in and out, a link that stays in the layer gone through as in the container;
#   * an absolute link, a link that climbs out and a chain of links refused, with nothing
#     written, read or named outside;
#   * a folder swapped for a link while files go in and out: nothing outside is ever touched;
#   * the container's /tmp must be a folder of its own.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import io
import itertools
import os
import sys
import tarfile
import threading
import time

import pytest

from harness.runtime import container_files as files

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason=(
    "Haskap's container engine runs on Linux only"))


# Returns: A tar of ``members``: name -> bytes (a file), None (a folder), a str (a link to it) or
#   ("hard", name).
def _tar(members: dict) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, what in members.items():
            info = tarfile.TarInfo(name)
            info.mtime = 1_700_000_000
            if what is None:
                info.type = tarfile.DIRTYPE
            elif isinstance(what, str):
                info.type, info.linkname = tarfile.SYMTYPE, what
            elif isinstance(what, tuple):
                info.type, info.linkname = tarfile.LNKTYPE, what[1]
            else:
                info.size, info.mode = len(what), 0o777
            tar.addfile(info, io.BytesIO(what) if isinstance(what, bytes) else None)
    return buf.getvalue()


# Returns: The tar ``data``, open to be read (all of it is in memory).
def _read(data: bytes) -> tarfile.TarFile:
    return tarfile.open(fileobj=io.BytesIO(data))


@pytest.fixture
def places(tmp_path):
    upper, person = tmp_path / "upper", tmp_path / "person"
    upper.mkdir()
    person.mkdir()
    (person / "mine").write_text("the person's")
    return upper, person


# Everything of the person's folder, as it must stay.
def _untouched(person) -> bool:
    return {p.name: p.read_text() for p in person.iterdir()} == {"mine": "the person's"}


def test_files_go_in_and_out(places):
    upper, _person = places
    files.put(upper, "/root/new", _tar({"d": None, "d/a": b"one", "b/c": b"two", "l": "d/a",
                                        "h": ("hard", "d/a"), "../up": b"no", "/abs": b"no"}))
    at = upper / "root" / "new"
    assert (at / "d" / "a").read_bytes() == b"one" and (at / "b" / "c").read_bytes() == b"two"
    assert os.readlink(at / "l") == "d/a" and (at / "h").samefile(at / "d" / "a")
    assert (at / "d" / "a").stat().st_mtime == 1_700_000_000
    assert (at / "b" / "c").stat().st_mode & 0o777 == 0o755
    assert not (at / "abs").exists() and not (upper / "root" / "up").exists()
    # A shorter file over a longer one, and through a link that stays in the layer.
    files.put(upper, "/root/new", _tar({"l": "d"}))
    (at / "to").symlink_to("../new/b")
    files.put(upper, "/root/new/to", _tar({"c": b"2"}))
    assert (at / "b" / "c").read_bytes() == b"2"
    got = _read(files.get(upper, "/root/new"))
    assert sorted(got.getnames()) == ["new", "new/b", "new/b/c", "new/d", "new/d/a", "new/h",
                                      "new/l", "new/to"]
    assert got.extractfile("new/b/c").read() == b"2"
    assert got.getmember("new/to").issym()
    one = _read(files.get(upper, "root/new/to/c"))
    assert one.getnames() == ["c"]
    assert _read(files.get(upper, "/")).getnames()[0] == "upper"
    with pytest.raises(FileNotFoundError):
        files.get(upper, "/root/none")


@pytest.mark.parametrize("to", ["{person}", "../person", "deep/../../person", "chain", "loop"])
def test_a_link_out_is_refused_both_ways(places, to):
    upper, person = places
    (upper / "deep").mkdir()
    (upper / "chain").symlink_to("chain2")
    (upper / "chain2").symlink_to(person)
    (upper / "loop").symlink_to("loop")
    (upper / "out").symlink_to(to.format(person=person))
    for path, member in (("/out", "new"), ("/", "out/new"), ("/", "out/sub/new")):
        with pytest.raises((files.Refused, tarfile.TarError, OSError)):
            files.put(upper, path, _tar({member: b"written"}))
    with pytest.raises(files.Refused):
        files.get(upper, "/out/mine")
    assert _untouched(person)
    # The link itself is copied out as the link it is, nothing of what it names.
    whole = _read(files.get(upper, "/"))
    assert whole.getmember("upper/out").issym()
    assert not any("mine" in n for n in whole.getnames())


def test_a_link_member_that_leads_out_is_refused(places):
    upper, person = places
    for member in ({"l": str(person)}, {"l": "../person"}, {"h": ("hard", "../person/mine")}):
        with pytest.raises((OSError, tarfile.TarError)):
            files.put(upper, "/", _tar(member))
    # And a hard link through a link the container made.
    (upper / "out").symlink_to(person)
    with pytest.raises((OSError, tarfile.TarError)):
        files.put(upper, "/", _tar({"h": ("hard", "out/mine")}))
    assert _untouched(person) and not (upper / "h").exists()


# (Each level is an open handle of Haskap's own process, which has only so many.)
def test_a_path_of_very_many_folders_is_refused(places):
    upper, _person = places
    with pytest.raises(files.Refused):
        files.put(upper, "/", _tar({"d/" * 1000 + "f": b"x"}))
    files.put(upper, "/", _tar({"d/" * 150 + "f": b"x"}))
    assert files.get(upper, "/" + "d/" * 150 + "f")


def test_a_hard_link_to_what_is_no_file_is_refused(places):
    upper, _person = places
    with pytest.raises((OSError, KeyError, tarfile.TarError)):
        files.put(upper, "/", _tar({"l": "none", "h": ("hard", "l")}))
    assert not (upper / "none").exists()


def test_what_is_no_file_is_never_written_to_or_waited_for(places):
    upper, _person = places
    os.mkfifo(upper / "pipe")
    with pytest.raises(OSError):
        files.put(upper, "/", _tar({"pipe": b"x"}))
    assert _read(files.get(upper, "/pipe")).getmember("pipe").isfifo()


# A program in the container swaps a folder for a link to the person's and back as fast as it
# can, while files go into that folder and out of it.
def test_a_folder_swapped_for_a_link_while_files_are_copied(places):
    upper, person = places
    (upper / "work").mkdir()
    (upper / "work" / "mine").write_text("the container's")
    (upper / "link").symlink_to(person)
    done = threading.Event()

    # (The copy makes the folder anew when it finds none: that one is moved away.)
    def move(a: str, b: str) -> None:
        for n in itertools.count():
            try:
                return os.rename(upper / a, upper / b)
            except OSError:
                os.rename(upper / b, upper / f"old-{time.monotonic_ns()}-{n}")

    def swap() -> None:
        while not done.is_set():
            move("work", "kept")
            move("link", "work")
            move("work", "link")
            move("kept", "work")

    t = threading.Thread(target=swap)
    t.start()
    went = refused = 0
    try:
        body = _tar({"new": b"written", "sub/new": b"written"})
        for _ in range(3000):
            try:
                files.put(upper, "/work", body)
                got = _read(files.get(upper, "/work/mine"))
                assert got.extractfile("mine").read() == b"the container's"
                went += 1
            except (OSError, tarfile.TarError):
                refused += 1
    finally:
        done.set()
        t.join()
    assert _untouched(person)
    assert went and refused


def test_tmp_must_be_a_folder_of_the_container(places):
    upper, person = places
    assert files.own_tmp(upper) == upper / "tmp" and (upper / "tmp").is_dir()
    assert files.own_tmp(upper) == upper / "tmp"
    for to in (person, "root"):
        (upper / "tmp").unlink() if (upper / "tmp").is_symlink() else (upper / "tmp").rmdir()
        (upper / "tmp").symlink_to(to)
        with pytest.raises(files.Refused):
            files.own_tmp(upper)
