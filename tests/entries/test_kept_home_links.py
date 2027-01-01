# tests/entries/test_kept_home_links.py
# Purpose: Checks that what Haskap itself does in the home it keeps for an entry between runs (its
#   sessions named, copied and noted, its settings, schedules, history and folders written) never
#   follows a link an earlier run's jail left there to the person's files: each stays as it was,
#   none is copied into the home, and Haskap's own file takes the link's place. What the entry
#   kept is gone on with as ever. The same when a run that goes on puts the link there at that very
#   moment, again and again.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import time
from contextlib import closing, contextmanager, suppress
from pathlib import Path
from types import SimpleNamespace

import pytest

from adapters._shared import own_sessions
from harness.entries import homes, pack_kept, registry
from harness.platform import native
from harness.runtime import run_database_change

pytestmark = pytest.mark.skipif(sys.platform == "win32",
                                reason="an ordinary Windows user may make no symbolic link")

SID = "11111111-2222-3333-4444-555555555555"
OTHER = "66666666-2222-3333-4444-555555555555"


# The home of every entry here, the working copy of a run, and the person's own folder.
@pytest.fixture
def kept(tmp_path, monkeypatch):
    home, work, person = tmp_path / homes.FOLDER / "agent", tmp_path / "work", tmp_path / "person"
    for d in (home, work, person):
        d.mkdir(parents=True)
    person.chmod(0o755)
    (person / "own.txt").write_text("the person's\n", encoding="utf-8")
    monkeypatch.setattr(homes, "home", lambda _id: home)
    monkeypatch.setattr("harness.paths.data_dir", lambda: tmp_path)
    return SimpleNamespace(home=home, work=work, person=person, own=person / "own.txt",
                           tmp=tmp_path, monkeypatch=monkeypatch)


def _untouched(kept) -> None:
    assert [p.name for p in kept.person.iterdir()] == ["own.txt"]
    assert kept.own.read_text(encoding="utf-8") == "the person's\n"
    assert kept.person.stat().st_mode & 0o777 == 0o755


# The place a run on the working copy keeps entry ``entry``'s sessions in.
def _at(entry: str, kept) -> own_sessions.Place:
    return own_sessions.Place(entry, kept.work, "project-x")


def _given(*options):
    return own_sessions.Given(options=list(options))


# Gemini CLI's note of the project's folder, and the sessions a git worktree of it left, taken in
# over the names of kept ones or into a linked folder of them.
def test_gemini_notes_and_sessions(kept):
    from adapters.gemini_cli_adapter import own_runs

    name = own_runs.name_of(_at("gemini-cli", kept).name)
    mine = kept.home / "tmp" / name
    mine.mkdir(parents=True)
    (mine / ".project_root").symlink_to(kept.own)
    run = kept.tmp / "gemini"
    run.mkdir()
    own_runs.linked(_at("gemini-cli", kept), run)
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
        assert own_runs.ended(_at("gemini-cli", kept), record, left.parents[2]) == SID
        _untouched(kept)
        assert (mine / "chats" / "session-1.jsonl").read_text(encoding="utf-8") == said


def test_qwen_sessions(kept):
    from adapters.qwen_code_adapter import own_runs

    left = kept.tmp / "left" / "projects" / "a-worktree" / "chats"
    left.mkdir(parents=True)
    (left / f"{SID}.jsonl").write_text('{"cwd":"/x"}\n', encoding="utf-8")
    record = kept.tmp / "record"
    own_runs.started(record, SID)
    here = kept.home / "projects" / _at("qwen-code", kept).name
    here.mkdir(parents=True)
    (here / "chats").symlink_to(kept.person)
    assert own_runs.ended(_at("qwen-code", kept), record, left.parents[2]) == SID
    _untouched(kept)
    (here / "chats" / f"{SID}.jsonl").unlink()
    (here / "chats" / f"{SID}.jsonl").symlink_to(kept.own)
    assert own_runs.ended(_at("qwen-code", kept), record, left.parents[2]) == SID
    _untouched(kept)
    # (Gone on with in its new folder, as ever.)
    assert own_runs.resumed(_at("qwen-code", kept), _given(("--resume", SID)), False)[1] == SID
    assert str(kept.work.resolve()) in (here / "chats" / f"{SID}.jsonl").read_text(encoding="utf-8")


def test_kimi_notes(kept):
    from adapters.kimi_cli_adapter import own_runs

    here = own_runs.sessions(_at("kimi-cli", kept))
    for sid in (SID, OTHER):
        folder = here / sid
        folder.mkdir(parents=True)
        (folder / own_runs.CONTEXT).write_text(json.dumps(
            {"role": "_system_prompt", "content": f"You work in {kept.work.resolve()}"}) + "\n", encoding="utf-8")
    (here / SID / own_runs.FOLDER).symlink_to(kept.own)
    (here / OTHER / own_runs.FOLDER).symlink_to(kept.person / "new")
    assert own_runs.resumed(_at("kimi-cli", kept), _given(("--session", SID))) == (SID, True)
    assert own_runs.ended(_at("kimi-cli", kept), SID)
    _untouched(kept)
    for sid in (SID, OTHER):
        assert (here / sid / own_runs.FOLDER).read_text(
            encoding="utf-8") == str(kept.work.resolve())


def test_roo_tasks(kept):
    from adapters.roo_cli_adapter import own_runs

    kept.own.write_text('{"theirs": 1}', encoding="utf-8")
    folder = own_runs.tasks(_at("roo-cli", kept)) / SID
    folder.mkdir(parents=True)
    (folder / own_runs.ITEM).symlink_to(kept.own)
    with pytest.raises(ValueError, match="no session"):
        own_runs.resumed(_at("roo-cli", kept), _given(("--session-id", SID)))
    assert kept.own.read_text(encoding="utf-8") == '{"theirs": 1}'
    (folder / own_runs.ITEM).unlink()
    (folder / own_runs.ITEM).write_text('{"id": "x"}', encoding="utf-8")
    own_runs.resumed(_at("roo-cli", kept), _given(("--session-id", SID)))
    assert json.loads((folder / own_runs.ITEM).read_text(encoding="utf-8")) == {
        "id": "x", "workspace": str(kept.work.resolve())}


# Claude Code's session of another project, copied to this one's: never over what a link there
# leads to, and never one read through a link, nor a folder of one that leads out.
def test_claude_sessions(kept):
    from adapters.claude_code_adapter import own_runs

    config = kept.home / "config"
    theirs, here = config / "projects" / "other", own_runs.project_folder(config, _at("claude-code", kept))
    (theirs / SID).mkdir(parents=True)
    (theirs / f"{SID}.jsonl").write_text("said\n", encoding="utf-8")
    (theirs / SID / "agent.jsonl").write_text("agent\n", encoding="utf-8")
    (theirs / SID / "stolen").symlink_to(kept.own)
    (here / f"{SID}.jsonl").symlink_to(kept.own)
    (here / SID).symlink_to(kept.person)
    assert own_runs.resumed(_given(("--resume", SID)), config, _at("claude-code", kept), False) == ["--resume", SID]
    _untouched(kept)
    assert (here / f"{SID}.jsonl").read_text(encoding="utf-8") == "said\n"
    assert [p.name for p in (here / SID).iterdir()] == ["agent.jsonl"]
    outside = kept.tmp / "elsewhere"
    outside.mkdir()
    (outside / f"{OTHER}.jsonl").write_text("private\n", encoding="utf-8")
    (config / "projects" / "planted").symlink_to(outside)
    with pytest.raises(ValueError, match="no session"):
        own_runs.resumed(_given(("--resume", OTHER)), config, _at("claude-code", kept), False)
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

    ctx = SimpleNamespace(entry=registry.get("codex-security"), project="one-1")
    state = pack_kept.folder(ctx.entry, "one-1") / "state"
    state.symlink_to(kept.person)
    os.close(runner._lock_file(ctx))
    _untouched(kept)
    assert not state.is_symlink() and state.stat().st_mode & 0o777 == 0o700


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


# Puts a link to its second argument in the place of its first, and what was there back, again and again,
# whatever is made or taken away there meanwhile.
SWAP = """
import os, shutil, sys
at, to, aside = sys.argv[1:]
def tried(do, *given):
    try:
        do(*given)
    except OSError:
        pass
print(flush=True)
while True:
    tried(os.rename, at, aside)
    tried(os.symlink, to, at)
    if os.path.islink(at):
        for _ in range(200):
            os.path.lexists(at)
        tried(os.unlink, at)
    tried(os.rename, aside, at)
    tried(shutil.rmtree, aside)
"""


# While it is open, another process does so with ``at`` and ``to``, as a run that goes on could.
@contextmanager
def _swapped(at: Path, to: Path, tmp: Path):
    going = subprocess.Popen([sys.executable, "-I", "-c", SWAP, str(at), str(to), str(tmp / "aside")],
                             stdout=subprocess.PIPE)
    try:
        going.stdout.readline()
        yield
        assert going.poll() is None
    finally:
        going.kill()
        going.wait()
        going.stdout.close()
        # (What was there is there again.)
        if at.is_symlink():
            at.unlink()
        if os.path.lexists(tmp / "aside") and not at.exists():
            (tmp / "aside").rename(at)


# A folder of the person's with, in it, what Haskap would take away or change in the kept one.
def _persons(tmp: Path, *names: str) -> Path:
    folder = tmp / "theirs"
    for name in names:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text("the person's\n", encoding="utf-8")
        os.utime(folder / name, (1, 1))
    return folder


def _all_in(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


# Each of these: (what Haskap does in the home at a run's start or end, the folder a run that goes on swaps,
#   the names in the person's folder that it would have reached).
def _codex(kept):
    from adapters.codex_adapter import own_runs

    at = _at("codex", kept)
    home = own_runs.kept_home(at)
    (home / "generated_images").mkdir()
    return lambda: own_runs.kept_home(at), home / "generated_images", ("old.png", "in/old.png")


def _opencode(kept):
    from adapters.opencode_adapter import own_runs

    at = _at("opencode", kept)
    return lambda: own_runs.kept_home(at), own_runs.kept_home(at)[0] / "opencode", ("letter.txt", "photos/a.png")


def _qwen(kept):
    from adapters.qwen_code_adapter import person

    return (lambda: person.home("qwen-code"), person.home("qwen-code") / person.DIR,
            ("projects/thesis.txt", *(f"{n}/a.txt" for n in person.PASSING)))


# (Its sessions, copied into the project's kept folder.)
def _qwen_sessions(kept):
    from adapters.qwen_code_adapter import own_runs

    left, record = kept.tmp / "left" / "projects" / "a-worktree" / "chats", kept.tmp / "record"
    left.mkdir(parents=True)
    (left / f"{SID}.jsonl").write_text("{}\n", encoding="utf-8")
    own_runs.started(record, SID)
    at = _at("qwen-code", kept)
    here = own_runs.project(at)
    return lambda: own_runs.ended(at, record, left.parents[2]), here, ("chats/letter.txt",)


def _goose(kept):
    from adapters.goose_adapter import kept as goose

    return (lambda: goose.forget_keys(kept.home), goose._folder(kept.home, kept.home / goose.CONFIG / "goose"),
            (goose.SECRETS,))


# (The folders its Telegram gateway gives each person.)
def _goose_gateway(kept):
    from adapters.goose_adapter import kept as goose

    config = kept.home / goose.CONFIG
    chats = goose._folder(config, config / "goose" / "gateway")
    return (lambda: goose.gateway(config, ["12345"], kept.work), chats, ("telegram", "letter.txt"))


# (Its Cloud's sign-in file, which holds the run's grant.)
def _codex_security(kept):
    from adapters.codex_security_adapter import runner

    ctx = SimpleNamespace(entry=registry.get("codex-security"), project="one-1", proxy_token="a-grant")
    kept.monkeypatch.setattr(runner, "_hold_cloud", lambda _ctx: None)
    kept.monkeypatch.setattr("harness.subscription.openai_signin.account_id", lambda: "an-account")
    ctx.proxy_port, ctx.outputs_dir = 1, kept.tmp
    return lambda: runner.cloud_signin(ctx), runner._state(ctx), (f"{runner.CRED_HOME}/auth.json",)


# What another run does at the very moment Haskap makes the home ready reaches nothing of the person's.
@pytest.mark.parametrize("start", [_codex, _opencode, _qwen, _qwen_sessions, _goose, _goose_gateway, _codex_security])
def test_a_folder_swapped_for_a_link_meanwhile(start, kept):
    ready, swapped, names = start(kept)
    theirs = _persons(kept.tmp, *names)

    def there() -> tuple:
        return _all_in(theirs), sorted(p.relative_to(theirs).as_posix() for p in theirs.rglob("*")), \
            theirs.stat().st_mode

    was, until, tries = there(), time.monotonic() + 4, 0
    with _swapped(swapped, theirs, kept.tmp):
        while time.monotonic() < until and there() == was:
            tries += 1
            # (A folder that is not there for a moment is no harm: the start says so.)
            with suppress(OSError, ValueError):
                ready()
    assert there() == was and tries > 20


# The recipe of a goose job is read and written in goose's own folder alone: a run writes the list that names it,
# and could name one through a link of its own, or a file of the person's. The run is told, and its job stays.
@pytest.mark.parametrize("named", ["swapped", "outside", "up", "a link", "goose's own"])
def test_the_recipe_of_a_goose_job_is_in_its_own_folder(named, kept):
    from adapters.goose_adapter import kept as goose
    from adapters.goose_adapter import taken

    data, theirs, scratch = goose.data(kept.home, kept.home / "data"), kept.tmp / "theirs", kept.tmp / "scratch"
    recipe, unmodelled = "title: A\nsettings:\n  goose_model: other\n", "title: A\nsettings:\n  goose_model: null\n"
    for d in (data / "scheduled_recipes", theirs / "scheduled_recipes", scratch):
        d.mkdir(parents=True)
    own, private = (d / "scheduled_recipes" / "daily.yaml" for d in (data, theirs))
    private.write_text(recipe, encoding="utf-8")
    (scratch / "l").symlink_to(data)
    source = {"swapped": scratch / "l" / "scheduled_recipes" / "daily.yaml", "outside": private, "goose's own": own,
              "up": data / ".." / ".." / ".." / ".." / "theirs" / "scheduled_recipes" / "daily.yaml",
              "a link": data / "scheduled_recipes" / "linked.yaml"}[named]
    if named == "a link":
        source.symlink_to(private)
    goose._write(kept.home / goose.NOTES, '{"daily": {"from": "one"}}')
    list_, until, tries = data / goose.SCHEDULE, time.monotonic() + 3, 0
    with _swapped(scratch / "l", theirs, kept.tmp):
        while (time.monotonic() < until or tries <= 20) and private.read_text(encoding="utf-8") == recipe:
            tries, said = tries + 1, []
            own.write_text(recipe, encoding="utf-8")
            list_.write_text(json.dumps([{"id": "daily", "source": str(source)}]), encoding="utf-8")

            def take(said=said) -> str:
                return goose.take(_at("goose", kept), kept.home, "data/goose", "job: daily", kept.work, said,
                                  lambda jobs, files: taken.given(scratch / "run", data, jobs, files, config=scratch,
                                                                  state=scratch, agents=scratch, schedule=goose.SCHEDULE))

            view = scratch / "run" / taken.VIEW / "data"
            if named == "a link":
                with pytest.raises(ValueError, match="waits for you"):
                    take()
            else:
                assert take() == "daily" == json.loads((view / goose.SCHEDULE).read_text())[0]["id"]
                assert ["job daily" in x for x in said] == [True] * (named != "goose's own")
            if named == "goose's own":
                assert (view / "scheduled_recipes" / "daily.yaml").read_text() == unmodelled
            assert own.read_text(encoding="utf-8") == recipe
            assert json.loads(list_.read_text(encoding="utf-8"))[0]["source"] == str(source)
    assert private.read_text(encoding="utf-8") == recipe and tries > 20


# A database of sessions swapped for a link meanwhile, or kept in a folder that is, is not read through it.
@pytest.mark.parametrize("folder", [True, False])
def test_a_database_swapped_for_a_link_meanwhile(folder, kept):
    from adapters.opencode_adapter import own_runs

    def made(path: Path, where: str) -> Path:
        path.parent.mkdir(parents=True)
        with closing(sqlite3.connect(path)) as c, c:
            c.execute("CREATE TABLE session_v2 (id TEXT PRIMARY KEY, directory TEXT)")
            c.execute("INSERT INTO session_v2 VALUES ('ses_1', ?)", (where,))
        return path

    data = kept.home / "data"
    mine, theirs = (made(d / "opencode" / "opencode.db", w) for d, w in ((data, "mine"), (kept.tmp / "theirs", "private")))
    seen, until = set(), time.monotonic() + 4
    with _swapped(*((p.parent if folder else p) for p in (mine, theirs)), kept.tmp):
        while time.monotonic() < until and "private" not in seen:
            with suppress(ValueError):
                seen.add(own_runs.place_of(data, "ses_1"))
    assert "private" not in seen and own_runs.place_of(data, "ses_1") == "mine"


# Nor written through it, nor is what another process puts there copied from it.
def test_a_database_written_and_copied_meanwhile(kept):
    def made(path: Path, word: str) -> Path:
        with closing(sqlite3.connect(path)) as c, c:
            c.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, words TEXT)")
            c.execute("INSERT INTO sessions VALUES (?, ?)", (word, word))
        return path

    theirs = made(kept.person / "theirs.db", "private")
    (kept.home / "data").mkdir()
    mine, extra = made(kept.home / "data" / "s.db", "mine"), made(kept.tmp / "extra.db", "extra")
    was, seen, until, out = theirs.read_bytes(), set(), time.monotonic() + 4, kept.tmp / "out.db"
    with _swapped(mine, theirs, kept.tmp):
        while time.monotonic() < until:
            with suppress(OSError):
                seen |= {w for (w,) in own_sessions.rows(mine, "sessions", "SELECT words FROM sessions")}
            with suppress(OSError):
                run_database_change.add(extra, mine, wait=0.5)
            out.unlink(missing_ok=True)
            with suppress(OSError):
                own_sessions.only_of(mine, out, {"sessions": "id"}, ["mine", "private"])
                if out.exists():
                    seen |= {w for (w,) in own_sessions.rows(out, "sessions", "SELECT words FROM sessions")}
    seen |= {w for (w,) in own_sessions.rows(mine, "sessions", "SELECT words FROM sessions")}
    assert "mine" in seen and "private" not in seen
    assert theirs.read_bytes() == was


# A session of Claude Code's of another project is not copied through a link put on the way to it once Haskap
# has looked.
def test_claude_sessions_further_in(kept):
    from adapters.claude_code_adapter import own_runs

    theirs, config, at = _persons(kept.tmp, f"{SID}/private.jsonl"), kept.home / "config", _at("claude-code", kept)
    other, here = config / "projects" / "other", own_runs.project_folder(config, at)
    (other / SID).mkdir(parents=True)
    (other / f"{SID}.jsonl").write_text("said\n", encoding="utf-8")
    copied = own_sessions.copied

    def then_swapped(*given):
        copied(*given)
        other.rename(kept.tmp / "aside")
        other.symlink_to(theirs)

    kept.monkeypatch.setattr(own_sessions, "copied", then_swapped)
    with suppress(ValueError):
        own_runs.resumed(_given(("--resume", SID)), config, at, False)
    assert other.is_symlink() and not list(here.rglob("private.jsonl"))


# Nor while another run puts one there again and again.
def test_claude_sessions_swapped_meanwhile(kept):
    from adapters.claude_code_adapter import own_runs

    theirs, config = _persons(kept.tmp, f"{SID}/private.jsonl", f"{SID}.jsonl"), kept.home / "config"
    at = _at("claude-code", kept)
    other, here = config / "projects" / "other", own_runs.project_folder(config, at)
    (other / SID).mkdir(parents=True)
    (other / SID / "agent.jsonl").write_text("agent\n", encoding="utf-8")
    (other / f"{SID}.jsonl").write_text("said\n", encoding="utf-8")
    until, tries = time.monotonic() + 4, 0
    with _swapped(other, theirs, kept.tmp):
        while time.monotonic() < until:
            tries += 1
            with suppress(ValueError):
                own_runs.resumed(_given(("--resume", SID)), config, at, False)
            assert "the person's\n" not in {p.read_text(encoding="utf-8") for p in here.rglob("*") if p.is_file()}
            shutil.rmtree(here, ignore_errors=True)
    assert tries > 20


# The person's settings and extensions of Qwen Code, copied for a run, are none of what a link put there leads to.
def test_what_qwen_code_is_given_meanwhile(kept):
    from adapters.qwen_code_adapter import person

    qwen = person.home("qwen-code") / person.DIR
    theirs = kept.tmp / "theirs"
    for top, word in ((qwen, "mine"), (theirs, "private")):
        (top / "extensions" / word).mkdir(parents=True)
        (top / "extensions" / word / "qwen-extension.json").write_text(json.dumps({"name": word}), encoding="utf-8")
        (top / "settings.json").write_text(json.dumps({"ui": word}), encoding="utf-8")
    seen: set = set()

    def given(n: int) -> None:
        run = kept.tmp / f"run-{n}" / ".qwen"
        run.mkdir(parents=True)
        with suppress(OSError, ValueError):
            person.given("qwen-code", run, Path("/a/server"), "/a/risk", "a-grant", (), [], [])
        seen.update((p.name for p in run.glob("extensions/*")), (person._json(run / "settings.json").get("ui"),))

    given(0)
    assert seen == {"mine"}
    until, n = time.monotonic() + 4, 0
    with _swapped(qwen, theirs, kept.tmp):
        while time.monotonic() < until and "private" not in seen:
            given(n := n + 1)
    assert "private" not in seen and n > 20


# A pipe a run left where goose's or Qwen Code's own files of the person are is not waited for.
def test_a_pipe_in_a_home_never_holds_up_a_run(kept):
    from adapters.goose_adapter import kept as goose
    from adapters.qwen_code_adapter import person

    qwen = person.folder("qwen-code") / person.DIR
    config = kept.home / goose.CONFIG
    (config / "goose").mkdir(parents=True)
    for pipe in (qwen / "settings.json", qwen / "QWEN.md", config / "goose" / "config.yaml", kept.home / goose.SCHEDULE):
        os.mkfifo(pipe)
    signal.alarm(20)
    try:
        person.home("qwen-code")
        assert person._text(qwen / "QWEN.md") == "" and person._json(qwen / "settings.json") == {}
        assert goose._yaml(config / "goose" / "config.yaml") == {} and goose._jobs(kept.home) == []
    finally:
        signal.alarm(0)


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


# Returns: The Markdown files of ``home`` as Python finds them.
def _by_python(home) -> list[str]:
    return sorted(p.relative_to(home).as_posix() for p in home.rglob("*.md") if p.is_file() and not p.is_symlink())


def test_the_markdown_files_of_a_home_are_the_ones_there_and_none_a_link_leads_to(tmp_path):
    home, other = tmp_path / "home", tmp_path / "other"
    other.mkdir()
    (other / "not-its-own.md").write_text("x")
    for name in ("b.md", ".md", "a/é.md", "a/Z.MD", ".hid/den/x.md", "a b/.y.md", "\U0001f511/\uffee.md", "a/md", "a/n.md.txt",
                 "line\nend.md", "no\udce9text/f\udcff.md", "/".join(["deep"] * 60) + "/end.md"):
        at = home / name
        at.parent.mkdir(parents=True, exist_ok=True)
        at.write_text("x")
    (home / "folder.md").mkdir()
    (home / "folder.md" / "in.md").write_text("x")
    (home / "link.md").symlink_to(other / "not-its-own.md")
    (home / "link").symlink_to(other)
    (home / "round").symlink_to(home)
    os.mkfifo(home / "pipe.md")
    (home / "shut").mkdir()
    (home / "shut" / "in.md").write_text("x")
    (home / "shut").chmod(0)
    try:
        found = native.part("sizes").ending_in(home, ".md")
        assert found == _by_python(home)
        assert len(found) == 10 and not any("not-its-own" in name for name in found)
        # (How large and how new it is, and what it takes on the disk, is of the same things, links left out.)
        there = [p.lstat() for p in home.rglob("*") if not p.is_symlink()]
        plain = [st for st in there if not stat.S_ISDIR(st.st_mode)]
        size, newest = native.part("sizes").files(home)
        assert size == sum(st.st_size for st in plain) and newest == pytest.approx(max(st.st_mtime for st in plain))
        assert native.part("sizes").held(home) == sum(st.st_blocks * 512 for st in there)
    finally:
        (home / "shut").chmod(0o700)
    # (A home the person moved is a link itself.)
    moved = tmp_path / "moved"
    moved.symlink_to(home)
    assert native.part("sizes").ending_in(moved, ".md") == _by_python(moved)
    assert native.part("sizes").ending_in(tmp_path / "none", ".md") == []
    assert native.part("sizes").ending_in(other / "not-its-own.md", ".md") == []
