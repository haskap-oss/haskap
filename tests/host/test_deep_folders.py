"""Folders an agent has put in one another for ever: Haskap goes over them, and removes them, in little memory and goes on."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness.runtime import anchored, file_lock

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Windows holds no path this long")

LOOKS = """
import resource, sys
from pathlib import Path
from harness.platform import native
resource.setrlimit(resource.RLIMIT_AS, (2 << 30, 2 << 30))
at = Path(sys.argv[1])
kept = native.part("kept_copies")
watch = native.part("file_watch").FileWatch([("w", at)])
found = {"snapshot": [str(p) for p in kept.snapshot(at, 20000)], "names": [str(p) for p in kept.names(at, "")]}
(at / "top.md").write_text("more", encoding="utf-8")
found["watch"] = [c["path"] for c in watch.scan()]
from harness.runtime import anchored, file_lock
import os
os.mkdir(at / "other")
os.rename(at / ("d" * 250) / ("d" * 250), at / "other" / "moved")
anchored.remove(at.parent, "deep/other")
file_lock.rmtree(at)
assert not at.exists()
for what, names in found.items():
    print(what, "top.md" in names or "w/top.md" in names, len(names), max(map(len, names)))
"""


@pytest.fixture
def deep(tmp_path):
    """A folder with a file and 3000 folders in one another, each with a file and a second folder beside the next."""
    top = tmp_path / "deep"
    top.mkdir()
    (top / "top.md").write_text("x", encoding="utf-8")
    at = os.open(top, os.O_RDONLY)
    for _ in range(3000):
        os.close(os.open("a.md", os.O_CREAT | os.O_WRONLY, dir_fd=at))
        os.mkdir("s" * 250, dir_fd=at)
        os.mkdir("d" * 250, dir_fd=at)
        below = os.open("d" * 250, os.O_RDONLY, dir_fd=at)
        os.close(at)
        at = below
    os.close(at)
    yield top
    for shut in (top, top / ("d" * 250), top / ("d" * 250) / ("d" * 250)):
        if shut.exists():
            shut.chmod(0o700)
    subprocess.run(["rm", "-rf", str(top)], check=True)


def test_folders_in_one_another_for_ever_do_not_take_all_memory(deep):
    got = subprocess.run([sys.executable, "-c", LOOKS, str(deep)], check=False, capture_output=True, text=True,
                         cwd=Path(__file__).resolve().parents[2], timeout=300)
    assert got.returncode == 0, got.stderr[-2000:]
    for line in got.stdout.splitlines():
        what, top, _files, longest = line.split()
        assert top == "True", what
        assert int(longest) < 4200, (what, longest)
    assert len(got.stdout.splitlines()) == 3


# Each way Haskap removes what a program it does not trust may have filled, folders nobody may open among it.
REMOVERS = {
    "a temporary folder": "file_lock.temporary_folder(dir=at.parent)",
    "a run's cache": "from harness.entries import entry_cache; entry_cache._RULES.remove(at)",
    "an installation": "from harness.entries import install; install._remove_tree(at)",
    "an image": "from harness.runtime import container; container._rmtree(at)",
    "a run's folder on another machine": "from harness.entries import remote_agent; remote_agent._remove(str(at))",
}
REMOVES = """
import os, resource, sys
from pathlib import Path
from harness.runtime import file_lock
at = Path(sys.argv[1])
what = sys.argv[2]
if "temporary_folder" in what:
    kept = eval(what)
    os.rename(at, Path(kept.name) / "deep")
    os.chmod(kept.name, 0)
    at, what = Path(kept.name), "kept.cleanup()"
else:
    exec(what.split(";")[0])                          # (What it imports is not measured.)
resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30))
exec(what)
assert not os.path.lexists(at)
"""


@pytest.mark.parametrize("what", REMOVERS)
def test_each_way_removes_them_in_little_memory_with_what_nobody_may_open(deep, what):
    if what == "a run's folder on another machine" and sys.platform != "linux":
        pytest.skip("entries run on Linux machines alone")
    (deep / ("d" * 250) / ("d" * 250)).chmod(0)
    (deep / ("d" * 250)).chmod(0o400)
    if what != "a temporary folder":
        deep.chmod(0)                                 # (Only one's own folder that one may write in can be moved.)
    got = subprocess.run([sys.executable, "-c", REMOVES, str(deep), REMOVERS[what]], check=False, capture_output=True,
                         text=True, cwd=Path(__file__).resolve().parents[2], timeout=300)
    assert got.returncode == 0, got.stderr[-2000:]
    assert not deep.exists()


def test_a_temporary_folder_is_removed_when_it_ends_and_says_what_it_could_not_remove(tree, monkeypatch):
    with file_lock.temporary_folder(prefix="hx-", dir=tree) as made:
        assert Path(made).parent == tree and Path(made).name.startswith("hx-")
        (Path(made) / "link").symlink_to(tree / "e")
    assert not os.path.lexists(made) and (tree / "e" / "file").is_file()
    with file_lock.temporary_folder(dir=tree) as made:        # (Removed by what was in it: no error, as Python's own.)
        os.rmdir(made)

    def refused(*_a, **_k):
        raise PermissionError(13, "no")

    for quiet in (False, True):
        kept = file_lock.temporary_folder(dir=tree, ignore_cleanup_errors=quiet)
        (Path(kept.name) / "file").write_text("x", encoding="utf-8")
        with monkeypatch.context() as m:
            m.setattr(os, "unlink", refused)
            if quiet:
                kept.cleanup()
            else:
                with pytest.raises(PermissionError):
                    kept.cleanup()
        assert (Path(kept.name) / "file").is_file()


def test_folders_nobody_may_open_go_only_where_that_is_asked(tree):
    if os.geteuid() == 0:
        pytest.skip("root may do everything")
    (tree / "a" / "b").chmod(0)
    (tree / "a").chmod(0o500)
    with pytest.raises(PermissionError):
        file_lock.rmtree(tree)
    beside = tree.parent / "beside"
    beside.chmod(0o500)
    file_lock.rmtree(tree, unlock=True)
    assert not tree.exists()
    assert beside.stat().st_mode & 0o777 == 0o500 and (beside / "stays").is_file()
    beside.chmod(0o700)


@pytest.fixture
def tree(tmp_path):
    """A folder with files, folders in one another and links to what is beside it."""
    (tmp_path / "beside").mkdir()
    (tmp_path / "beside" / "stays").write_text("x", encoding="utf-8")
    top = tmp_path / "top"
    for rel in ("a/b/c", "a/d", "e"):
        (top / rel).mkdir(parents=True)
        (top / rel / "file").write_text("x", encoding="utf-8")
    (top / "a" / "link").symlink_to(tmp_path / "beside")
    (top / "a" / "b" / "up").symlink_to("../../..")
    os.mkfifo(top / "e" / "pipe")
    return top


@pytest.mark.parametrize("remove", [file_lock.rmtree, lambda top: anchored.remove(top.parent, top.name)])
def test_a_folder_is_removed_with_all_it_holds_and_no_link_is_followed(tree, remove):
    before = len(os.listdir("/proc/self/fd")) if sys.platform == "linux" else 0
    remove(tree)
    assert [p.name for p in tree.parent.iterdir()] == ["beside"]
    assert (tree.parent / "beside" / "stays").read_text(encoding="utf-8") == "x"
    assert before == (len(os.listdir("/proc/self/fd")) if sys.platform == "linux" else 0)


def test_what_is_no_folder_is_refused_or_left_alone(tree):
    link = tree / "a" / "link"
    for path, error in ((link, OSError), (tree / "e" / "file", NotADirectoryError), (tree / "none", FileNotFoundError)):
        with pytest.raises(error) as got:
            file_lock.rmtree(path)
        assert str(path) in str(got.value)
        file_lock.rmtree(path, ignore_errors=True)
    assert link.is_symlink() and (tree / "e" / "file").is_file()


@pytest.mark.parametrize("mode", [0o000, 0o400, 0o500])
def test_a_folder_that_cannot_be_removed_is_told_and_the_rest_goes_where_errors_do_not_matter(tree, mode):
    if os.geteuid() == 0:
        pytest.skip("root may do everything")
    shut = tree / "a" / "b"
    shut.chmod(mode)
    try:
        with pytest.raises(PermissionError) as got:
            file_lock.rmtree(tree)
        assert str(shut) in str(got.value)
        file_lock.rmtree(tree, ignore_errors=True)
        assert [p.relative_to(tree).as_posix() for p in sorted(tree.rglob("*")) if p != shut and shut not in p.parents] == ["a"]
    finally:
        shut.chmod(0o700)
    assert (shut / "c").is_dir()


def test_a_folder_moved_while_it_is_removed_leads_to_nothing_else(tree, monkeypatch):
    real, moved = os.rmdir, tree.parent / "beside" / "moved"

    def rmdir(name, *, dir_fd=None):
        real(name, dir_fd=dir_fd)
        if name == "c":                                # (The folder it is at, a/b, is somewhere else now.)
            os.rename(tree / "a" / "b", moved)

    monkeypatch.setattr(os, "rmdir", rmdir)
    with pytest.raises(OSError, match="moved while it was removed"):
        file_lock.rmtree(tree)
    assert (tree.parent / "beside" / "stays").is_file()
    assert moved.is_dir()
