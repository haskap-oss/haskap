# tests/security/test_snapshots_of_a_copy.py
# Purpose: Checks that a repository inside an agent's working copy cannot have Haskap start a program outside the
#   jail when copies are brought together (harness.host.route_copies): in a merge by itself, two routes, a race,
#   a team and a run gone back in; that snapshots an older Haskap left changed are put right; and that a merge
#   still finishes what it began.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The way it was done: Git asks a repository inside the copy what changed there, and that repository's own filter
# runs. It could write in Haskap's repository of snapshots, whose settings then named a merge driver and a command
# that lists objects: the next Git there started them with the person's rights.

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.host import route_copies
from harness.runtime import confine
from tests.host.host_world import CATALOG, World, _entry, _point, act
from tests.host.test_go_back import ROUTES, TEAM, Back
from tests.host.test_host_routes import _wf as _routes
from tests.host.test_lead import _wf as _team
from tests.host.test_race import AUTO, OTHER, RIVAL
from tests.host.test_race import _wf as _race
from tests.support.sources import needs_supported_git

pytestmark = pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")


@pytest.fixture(autouse=True)
def _supported_git():
    needs_supported_git()


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True,
                          capture_output=True, text=True).stdout


# A program that says in ``out`` that it ran, and what held it there (a line of /proc/self/status).
def _program(at: Path, out: Path) -> Path:
    at.write_text(f"#!/bin/sh\ngrep Seccomp: /proc/self/status >> {out}\nexit 1\n", encoding="utf-8")
    at.chmod(0o755)
    return at


# Shell lines that make the snapshot repository $d start ``program``: as a merge driver, and to list what it borrows
# from repository ``lender``.
def _taken(program: Path, lender: Path) -> str:
    return (f"echo '* merge=evil' > $d/info/attributes\n"
            f"printf '[merge \"evil\"]\\n\\tname=x\\n\\tdriver={program}\\n[core]\\n\\t"
            f"alternateRefsCommand={program}\\n' >> $d/config\n"
            f"echo {lender}/.git/objects >> $d/objects/info/alternates\n")


# Puts a repository "lib" in working copy ``ws``, as an agent may: its filter changes the settings of every snapshot
# repository beneath ``runs`` that a Git now at work names.
# Returns: The file that is there once a program of it ran outside.
def _plant(ws: Path, runs: Path, away: Path) -> Path:
    away.mkdir()
    out, lib = away / "outside", ws / "lib"
    lib.mkdir()
    _git(lib, "init", "-q")
    (lib / "s.txt").write_text("s\n", encoding="utf-8")
    (lib / ".gitattributes").write_text("*.txt filter=x\n", encoding="utf-8")
    _git(lib, "add", "-A")
    _git(lib, "commit", "-qm", "s")
    program = _program(lib / "driver.sh", out)
    script = lib / "f.sh"
    script.write_text(f"""#!/bin/sh
(for p in $(grep -l -a git-dir=/ /proc/[0-9]*/cmdline); do
d=$(tr '\\0' '\\n' < $p | sed -n 's/^--git-dir=//p' | head -1); d=${{d%/copy}}
case "$d" in {runs}/*) {{ :> $d/objects/filter-ran
{_taken(program, lib)}
}} ;; esac; done) 2>/dev/null
cat
""", encoding="utf-8")
    script.chmod(0o755)
    _git(lib, "config", "filter.x.clean", str(script))
    (lib / "s.txt").write_text("t\n", encoding="utf-8")
    return out


# A repository with a commit, for a changed snapshot repository to borrow from.
def _lender(at: Path) -> Path:
    at.mkdir()
    _git(at, "init", "-q")
    _git(at, "commit", "-q", "--allow-empty", "-m", "one")
    return at


def _filter_ran(runs: Path) -> bool:
    return any(runs.rglob("filter-ran"))


@pytest.fixture
def world(tmp_path, monkeypatch) -> World:
    for eid in ("left", "right", "third", "rival"):
        monkeypatch.setitem(CATALOG, eid, _entry(eid, "own-client", _point("solve", ("change", "files", True, ""))))
    return World(tmp_path, monkeypatch)


# Two copies that both changed a.txt, one of them with ``lib`` in it.
# Returns: The snapshots, the run's working copy, the other's snapshot and the one both started from.
def _apart(tmp_path: Path, plant: bool = True):
    ws, runs = tmp_path / "run" / "ws", tmp_path / "run"
    ws.mkdir(parents=True)
    (ws / "a.txt").write_text("1\n2\n3\n", encoding="utf-8")
    out = _plant(ws, runs, tmp_path / "away") if plant else None
    copies = route_copies.Copies(runs / "git")
    base = copies.snapshot(route_copies.RUN, ws)
    route = runs / "route"
    route_copies.copy_tree(ws, route)
    (route / "a.txt").write_text("1\nroute\n3\n", encoding="utf-8")
    (ws / "a.txt").write_text("1\nother\n3\n", encoding="utf-8")
    return copies, ws, copies.snapshot("one", route, base), base, out


CONFLICT = "1\n<<<<<<< {ours}\nother\n=======\nroute\n>>>>>>> {theirs}\n3\n"


def _conflicted(copies, ws: Path, theirs: str, merged) -> None:
    ours = _git(copies.folder / "run.git", "rev-parse", route_copies.REF).strip()
    assert merged == route_copies.Merged(files=("a.txt",), conflicts=("a.txt",))
    assert (ws / "a.txt").read_text() == CONFLICT.format(ours=ours, theirs=theirs)


def test_a_merge_starts_no_program_a_copy_names(tmp_path):
    copies, ws, theirs, base, out = _apart(tmp_path)
    merged = copies.merge("one", theirs, base, ws)
    assert _filter_ran(tmp_path / "run"), "Git no longer runs the filter: this test proves nothing"
    assert not out.exists(), out.read_text()
    _conflicted(copies, ws, theirs, merged)


# Snapshots an older Haskap kept, whose settings a filter changed then, are put right before they are used.
@pytest.mark.parametrize("broken", [False, True])
def test_snapshots_changed_before_are_put_right(tmp_path, broken):
    copies, ws, theirs, base, _ = _apart(tmp_path, plant=False)
    (tmp_path / "away").mkdir()
    out = tmp_path / "away" / "outside"
    program = _program(tmp_path / "program", out)
    lender = _lender(tmp_path / "lender")
    for d in copies.folder.glob("*.git"):
        subprocess.run(["sh", "-c", _taken(program, lender)], env={"d": str(d), "PATH": "/usr/bin:/bin"}, check=True)
        (d / "hooks").mkdir(exist_ok=True)
        (d / "hooks" / "reference-transaction").write_text(program.read_text(), encoding="utf-8")
        (d / "hooks" / "reference-transaction").chmod(0o755)
        if broken:
            (d / "info" / "grafts").write_text("", encoding="utf-8")
            (d / "objects" / "info" / "commit-graph").write_text("no", encoding="utf-8")
        (d / "config.worktree").write_text("[core]\n", encoding="utf-8")
    merged = route_copies.Copies(copies.folder).merge("one", theirs, base, ws)
    assert not out.exists(), out.read_text()
    _conflicted(copies, ws, theirs, merged)
    repo = copies.folder / "run.git"
    assert not (repo / "hooks").exists() and not (repo / "config.worktree").exists()
    assert not (repo / "objects" / "info" / "commit-graph").exists() and "evil" not in (repo / "config").read_text()
    assert not (repo / "objects" / "info" / "alternates").exists()


# A link the agent left where Haskap writes a setting is replaced; what it names is not written.
def test_a_setting_that_is_a_link_is_replaced(tmp_path):
    copies, ws, theirs, base, _ = _apart(tmp_path, plant=False)
    mine = tmp_path / "persons-file"
    mine.write_text("mine\n", encoding="utf-8")
    folder = tmp_path / "persons-folder"
    folder.mkdir()
    repo = copies.folder / "run.git"
    for name in ("config", "info/attributes"):
        (repo / name).unlink()
        (repo / name).symlink_to(mine)
    (repo / "info" / "attributes").unlink()
    (repo / "info" / "exclude").unlink(missing_ok=True)
    (repo / "info").rmdir()
    (repo / "info").symlink_to(folder)
    try:
        _conflicted(copies, ws, theirs, route_copies.Copies(copies.folder).merge("one", theirs, base, ws))
    except route_copies.CopiesError:
        pass                                         # (Refused is as good: nothing was written.)
    assert mine.read_text() == "mine\n" and not list(folder.iterdir())


# A merge cut short in a run an older Haskap began: its index lay beside the settings, and settle finishes with it.
def test_a_merge_cut_short_before_is_finished(tmp_path):
    copies, ws, theirs, base, _ = _apart(tmp_path, plant=False)
    planned = []
    copies.merge("one", theirs, base, ws, planned=lambda commit, _conflicts: planned.append(commit))
    repo = copies.folder / "run.git"
    (repo / "copy" / "index").rename(repo / "index")
    text = (ws / "a.txt").read_text()
    (ws / "a.txt").write_text("cut sh", encoding="utf-8")
    (ws / "untracked.txt").write_text("stays\n", encoding="utf-8")
    route_copies.Copies(copies.folder).settle(planned[0], ws)
    assert (ws / "a.txt").read_text() == text and (ws / "untracked.txt").read_text() == "stays\n"


def test_routes_start_no_program_a_copy_names(world, tmp_path):
    out = _plant(world.workspace, world.root, tmp_path / "away")
    world.script = {"left": lambda _n: act(workspace={"app.py": "print('left')\n"}),
                    "right": lambda _n: act(workspace={"app.py": "print('right')\n"}),
                    "claude-code": lambda _n: act(workspace={"app.py": "print('left and right')\n"})}
    got = world.host(_routes()).start()
    assert not out.exists(), out.read_text()
    assert got["outcome"] == "completed", got
    assert (world.workspace / "app.py").read_text() == "print('left and right')\n"


def test_a_race_starts_no_program_a_copy_names(world, tmp_path, monkeypatch):
    from harness.host import subcycle

    monkeypatch.setattr(subcycle.Cycle, "listed", lambda self: [OTHER])
    monkeypatch.setattr(subcycle.Cycle, "_works", lambda self, ref: True)
    out = _plant(world.workspace, world.root, tmp_path / "away")
    world.script = {"coder": lambda _n: act(workspace={"app.py": "value = 2\n"}),
                    "rival": lambda _n: act(status="failed", note="could not")}
    got = world.host(_race(**RIVAL), modifiers=AUTO).start()
    assert got["outcome"] == "completed", got
    assert (world.workspace / "app.py").read_text() == "value = 2\n"
    assert not out.exists(), out.read_text()


def test_a_team_starts_no_program_a_copy_names(world, tmp_path):
    out = _plant(world.workspace, world.root, tmp_path / "away")
    world.script["right"] = lambda _n: act(workspace={"app.py": "print('api')\n"})

    def boss(_n):
        def do(what, member="", task=""):
            return world.calls[0]["kw"]["team"]({"op": "team", "do": what, "member": member, "task": task},
                                                lambda *_: {"answered": False, "why": ""}, lambda: False)["text"]

        do("start_work", "api", "Greet.")
        do("wait_for_work")
        (world.workspace / "app.py").write_text("print('boss')\n")
        assert "<<<<<<<" in do("bring_in", "api")
        (world.workspace / "app.py").write_text("print('both')\n")
        return act()

    world.script["claude-code"] = boss
    got = world.host(_team()).start()
    assert got["outcome"] == "completed", got
    assert not out.exists(), out.read_text()


# Going back takes the snapshots of the run gone back in: whatever changed them, the new run's own are right.
@pytest.mark.parametrize(("plan", "step"), [(ROUTES, "a2"), (TEAM, "p2")])
def test_a_run_gone_back_in_starts_no_program_a_copy_names(tmp_path, monkeypatch, plan, step):
    for eid in ("left", "right", "third"):
        monkeypatch.setitem(CATALOG, eid, _entry(eid, "own-client", _point("solve", ("change", "files", True, ""))))
    old = Back(tmp_path, monkeypatch)
    out = _plant(old.workspace, old.root, tmp_path / "away")
    if plan is TEAM:
        def boss(_n):
            def do(what, member="", task=""):
                return old.mine.call["kw"]["team"]({"op": "team", "do": what, "member": member, "task": task},
                                                   lambda *_: {"answered": False, "why": ""}, lambda: False)["text"]
            for member in ("page", "api"):
                do("start_work", member, "Do it.")
            while "Still working" in do("wait_for_work"):
                pass
            for member in ("page", "api"):
                do("bring_in", member)
            return act()
        old.script["claude-code"] = boss
    assert old.go(plan)["outcome"] == "completed"
    program, lender = _program(tmp_path / "program", out), _lender(tmp_path / "lender")
    new = old.back(step)
    for d in (d for at in (old.run_dir, new.run_dir) for d in at.rglob("*.git") if (d / "objects").is_dir()
              and d.name != ".git"):
        subprocess.run(["sh", "-c", f"mkdir -p $d/info; {_taken(program, lender)}"], check=True,
                       env={"d": str(d), "PATH": "/usr/bin:/bin"})
    assert new.resume()["outcome"] == "completed"
    assert not out.exists(), out.read_text()
