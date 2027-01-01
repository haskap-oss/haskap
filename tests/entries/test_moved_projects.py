# tests/entries/test_moved_projects.py
# Purpose: Proves what harness/entries/project_names.py makes of project folders that go to other places, in any order and
#   whatever comes in their place: a project keeps its name and its jobs when the person says where it is, a link left at
#   the earlier place says it too, another folder at a project's place is asked about first, and no two folders ever
#   have one project's name.
# Used by: pytest.

from __future__ import annotations

import json
import os
import random
import shutil
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import project_names, schedules
from harness.host import cli
from tests.entries.test_project_names import _ran, earlier  # noqa: F401 - a fixture


@pytest.fixture
def world(earlier, monkeypatch):  # noqa: F811
    from harness import paths
    from harness.runtime import root_move
    from harness.ui import host_runs

    monkeypatch.setattr(host_runs, "root_of", lambda _state: cli.runs_root())
    w = SimpleNamespace(tmp=earlier.tmp, count=0, homes=1, home=earlier.tmp / "H1", pairs=[])
    monkeypatch.setattr(paths, "layout", lambda: "default")
    monkeypatch.setattr(paths, "haskap_home", lambda: w.home)
    monkeypatch.setattr(root_move, "relocation_pairs", lambda: w.pairs)
    monkeypatch.setattr(cli, "runs_root", lambda given="": w.home / "host-runs")
    (w.home / "host-runs").mkdir(parents=True)
    return w


# Makes ``folder``. (A moment after any other: on a few disks a folder's time is no finer than that.)
def _make(folder: Path) -> Path:
    time.sleep(0.006)
    folder.mkdir(parents=True)
    return folder


# A run on ``repo``, recorded as Haskap does. Returns: The project's name.
def _run(w, run: str, repo: Path) -> str:
    w.count += 1
    name = project_names.begins(repo)
    _ran(cli.runs_root(), run, Path(os.path.realpath(repo)), f"2096-12-31T00:{w.count // 60:02d}:{w.count % 60:02d}+00:00",
         project=name, repo_ident=project_names.ident(repo), **{project_names.RECORDED: project_names.FORM})
    (cli.runs_root() / run / "host" / "workflow.json").write_text('{"nodes": [{"id": "run", "entry": "goose"}]}')
    return name


# Moves Haskap's own folder, as harness.runtime.root_move does.
def _home_moved(w) -> None:
    w.homes += 1
    old, new = w.home, w.tmp / f"H{w.homes}"
    old.rename(new)
    w.home, w.pairs = new, [(str(p), str(new)) for p in (old, *(a for a, _b in w.pairs))]


def _job(run: str) -> Path | str | None:
    return schedules.works_on(None, "goose", run)


@pytest.mark.parametrize("parent", [False, True])
def test_a_link_left_at_the_earlier_place_says_where_it_is(world, parent):
    a, b = _make(world.tmp / "a/p"), world.tmp / "b/p"
    name = _run(world, "r1", a)
    if parent:
        a.parent.rename(b.parent)
        a.parent.symlink_to(b.parent)
    else:
        b.parent.mkdir()
        a.rename(b)
        a.symlink_to(b)
    assert project_names.named(a) == project_names.named(b) == name and _job("r1") == b
    project_names.moved(a, b)
    assert project_names.named(a) == project_names.named(b) == name and _job("r1") == b


def test_a_link_made_after_it_was_said_and_a_folder_in_its_place(world):
    a, b = _make(world.tmp / "a/p"), world.tmp / "b/p"
    b.parent.mkdir()
    name = _run(world, "r1", a)
    a.rename(b)
    project_names.moved(a, b)
    a.symlink_to(b)
    assert project_names.named(a) == project_names.named(b) == name and _job("r1") == b
    a.unlink()
    _make(a)
    assert _run(world, "r2", a) != name and _job("r1") == b and _job("r2") == a


# A link to another project at a project's place gives that one nothing of it.
def test_a_link_to_another_project(world):
    a, c, d = _make(world.tmp / "a/p"), _make(world.tmp / "c/p"), world.tmp / "d"
    first, second = _run(world, "r1", a), _run(world, "r2", c)
    a.rename(world.tmp / "old")
    a.symlink_to(c)
    assert _job("r1") is None and project_names.named(c) == second != first
    c.rename(d)
    project_names.moved(c, d)
    assert project_names.named(d) == second


# A fresh clone, or a copy put back, where a project was: it begins with nothing, and the person is asked.
@pytest.mark.parametrize("answer", ["same", "another"])
def test_another_folder_at_a_projects_place_is_asked_about(world, answer, capsys):
    from harness import cli as harness_cli

    def say(*words: str) -> str:
        harness_cli.main(["entries", *words])
        return capsys.readouterr().out

    a = _make(world.tmp / "a b")
    name = _run(world, "r1", a)
    assert "nothing to ask" in say("moved", "", str(a))
    a.rename(world.tmp / "away")
    _make(a)
    assert project_names.named(a) != name and _job("r1") is None and str(a) in project_names.gone(a)
    told = say("moved", "", str(a))
    assert "the folder there now is another one" in told
    assert f"harness entries moved '{a}' '{a}'" in told and f"harness entries apart '{a}'" in told
    if answer == "same":
        say("moved", str(a), str(a))
        assert project_names.named(a) == name and _job("r1") == a
    else:
        say("apart", str(a))
        assert project_names.named(a) != name and _job("r1") is None
        project_names.moved(a, world.tmp / "away")
        assert project_names.named(world.tmp / "away") == name != project_names.named(a)
        assert _job("r1") == world.tmp / "away"
    assert str(a) not in project_names.gone(a) and "nothing to ask" in say("moved", "", str(a))


# Haskap's own folder goes elsewhere when another project came to a project's place, before anyone said so, and before or
# after that one's first run: it has nothing of the earlier one's, and no job of that one starts in it.
@pytest.mark.parametrize("ran", [True, False])
def test_haskaps_folder_moves_before_anyone_answered(world, ran):
    a = _make(world.home / "projects/a")
    first = _run(world, "r1", a)
    if ran:
        a.rmdir()
        second = _run(world, "r2", _make(a))
    _home_moved(world)
    a = world.home / "projects/a"
    if not ran:
        assert project_names.named(a) == first and _job("r1") == a
        a.rmdir()
        second = _run(world, "r2", _make(a))
    assert project_names.named(a) == second != first and _job("r1") is None and _job("r2") == a
    assert str(a) in project_names.gone(a) and project_names.asked(a, second) == "open"


# Of several that were at a place, yes means the one that was there last; and each says so until it is answered.
@pytest.mark.parametrize("answer", ["same", "another"])
def test_yes_is_the_one_that_was_there_last(world, answer):
    a, x = _make(world.tmp / "a"), world.tmp / "x"
    names = [_run(world, "r1", a)]
    a.rename(x)
    project_names.moved(a, x)
    for n in range(2, 5):
        assert project_names.asked(x, names[-1]) != "open" or n > 2
        x.rmdir()
        names.append(_run(world, f"r{n}", _make(x)))
        assert names[-1] == _run(world, f"r{n}b", x) and project_names.asked(x, names[-1]) == "open"
    assert len(set(names)) == 4 and not any(project_names.asked(x, n) == "open" for n in names[:-1])
    if answer == "same":
        project_names.moved(x, x)
        assert project_names.named(x) == names[2] and (_job("r3"), _job("r4")) == (x, None)
        assert (project_names.asked(x, names[3]), project_names.asked(x, names[2])) == ("same", "")
        assert project_names.apart(x) is not None and project_names.named(x) == names[3]
    else:
        assert project_names.apart(x) == ("", "") and project_names.named(x) == names[3]
    assert project_names.asked(x, names[3]) != "open" and _run(world, "r9", x) == names[3]
    assert project_names.asked(x, names[3]) != "open"


# What a page asked is answered, and nothing else: also pressed twice, or on a page that is older than what is there.
@pytest.mark.parametrize("same", [True, False])
def test_an_answer_is_only_to_what_was_asked(world, same):
    x = _make(world.tmp / "x")
    first = _run(world, "r1", x)
    x.rmdir()
    second = _run(world, "r2", _make(x))
    assert not project_names.answer(x, first, True) and not project_names.answer(x, "", True)
    for _ in range(2):
        assert project_names.answer(x, second, same)
        assert project_names.named(x) == (first if same else second) and project_names.asked(x, second) == ("same" if same else "")
    # (Yes can be taken back where it was said; a no is for good there.)
    assert project_names.answer(x, second, not same) is same
    assert project_names.named(x) == second and project_names.asked(x, second) == ""
    assert not project_names.answer(x, second, True)
    # Another one has come: whatever an old page says of the one before gives it nothing.
    x.rmdir()
    _make(x)
    for answer in (True, False):
        assert not project_names.answer(x, second, answer)
    with pytest.raises(project_names.Changed):
        project_names.moved(x, x, only=second)
    with pytest.raises(project_names.Changed):
        project_names.apart(x, only=second)
    third = project_names.named(x)
    assert third not in (first, second) and _run(world, "r3", x) == third and project_names.asked(x, third) == "open"
    project_names.moved(x, x, only=third)
    assert project_names.named(x) == second
    x.rmdir()
    assert project_names.asked(x, third) == "" and not project_names.answer(x, third, False)


# Haskap's own folder on another disk, where every folder is made anew: what came in a project's place after Haskap's first
# start there is another one. (What came before it, unseen, cannot be told.)
@pytest.mark.parametrize("same_path", [True, False])
@pytest.mark.parametrize("replaced", ["after the start", "before the start", "never"])
def test_haskaps_folder_on_another_disk(world, monkeypatch, replaced, same_path):
    from harness.runtime import root_move

    monkeypatch.delenv("HASKAP_SANDBOX", raising=False)
    a, b = _make(world.home / "projects/a"), _make(world.home / "projects/b")
    root_move.note_location()
    first, other = _run(world, "r1", a), _run(world, "r2", b)
    old, new = world.home, world.tmp / "disk"
    time.sleep(0.006)
    shutil.copytree(old, new, symlinks=True)
    shutil.rmtree(old)
    if same_path:
        shutil.copytree(new, old, symlinks=True)
    else:
        world.home, world.pairs = new, [(str(old), str(new))]
    a, b = world.home / "projects/a", world.home / "projects/b"
    if replaced == "before the start":
        a.rmdir()
        _make(a)
    for _ in range(2):
        root_move.note_location()
    assert root_move.read_marker(world.home)["born"] == project_names._born(world.home)
    if replaced == "after the start":
        a.rmdir()
        _make(a)
    now = _run(world, "r3", a)
    assert (now != first) == (replaced == "after the start") == (project_names.asked(a, now) == "open")
    assert _job("r1") == (None if now != first else a) and _run(world, "r4", b) == other and _job("r2") == b


# A note that cannot be read keeps Haskap from no start, and the next start looks again.
def test_a_start_with_a_note_that_cannot_be_read(world, monkeypatch):
    from harness.runtime import root_move

    monkeypatch.delenv("HASKAP_SANDBOX", raising=False)
    _run(world, "r1", _make(world.home / "projects/a"))
    note = project_names._homes() / project_names.PLACES
    good = note.read_bytes()
    note.write_bytes(b"[]")
    assert "born" not in root_move.note_location() and note.read_bytes() == b"[]"
    note.write_bytes(good)
    assert root_move.note_location()["born"] == project_names._born(world.home)


# A project's own folder that comes back to its place is that project's, whatever was there since.
def test_back_at_its_own_place(world):
    a, b, c, aside = _make(world.tmp / "a"), _make(world.tmp / "b"), world.tmp / "c", world.tmp / "aside"
    first, second = _run(world, "r1", a), _run(world, "r2", b)
    a.rename(aside)
    b.rename(a)
    project_names.moved(b, a)
    a.rename(c)
    project_names.moved(a, c)
    aside.rename(a)
    assert (project_names.named(a), project_names.named(c)) == (first, second) and (_job("r1"), _job("r2")) == (a, c)
    assert _run(world, "r3", a) == first and project_names.asked(a, first) != "open"


# Notes of a version that said less, and two projects of one place, each told from the other.
def test_earlier_notes_and_what_two_of_a_place_are_called(world):
    a = _make(world.tmp / "shop")
    first = _run(world, "r1", a)
    a.rmdir()
    second = _run(world, "r2", _make(a))
    words = project_names.shown([first, second])
    assert words[first] != words[second] and all(w.startswith(f"shop ({a}, ") for w in words.values())
    note = project_names._homes() / project_names.PLACES
    note.write_text(json.dumps({"names": json.loads(note.read_text())["names"], "moved": {}, "left": {}}))
    assert project_names.named(a) == second


# Folders that change places, are cloned again, go away and come back, and what is said of it late: no folder ever has the
# name of another project, and one of which all was said has its own, and its jobs.
@pytest.mark.parametrize("seed", range(int(os.environ.get("HASKAP_TEST_SEEDS", "24"))))
def test_what_is_said_late(world, seed):
    r, own, late = random.Random(seed), seed % 3, seed % 2
    (world.home / "projects").mkdir()

    def spots() -> list[Path]:
        return [world.tmp / f"s{i}" for i in range(4)] + [world.home / f"projects/s{i}" for i in range(3 if own else 0)]

    at, names, jobs, owed, log = {}, {}, {}, {}, []   # (owed: where a project was, when nobody has said yet that it moved)
    for step in range(30):
        s = spots()
        free = [i for i in range(len(s)) if i not in at.values()]
        known = [p for p in at if p in names and p not in owed]
        op = r.choice(["new", "move", "move", "run", "run", "run", "swap", "clone", "gone", "home", "say"])
        if op == "new" and free:
            at[step] = r.choice(free)
            _make(s[at[step]])
        elif op == "move" and at and free:
            p = r.choice(list(at))
            was, at[p] = at[p], r.choice(free)
            s[was].rename(s[at[p]])
            if p in names and late and r.random() < 0.5:
                owed.setdefault(p, was)
            elif p in known:
                project_names.moved(s[was], s[at[p]])
        elif op == "say" and owed:
            p = r.choice(list(owed))
            if (was := owed.pop(p)) != at[p]:
                project_names.moved(s[was], s[at[p]])
        elif op == "swap" and len(at) > 1:
            p, q = r.sample(list(at), 2)
            s[at[p]].rename(world.tmp / "between")
            s[at[q]].rename(s[at[p]])
            (world.tmp / "between").rename(s[at[q]])
            at[p], at[q] = at[q], at[p]
            for x, was in ((p, at[q]), (q, at[p])):
                if x in names:
                    owed.setdefault(x, was)
        elif op == "clone" and known:
            p = s[at[r.choice(known)]]
            p.rmdir()
            _make(p)
            project_names.moved(p, p)
        elif op == "gone" and at:
            p = r.choice(list(at))
            s[at.pop(p)].rmdir()
            owed.pop(p, None)
        elif op == "home" and own == 2:
            _home_moved(world)
        elif op == "run" and (can := [p for p in at if p not in owed]):
            p = r.choice(can)
            assert _run(world, f"r{step}", s[at[p]]) == names.setdefault(p, project_names.named(s[at[p]])), log
            jobs[f"r{step}"] = p
        else:
            continue
        log.append((op, dict(at), dict(owed)))
        s = spots()
        now = {p: project_names.named(s[i]) for p, i in at.items()}
        assert len(set(now.values())) == len(now), (now, log)
        for p, name in now.items():
            assert name not in {n for q, n in names.items() if q != p} and (p not in names or p in owed or name == names[p]), (p, now, names, log)
        for run, p in jobs.items():
            there = s[at[p]] if p in at else None
            assert _job(run) in ((None, there) if p in owed else (there,)), (run, p, log)


def test_two_that_changed_places(world):
    a, b, between = _make(world.tmp / "a"), _make(world.tmp / "b"), world.tmp / "t"
    names = _run(world, "r1", a), _run(world, "r2", b)
    a.rename(between)
    b.rename(a)
    between.rename(b)
    assert not {project_names.named(a), project_names.named(b)} & set(names)
    project_names.moved(a, b)
    project_names.moved(b, a)
    assert (project_names.named(b), project_names.named(a)) == names and (_job("r1"), _job("r2")) == (b, a)


# In Haskap's own folder: the next project at the place of one that went elsewhere has its own name and jobs, also when
# Haskap's folder moves after that.
@pytest.mark.parametrize("home_moves", [False, True])
def test_a_new_project_at_an_earlier_ones_place(world, home_moves):
    a, x = _make(world.home / "projects/a"), world.tmp / "x"
    first = _run(world, "r1", a)
    a.rename(x)
    project_names.moved(a, x)
    _make(a)
    second = _run(world, "r2", a)
    if home_moves:
        _home_moved(world)
        a = world.home / "projects/a"
    assert (project_names.named(x), project_names.named(a)) == (first, second) and first != second
    assert (_job("r1"), _job("r2")) == (x, a)
    y = world.tmp / "y" / "a"
    y.parent.mkdir()
    a.rename(y)
    assert project_names.gone(y) == {str(a): True}
    project_names.moved(a, y)
    assert (project_names.named(x), project_names.named(y), _job("r2")) == (first, second, y)


def test_a_folder_where_haskaps_own_was(world):
    earlier_home, a = world.home, _make(world.home / "projects/a")
    name = _run(world, "r1", a)
    _home_moved(world)
    stranger = _make(earlier_home / "projects/a")
    assert project_names.named(world.home / "projects/a") == name != project_names.named(stranger)


# The runs of earlier versions, which said less of their project.
@pytest.mark.parametrize("named", ["its first commit", "its place", ""])
def test_the_jobs_of_earlier_versions(world, named):
    a, b, c = _make(world.tmp / "a"), world.tmp / "b", world.tmp / "c"
    _run(world, "r1", a)
    file = cli.runs_root() / "r1" / "host" / "run.json"
    doc = {k: v for k, v in json.loads(file.read_text()).items() if k not in (project_names.RECORDED, "repo_ident", "project")}
    if named:
        doc["project"] = "git-" + "a" * 40 if named == "its first commit" else project_names.of(a)
    file.write_text(json.dumps(doc))
    assert _job("r1") == a
    a.rename(b)
    assert _job("r1") is None
    project_names.moved(a, b)
    assert _job("r1") == b
    _make(a)
    assert _job("r1") == b
    b.rename(c)
    assert _job("r1") is None
    project_names.moved(b, c)
    assert _job("r1") == c


def test_a_place_that_is_no_text(world):
    a, b = (Path(os.fsdecode(os.fsencode(world.tmp) + tail)) for tail in (b"/\xff", b"/\xfe"))
    name = _run(world, "r1", _make(a))
    a.rename(b)
    project_names.moved(a, b)
    assert project_names.named(b) == name and _job("r1") == b


# One who says each move: every project keeps its name and its jobs, and no two share one.
@pytest.mark.parametrize("seed", range(int(os.environ.get("HASKAP_TEST_SEEDS", "24"))))
def test_a_person_who_says_each_move(world, seed):
    r, own = random.Random(seed), seed % 3
    (world.home / "projects").mkdir()

    def spots() -> list[Path]:
        return [world.tmp / f"s{i}" for i in range(4)] + [world.home / f"projects/s{i}" for i in range(3 if own else 0)]

    at, names, jobs, log = {}, {}, {}, []
    for step in range(25):
        free = [i for i in range(len(spots())) if i not in at.values()]
        op = r.choice(["new", "move", "move", "run", "run", "home"])
        if op == "new" and free:
            p = step
            at[p] = r.choice(free)
            names[p], jobs[f"r{step}"] = _run(world, f"r{step}", _make(spots()[at[p]])), p
        elif op == "move" and at and free:
            p = r.choice(list(at))
            was, at[p] = spots()[at[p]], r.choice(free)
            was.rename(spots()[at[p]])
            project_names.moved(was, spots()[at[p]])
        elif op == "run" and at:
            p = r.choice(list(at))
            _run(world, f"r{step}", spots()[at[p]])
            jobs[f"r{step}"] = p
        elif op == "home" and own == 2:
            _home_moved(world)
        else:
            continue
        log.append((op, dict(at)))
        assert {p: project_names.named(spots()[i]) for p, i in at.items()} == names, log
        assert len(set(names.values())) == len(names), log
        assert {run: _job(run) for run in jobs} == {run: spots()[at[p]] for run, p in jobs.items()}, log


# One who says anything, at any time, or nothing, with links too: no two folders ever have one project's name, and
# while nothing was said a folder has the name of no run on another.
@pytest.mark.parametrize("says", [True, False])
@pytest.mark.parametrize("seed", range(int(os.environ.get("HASKAP_TEST_SEEDS", "24"))))
def test_whatever_is_said(world, seed, says):
    r, own, log = random.Random(seed), seed % 3, []
    (world.home / "projects").mkdir()

    def spots() -> list[Path]:
        return [world.tmp / f"s{i}" for i in range(4)] + [world.home / f"projects/s{i}" for i in range(2 if own else 0)]

    ran: dict[str, set] = {}
    for step in range(30):
        s = spots()
        a, b = r.choice(s), r.choice(s)
        op = r.choice(["new", "move", "move", "remove", "run", "run", "link", *(["moved"] * 3 + ["apart"] if says else []), "home"])
        try:
            if op == "new" and not os.path.lexists(a):
                _make(a)
            elif op == "move" and os.path.lexists(a) and not os.path.lexists(b):
                a.rename(b)
            elif op == "remove" and os.path.lexists(a):
                a.unlink() if a.is_symlink() else a.rmdir()
            elif op == "link" and a.is_dir() and not os.path.lexists(b):
                b.symlink_to(a.resolve())
            elif op == "run" and a.is_dir():
                ran.setdefault(_run(world, f"r{step}", a), set()).add(project_names._born(a))
            elif op == "moved":
                project_names.moved(a, b)
            elif op == "apart":
                project_names.apart(a)
            elif op == "home" and own == 2:
                _home_moved(world)
            else:
                continue
        except ValueError:
            continue
        log.append((op, a.name, b.name))
        names = {os.path.realpath(p): project_names.named(p) for p in spots() if p.is_dir()}
        assert len(set(names.values())) == len(names), (names, log)
        for p, name in names.items() if not says else ():
            assert ran.get(name, set()) <= {project_names._born(p)}, (p, name, log)
