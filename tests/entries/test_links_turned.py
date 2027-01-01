# tests/entries/test_links_turned.py
# Purpose: A link leads where the links on its way lead, so what a run on another machine makes in one place can turn a link
#   in another: after any run no link of the project, or of what an entry keeps, leads out of its place that did not when the
#   person made it. What is new on the way is left out and named; what was here stays.
# Used by: pytest

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import brought_home, remote, remote_agent
from harness.machines import placement, vm_session
from tests.entries.test_brought_home import Trip
from tests.entries.test_links_back import _back, _nothing_kept_after, _tree  # noqa: F401


# A place of the person's here, with a link of theirs to another disk, and runs that change a copy of it elsewhere.
class Place:

    def __init__(self, tmp: Path, how: str) -> None:
        self.tmp, self.how, self.n = tmp, how, 0
        self.here, self.disk = tmp / "here", tmp / "disk"
        (self.here / "d").mkdir(parents=True)
        (self.here / "d" / "f").write_text("f")
        self.disk.mkdir()
        (self.disk / "x").write_text("SECRET")
        (tmp / "x").write_text("SECRET")
        os.symlink(self.disk, self.here / "data")
        self.vm = vm_session.Session(transport=remote.LocalTransport(), guest="PY", popen=lambda argv: None)
        self.vm.m = remote.Machine(remote.LocalTransport(), root=str(tmp / "vm-root"))
        self.vm.there = lambda p: f"{tmp}/vm{p}"
        self.vm.places, self.vm._project = [self.here], self.here

    # A run that does ``change`` there (and ``meanwhile`` happens here). Returns: What the person is told.
    def run(self, change, meanwhile=lambda here: None) -> str:
        self.n += 1
        tmp = self.tmp / f"run{self.n}"
        tmp.mkdir()
        if self.how == "home":
            trip = Trip(self.here, tmp)
            change(trip.there)
            meanwhile(self.here)
            return trip.back()
        if self.how == "vm":
            self.vm.push([self.here])
            change(Path(self.vm.there(self.here)))
            meanwhile(self.here)
            told = len(self.vm.told)
            assert self.vm.finish() == ""
            return " ".join(self.vm.told[told:])
        there = tmp / "there"
        shutil.copytree(self.here, there, symlinks=True)
        change(there)
        meanwhile(self.here)
        return _back(there, self.here, tmp, m=self._incus(there, tmp) if self.how == "incus" else None)

    def _incus(self, there: Path, tmp: Path) -> placement.IncusMachine:
        pack = [sys.executable, "-I", remote_agent.__file__, "packto", str(tmp / "back.tar"), str(there)]
        out = subprocess.run(pack, capture_output=True, check=True).stdout
        transport = SimpleNamespace(run=lambda *_a, **_k: subprocess.CompletedProcess([], 0, out, b""))
        return placement.IncusMachine(transport, root="/nowhere", pull=lambda _there, to: shutil.copy(tmp / "back.tar", to))

    # Returns: The links here that lead out of the place, but the person's own; what is here.
    def now(self) -> tuple[list[str], dict[str, str]]:
        tree = {name: is_ for name, is_ in _tree(self.here).items()
                if name.partition("/")[0] not in ("projects.lock", brought_home.FROM)}
        root = os.path.realpath(self.here)
        out = [name for name, is_ in tree.items() if is_.startswith("-> ") and is_ != f"-> {self.disk}"
               and os.path.commonpath([root, os.path.realpath(self.here / name)]) != root]
        assert _tree(self.disk) == {"x": "SECRET"}
        return out, tree


@pytest.fixture(params=["project", "home", "vm", "incus"])
def place(tmp_path, request):
    return Place(tmp_path, request.param)


def _put(at: Path, name: str, to: str | None = None) -> None:
    at = at / name
    if at.is_dir() and not at.is_symlink():
        shutil.rmtree(at)
    else:
        at.unlink(missing_ok=True)
    os.symlink(to, at) if to is not None else at.mkdir()


# The folder that the run put there is not put here, so a link into it would lead to the person's other disk.
def test_a_new_link_through_one_of_the_persons_that_stays(place):
    was = place.now()[1]

    def change(there):
        _put(there, "data")
        (there / "data" / "x").write_text("theirs")
        os.symlink("data/x", there / "rel")
        os.symlink("d/f", there / "good")
    said = place.run(change)
    assert place.now() == ([], {**was, "good": "-> d/f"})
    assert ": rel." in said and "data" in said


def _one(there):
    (there / "d" / "e").mkdir()
    (there / "d" / "e" / "w").write_text("w")
    os.symlink("d/e/../../x", there / "rel")
    (there / "x").write_text("x")


# Each run alone leaves nothing that leads out, both together would.
def test_a_folder_on_the_way_that_another_run_makes_a_link(place):
    place.run(_one)
    was = place.now()
    assert was[0] == [] and was[1]["rel"] == "-> d/e/../../x"

    def two(there):
        _put(there, "d/e", ".")
        (there / "d" / "f").write_text("new")
    said = place.run(two)
    assert place.now() == ([], {**was[1], "d/f": "new"})
    assert "already would lead out of" in said and ": d/e." in said


def test_a_third_run_that_undoes_a_part(place):
    place.run(_one)

    def two(there):
        (there / "rel").unlink()
        _put(there, "d/e", ".")
    assert place.run(two) == ""
    assert place.now()[1]["d/e"] == "-> ."
    was = place.now()[1]
    # The link is back: it is the new one now.
    said = place.run(lambda there: os.symlink("d/e/../../x", there / "rel"))
    assert place.now() == ([], was) and ": rel." in said
    # And with the folder in its place again it may be.
    assert place.run(lambda there: (_put(there, "d/e"), os.symlink("d/e/../../x", there / "rel"))) == ""
    assert place.now() == ([], {**was, "d/e": "/", "rel": "-> d/e/../../x"})


def test_a_link_of_the_persons_own_is_not_turned(place):
    (place.here / "a" / "b" / "c").mkdir(parents=True)
    (place.here / "x").write_text("mine")
    os.symlink("a/b/c", place.here / "deep")
    os.symlink("deep/../../../x", place.here / "mine")
    was = place.now()
    assert was[0] == []
    # Another link, a folder or a file in the place of the one on its way, or nothing.
    for change in (lambda there: _put(there, "deep", "d"), lambda there: (_put(there, "deep"), (there / "deep/new").touch()),
                   lambda there: (_put(there, "a/b", "../d"), _put(there, "deep", "d"))):
        said = place.run(change)
        assert place.now() == was and ("deep" in said or "a/b" in said), said
    (place.here / "mine").unlink()
    place.run(lambda there: _put(there, "deep", "d"))
    assert place.now()[1]["deep"] == "-> d"


# Links of two runs, each on the way of the next, as high up as one likes.
def test_a_long_way(place):
    def one(there):
        for n in range(6):
            (there / f"l{n}" / "a" / "b").mkdir(parents=True)
        os.symlink("l0/up/x", there / "rel")
        for n in range(6):
            os.symlink(f"a/b/../../../l{n + 1}/up" if n < 5 else "a/b/../..", there / f"l{n}" / "up")
    place.run(one)
    was = place.now()
    assert was[0] == [] and "rel" in was[1]

    def two(there):
        for n in range(6):
            _put(there, f"l{n}/a/b", "..")
            _put(there, f"l{n}/a/c", "b")
    said = place.run(two)
    out, now = place.now()
    assert out == [] and {name for name in was[1] if name not in now} <= {f"l{n}/a/b" for n in range(6)}
    assert "already would lead out of" in said or "since they are links that lead out of" in said, said


# What the person, or another run, changes here meanwhile counts as it is when all is put back.
# (Only what an entry keeps is put together of both.)
def test_a_link_that_is_made_here_meanwhile(tmp_path):
    place = Place(tmp_path, "home")
    place.run(_one)
    was = place.now()[1]
    (place.here / "rel").unlink()
    said = place.run(lambda there: _put(there, "d/e", "."), lambda here: os.symlink("d/e/../../x", here / "rel"))
    assert place.now() == ([], was) and ": d/e." in said


# What could not be put in place leaves another way than the one that was judged.
def test_what_is_half_put_back_is_looked_at_again(tmp_path, monkeypatch):
    place = Place(tmp_path, "home")
    (place.here / "a" / "b" / "c").mkdir(parents=True)
    os.symlink("a/b/c", place.here / "deep")
    os.symlink("deep/../../../x", place.here / "mine")
    (place.here / "x").write_text("mine")
    was = place.now()[1]

    def change(there):
        _put(there, "deep", "d")
        _put(there, "mine", "x")
    put = brought_home._Back._file
    monkeypatch.setattr(brought_home._Back, "_file", lambda self, rel, *more: rel == "mine" or put(self, rel, *more))
    said = place.run(change)
    assert place.now() == ([], was) and "already would lead out of" in said and ": deep." in said


# What is kept beside what stays is in the home too, where a later run may put a folder on the way.
def test_a_link_that_is_kept_beside_leads_nowhere_else(tmp_path):
    place = Place(tmp_path, "home")

    def one(there):
        _put(there, "data")
        (there / "data" / "w").write_text("w")
        (there / "p" / "q" / "r" / "s" / "t").mkdir(parents=True)
        os.symlink("p/q/r/s/t", there / "c")
        os.symlink("../c/../../../../../x", there / "data" / "sly")
    said = place.run(one)
    apart, = (place.here / brought_home.FROM).iterdir()
    assert _tree(apart) == {"data": "/", "data/w": "w"} and ": data/sly." in said
    assert place.now()[0] == []


# A project of many files without a link is put back in the time it took before.
def test_no_link_costs_nothing(tmp_path, monkeypatch):
    place = Place(tmp_path, "project")
    (place.here / "data").unlink()
    for n in range(200):
        (place.here / f"m{n}").mkdir()
        for i in range(50):
            (place.here / f"m{n}" / str(i)).touch()
    got = tmp_path / "got"
    shutil.copytree(place.here, got)
    start = time.monotonic()
    assert remote.mirror(got, place.here) == []
    assert time.monotonic() - start < 5
