# tests/entries/test_kept_home_links.py
# Purpose: Checks that what Haskap itself does in the home it keeps for an entry between runs (its
#   sessions named, copied and noted, its settings, schedules, history and folders written) never
#   follows a link an earlier run's jail left there to the person's files: each stays as it was,
#   none is copied into the home, and Haskap's own file takes the link's place. What the entry
#   kept is gone on with as ever.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import signal
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from adapters._shared import own_sessions
from harness.entries import homes

pytestmark = pytest.mark.skipif(sys.platform == "win32",
                                reason="an ordinary Windows user may make no symbolic link")

SID = "11111111-2222-3333-4444-555555555555"
OTHER = "66666666-2222-3333-4444-555555555555"


# The home of every entry here, the working copy of a run, and the person's own folder.
@pytest.fixture
def kept(tmp_path, monkeypatch):
    home, work, person = tmp_path / "home", tmp_path / "work", tmp_path / "person"
    for d in (home, work, person):
        d.mkdir()
    person.chmod(0o755)
    (person / "own.txt").write_text("the person's\n", encoding="utf-8")
    monkeypatch.setattr(homes, "home", lambda _id: home)
    return SimpleNamespace(home=home, work=work, person=person, own=person / "own.txt",
                           tmp=tmp_path)


def _untouched(kept) -> None:
    assert [p.name for p in kept.person.iterdir()] == ["own.txt"]
    assert kept.own.read_text(encoding="utf-8") == "the person's\n"
    assert kept.person.stat().st_mode & 0o777 == 0o755


def _given(*options):
    return own_sessions.Given(options=list(options))


# Gemini CLI's note of the project's folder, and the sessions a git worktree of it left, taken in
# over the names of kept ones or into a linked folder of them.
def test_gemini_notes_and_sessions(kept):
    from adapters.gemini_cli_adapter import own_runs

    name = own_runs.name_of(kept.work)
    mine = kept.home / "tmp" / name
    mine.mkdir(parents=True)
    (mine / ".project_root").symlink_to(kept.own)
    run = kept.tmp / "gemini"
    run.mkdir()
    own_runs.linked("gemini-cli", run, kept.work)
    _untouched(kept)
    assert (mine / ".project_root").read_text(encoding="utf-8") == str(kept.work.resolve())
    left = kept.tmp / "left" / "tmp" / "a-worktree" / "chats"
    left.mkdir(parents=True)
    said = json.dumps({"sessionId": SID})
    (left / "session-1.jsonl").write_text(said, encoding="utf-8")
    record = kept.tmp / "record"
    own_runs.started(record, SID)
    for planted, at in ((mine / "chats", kept.person), (mine / "chats" / "session-1.jsonl", kept.own)):
        planted.parent.mkdir(exist_ok=True)
        if planted.is_file():
            planted.unlink()
        planted.symlink_to(at)
        assert own_runs.ended("gemini-cli", kept.work, record, left.parents[2]) == SID
        _untouched(kept)
        assert (mine / "chats" / "session-1.jsonl").read_text(encoding="utf-8") == said


def test_qwen_sessions(kept):
    from adapters.qwen_code_adapter import own_runs

    left = kept.tmp / "left" / "projects" / "a-worktree" / "chats"
    left.mkdir(parents=True)
    (left / f"{SID}.jsonl").write_text('{"cwd":"/x"}\n', encoding="utf-8")
    record = kept.tmp / "record"
    own_runs.started(record, SID)
    here = kept.home / "projects" / own_sessions.project_key(kept.work)
    here.mkdir(parents=True)
    (here / "chats").symlink_to(kept.person)
    assert own_runs.ended("qwen-code", kept.work, record, left.parents[2]) == SID
    _untouched(kept)
    (here / "chats" / f"{SID}.jsonl").unlink()
    (here / "chats" / f"{SID}.jsonl").symlink_to(kept.own)
    assert own_runs.ended("qwen-code", kept.work, record, left.parents[2]) == SID
    _untouched(kept)
    # (Gone on with in its new folder, as ever.)
    assert own_runs.resumed("qwen-code", kept.work, _given(("--resume", SID)), False)[1] == SID
    assert str(kept.work.resolve()) in (here / "chats" / f"{SID}.jsonl").read_text(encoding="utf-8")


def test_kimi_notes(kept):
    from adapters.kimi_cli_adapter import own_runs

    for sid in (SID, OTHER):
        folder = kept.home / own_runs.SESSIONS / sid
        folder.mkdir(parents=True)
        (folder / own_runs.CONTEXT).write_text('{"role":"user"}\n', encoding="utf-8")
    (kept.home / own_runs.SESSIONS / SID / own_runs.FOLDER).symlink_to(kept.own)
    (kept.home / own_runs.SESSIONS / OTHER / own_runs.FOLDER).symlink_to(kept.person / "new")
    assert own_runs.resumed("kimi-cli", kept.work, _given(("--session", SID))) == (SID, True)
    assert own_runs.ended("kimi-cli", kept.work, SID)
    _untouched(kept)
    for sid in (SID, OTHER):
        assert (kept.home / own_runs.SESSIONS / sid / own_runs.FOLDER).read_text(
            encoding="utf-8") == str(kept.work.resolve())


def test_roo_tasks(kept):
    from adapters.roo_cli_adapter import own_runs

    kept.own.write_text('{"theirs": 1}', encoding="utf-8")
    folder = kept.home / own_runs.TASKS / SID
    folder.mkdir(parents=True)
    (folder / own_runs.ITEM).symlink_to(kept.own)
    with pytest.raises(ValueError, match="no session"):
        own_runs.resumed("roo-cli", kept.work, _given(("--session-id", SID)))
    assert kept.own.read_text(encoding="utf-8") == '{"theirs": 1}'
    (folder / own_runs.ITEM).unlink()
    (folder / own_runs.ITEM).write_text('{"id": "x"}', encoding="utf-8")
    own_runs.resumed("roo-cli", kept.work, _given(("--session-id", SID)))
    assert json.loads((folder / own_runs.ITEM).read_text(encoding="utf-8")) == {
        "id": "x", "workspace": str(kept.work.resolve())}


# Claude Code's session of another project, copied to this one's: never over what a link there
# leads to, and never one read through a link, nor a folder of one that leads out.
def test_claude_sessions(kept):
    from adapters.claude_code_adapter import own_runs

    config = kept.home / "config"
    theirs, here = config / "projects" / "other", own_runs.project_folder(config, kept.work)
    (theirs / SID).mkdir(parents=True)
    here.mkdir(parents=True)
    (theirs / f"{SID}.jsonl").write_text("said\n", encoding="utf-8")
    (theirs / SID / "agent.jsonl").write_text("agent\n", encoding="utf-8")
    (theirs / SID / "stolen").symlink_to(kept.own)
    (here / f"{SID}.jsonl").symlink_to(kept.own)
    (here / SID).symlink_to(kept.person)
    assert own_runs.resumed(_given(("--resume", SID)), config, kept.work, False) == ["--resume", SID]
    _untouched(kept)
    assert (here / f"{SID}.jsonl").read_text(encoding="utf-8") == "said\n"
    assert [p.name for p in (here / SID).iterdir()] == ["agent.jsonl"]
    outside = kept.tmp / "elsewhere"
    outside.mkdir()
    (outside / f"{OTHER}.jsonl").write_text("private\n", encoding="utf-8")
    (config / "projects" / "planted").symlink_to(outside)
    with pytest.raises(ValueError, match="no session"):
        own_runs.resumed(_given(("--resume", OTHER)), config, kept.work, False)
    assert not (here / f"{OTHER}.jsonl").exists()


# goose's files are written whole beside the old ones: not through a link at that name either.
def test_goose_files(kept):
    from adapters.goose_adapter import kept as goose

    data = goose.data(kept.home, kept.home / "data")
    (data / goose.SCHEDULE).write_text('[{"id": "daily"}]', encoding="utf-8")
    (data / f".{goose.SCHEDULE}.haskap").symlink_to(kept.own)
    assert goose.turn(kept.home, data, "daily", False) == "daily"
    _untouched(kept)
    assert json.loads((data / goose.SCHEDULE).read_text(encoding="utf-8")) == [
        {"id": "daily", "paused": True}]


def test_bambooai_settings(kept):
    from adapters.bambooai_adapter import runner

    source = kept.tmp / "source" / "web_app"
    source.mkdir(parents=True)
    (source / "LLM_CONFIG_template.json").write_text('{"agent_configs": []}', encoding="utf-8")
    home = kept.home / "bambooai"
    (home / "config" / "me").mkdir(parents=True)
    kept.own.write_text('{"theirs": 1, "model_properties": {}}', encoding="utf-8")
    was = kept.own.read_text(encoding="utf-8")
    (home / "LLM_CONFIG_template.json").symlink_to(kept.own)
    (home / "config" / "me" / "LLM_CONFIG.json").symlink_to(kept.own)
    runner.app_config(source.parent, home, "a-model", "openai")
    assert kept.own.read_text(encoding="utf-8") == was
    assert json.loads((home / "LLM_CONFIG_template.json").read_text(encoding="utf-8"))


# Hermes Agent's history, its lock, its jobs and its folders; and none of its runs may write
# beside its folders, where Haskap keeps that history.
def test_hermes_history_and_jobs(kept):
    from adapters.hermes_agent_adapter import kept as hermes
    from adapters.hermes_agent_adapter import runner, sessions

    theirs = kept.tmp / "theirs.db"
    with sqlite3.connect(theirs) as con:
        con.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, words TEXT)")
        con.execute("INSERT INTO sessions VALUES ('a', 'private')")
    con.close()
    was = theirs.read_bytes()
    db = kept.home / runner.STATE_DB
    db.symlink_to(theirs)
    (kept.home / f"{runner.STATE_DB}.merge-lock").symlink_to(kept.person / "lock")
    sessions.start_copy(db, kept.tmp / "run.db", kept.tmp / "base.db", None)
    assert not (kept.tmp / "run.db").exists()
    assert not sessions.forget(db, "a")
    run = kept.tmp / "mine.db"
    with sqlite3.connect(run) as con:
        con.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, words TEXT)")
        con.execute("INSERT INTO sessions VALUES ('b', 'mine')")
    con.close()
    (kept.home / f"{runner.STATE_DB}-wal").symlink_to(kept.own)
    assert sessions.merge_back(run, None, db)["sessions"] == 1
    assert theirs.read_bytes() == was and not db.is_symlink()
    _untouched(kept)
    cron = kept.home / "cron"
    cron.mkdir()
    (cron / "jobs.json").write_text('{"jobs": [{"id": "j"}, {"id": "k"}]}', encoding="utf-8")
    for name in (".jobs.lock", ".jobs.json.turn", ".jobs.json.forget"):
        (cron / name).symlink_to(kept.person / "own.txt")
    hermes.turn_job(kept.home, "j", False)
    hermes.forget(kept.home, "job:k")
    _untouched(kept)
    assert [(j["id"], j["enabled"]) for j in json.loads(
        (cron / "jobs.json").read_text(encoding="utf-8"))["jobs"]] == [("j", False)]
    (kept.home / "memories").symlink_to(kept.person)
    runner.kept_home(SimpleNamespace(entry=SimpleNamespace(id="hermes-agent", source_dir=kept.work)))
    assert not (kept.home / "memories").is_symlink()
    _untouched(kept)


# A job's or a session's id is Hermes Agent's own to choose: forgetting one deletes its output in the home and nothing
# by a name that is a way out of it, and nothing through a folder that is a link. What it forgets otherwise goes as ever.
def test_hermes_forgets_only_what_is_in_its_home(kept):
    from adapters.hermes_agent_adapter import kept as hermes

    out = kept.home / "cron" / "output"
    (out / "good").mkdir(parents=True)
    up = "../../../person"
    ids = [up, str(kept.person), ".", "..", "", "good"]
    (kept.home / "cron" / "jobs.json").write_text(
        json.dumps({"jobs": [{"id": i, "name": "Daily news"} for i in ids]}), encoding="utf-8")
    for i in ids[:4]:
        hermes.forget(kept.home, f"job:{i}")
        _untouched(kept)
        assert (out / "good").is_dir()
    hermes.forget(kept.home, "job:good")
    assert out.is_dir() and not (out / "good").exists()
    (kept.person / "notes.json").write_text("theirs", encoding="utf-8")
    with sqlite3.connect(kept.home / "state.db") as con:
        con.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, parent_session_id TEXT)")
        con.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT)")
        con.executemany("INSERT INTO sessions (id) VALUES (?)", [("../../person/notes",), ("mine",)])
    con.close()
    (kept.home / "sessions").mkdir()
    (kept.home / "sessions" / "mine.jsonl").write_text("{}", encoding="utf-8")
    hermes.forget(kept.home, "session:../../person/notes")
    hermes.forget(kept.home, "session:mine")
    assert (kept.person / "notes.json").read_text(encoding="utf-8") == "theirs"
    assert not list((kept.home / "sessions").iterdir())
    (kept.person / "notes.json").unlink()
    (kept.home / "skills" / "own").mkdir(parents=True)
    (kept.home / "skills" / "own" / "SKILL.md").write_text("# Own", encoding="utf-8")
    hermes.forget(kept.home, "skill:skills/own")
    assert not (kept.home / "skills" / "own").exists()
    beside = homes.programs(kept.home)
    beside.mkdir(exist_ok=True)
    (beside / "packages").symlink_to(kept.person)
    hermes.forget(kept.home, "other:packages")
    assert not (beside / "packages").is_symlink()
    _untouched(kept)


# A pipe a run left where a file of its home is read for its Setup page is not waited for.
def test_a_pipe_in_a_home_never_holds_up_its_setup_page(kept, monkeypatch):
    from adapters.hermes_agent_adapter import extras, runner
    from adapters.hermes_agent_adapter import kept as hermes
    from harness.entries import schedules, setup

    beside = homes.programs(kept.home)
    for at in (kept.home / "skills/a/SKILL.md", kept.home / "cron/jobs.json", beside / "packages/facts.json",
               beside / "python-extras/installed.json"):
        at.parent.mkdir(parents=True)
        os.mkfifo(at)
    signal.alarm(20)
    try:
        assert hermes.items(kept.home) is not None and runner.packages(kept.home) == []
        assert extras._read(beside / "python-extras" / "installed.json") == []
        assert hermes.text(kept.home, "other:python-extras").endswith("Nothing listed.")
        monkeypatch.setattr(setup, "_adapter_module", lambda _e: SimpleNamespace(
            home_listing=lambda _h: {"skills": ["skills/a/SKILL.md", "../person/own.txt"]}))
        entry = SimpleNamespace(id="hermes-agent")
        assert schedules._jobs(entry, kept.home) == []
        rows = setup._plain_items(entry, kept.home)
        assert [r["name"] for r in rows] == ["A", "Person"]
    finally:
        signal.alarm(0)


# Codex Security's state folder, which its jail could replace: made private, and its lock made,
# in a folder of its own.
def test_codex_security_state(kept):
    from adapters.codex_security_adapter import runner

    (kept.home / "state").symlink_to(kept.person)
    ctx = SimpleNamespace(entry=SimpleNamespace(id="codex-security"))
    os.close(runner._lock_file(ctx))
    _untouched(kept)
    assert not (kept.home / "state").is_symlink()
    assert (kept.home / "state").stat().st_mode & 0o777 == 0o700


# The mark Haskap leaves once a project's dependencies are installed, where what it installed
# (a package's own build) left a link.
def test_an_installed_packages_link_is_not_written_through(kept, monkeypatch):
    from adapters._shared import project_deps
    from harness.runtime import run_python, untrusted

    (kept.work / "requirements.txt").write_text("a-package\n", encoding="utf-8")

    def installed(argv, **_kw):
        (Path(argv[argv.index("--target") + 1]).parent / project_deps.DONE).symlink_to(kept.own)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(untrusted, "run", installed)
    monkeypatch.setattr(run_python, "_uv", lambda: Path("/usr/bin/true"))
    deps = project_deps.install(SimpleNamespace(entry=SimpleNamespace(id="an-entry")),
                                Path(sys.executable), kept.work)
    _untouched(kept)
    assert deps.folder is not None and not (deps.folder / project_deps.DONE).is_symlink()


# A folder a pack keeps, which an earlier run of the whole home could have replaced, is a folder
# again; a pack is not refused for good over it.
def test_a_packs_kept_folder(kept, monkeypatch):
    from harness.entries import broker

    (kept.home / "a").symlink_to(kept.person)
    monkeypatch.setattr(broker, "_homes", lambda _e: [kept.home.resolve()])
    pack = SimpleNamespace(manifest=SimpleNamespace(name="A pack", pack=SimpleNamespace(
        keeps=("a/b",))))
    [(flag, at, inside)] = broker._kept_mounts(pack, Path("/home/x"))
    _untouched(kept)
    assert (flag, at, inside) == ("--bind", str(kept.home.resolve() / "a" / "b"), "/home/x/a/b")


# A home the person put on another disk, with a link in its place: what is kept beside it is still its run's.
def test_a_moved_homes_programs_are_its_runs(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from harness.entries import broker

    monkeypatch.setattr("harness.paths.data_dir", lambda: tmp_path)
    disk = tmp_path / "disk" / "hermes-agent"
    disk.mkdir(parents=True)
    (tmp_path / homes.FOLDER).mkdir()
    (tmp_path / homes.FOLDER / "hermes-agent").symlink_to(disk)
    beside = homes.programs(tmp_path / homes.FOLDER / "hermes-agent")
    beside.mkdir()
    entry = SimpleNamespace(id="hermes-agent", manifest=SimpleNamespace(sandbox=SimpleNamespace(home=True)))
    assert broker._homes(entry) == [disk]
    assert broker._kept_programs(entry) == [beside]
