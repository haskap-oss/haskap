# tests/host/test_kept_copies.py
# Purpose: Checks that a working copy is kept and put back exactly as it was (harness.host.kept_copies):
#   its files, their modes and times, links, empty folders and Git's own state; that what did not change
#   costs no room, nor all that did not beside what did; that Git is asked what is ignored only when that can
#   matter; that a large folder .gitignore names is only listed, and said to be left out once it changed; that a damaged or missing file is never put back as if it were whole; and that no link a run left
#   is followed.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from harness.host import kept_copies
from harness.host.kept_copies import Kept, KeptError
from tests.host.host_world import git_repo, swapping


# Returns: Everything in folder ``d``: {path: (mode, content or link target or None for a folder)}, Git's
#   objects aside.
def _all(d: Path) -> dict:
    out = {}
    for p in sorted(d.rglob("*")):
        rel = p.relative_to(d).as_posix()
        if rel.startswith(".git/objects"):
            continue
        out[rel] = (p.lstat().st_mode, os.readlink(p) if p.is_symlink() else None if p.is_dir()
                    else (p.read_bytes(), p.stat().st_mtime_ns))
    return out


def _git(ws: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(ws),
                           *args], check=True, capture_output=True, text=True).stdout


# Returns: How much the contents of ``k`` take on disk.
def _size(k: Kept) -> int:
    return sum(p.stat().st_size for p in (k.folder / "objects").rglob("*") if p.is_file())


@pytest.fixture
def ws(tmp_path) -> Path:
    repo = git_repo(tmp_path / "repo", {"app.py": "one\n", "docs/a.md": "a\n", ".gitignore": "libs/\n.cache/\n",
                                        "big.txt": os.urandom(40_000).hex()})
    at = tmp_path / "ws"
    shutil.copytree(repo, at, symlinks=True)
    return at


def test_a_copy_is_put_back_exactly_as_it_was(ws, tmp_path):
    k, base = Kept(tmp_path / "kept"), _git(ws, "rev-parse", "HEAD").strip()
    (ws / "app.py").write_text("two\n")
    os.chmod(ws / "app.py", 0o755)
    os.utime(ws / "app.py", (1_700_000_000, 1_700_000_000))
    os.symlink("app.py", ws / "link")
    (ws / "empty").mkdir()
    (ws / "libs").mkdir()
    (ws / "libs" / "x.so").write_bytes(b"\0\1")
    (ws / "docs" / "a.md").unlink()
    _git(ws, "add", "app.py")                      # (Git's index is part of it)
    (ws / "new.py").write_text("new\n")
    _git(ws, "commit", "-qm", "a step's own commit")
    was, first = _all(ws), k.keep(ws, base=base)
    # What came after is not in it.
    (ws / "app.py").write_text("three\n")
    shutil.rmtree(ws / "empty")
    (ws / "new.py").unlink()
    _git(ws, "commit", "-qam", "later")
    second = k.keep(ws, base=base)
    assert k.restore(first, tmp_path / "back", [ws]) == [] and _all(tmp_path / "back") == was
    assert _git(tmp_path / "back", "log", "--format=%s").split("\n")[0] == "a step's own commit"
    assert k.restore(second, tmp_path / "now", [ws]) == [] and _all(tmp_path / "now") == _all(ws)


def test_what_did_not_change_takes_no_room(ws, tmp_path):
    k, base = Kept(tmp_path / "kept"), _git(ws, "rev-parse", "HEAD").strip()
    k.keep(ws, base=base)
    first = _size(k)
    assert first < 20_000                          # (the project's own 80 KB file is not kept again)
    for n in range(5):
        (ws / "app.py").write_text(f"{n}\n")
        k.keep(ws, base=base)
    assert _size(k) - first < 20_000
    shared = Kept(tmp_path / "other")
    k.share(shared, [k.keep(ws, base=base)])
    assert shared.restore(k.keep(ws, base=base), tmp_path / "back", [ws]) == []
    kept = [p for p in (shared.folder / "objects").rglob("*") if p.is_file()]
    assert kept and all(p.stat().st_nlink > 1 for p in kept)


# Returns: ``ws`` with a hundred more files, and the commit it is at.
def _wide(ws: Path) -> str:
    (ws / "src").mkdir()
    for n in range(100):
        (ws / "src" / f"{n}.py").write_text(f"file {n}\n")
    return _git(ws, "rev-parse", "HEAD").strip()


def test_a_list_tells_only_what_is_another_than_before(ws, tmp_path):
    k, base = Kept(tmp_path / "kept"), _wide(ws)
    first = k.keep(ws, base=base)
    (ws / "src" / "1.py").write_text("changed\n")
    (ws / "src" / "2.py").unlink()
    (ws / "src" / "new.py").write_text("new\n")
    os.symlink("1.py", ws / "src" / "link")
    was, second = _all(ws), k.keep(ws, base=base)
    kept = k.get_json(second)
    assert kept["on"] == first and set(kept["changed"]) == {"src/1.py", "src/new.py"} and kept["gone"] == ["src/2.py"]
    assert kept["links"] == {"src/link": "1.py"} and "dirs" not in kept
    # The same copy has the same list, and what is as it was once more is told no more.
    assert k.keep(ws, base=base) == second
    (ws / "src" / "new.py").unlink()
    assert set(k.get_json(k.keep(ws, base=base))["changed"]) == {"src/1.py"}
    # Another run that is given the list has the one it is told on as well.
    other = Kept(tmp_path / "other")
    k.share(other, [second])
    for n, of in enumerate((k, other)):
        assert of.missing(second, [ws]) == {"files": [], "folders": []}
        assert of.restore(second, tmp_path / f"back{n}", [ws]) == [] and _all(tmp_path / f"back{n}") == was
    k._path(first).unlink()
    with pytest.raises(KeptError):
        k.restore(second, tmp_path / "no", [ws])
    assert not (tmp_path / "no").exists()
    # A list whose ground is gone is told whole again.
    assert "on" not in k.get_json(k.keep(ws, base=base))


def test_a_copy_that_is_much_another_is_listed_whole(ws, tmp_path):
    k, base = Kept(tmp_path / "kept"), _wide(ws)
    k.keep(ws, base=base)
    for n in range(60):
        (ws / "src" / f"{n}.py").write_text(f"another {n}\n")
    was, sha = _all(ws), k.keep(ws, base=base)
    assert "on" not in k.get_json(sha)
    assert k.restore(sha, tmp_path / "back", [ws]) == [] and _all(tmp_path / "back") == was


# (What is on the disk of what was read may be behind: it is written again only once much is another.)
def test_a_program_that_goes_on_with_the_copy_of_another_lists_it_the_same(ws, tmp_path):
    k, base = Kept(tmp_path / "kept"), _wide(ws)
    time.sleep(0.1)                                # (A file changed just before it is read is read once more.)
    k.keep(ws, base=base)
    on_disk = k._index(ws).read_bytes()
    (ws / "src" / "1.py").write_text("changed\n")
    (ws / "app.py").write_text("changed too\n")
    sha = k.keep(ws, base=base)
    assert k._index(ws).read_bytes() == on_disk
    shutil.copytree(k.folder, tmp_path / "next")
    later = Kept(tmp_path / "next")
    assert later.list_of(later.keep(ws, base=base)) == k.list_of(sha)
    # Once much is another, it is written.
    for n in range(20):
        (ws / "src" / f"{n}.py").write_text(f"another {n}\n")
    k.keep(ws, base=base)
    assert k._index(ws).read_bytes() != on_disk


def test_git_is_asked_what_is_ignored_only_when_it_can_matter(ws, tmp_path, monkeypatch):
    monkeypatch.setattr(kept_copies, "GROUP_FILES", 5)
    asked, real = [], Kept._ignored
    monkeypatch.setattr(Kept, "_ignored", lambda self, at: asked.append(at) or real(self, at))
    k, base = Kept(tmp_path / "kept"), _git(ws, "rev-parse", "HEAD").strip()
    k.keep(ws, base=base)
    (ws / "app.py").write_text("two\n")
    k.keep(ws, base=base)
    assert not asked
    for folder in ("libs", ".cache"):
        (ws / folder).mkdir()
        for n in range(9):
            (ws / folder / str(n)).write_text(f"{folder} {n}\n")
    sha = k.keep(ws, base=base)
    assert asked and set(k.list_of(sha)["groups"]) == {"libs", ".cache"}
    assert k.keep(ws, base=base) == sha
    # Only the list of the folder that changed is another.
    (ws / "libs" / "1").write_text("another\n")
    was, now = k.list_of(sha)["groups"], k.list_of(k.keep(ws, base=base))["groups"]
    assert was[".cache"] == now[".cache"] and was["libs"] != now["libs"]
    assert k.missing(sha, [ws]) == {"files": [], "folders": ["libs"]}


def test_a_large_folder_git_ignores_is_listed_and_left_out_once_it_changed(ws, tmp_path, monkeypatch):
    monkeypatch.setattr(kept_copies, "GROUP_FILES", 5)
    k, base = Kept(tmp_path / "kept"), _git(ws, "rev-parse", "HEAD").strip()
    (ws / "libs").mkdir()
    for n in range(9):
        (ws / "libs" / f"{n}.js").write_text(f"lib {n}\n")
    sha = k.keep(ws, base=base)
    assert k.restore(sha, tmp_path / "same", [ws]) == []
    assert (tmp_path / "same" / "libs" / "8.js").read_text() == "lib 8\n"
    (ws / "libs" / "8.js").write_text("another version\n")
    assert k.missing(sha, [ws]) == {"files": [], "folders": ["libs"]}
    assert k.restore(sha, tmp_path / "less", [ws]) == ["libs"]
    assert not list((tmp_path / "less").glob("libs/*")) and (tmp_path / "less" / "app.py").read_text() == "one\n"


def test_a_file_that_is_not_whole_is_never_put_back(ws, tmp_path):
    k, base = Kept(tmp_path / "kept"), _git(ws, "rev-parse", "HEAD").strip()
    (ws / "app.py").write_text("two\n")
    sha = k.keep(ws, base=base)
    row = k.get_json(sha)["files"]["app.py"]
    (ws / "app.py").write_text("three\n")
    k._path(row[3]).write_bytes(b"damaged")
    with pytest.raises(KeptError):
        k.restore(sha, tmp_path / "back", [ws])
    k._path(row[3]).unlink()
    assert k.missing(sha, [ws])["files"] == ["app.py"]
    with pytest.raises(KeptError, match="app.py"):
        k.restore(sha, tmp_path / "back", [ws])
    assert not (tmp_path / "back").exists()


# A run that puts a link in the place of its Git objects, or of its whole copy, has nothing of the person's copied into the
# next one's working copy.
def test_nothing_is_taken_through_a_link_a_run_left(ws, tmp_path):
    k, base = Kept(tmp_path / "kept"), _git(ws, "rev-parse", "HEAD").strip()
    sha, objects = k.keep(ws, base=base), ws / ".git" / "objects"
    theirs = tmp_path / "theirs" / ".git" / "objects"
    shutil.copytree(objects, theirs)
    (theirs / "notes.txt").write_text("private\n")
    os.symlink(tmp_path / "theirs", ws / "workspace")
    k.restore(sha, tmp_path / "again", [ws, ws / "workspace"])
    assert not (tmp_path / "again/.git/objects/notes.txt").exists()
    shutil.rmtree(objects)
    os.symlink(theirs, objects)
    with contextlib.suppress(KeptError):            # (Its history cannot be had any more.)
        k.restore(sha, tmp_path / "more", [ws])
    assert not (tmp_path / "more/.git/objects/notes.txt").exists()


def test_the_run_keys_are_not_kept(ws, tmp_path):
    k = Kept(tmp_path / "kept")
    (ws / ".env").write_text("KEY=secret-of-the-person\n")
    k.restore(k.keep(ws, instead={".env": None}), tmp_path / "none", [ws])
    assert not (tmp_path / "none" / ".env").exists()
    k.restore(k.keep(ws, instead={".env": b"OWN=1\n"}), tmp_path / "own", [ws])
    assert (tmp_path / "own" / ".env").read_bytes() == b"OWN=1\n"
    # (Given once, it is not in the next list unless it is given there.)
    k.restore(k.keep(ws, instead={".env": None}), tmp_path / "gone", [ws])
    assert not (tmp_path / "gone" / ".env").exists()
    k.restore(k.keep(ws), tmp_path / "theirs", [ws])
    assert (tmp_path / "theirs" / ".env").read_text() == "KEY=secret-of-the-person\n"


@pytest.mark.skipif(os.name == "nt", reason="there a folder is gone over by its path")
def test_a_folder_swapped_for_a_link_while_it_is_kept_leads_nowhere(ws, tmp_path):
    # (The person's has files of the same names, sizes and times.)
    secret = "TOPSECRET"
    (tmp_path / "person").mkdir()
    for at, text in ((ws / "docs", "a project"), (tmp_path / "person", secret)):
        for n in range(50):
            (at / f"{n}.md").write_text(text)
            os.utime(at / f"{n}.md", (1_700_000_000, 1_700_000_000))
    (ws / "a.txt").write_text(os.urandom(500_000).hex())
    with swapping(ws / "docs", tmp_path / "person"):
        for n in range(60):
            k = Kept(tmp_path / "kept" / str(n))
            # (A copy that changes under it may be one that cannot be kept, as it always was.)
            with contextlib.suppress(OSError):
                k.keep(ws)
            assert not k.has(hashlib.sha256(secret.encode()).hexdigest())
            shutil.rmtree(k.folder)


@pytest.mark.skipif(os.name == "nt", reason="there are no such files")
def test_a_pipe_is_not_kept_and_never_waited_for(ws, tmp_path):
    os.mkfifo(ws / "docs" / "pipe")
    k = Kept(tmp_path / "kept")
    sha = k.keep(ws)
    k.restore(sha, tmp_path / "again", [ws])
    assert sorted(os.listdir(tmp_path / "again" / "docs")) == ["a.md"]
