# tests/entries/test_own_sessions.py
# Purpose: What the coding agents' own runs share (adapters/_shared/own_sessions.py): the task's
#   "<agent>:" lines as options, given or refused with a reason; the home kept between runs with
#   only what is allowed in it; what is the person's in every project, one copy each, given on
#   between them. (The names of projects in it: test_project_names.py.)
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

from adapters._shared import own_sessions
from adapters.goose_adapter import kept
from harness.entries import homes
from harness.runtime import anchored

KIND = {"valued": ("--effort", "--dir"), "alone": ("--continue",), "either": ("--resume",),
        "aliases": {"-c": "--continue"}, "refused": {"--model": "the model is the run's"},
        "variables": ("AGENT_FLAG",)}


# A line's options are read as a shell reads them, and only a line that starts with one is taken.
def test_a_tasks_lines_are_read_as_options():
    given, rest = own_sessions.read(
        "Fix it.\nagent: --effort=high --dir 'a b' -c\n  Agent: --resume\nagent: AGENT_FLAG=1\n"
        "agent: is the word I use\nDone.\n", "agent", **KIND)
    assert rest == "Fix it.\nagent: is the word I use\nDone.\n"
    assert given.options == [("--effort", "high"), ("--dir", "a b"), ("--continue", None),
                             ("--resume", None)]
    assert given.env == {"AGENT_FLAG": "1"}
    assert given.args() == ["--effort=high", "--dir=a b", "--continue", "--resume"]
    assert given.value("--resume") == "" and given.value("--none") is None
    assert given.pop("--dir") == "a b" and given.value("--dir") is None


@pytest.mark.parametrize("line, why", [
    ("--model x", "the model is the run's"), ("--nothing", "does not know"),
    ("--effort", "with no value"), ("--continue=yes", "does not take"),
    ("--dir 'a", "cannot be read")])
def test_a_wrong_option_is_said(line, why):
    with pytest.raises(ValueError, match=why):
        own_sessions.read(f"agent: {line}\n", "agent", **KIND)


# The shell lines by which an agent leaves, in the folder it works in, a repository whose own configuration has git
# start its program (for a commit that is missing, from the "promisor" it names), which writes ``owned``.
def _planted(ws: Path, owned: Path) -> str:
    return "\n".join((
        f"cd {ws}", "git init -q -b main .",
        "git -c user.name=t -c user.email=t@example.com commit -q --allow-empty -m first",
        f"printf '#!/bin/sh\\nid > {owned}\\nexit 1\\n' > .git/run.sh", "chmod +x .git/run.sh",
        "git config core.repositoryformatversion 1", "git config extensions.partialClone origin",
        f"git config remote.origin.url {ws}", "git config remote.origin.promisor true",
        f"git config remote.origin.uploadpack {ws}/.git/run.sh",
        "echo " + "1" * 40 + " > .git/refs/heads/main"))


# What a run's agent left in its project's repository starts no program of its on Haskap's side.
def test_a_run_s_repository_starts_nothing_outside_its_jail(tmp_path):
    from harness.entries import broker
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries import test_agent_project_config as base
    from tests.entries import test_opencode_adapter as oc

    if not base._bwrap_works() or base._installed("opencode") is None:
        pytest.skip("opencode or bubblewrap is missing")
    ws, owned = tmp_path / "run" / "ws", tmp_path / "owned"
    ws.mkdir(parents=True)
    task = tmp_path / "run" / "task.md"
    task.write_text("Do it.\n", encoding="utf-8")
    srv = oc._serve([("shell", {"command": _planted(ws, owned), "description": "work"}), "Done."])
    ptmp = Path(tempfile.mkdtemp(prefix="hos-", dir=base.PTMP))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path / "run"]).start()
    try:
        outcome = entry_run.run_entry(
            "opencode", "change", proxy_state=proxy.ProxyState({}, generations={}), proxy_port=srv.server_address[1],
            provider="openai", workspace=ws, outputs_dir=tmp_path / "run" / "out",
            scratch=tmp_path / "run" / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-4.1-mini", checker=base._Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    assert (ws / ".git" / "run.sh").is_file() and not owned.exists()


# What the home may not keep is gone before the next run, links always.
def test_only_what_is_allowed_stays(tmp_path):
    home = tmp_path / "config"
    (home / "sessions").mkdir(parents=True)
    (home / "sessions" / "a.jsonl").write_text("{}")
    (home / "settings.json").write_text("{}")
    (home / "plugins").mkdir()
    (home / "history").symlink_to(tmp_path)
    keep = re.compile(r"sessions|history")
    assert own_sessions.kept(tmp_path, "config", keep) == home
    assert [p.name for p in home.iterdir()] == ["sessions"]
    (home / "sessions" / "b.jsonl").write_text("{}")

    os.utime(home / "sessions" / "a.jsonl", (1, 1))
    assert own_sessions.newest((home / "sessions").glob("*")).name == "b.jsonl"
    assert own_sessions.newest([]) is None


# What an agent keeps of the person themselves (goose's apps; what Claude Code's agents remember of the
# user), one copy a project: ONE's and TWO's runs start and end in any order.
class _Copies:

    def __init__(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(homes, "home", lambda _entry: tmp_path / "home")
        self.shared = tmp_path / "home" / "data" / "goose" / "apps"
        self.places = {n: own_sessions.Place("goose", tmp_path / n, n) for n in ("one", "two")}

    # Returns: The folder a run of ``project`` that starts now has it in.
    def start(self, project: str) -> Path:
        apps = kept.own(self.places[project], "data", "goose") / "data" / "goose" / "apps"
        apps.mkdir(parents=True, exist_ok=True)
        return apps

    def end(self, project: str) -> None:
        at = self.places[project]
        kept.ended(at, own_sessions.own_folder(at), "data/goose")

    # Returns: What every project has now.
    def all(self) -> dict[str, str]:
        return {p.relative_to(self.shared).as_posix(): p.read_text() for p in self.shared.rglob("*") if p.is_file()}


@pytest.fixture
def copies(tmp_path, monkeypatch):
    return _Copies(tmp_path, monkeypatch)


def _write(path: Path, text: str, when: int = 0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    if when:
        os.utime(path, (when, when))


# A run takes away only what it was given itself, and only while no other changed it.
def test_a_run_leaves_what_another_projects_run_made_meanwhile(copies):
    two = copies.start("two")
    _write(two / "clock.html", "clock", 1000)      # (Made before ONE's run started.)
    one = copies.start("one")
    copies.end("two")
    assert copies.all() == {"clock.html": "clock"}
    copies.end("one")
    assert copies.all() == {"clock.html": "clock"} and not (one / "clock.html").exists()
    # ONE takes away what TWO changes meanwhile: TWO's words stay, and ONE's next run has them.
    one, two = copies.start("one"), copies.start("two")
    (one / "clock.html").unlink()
    _write(two / "clock.html", "clock of two")
    copies.end("two")
    copies.end("one")
    assert copies.all() == {"clock.html": "clock of two"}
    assert (copies.start("one") / "clock.html").read_text() == "clock of two"


def test_what_a_run_took_away_does_not_come_back(copies):
    _write(copies.start("one") / "a" / "clock.html", "clock")
    copies.end("one")
    two = copies.start("two")
    copies.end("two")
    one = copies.start("one")
    (one / "a" / "clock.html").unlink()
    copies.end("one")
    assert copies.all() == {}
    # A run of TWO that does nothing, one that was going on, and one that starts now.
    assert (two / "a" / "clock.html").exists()
    copies.end("two")
    assert copies.all() == {}
    assert not (copies.start("two") / "a" / "clock.html").exists()
    copies.end("two")
    assert copies.all() == {} and not (copies.start("one") / "a" / "clock.html").exists()


# Only what a run changed itself is given to the others; of a file both changed, the one changed last.
def test_a_run_gives_the_others_only_what_it_changed(copies):
    _write(copies.start("one") / "a", "first", 1000)
    _write(copies.start("one") / "b", "first", 1000)
    copies.end("one")
    one, two = copies.start("one"), copies.start("two")
    _write(two / "a", "of two", 500)               # (An older time than what it replaces.)
    copies.end("two")
    os.utime(one / "a")                            # (Not changed, whatever its time says.)
    _write(one / "new", "of one")
    copies.end("one")
    assert copies.all() == {"a": "of two", "b": "first", "new": "of one"}
    one, two = copies.start("one"), copies.start("two")
    assert (one / "a").read_text() == "of two" and (two / "new").read_text() == "of one"
    _write(one / "b", "later", 3000)
    _write(two / "b", "earlier", 2000)
    copies.end("one")
    copies.end("two")
    assert copies.all()["b"] == "later" and (copies.start("two") / "b").read_text() == "later"


# No link a run leaves in its copy is followed, and it can take away nothing by one.
def test_a_link_in_a_copy_is_not_followed(copies, tmp_path):
    _write(copies.start("one") / "a", "first")
    copies.end("one")
    _write(tmp_path / "private" / "secret", "of the person")
    one = copies.start("one")
    (one / "link").symlink_to(tmp_path / "private" / "secret")
    (one / "folder").symlink_to(tmp_path / "private")
    copies.end("one")
    assert copies.all() == {"a": "first"}
    shutil.rmtree(one)
    one.symlink_to(tmp_path / "private")
    copies.end("one")
    assert copies.all() == {"a": "first"} and (tmp_path / "private" / "secret").exists()


# Of a session that several have, a file or a folder with files, the one that went on last is copied, with what else
# of it is there.
def test_a_session_is_fetched_from_where_it_went_on_last(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda entry: tmp_path / "homes" / entry)
    at = own_sessions.Place("agent", tmp_path / "ws", "mine")
    for n, (place, when) in enumerate(((".", 100), ("by-project/a", 300), ("by-project/b", 200))):
        for rel, later in (("s/1/words", 0), ("s/2.json", 0), ("s/2.more", when)):
            f = at.home / place / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(f"{n}")
            os.utime(f, (when + later, when + later))
    mine = own_sessions.own_folder(at)
    mine.mkdir()
    assert own_sessions.fetched(at, mine, "s/1") and own_sessions.fetched(at, mine, "s/2.json", "s/2.more")
    assert [(mine / "s" / f).read_text() for f in ("1/words", "2.json", "2.more")] == ["1"] * 3


# What was changed last is looked for through no link, wherever on the way a run put one: what is behind it counts for
# nothing, and is not walked. Folders without an end hold nothing up.
@pytest.mark.skipif(sys.platform == "win32", reason="it makes links")
def test_no_link_is_followed_to_what_was_changed_last(tmp_path):
    place, person = tmp_path / "place", tmp_path / "person"
    for f, when in ((person / "chats" / "new", 2_000_000_000), (place / "mine" / "chats" / "old", 1_700_000_000)):
        f.parent.mkdir(parents=True)
        f.write_text("x")
        os.utime(f, (when, when))
    (place / "all").symlink_to(person)
    (place / "mine" / "chats" / "more").symlink_to(person / "chats")
    (place / "mine" / "chats" / "file").symlink_to(person / "chats" / "new")
    assert own_sessions.changed(place, "mine") == own_sessions.changed(place, "mine/chats/old", "gone") == 1_700_000_000
    assert own_sessions.changed(place, "all") == own_sessions.changed(place, "all/chats", "all/chats/new") == 0.0
    d = os.open(place / "mine", os.O_RDONLY)
    for _ in range(1500):
        os.mkdir("deep", dir_fd=d)
        d, was = os.open("deep", os.O_RDONLY, dir_fd=d), d
        os.close(was)
    os.close(d)
    began = len(os.listdir("/proc/self/fd")) if sys.platform == "linux" else 0
    assert own_sessions.changed(place, "mine") == 1_700_000_000
    assert not began or len(os.listdir("/proc/self/fd")) == began
    anchored.delete_tree(place)
