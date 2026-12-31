# tests/runtime/test_anchored.py
# Purpose: Checks the link-safe file operations inside a tree that agent code can change
#   (harness.runtime.anchored, and on Windows harness.platform.windows.windows_anchored) on every
#   platform: files written (parents made, rewritten shorter, bytes kept exactly), read, removed
#   and folders made inside the tree; a linked folder on the way (a symlink, on Windows a
#   junction) never followed, the victim it points to untouched, with UnsafePath (ELOOP); a link
#   at the last entry refused for reading and writing and removed itself, never its target; a
#   folder where a file belongs, a file where a folder belongs and paths leaving the tree
#   refused. A folder held is the one written: elsewhere a held folder renamed still takes the
#   write; on Windows it cannot be renamed while held. On Windows also: a name with a backslash
#   or a colon refused, a folder Windows places anywhere but in the one held refused, a file
#   made without its write bit read-only and still removable. The helpers on a held folder's
#   entries (lstat_at, mkdir_at, create_at, set_times, remove_at, link_at, symlink_at): an entry
#   seen as itself, a new file only where nothing is, a folder removed whole with the links
#   planted in it (a junction, a symbolic link where one may be made) removed themselves and
#   their targets untouched, and a link to Haskap's own folder or file (a junction and a copy on
#   Windows). A folder swept, a lock file opened and a folder further in copied follow no link, and an
#   anchor in a home kept for an entry is reached through none.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import errno
import hashlib
import os
import sys

import pytest

from harness.runtime import anchored

WINDOWS = sys.platform == "win32"


# Makes ``at`` a link to the folder ``target``: a junction on Windows (no privilege needed), a
#   symlink elsewhere.
def _link_folder(target, at) -> None:
    if WINDOWS:
        import _winapi

        _winapi.CreateJunction(str(target), str(at))
    else:
        os.symlink(target, at)


# Makes ``at`` a symlink to the file ``target``; skips the test on a Windows PC that may not make
#   one (no Developer Mode, not an administrator).
def _link_file(target, at) -> None:
    try:
        os.symlink(target, at)
    except OSError as exc:
        if WINDOWS and getattr(exc, "winerror", None) == 1314:
            pytest.skip("this Windows user may not make symbolic links (no Developer Mode)")
        raise


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "victim.txt").write_bytes(b"the person's own\n")
    return root, outside


def test_files_are_written_read_and_removed_inside_the_tree(tree):
    root, _ = tree
    anchored.write_bytes(root, "a/b/c.txt", b"one\r\ntwo\n\x1a three\n")
    assert (root / "a" / "b" / "c.txt").read_bytes() == b"one\r\ntwo\n\x1a three\n"
    assert anchored.read_bytes(root, "a/b/c.txt") == b"one\r\ntwo\n\x1a three\n"
    anchored.write_bytes(root, "a/b/c.txt", b"x")
    assert anchored.read_bytes(root, "a/b/c.txt") == b"x"
    assert anchored.digest(root, "a/b/c.txt") == hashlib.sha256(b"x").hexdigest()
    with pytest.raises(FileNotFoundError):
        anchored.digest(root, "a/missing.txt")
    assert anchored.read_bytes(root, "a/missing.txt") is None
    assert anchored.read_bytes(root, "nowhere/missing.txt") is None
    assert anchored.read_bytes(root.parent / "no-root", "a.txt") is None
    anchored.unlink(root, "a/b/c.txt")
    assert not (root / "a" / "b" / "c.txt").exists()
    anchored.unlink(root, "a/b/c.txt")
    anchored.unlink(root, "nowhere/c.txt")
    top = anchored.open_anchor(root)
    try:
        made = anchored.descend(top, "made", create=True)
        os.close(made)
        again = anchored.descend(top, "made", create=True)
        os.close(again)
        assert (root / "made").is_dir()
        with pytest.raises(FileNotFoundError):
            anchored.descend(top, "absent")
    finally:
        os.close(top)


def test_a_linked_folder_on_the_way_is_never_followed(tree):
    root, outside = tree
    # (Linux answers ENOTDIR to a link opened as a folder without following it, others ELOOP.)
    refused = (errno.ELOOP, errno.ENOTDIR)
    _link_folder(outside, root / "link")
    for act in (lambda: anchored.read_bytes(root, "link/victim.txt"),
                lambda: anchored.digest(root, "link/victim.txt"),
                lambda: anchored.write_bytes(root, "link/victim.txt", b"overwritten"),
                lambda: anchored.write_bytes(root, "link/new/file.txt", b"planted"),
                lambda: anchored.unlink(root, "link/victim.txt"),
                lambda: anchored.open_anchor(root / "link")):
        with pytest.raises(anchored.UnsafePath) as caught:
            act()
        assert caught.value.errno in refused
    top = anchored.open_anchor(root)
    try:
        with pytest.raises(anchored.UnsafePath) as caught:
            anchored.descend(top, "link", create=True)
        assert caught.value.errno in refused
    finally:
        os.close(top)
    assert (outside / "victim.txt").read_bytes() == b"the person's own\n"
    assert sorted(p.name for p in outside.iterdir()) == ["victim.txt"]


def test_a_linked_folder_as_the_last_entry_is_refused_and_removed_itself(tree):
    root, outside = tree
    _link_folder(outside, root / "link")
    with pytest.raises(anchored.UnsafePath) as caught:
        anchored.read_bytes(root, "link")
    assert caught.value.errno == errno.ELOOP
    anchored.unlink(root, "link")
    assert not os.path.lexists(root / "link")
    assert (outside / "victim.txt").read_bytes() == b"the person's own\n"


def test_a_linked_file_is_refused_and_removed_itself(tree):
    root, outside = tree
    _link_file(outside / "victim.txt", root / "link.txt")
    for act in (lambda: anchored.read_bytes(root, "link.txt"),
                lambda: anchored.digest(root, "link.txt"),
                lambda: anchored.write_bytes(root, "link.txt", b"overwritten")):
        with pytest.raises(anchored.UnsafePath) as caught:
            act()
        assert caught.value.errno == errno.ELOOP
    anchored.unlink(root, "link.txt")
    assert not os.path.lexists(root / "link.txt")
    assert (outside / "victim.txt").read_bytes() == b"the person's own\n"


def test_the_wrong_kind_of_entry_and_paths_out_of_the_tree_are_refused(tree):
    root, _ = tree
    (root / "folder").mkdir()
    (root / "file.txt").write_bytes(b"f")
    with pytest.raises(anchored.UnsafePath) as caught:
        anchored.read_bytes(root, "folder")
    assert caught.value.errno == errno.EINVAL
    with pytest.raises(IsADirectoryError):
        anchored.write_bytes(root, "folder", b"x")
    with pytest.raises(OSError) as caught:
        anchored.unlink(root, "folder")
    assert caught.value.errno in (errno.EISDIR, errno.EPERM)
    with pytest.raises(anchored.UnsafePath) as caught:
        anchored.write_bytes(root, "file.txt/inner.txt", b"x")
    assert caught.value.errno == errno.ENOTDIR
    with pytest.raises(anchored.UnsafePath) as caught:
        anchored.open_anchor(root / "file.txt")
    assert caught.value.errno == errno.ENOTDIR
    for rel in ("../outside/victim.txt", "a/../../x", "/etc/passwd", "", "."):
        with pytest.raises(anchored.UnsafePath) as caught:
            anchored.write_bytes(root, rel, b"x")
        assert caught.value.errno == errno.EINVAL
    assert (root / "folder").is_dir() and (root / "file.txt").read_bytes() == b"f"


@pytest.mark.skipif(WINDOWS, reason="a held folder cannot be renamed on Windows (next test)")
def test_a_held_folder_renamed_still_takes_the_write(tree):
    root, _ = tree
    (root / "a").mkdir()
    with anchored.parent_of(root, "a/file.txt") as (d, name):
        os.rename(root / "a", root / "moved")
        (root / "a").mkdir()
        fd = os.open(name, os.O_WRONLY | os.O_CREAT, 0o644, dir_fd=d)
        os.close(fd)
    assert (root / "moved" / "file.txt").exists() and not (root / "a" / "file.txt").exists()


@pytest.mark.skipif(not WINDOWS, reason="Windows' sharing modes")
def test_a_held_folder_cannot_be_renamed_or_deleted_on_windows(tree, tmp_path):
    root, _ = tree
    (root / "a" / "b").mkdir(parents=True)
    with anchored.parent_of(root, "a/b/file.txt") as (_d, _name):
        for held in (root, root / "a", root / "a" / "b"):
            with pytest.raises(PermissionError):
                os.rename(held, tmp_path / "moved")
        with pytest.raises(PermissionError):
            os.rmdir(root / "a" / "b")
    os.rename(root / "a", root / "free")
    assert (root / "free" / "b").is_dir()


@pytest.mark.skipif(not WINDOWS, reason="Windows names")
def test_a_name_with_a_backslash_or_a_colon_is_refused_on_windows(tree):
    from harness.platform.windows import windows_anchored

    root, _ = tree
    (root / "a").mkdir()
    for rel in ("a\\..\\..\\outside\\victim.txt", "a\\b.txt", "file.txt:stream", "C:x"):
        with pytest.raises(anchored.UnsafePath) as caught:
            anchored.write_bytes(root, rel, b"x")
        assert caught.value.errno == errno.EINVAL
    top = anchored.open_anchor(root)
    try:
        with pytest.raises(OSError) as caught:
            windows_anchored.open_dir("a\\..", dir_fd=top)
        assert caught.value.errno == errno.EINVAL
    finally:
        os.close(top)
    assert sorted(p.name for p in root.iterdir()) == ["a"]


@pytest.mark.skipif(not WINDOWS, reason="Windows' own path of a handle")
def test_a_folder_windows_places_elsewhere_is_refused(tree, monkeypatch):
    from harness.platform.windows import windows_anchored

    root, _ = tree
    (root / "a").mkdir()
    real = windows_anchored._final
    monkeypatch.setattr(windows_anchored, "_final",
                        lambda handle, name: ("\\Device\\Elsewhere\\a" if name == "a"
                                              else real(handle, name)))
    with pytest.raises(anchored.UnsafePath) as caught:
        anchored.write_bytes(root, "a/file.txt", b"x")
    assert caught.value.errno == errno.ELOOP
    assert not (root / "a" / "file.txt").exists()


@pytest.mark.skipif(not WINDOWS, reason="Windows' read-only attribute")
def test_a_file_made_without_its_write_bit_is_read_only_and_still_removed(tree):
    root, _ = tree
    anchored.write_bytes(root, "ro.txt", b"r", mode=0o444)
    assert os.stat(root / "ro.txt").st_file_attributes & 0x1
    assert anchored.read_bytes(root, "ro.txt") == b"r"
    anchored.unlink(root, "ro.txt")
    assert not (root / "ro.txt").exists()


# The entry helpers a caller holding a folder uses (anchored.lstat_at, mkdir_at, create_at,
# set_times, remove_at): an entry looked at as itself, a linked folder (a junction on Windows)
# S_IFLNK; a new file made only where nothing is, a planted link there refused and its target
# untouched; times set through the file's own descriptor; a folder removed with all it holds,
# the linked folder planted inside it removed itself and the folder it points to whole.
def test_a_held_folders_entries_are_looked_at_made_and_removed_as_themselves(tree):
    import stat

    root, outside = tree
    (outside / "inner").mkdir()
    (outside / "inner" / "deep.txt").write_bytes(b"deep\n")
    top = anchored.open_anchor(root)
    try:
        anchored.mkdir_at(top, "made")
        assert stat.S_ISDIR(anchored.lstat_at(top, "made").st_mode)
        with pytest.raises(FileExistsError):
            anchored.mkdir_at(top, "made")
        made = anchored.descend(top, "made")
        try:
            fd = anchored.create_at(made, "new.txt", 0o644)
            try:
                os.write(fd, b"new\n")
                anchored.set_times(fd, 1_000_000_000_000_000_000, 1_100_000_000_000_000_000)
            finally:
                os.close(fd)
            with pytest.raises(FileExistsError):
                os.close(anchored.create_at(made, "new.txt"))
            st = anchored.lstat_at(made, "new.txt")
            assert stat.S_ISREG(st.st_mode) and st.st_size == 4 and st.st_nlink == 1
            assert st.st_mtime_ns == 1_100_000_000_000_000_000
            _link_folder(outside, root / "made" / "planted")
            assert stat.S_ISLNK(anchored.lstat_at(made, "planted").st_mode)
            # A new file is never made through a planted link.
            with pytest.raises(FileExistsError):
                os.close(anchored.create_at(made, "planted"))
            (root / "made" / "sub").mkdir()
            _link_folder(outside / "inner", root / "made" / "sub" / "deeper")
        finally:
            os.close(made)
        with pytest.raises(FileNotFoundError):
            anchored.lstat_at(top, "missing")
        anchored.remove_at(top, "missing")
        anchored.remove_at(top, "made")
        assert not os.path.lexists(root / "made")
        # A linked folder as the entry itself: removed itself.
        _link_folder(outside, root / "link")
        anchored.remove_at(top, "link")
        assert not os.path.lexists(root / "link")
    finally:
        os.close(top)
    assert (outside / "victim.txt").read_bytes() == b"the person's own\n"
    assert (outside / "inner" / "deep.txt").read_bytes() == b"deep\n"
    assert sorted(p.name for p in outside.iterdir()) == ["inner", "victim.txt"]


# A symbolic link to a file planted inside a folder being removed (where this user may make one)
# is removed itself, its target kept; one at a new file's name is refused.
def test_a_planted_file_link_is_removed_itself_and_never_written_through(tree):
    root, outside = tree
    (root / "folder").mkdir()
    _link_file(outside / "victim.txt", root / "folder" / "link.txt")
    top = anchored.open_anchor(root)
    try:
        folder = anchored.descend(top, "folder")
        try:
            with pytest.raises(FileExistsError):
                os.close(anchored.create_at(folder, "link.txt"))
        finally:
            os.close(folder)
        anchored.remove_at(top, "folder")
    finally:
        os.close(top)
    assert not os.path.lexists(root / "folder")
    assert (outside / "victim.txt").read_bytes() == b"the person's own\n"


# A link to a folder or file of Haskap's own (anchored.link_at): a symbolic link elsewhere; on
# Windows a junction made through the held folder for a folder and a copy for a file. Nothing
# may be at its name already. A link's own text has no Windows form and is refused there.
def test_a_link_is_made_to_a_folder_or_file_of_haskaps_own(tree):
    import stat

    root, outside = tree
    (outside / "set").mkdir()
    (outside / "set" / "weights.bin").write_bytes(b"w" * 3000)
    top = anchored.open_anchor(root)
    try:
        anchored.link_at(top, "folder", outside / "set")
        anchored.link_at(top, "file", outside / "set" / "weights.bin")
        with pytest.raises(FileExistsError):
            anchored.link_at(top, "folder", outside)
        assert stat.S_ISLNK(anchored.lstat_at(top, "folder").st_mode)
        assert (root / "folder" / "weights.bin").read_bytes() == b"w" * 3000
        assert (root / "file").read_bytes() == b"w" * 3000
        if WINDOWS:
            assert os.path.isjunction(root / "folder")
            assert not os.path.islink(root / "file") and (root / "file").stat().st_mtime_ns == (
                outside / "set" / "weights.bin").stat().st_mtime_ns
            with pytest.raises(OSError) as caught:
                anchored.symlink_at(top, "text", "../elsewhere")
            assert caught.value.errno == errno.ENOTSUP
        else:
            assert os.path.islink(root / "file")
            anchored.symlink_at(top, "text", "../elsewhere")
            assert os.readlink(root / "text") == "../elsewhere"
        anchored.remove_at(top, "folder")
        anchored.remove_at(top, "file")
    finally:
        os.close(top)
    assert (outside / "set" / "weights.bin").read_bytes() == b"w" * 3000


# What Haskap itself puts in a tree replaces a link in its way, at the last place or before it,
# and never writes through one, nor through a file shared with another place; a folder at its
# place, or a file on the way, is refused.
def test_what_haskap_puts_replaces_a_link_in_its_way(tree):
    root, outside = tree
    victim = outside / "victim"
    victim.write_bytes(b"theirs")
    _link_folder(outside, root / "way")
    os.link(victim, root / "shared")
    anchored.put_bytes(root, "way/victim", b"ours")
    anchored.put_bytes(root, "shared", b"ours")
    assert victim.read_bytes() == b"theirs" and len(list(outside.iterdir())) == 2
    assert (root / "way" / "victim").read_bytes() == b"ours" == (root / "shared").read_bytes()
    for rel in ("way", "shared/x"):
        with pytest.raises(anchored.UnsafePath):
            anchored.put_bytes(root, rel, b"x")
    source = root / "from"
    source.mkdir()
    (source / "f").write_bytes(b"data")
    os.utime(source / "f", ns=(10**18, 10**18))
    anchored.put_file(source, "f", root, "a/b/f")
    assert (root / "a" / "b" / "f").read_bytes() == b"data"
    assert (root / "a" / "b" / "f").stat().st_mtime_ns == 10**18
    _link_folder(outside, source / "out")
    with pytest.raises(anchored.UnsafePath):
        anchored.put_file(source, "out/victim", root, "stolen")
    assert not (root / "stolen").exists()


# A file that says it has a great deal of room it has not, as a run can make one, takes no more in its copy.
@pytest.mark.skipif(sys.platform != "linux", reason="shown so on Linux")
def test_a_hole_in_a_file_stays_one_in_its_copy(tree):
    root, _outside = tree
    source = root / "from"
    source.mkdir()
    with open(source / "f", "wb") as fh:
        for at in (0, 5 << 30, (9 << 30) + 7):
            fh.seek(at)
            fh.write(b"data")
        fh.truncate(1 << 40)
    anchored.put_tree(source, root, "to")
    st = (root / "to" / "f").stat()
    assert st.st_size == 1 << 40 and st.st_blocks * 512 < 1 << 20
    with open(root / "to" / "f", "rb") as fh:
        for at in (0, 5 << 30, (9 << 30) + 7):
            fh.seek(at)
            assert fh.read(5) == b"data\0"


# A tree is copied with what its links inside it lead to; one leading out, to nothing or round
# in a circle is left out and named, and so is a tree that is itself a link.
def test_a_tree_is_copied_without_what_its_links_lead_out_to(tree):
    root, outside = tree
    (outside / "victim").write_bytes(b"theirs")
    source = root / "from"
    (source / "sub" / "deep").mkdir(parents=True)
    (source / "sub" / "f").write_bytes(b"f")
    (source / "empty").mkdir()
    _link_folder(outside, source / "out")
    _link_folder(source / "sub", source / "in")
    _link_folder(source / "sub", source / "sub" / "deep" / "round")
    assert anchored.put_tree(source, root, "to") == [
        "in/deep/round", "out", "sub/deep/round"]
    got = sorted(p.relative_to(root / "to").as_posix() for p in (root / "to").rglob("*"))
    assert got == ["empty", "in", "in/deep", "in/f", "sub", "sub/deep", "sub/f"]
    _link_folder(outside, root / "whole")
    assert anchored.put_tree(root / "whole", root, "whole-to") == ["."]
    assert not (root / "whole-to").exists()


# A file is moved in by its name, or by the first free one beside it, a dangling link counted as
# taken.
def test_a_file_is_moved_in_by_a_free_name(tree, tmp_path):
    root, outside = tree
    _link_folder(outside, root / "way")
    names = []
    for data in (b"1", b"2"):
        (tmp_path / "new").write_bytes(data)
        names.append(anchored.move_in(tmp_path / "new", root, "way/a.txt"))
    assert names == [root / "way" / "a.txt", root / "way" / "a (1).txt"]
    assert [p.read_bytes() for p in names] == [b"1", b"2"]
    assert [p.name for p in outside.iterdir()] == ["victim.txt"] and not (tmp_path / "new").exists()


# A folder is made in the place of a link, at the last place or before it, its permissions set
# only when asked; and a file that could not be written whole leaves the one that was there.
def test_a_folder_and_a_file_are_put_whole(tree, monkeypatch):
    root, outside = tree
    _link_folder(outside, root / "way")
    assert anchored.folder(root, "way/in") == root / "way" / "in"
    assert (root / "way" / "in").is_dir() and [p.name for p in outside.iterdir()] == ["victim.txt"]
    if not WINDOWS:
        (root / "way" / "in").chmod(0o755)
        anchored.folder(root, "way/in", mode=0o700)
        assert (root / "way" / "in").stat().st_mode & 0o777 == 0o755
        anchored.folder(root, "way/in", mode=0o700, always=True)
        anchored.folder(root, "new", mode=0o700)
        assert {(root / n).stat().st_mode & 0o777 for n in ("way/in", "new")} == {0o700}
        anchored.put_bytes(root, "f", b"old")
        with pytest.raises(TypeError):
            anchored.put_bytes(root, "f", "not bytes")
        assert (root / "f").read_bytes() == b"old"
        assert sorted(p.name for p in root.iterdir()) == ["f", "new", "way"]


# A folder is emptied of what is to go, itself in the place of a link; what a link in it leads to stays.
def test_a_folder_is_swept_of_what_is_to_go(tree):
    root, outside = tree
    _link_folder(outside, root / "way")
    assert anchored.swept(root, "way/in", lambda _n, _st: True) == root / "way" / "in"
    assert [p.name for p in outside.iterdir()] == ["victim.txt"]
    here = root / "way" / "in"
    (here / "old" / "deep").mkdir(parents=True)
    (here / "keep").write_bytes(b"kept")
    _link_folder(outside, here / "led")
    anchored.swept(root, "way/in", lambda n, _st: n != "keep")
    assert [p.name for p in here.iterdir()] == ["keep"]
    assert [p.name for p in outside.iterdir()] == ["victim.txt"]
    with pytest.raises(anchored.UnsafePath):
        anchored.swept(root, "way/in/keep", lambda _n, _st: True)


# A lock file is made where none is or something else is in its place, and is the same one after that.
def test_a_lock_file_is_never_opened_through_a_link(tree):
    root, outside = tree
    victim = outside / "victim.txt"
    was = victim.read_bytes()
    _link_file(victim, root / "a.lock")
    (root / "b.lock").mkdir()
    if not WINDOWS:
        os.mkfifo(root / "c.lock")
    for name in ("a.lock", "b.lock", "c.lock"):
        one, two = anchored.lock_file(root, name), anchored.lock_file(root, name)
        try:
            os.write(one, b"x")
            assert os.path.samestat(os.fstat(one), os.fstat(two))
            assert (root / name).is_file() and not (root / name).is_symlink()
        finally:
            os.close(one)
            os.close(two)
    assert victim.read_bytes() == was


# Of a folder further in than its anchor, no link on the way to it is followed.
def test_a_tree_further_in_is_copied_from_where_it_is(tree):
    root, outside = tree
    (outside / "in").mkdir()
    (outside / "in" / "f").write_bytes(b"theirs")
    (root / "from" / "in").mkdir(parents=True)
    (root / "from" / "in" / "f").write_bytes(b"ours")
    _link_folder(outside / "in", root / "from" / "in" / "out")
    assert anchored.put_tree(root, root, "to", "from/in") == ["out"]
    assert [p.name for p in (root / "to").iterdir()] == ["f"]
    _link_folder(outside, root / "way")
    with pytest.raises(anchored.UnsafePath):
        anchored.put_tree(root, root, "stolen", "way/in")
    assert not (root / "stolen" / "f").exists()


# An anchor inside a home Haskap keeps for an entry is reached from the home: a link on the way to it is
# refused, or replaced where Haskap puts something, and never followed.
def test_an_anchor_in_a_kept_home_is_reached_through_no_link(tree, monkeypatch):
    root, outside = tree
    monkeypatch.setattr("harness.paths.data_dir", lambda: root)
    home = root / anchored.KEPT_HOMES / "agent"
    home.mkdir(parents=True)
    victim = outside / "in" / "deep" / "f"
    victim.parent.mkdir(parents=True)
    victim.write_bytes(b"theirs")
    _link_folder(outside / "in", home / "way")
    at = home / "way" / "deep"
    assert anchored.names_in(at.parent, "deep") == []
    for do in (lambda: anchored.read_bytes(at, "f"), lambda: anchored.unlink(at, "f"), lambda: anchored.remove(at, "f"),
               lambda: anchored.put_file(at, "f", root, "stolen"), lambda: anchored.read_bytes(home / "x" / ".." / "way", "f")):
        with pytest.raises(anchored.UnsafePath):
            do()
    if sys.platform.startswith("linux"):
        with pytest.raises(anchored.UnsafePath):
            os.close(anchored.hold(at, "f"))
    anchored.put_bytes(at, "f", b"ours")
    assert not (home / "way").is_symlink() and (at / "f").read_bytes() == b"ours" == anchored.read_bytes(at, "f")
    assert victim.read_bytes() == b"theirs" and [p.name for p in victim.parent.iterdir()] == ["f"]
    # (Elsewhere the way to the anchor is the caller's: a folder of the person's may be reached through a link.
    #   So may a project of theirs in a folder that is called as Haskap's is.)
    project = outside / anchored.KEPT_HOMES / "project"
    project.mkdir(parents=True)
    for folder in (root, project):
        _link_folder(outside / "in", folder / "way")
        assert anchored.read_bytes(folder / "way" / "deep", "f") == b"theirs"


# A home that the person moved to another disk, with a link in its place, is used there; a link further in is
# followed no more than elsewhere, and neither is one at a folder of that name that is not Haskap's own.
def test_a_home_the_person_moved_elsewhere_is_used_there(tree, monkeypatch):
    root, outside = tree
    monkeypatch.setattr("harness.paths.data_dir", lambda: root)
    (root / anchored.KEPT_HOMES).mkdir()
    (outside / "moved").mkdir()
    home = root / anchored.KEPT_HOMES / "agent"
    _link_folder(outside / "moved", home)
    anchored.put_bytes(home / "data", "in/f", b"ours")
    anchored.put_bytes(home, "g", b"ours")
    assert (outside / "moved" / "data" / "in" / "f").read_bytes() == b"ours" == anchored.read_bytes(home / "data", "in/f")
    assert home.is_symlink() and anchored.read_bytes(home, "g") == b"ours"
    assert anchored.names_in(home, "data") == ["in"]
    (outside / "theirs").mkdir()
    (outside / "theirs" / "f").write_bytes(b"theirs")
    _link_folder(outside / "theirs", home / "way")
    other = root / "scratch" / anchored.KEPT_HOMES
    other.mkdir(parents=True)
    _link_folder(outside / "theirs", other / "agent")
    for at in (home / "way", other / "agent"):
        with pytest.raises(anchored.UnsafePath):
            anchored.read_bytes(at, "f")
    if sys.platform.startswith("linux"):
        os.close(anchored.hold(home / "data", "in/f"))
