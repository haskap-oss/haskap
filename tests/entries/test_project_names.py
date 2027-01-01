# tests/entries/test_project_names.py
# Purpose: Checks that a project's name in what Haskap keeps between runs is made of the person's own
#   folder of it (harness.entries.project_names): a working copy whose git a run made look like another
#   project's is given nothing of that project and files nothing under it, and costs no wait; and
#   that what earlier versions kept under a repository's first commit, or under a run's working copy,
#   is found by every project folder they had a run on, once and whole, and by no later one; and that a project's
#   folder that goes to another place keeps its name, with Haskap's own folder or when the person says so.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from adapters._shared import own_sessions
from harness.entries import homes, project_names
from harness.host import cli
from tests.entries import test_qwen_own_runs as qwen
from tests.support import agent_runs

SID, OTHER = "11111111-2222-3333-4444-555555555555", "66666666-2222-3333-4444-555555555555"
ID = re.compile(r"[0-9a-f-]{36}")
GIT = ("git", "-c", "user.name=t", "-c", "user.email=t@example.com")


def _git(folder: Path, *args: str) -> str:
    return subprocess.run([*GIT, "-C", str(folder), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


# Returns: A project in ``folder`` whose first commit says ``word``.
def _project(folder: Path, word: str) -> Path:
    folder.mkdir(parents=True)
    _git(folder, "init", "-q", "-b", "main")
    (folder / "a.txt").write_text(word)
    _git(folder, "add", "-A")
    _git(folder, "commit", "-q", "-m", word)
    return folder


# ---- What a run may write in its working copy to pass as project ``theirs``

def _link(ws: Path, theirs: Path) -> None:
    shutil.rmtree(ws / ".git")
    (ws / ".git").symlink_to(theirs / ".git")


def _file(ws: Path, theirs: Path) -> None:
    shutil.rmtree(ws / ".git")
    (ws / ".git").write_text(f"gitdir: {theirs}/.git\n")


def _commondir(ws: Path, theirs: Path) -> None:
    (ws / ".git" / "commondir").write_text(f"{theirs}/.git\n")


def _alternates(ws: Path, theirs: Path) -> None:
    (ws / ".git" / "objects" / "info").mkdir(exist_ok=True)
    (ws / ".git" / "objects" / "info" / "alternates").write_text(f"{theirs}/.git/objects\n")
    (ws / ".git" / "refs" / "heads" / "main").write_text(_git(theirs, "rev-parse", "HEAD") + "\n")


# An object of another content under the other project's commit id.
def _made_up(ws: Path, theirs: Path) -> None:
    mine, want = _git(ws, "rev-parse", "HEAD"), _git(theirs, "rev-parse", "HEAD")
    objects = ws / ".git" / "objects"
    (objects / want[:2]).mkdir(exist_ok=True)
    shutil.copyfile(objects / mine[:2] / mine[2:], objects / want[:2] / want[2:])
    (ws / ".git" / "refs" / "heads" / "main").write_text(want + "\n")


TRICKS = [_link, _file, _commondir, _alternates, _made_up]


@pytest.fixture
def kept(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)
    return tmp_path


# Returns: What an adapter is told of a run on ``project`` in working copy ``ws``.
def _ctx(ws: Path, project: Path | str, entry: str = "agent") -> SimpleNamespace:
    return SimpleNamespace(entry=SimpleNamespace(id=entry), workspace=ws,
                           project=project_names.of(project), project_before=())


# Whatever a run makes of its working copy's git, the project stays the person's folder.
@pytest.mark.skipif(sys.platform == "win32", reason="it makes links")
@pytest.mark.parametrize("trick", TRICKS)
def test_a_run_cannot_pass_as_another_project(trick, kept):
    mine, theirs = _project(kept / "mine", "mine"), _project(kept / "theirs", "theirs")
    ws = kept / "ws"
    _git(kept, "clone", "-q", str(mine), str(ws))
    there = own_sessions.place(_ctx(kept / "ws-theirs", theirs))
    own_sessions.note_last(there, SID, ID)
    trick(ws, theirs)
    here = own_sessions.place(_ctx(ws, mine))
    assert own_sessions.last(here, ID) == "" and here.name != there.name
    own_sessions.note_last(here, OTHER, ID)
    assert own_sessions.last(there, ID) == SID and own_sessions.last(here, ID) == OTHER


# A pipe in the place of a file of its git is not even opened.
@pytest.mark.skipif(sys.platform == "win32", reason="it makes a pipe")
@pytest.mark.parametrize("name", ["HEAD", "config"])
def test_a_pipe_in_its_git_costs_no_wait(name, kept):
    ws = _project(kept / "ws", "mine")
    (ws / ".git" / name).unlink()
    os.mkfifo(ws / ".git" / name)
    since = time.monotonic()
    own_sessions.note_last(own_sessions.place(_ctx(ws, kept / "mine")), SID, ID)
    assert time.monotonic() - since < 5


# A whole run of Qwen Code whose working copy passes as another project's: it is not given that
# project's session and memory, and what it says is not what the person goes on with there.
@qwen.jailed
@pytest.mark.parametrize("trick", [_file, _commondir])
def test_a_run_neither_reads_nor_plants_another_projects_sessions(trick, kept):
    mine, theirs = _project(kept / "mine", "mine"), _project(kept / "theirs", "theirs")
    names = {p: project_names.of(p) for p in (mine, theirs)}

    def go(folder: str, project: Path, task: str, done: str, make=lambda ws: None):
        ws = kept / folder / "ws"
        _git(kept, "clone", "-q", str(project), str(ws))
        make(ws)
        stand = agent_runs.Stand(done=done)
        out, _ = agent_runs.run("qwen-code", "change", kept / folder, task, stand,
                                project=names[project], **qwen.RUN)
        assert out.status == "completed", out
        return stand

    go("one", theirs, "THEIR WORDS\n", "THEIR ANSWER")
    with pytest.raises(ValueError, match="no earlier session"):
        go("two", mine, "qwen: --continue\nOn.\n", "", lambda ws: trick(ws, theirs))
    go("three", mine, "PLANTED WORDS\n", "PLANTED ANSWER", lambda ws: trick(ws, theirs))
    said = go("four", theirs, "qwen: --continue\nOn.\n", "Fine.").said()
    assert "THEIR WORDS" in said and "PLANTED" not in said


# ---- The name

def test_a_project_is_its_folder(tmp_path):
    one = _project(tmp_path / "one", "first")
    _git(tmp_path, "clone", "-q", str(one), str(tmp_path / "two"))
    name = project_names.of(one)
    assert name == project_names.of(str(one)) and re.fullmatch(r"one-[0-9a-f]{20}", name)
    assert name != project_names.of(tmp_path / "two")
    odd = project_names.of(tmp_path / "Ünïcode dir, a very long one with many words in it")
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,51}", odd)
    assert project_names.of("") == project_names.of(None) == project_names.NONE
    if sys.platform != "win32":
        (tmp_path / "short").symlink_to(one)
        assert project_names.of(tmp_path / "short") == name


# ---- What earlier versions kept

# The record of a run an earlier version started on ``repo`` (``more``: of what a later one adds).
def _ran(root: Path, run_id: str, repo: Path | None, started: str, **more) -> Path:
    host = root / run_id / "host"
    (host / "workspace").mkdir(parents=True)
    base = _git(repo, "rev-parse", "HEAD") if repo and (repo / ".git").exists() else ""
    (host / "run.json").write_text(json.dumps({
        "run_id": run_id, "repo": str(repo or ""), "started": started, "base": base, **more}))
    return host / "workspace"


# What this version adds to the record of a run on ``repo``.
def _now(repo: Path) -> dict:
    return {"project": project_names.of(repo), project_names.RECORDED: project_names.FORM}


@pytest.fixture
def earlier(tmp_path, monkeypatch):
    where, runs = tmp_path / "homes", tmp_path / "host-runs"
    (where / "qwen-code" / "projects").mkdir(parents=True)
    runs.mkdir()
    monkeypatch.setattr(project_names, "_homes", lambda: where)
    monkeypatch.setattr(homes, "home", lambda entry: where / entry)
    monkeypatch.setattr(cli, "runs_root", lambda given="": runs)
    return SimpleNamespace(tmp=tmp_path, homes=where, runs=runs, home=where / "qwen-code")


def _place(folder: Path | None) -> own_sessions.Place:
    name = project_names.of(folder)
    return own_sessions.Place("qwen-code", Path("/nowhere"), name, project_names.before(name))


# Two clones of a project had one name: each finds all of it, and from then on has its own. A folder
# whose first run is after that is given nothing, whatever its repository says.
def test_every_clone_finds_what_was_kept_for_them_together(earlier):
    one = _project(earlier.tmp / "one", "first")
    for name in ("two", "late"):
        _git(earlier.tmp, "clone", "-q", str(one), str(earlier.tmp / name))
    two, late = earlier.tmp / "two", earlier.tmp / "late"
    old = f"git-{_git(one, 'rev-parse', 'HEAD')}"
    chats = earlier.home / "projects" / old / "chats"
    chats.mkdir(parents=True)
    (chats / f"{SID}.jsonl").write_text("said\n")
    os.utime(chats / f"{SID}.jsonl", (1_700_000_000, 1_700_000_000))
    (earlier.home / own_sessions.LAST).write_text(json.dumps({old: SID, "": OTHER}))
    _ran(earlier.runs, "r1", one, "2026-12-01T10:00:00+00:00")
    _ran(earlier.runs, "r2", two, "2026-12-02T10:00:00+00:00")
    _ran(earlier.runs, "r3", late, "2026-12-31T10:00:00+00:00", **_now(late))
    for folder in (one, two):
        at = _place(folder)
        assert at.before[-1] == old and own_sessions.last(at, ID) == SID
        mine = own_sessions.project_folder(at, earlier.home / "projects")
        got = mine / "chats" / f"{SID}.jsonl"
        assert got.read_text() == "said\n" and got.stat().st_mtime == 1_700_000_000
        got.write_text("said here\n")
        own_sessions.note_last(at, OTHER, ID)
        assert own_sessions.last(at, ID) == OTHER
        assert own_sessions.project_folder(at, earlier.home / "projects") == mine
        assert got.read_text() == "said here\n"
    assert (chats / f"{SID}.jsonl").read_text() == "said\n"
    # (A session kept with every project's together is known by the working copy it names, theirs too.)
    copy = earlier.runs / "r2" / "host" / "workspace"
    assert own_sessions.worked_in(_place(one), str(copy / "sub"))
    at = _place(late)
    host = earlier.runs / "r3" / "host"
    assert at.before == (project_names.of(host), project_names.of(host / "workspace"))
    assert own_sessions.last(at, ID) == "" and not own_sessions.worked_in(at, str(copy))
    assert list(own_sessions.project_folder(at, earlier.home / "projects").iterdir()) == []


# A note the first version of these names made says nothing of the runs since: it is made again, and the
# repository, to which a run's changes may have come since, is not asked again.
def test_an_earlier_note_is_made_again(earlier):
    one = _project(earlier.tmp / "one", "first")
    name, copies = project_names.of(one), [
        _ran(earlier.runs, "r1", one, "2026-12-01T10:00:00+00:00"),
        _ran(earlier.runs, "r2", one, "2026-12-31T10:00:00+00:00", project=project_names.of(one))]
    (earlier.homes / project_names.NOTE).write_text(json.dumps(
        {"names": {name: ["git-" + "a" * 40]}, "unread": {}}))
    want = (*(project_names.of(p) for c in copies for p in (c.parent, c)), "git-" + "a" * 40)
    assert project_names.before(name) == want and project_names.before(name) == want


# What a run kept names its own folder, or the working copy of a step or of a member of one: each is the
# project's, and one that lies beside them is not.
def test_every_folder_of_a_run_is_its_projects(earlier):
    one = _project(earlier.tmp / "one", "first")
    host = _ran(earlier.runs, "r1", one, "2026-12-01T10:00:00+00:00").parent
    copies = [host / "nodes" / "add-1" / "workspace", host / "routes" / "add-1" / "2" / "workspace"]
    for c in copies:
        c.mkdir(parents=True)
    _ran(earlier.runs, "r2", None, "2026-12-02T10:00:00+00:00")
    at = _place(one)
    for folder in (host / "nodes" / "x" / "outputs", *copies, copies[1] / "sub"):
        assert own_sessions.worked_in(at, str(folder)), folder
    for folder in (earlier.runs, earlier.runs / "r2" / "host" / "workspace", earlier.tmp):
        assert not own_sessions.worked_in(at, str(folder)), folder


# The versions up to 2026-12-31 (564ad84d0) said the project's name in a run's record, and noted the names of the projects
# they had found (form 2), but their adapters still kept under the repository's first commit: a project first used with
# one of them finds it too, in each such agent, with its clones, and one that is away for now at its next run.
def test_what_the_versions_between_kept_is_found(earlier, monkeypatch):
    from adapters.aider_adapter import own_runs as aider
    from adapters.claude_code_adapter import own_runs as claude
    from adapters.gemini_cli_adapter import own_runs as gemini
    from adapters.qwen_code_adapter import own_runs as qwen_runs

    known, one = _project(earlier.tmp / "known", "earlier"), _project(earlier.tmp / "one", "first")
    gone, two = _project(earlier.tmp / "gone", "second"), earlier.tmp / "two"
    _git(earlier.tmp, "clone", "-q", str(one), str(two))
    plain, late = earlier.tmp / "plain", earlier.tmp / "late"
    plain.mkdir()
    _git(earlier.tmp, "clone", "-q", str(one), str(late))
    first = {p: f"git-{_git(p, 'rev-parse', 'HEAD')}" for p in (known, one, gone)}
    _ran(earlier.runs, "r0", known, "2026-12-01T10:00:00+00:00")
    for n, repo in enumerate((one, two, gone, plain)):
        _ran(earlier.runs, f"r{n + 1}", repo, f"2026-12-31T1{n}:00:00+00:00", project=project_names.of(repo))
    _ran(earlier.runs, "r9", late, "2026-12-31T20:00:00+00:00", **_now(late))
    (earlier.homes / project_names.NOTE).write_text(json.dumps(
        {"form": 2, "names": {project_names.of(known): [first[known]]}, "unread": {}}))
    for old in first.values():
        for top, rel in (("claude-code", f"config/projects/{old}/{SID}.jsonl"),
                         ("qwen-code", f"projects/{old}/chats/{SID}.jsonl"),
                         ("gemini-cli", f"tmp/{old}/chats/session-1.jsonl")):
            own_sessions.put(earlier.homes / top, rel, old)
    own_sessions.put(earlier.homes / "aider", f"{aider.SESSIONS}/{SID}.md", "chat")
    own_sessions.put(earlier.homes / "aider", own_sessions.LAST, json.dumps(dict.fromkeys(first.values(), SID)))
    gone.rename(earlier.tmp / "away")
    asked, really = [], project_names._first_commit
    monkeypatch.setattr(project_names, "_first_commit", lambda folder, *at: asked.append(folder.name) or really(folder, *at))

    def places(folder):
        name = project_names.of(folder)
        return {e: own_sessions.Place(e, Path("/nowhere"), name, project_names.before(name))
                for e in ("claude-code", "qwen-code", "gemini-cli", "aider")}

    # Returns: What each agent's own run on ``folder`` finds of the project's sessions.
    def found(folder) -> set[str]:
        at = places(folder)
        claudes = claude.project_folder(own_sessions.own(at["claude-code"], claude._bring) / "config", at["claude-code"])
        geminis = own_sessions.project_folder(at["gemini-cli"], gemini.kept(at["gemini-cli"], "tmp"), gemini.name_of)
        files = [*claudes.glob("*.jsonl"), *qwen_runs.project(at["qwen-code"]).glob("chats/*.jsonl"), *geminis.glob("chats/*")]
        said = {p.read_text() for p in files}
        assert len(files) == (3 if said else 0) and own_sessions.last(at["aider"], ID) == (SID if said else "")
        assert len(list(aider.sessions(at["aider"]).iterdir())) == (1 if said else 0)
        return said

    assert found(one) == found(two) == {first[one]} and found(known) == {first[known]}
    assert found(plain) == found(late) == set()
    # (Each once, and not the one that is known.)
    assert sorted(asked) == ["gone", "one", "plain", "two"]
    (earlier.tmp / "away").rename(gone)
    assert found(gone) == {first[gone]}
    assert sorted(asked) == ["gone", "gone", "one", "plain", "two"]
    assert not project_names.alone(project_names.of(one), {first[one]})


# Many repositories are asked a few at a time.
def test_many_projects_are_asked_together(earlier, monkeypatch):
    folders = [earlier.tmp / f"p{n}" for n in range(12)]
    for n, folder in enumerate(folders):
        folder.mkdir()
        _ran(earlier.runs, f"r{n}", folder, f"2026-12-31T10:00:{n:02}+00:00", project=project_names.of(folder))
    at_work, most = [], []

    def slowly(folder):
        at_work.append(folder)
        most.append(len(at_work))
        time.sleep(0.05)
        at_work.remove(folder)
        return f"{folder.name}-commit"

    monkeypatch.setattr(project_names, "_first_commit", slowly)
    for folder in folders:
        assert project_names.before(project_names.of(folder))[-1] == f"git-{folder.name}-commit"
    assert len(most) == 12 and 1 < max(most) <= project_names.AT_ONCE


# A project without a repository had a name for each run's working copy: all are found, the memory
# written last over the others. So are the runs' that worked on no project.
def test_a_project_without_a_repository_finds_each_runs(earlier):
    plain = earlier.tmp / "plain"
    plain.mkdir()
    for i, (run, repo) in enumerate((("r1", plain), ("r2", plain), ("r3", None))):
        name = project_names.of(_ran(earlier.runs, run, repo, f"2026-12-0{i + 1}T10:00:00+00:00"))
        folder = earlier.home / "projects" / name
        folder.mkdir()
        (folder / f"{run}.jsonl").write_text(run)
        (folder / "MEMORY.md").write_text(f"of {run}")
        for f in folder.iterdir():
            os.utime(f, (1_700_000_000 + i, 1_700_000_000 + i))
        note = earlier.home / own_sessions.LAST
        note.write_text(json.dumps({**(json.loads(note.read_text()) if note.is_file() else {}),
                                    name: SID[:-1] + str(i)}))
    at = _place(plain)
    assert own_sessions.last(at, ID) == SID[:-1] + "1"
    mine = own_sessions.project_folder(at, earlier.home / "projects")
    assert sorted(p.name for p in mine.iterdir()) == ["MEMORY.md", "r1.jsonl", "r2.jsonl"]
    assert (mine / "MEMORY.md").read_text() == "of r2"
    none = own_sessions.project_folder(_place(None), earlier.home / "projects")
    assert sorted(p.name for p in none.iterdir()) == ["MEMORY.md", "r3.jsonl"]


# A copy that was stopped in the middle is made again, whole; a link in what was kept is not followed.
@pytest.mark.skipif(sys.platform == "win32", reason="it makes a link")
def test_a_copy_cut_off_is_begun_again(earlier, monkeypatch):
    from harness.runtime import anchored

    one = _project(earlier.tmp / "one", "first")
    _ran(earlier.runs, "r1", one, "2026-12-01T10:00:00+00:00")
    old = earlier.home / "projects" / f"git-{_git(one, 'rev-parse', 'HEAD')}"
    old.mkdir()
    (earlier.tmp / "own.txt").write_text("the person's")
    (old / "stolen").symlink_to(earlier.tmp / "own.txt")
    for name in ("a", "b"):
        (old / name).write_text(name)
    at, real = _place(one), anchored.put_file

    def cut(source, rel, root, to):
        if Path(rel).name == "b":
            raise KeyboardInterrupt
        real(source, rel, root, to)

    monkeypatch.setattr(anchored, "put_file", cut)
    with pytest.raises(KeyboardInterrupt):
        own_sessions.project_folder(at, earlier.home / "projects")
    monkeypatch.setattr(anchored, "put_file", real)
    mine = own_sessions.project_folder(at, earlier.home / "projects")
    assert sorted(p.name for p in mine.iterdir()) == ["a", "b"]
    assert sorted(p.name for p in mine.parent.iterdir()) == sorted((old.name, mine.name))


# A project that was not there when the names were noted (a disk not plugged in) is read at its next run.
def test_a_project_that_was_away_is_read_later(earlier):
    one = _project(earlier.tmp / "one", "first")
    _ran(earlier.runs, "r1", one, "2026-12-01T10:00:00+00:00")
    one.rename(earlier.tmp / "away")
    first = f"git-{_git(earlier.tmp / 'away', 'rev-parse', 'HEAD')}"
    assert first not in _place(one).before
    (earlier.tmp / "away").rename(one)
    assert _place(one).before[-1] == first
    # (Once read, it is what was read: its repository is not asked again.)
    shutil.rmtree(one / ".git")
    assert _place(one).before[-1] == first


# ---- A project's folder that goes to another place

# Haskap's own folder moved (twice), with a project in it: its name, its session and what earlier versions kept of it
# stay, by the records, which name the place it was at, and then without them.
def test_a_project_in_haskaps_folder_moves_with_it(earlier, monkeypatch):
    from harness import paths
    from harness.runtime import root_move

    where = SimpleNamespace(home=earlier.tmp / "a" / "data", pairs=[])
    monkeypatch.setattr(paths, "layout", lambda: "default")
    monkeypatch.setattr(paths, "haskap_home", lambda: where.home)
    monkeypatch.setattr(root_move, "relocation_pairs", lambda: where.pairs)
    monkeypatch.setattr(cli, "runs_root", lambda given="": where.home / "host-runs")

    def go(to: str) -> None:
        old, new = where.home, earlier.tmp / to / "data"
        new.parent.mkdir()
        old.rename(new)
        where.home, where.pairs = new, [(str(p), str(new)) for p in (old, *(a for a, _n in where.pairs))]

    one = _project(where.home / "projects" / "one", "first")
    ws = _ran(where.home / "host-runs", "r1", one, "2026-12-01T10:00:00+00:00")
    other = _project(earlier.tmp / "one", "another")
    name = project_names.named(one)
    assert name == project_names.of(one)
    own_sessions.note_last(own_sessions.Place("qwen-code", ws, name), SID, ID)
    go("b")
    now = where.home / "projects" / "one"
    assert project_names.of(now) != name == project_names.named(now)
    # (A session kept with every project's together names the working copy as it was called then.)
    at = own_sessions.Place("qwen-code", Path("/nowhere"), name, project_names.before(name))
    assert own_sessions.last(at, ID) == SID and own_sessions.worked_in(at, str(ws / "sub"))
    assert at.before[-1] == f"git-{_git(now, 'rev-parse', 'HEAD')}"
    _ran(where.home / "host-runs", "r2", now, "2026-12-31T10:00:00+00:00", **{**_now(now), "project": name})
    shutil.rmtree(where.home / "host-runs")
    go("c")
    assert project_names.named(where.home / "projects" / "one") == name
    assert project_names.named(other) == project_names.of(other) != name
    assert project_names.named(where.home / "projects" / "two") == project_names.of(where.home / "projects" / "two")


# A folder the person moved or renamed is a project of its own until they say that it is the one that was elsewhere:
# what holds the same is none, whatever its name. Then it has that project's name, and what comes to the earlier place
# later has another one. They can take it back.
def test_a_project_the_person_moved_goes_on_when_they_say_so(earlier):
    one = _project(earlier.tmp / "one", "first")
    fork = earlier.tmp / "forks" / "one"
    _git(earlier.tmp, "clone", "-q", str(one), str(fork))
    _ran(earlier.runs, "r1", one, "2026-12-31T10:00:00+00:00", repo_ident=project_names.ident(one), **_now(one))
    name = project_names.of(one)
    assert project_names.gone(fork) == [] and project_names.was_at(name) is None
    with pytest.raises(ValueError, match="still there"):
        project_names.moved(one, fork)
    new = earlier.tmp / "elsewhere" / "renamed"
    new.parent.mkdir()
    one.rename(new)
    # (That very folder, and one of the same name: both may be it. None is it unsaid.)
    assert project_names.gone(new) == project_names.gone(fork) == [str(one)]
    unlike = _project(earlier.tmp / "unlike", "first")
    assert project_names.gone(unlike) == [] and project_names.named(new) == project_names.of(new) != name
    _ran(earlier.runs, "r2", new, "2026-12-31T11:00:00+00:00", repo_ident=project_names.ident(new), **_now(new))
    assert project_names.was_at(project_names.of(new)) == (str(one), str(new))
    for bad, words in ((earlier.tmp / "never", "no run"), (one, "no folder")):
        with pytest.raises(ValueError, match=words):
            project_names.moved(bad, new if words == "no run" else earlier.tmp / "nothing")
    project_names.moved(one, new)
    assert project_names.named(new) == name and project_names.gone(new) == project_names.gone(fork) == []
    with pytest.raises(ValueError, match="no run"):
        project_names.moved(one, fork)
    assert project_names.named(_project(one, "first")) not in (name, project_names.of(new))
    shutil.rmtree(one)
    # (It moves on, with no run since.)
    last = earlier.tmp / "last" / "renamed"
    last.parent.mkdir()
    new.rename(last)
    assert project_names.gone(last) == [str(new)]
    project_names.moved(new, last)
    assert project_names.named(last) == name
    assert project_names.apart(last) and not project_names.apart(last)
    assert project_names.named(last) == project_names.of(last) and str(one) in project_names.gone(fork)
    project_names.moved(one, last)
    assert project_names.named(last) == name
    # (A note that cannot be read now is not one that says nothing.)
    note = project_names._homes() / project_names.PLACES
    note.rename(note.with_suffix(".away"))
    note.mkdir()
    for ask in (project_names.named, project_names.apart):
        with pytest.raises(OSError):
            ask(last)
    note.rmdir()
    note.with_suffix(".away").rename(note)
    assert project_names.named(last) == name


# What earlier versions kept under a repository's first commit is that project's whose runs began at a commit of it. A
# run may have brought another project's history into the person's folder since: that gives it no name.
def test_what_a_run_brought_since_names_no_project(earlier):
    theirs, mine = _project(earlier.tmp / "theirs", "theirs"), _project(earlier.tmp / "mine", "mine")
    firsts = {p: f"git-{_git(p, 'rev-parse', 'HEAD')}" for p in (theirs, mine)}
    _ran(earlier.runs, "r1", theirs, "2026-12-01T10:00:00+00:00")
    _ran(earlier.runs, "r2", mine, "2026-12-02T10:00:00+00:00")
    _git(mine, "fetch", "-q", str(theirs), "main")
    _git(mine, "reset", "-q", "--hard", "FETCH_HEAD")
    _ran(earlier.runs, "r3", mine, "2026-12-03T10:00:00+00:00")
    assert firsts[theirs] in _place(theirs).before and firsts[theirs] not in _place(mine).before
    assert firsts[mine] in _place(mine).before
    # (Nor where the commit it began at is no more.)
    (earlier.homes / project_names.NOTE).unlink()
    record = earlier.runs / "r2" / "host" / "run.json"
    record.write_text(json.dumps({**json.loads(record.read_text()), "base": "f" * 40}))
    assert firsts[theirs] in _place(theirs).before and firsts[theirs] not in _place(mine).before


# A run asked to go on in a folder the person moved names the earlier place and the command; once said, it goes on.
@qwen.jailed
def test_a_run_in_a_moved_folder_says_where_it_was(kept, monkeypatch, capsys):
    from harness import cli as harness_cli

    runs = kept / "host-runs"
    runs.mkdir()
    monkeypatch.setattr(cli, "runs_root", lambda given="": runs)
    monkeypatch.setattr(project_names, "_homes", lambda: kept / "homes")
    one, new = _project(kept / "one", "first"), kept / "new place" / "one"

    def go(folder: str, project: Path, task: str, done: str):
        ws = kept / folder / "ws"
        _git(kept, "clone", "-q", str(project), str(ws))
        _ran(runs, folder, project, f"2026-12-31T10:00:0{len(list(runs.iterdir()))}+00:00",
             **{**_now(project), "project": project_names.named(project)})
        stand = agent_runs.Stand(done=done)
        out, _ = agent_runs.run("qwen-code", "change", kept / folder, task, stand,
                                project=project_names.named(project), **qwen.RUN)
        assert out.status == "completed", out
        return stand.said()

    go("r1", one, "FIRST WORDS\n", "FIRST ANSWER")
    new.parent.mkdir()
    one.rename(new)
    with pytest.raises(ValueError, match="no earlier session") as said:
        go("r2", new, "qwen: --continue\nOn.\n", "")
    command = project_names.command(str(one), str(new))
    assert str(one) in str(said.value) and str(said.value).endswith(command)
    assert harness_cli.main(shlex.split(command)[1:]) == 0 and "goes on there" in capsys.readouterr().out
    assert "FIRST WORDS" in go("r3", new, "qwen: --continue\nOn.\n", "Fine.")
    assert harness_cli.main(["entries", "moved", str(one), str(new)]) == 1 and "no run" in capsys.readouterr().err
    assert harness_cli.main(["entries", "apart", str(new)]) == 0
    assert project_names.named(new) == project_names.of(new)
