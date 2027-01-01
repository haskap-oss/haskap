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
        # (Of what went with Haskap's own folder nothing says that it is another: it may have been copied.)
        for p, name in names.items() if not says and own != 2 else ():
            assert ran.get(name, set()) <= {project_names._born(p)}, (p, name, log)
