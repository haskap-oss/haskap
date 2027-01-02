# adapters/goose_adapter/kept.py
# Purpose: What goose keeps between runs in the home Haskap holds for it besides its sessions:
#   * its configuration (CONFIG: config.yaml, its hints) and the person's own folder of plugins,
#     skills and agents (AGENTS, its ~/.agents), as the person sets them with goose's own commands
#     (`goose configure`, `goose plugin install`) in its command line (the ``commands`` entry
#     point), the only run that writes them. Every other run of its own on Linux reads them: its
#     configuration as a copy, that folder read-only. A key typed into `goose configure` is not
#     kept (forget_keys): keys are connected in Haskap. A remote MCP server of its configuration
#     is reached in those runs once a task of the person's named it on an "mcp:" line (SERVERS:
#     what the run itself wrote there does not open a way out);
#   * each project's own data (own): its sessions and its schedules in a folder a run on another
#     project is not given; its apps and its list of projects, the person's, are every project's
#     (PERSONS);
#   * its schedules (its data folder's schedule.json and scheduled_recipes/, whichever run or
#     command of its made them). goose fires them only while it runs, so Haskap does
#     (harness.entries.schedules): each job is a run of the ``cron`` entry point of its own, on
#     the project it was made in, whose run and folder Haskap notes (NOTES). A run can write in
#     that list as it likes: a job one changed (its time, its recipe, or one that was off turned
#     on), or took out and put back, waits until the person turned it on (``waits``), having been
#     shown what it does (recipes.py), and so does one of an earlier version whose project nobody
#     noted. A scheduled run has copies of its own of the list and of what its jobs name (taken.py). Of
#     those, one that no job starts or loads, its model alone being told of it by its name (a journal the
#     job keeps), is its own to write: once Haskap itself brought back what such a run wrote, that is no
#     change (gave_back). One that Haskap cannot be sure of waits, and the page names it.
# Used by: adapters/goose_adapter/runner.py; tests/entries/test_goose_own_runs.py, test_goose_job_files.py.

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from adapters._shared import own_sessions, passed_on
from adapters.goose_adapter import recipes, taken
from harness.entries.contract import KeptDatabase
from harness.runtime import anchored, file_lock, run_database_change

CONFIG, AGENTS = "config", "agents"
# goose's own files: its schedules, and its keys where it has no keyring.
SCHEDULE, SECRETS = "schedule.json", "secrets.yaml"
# Where the second leads in the configuration its runs share: each run's own /tmp, which only its jail sees and which goes
# with it. So a key typed in one is in no other's sight, nor kept. (goose writes its keys to where a link leads.) On Linux
# alone: Windows lets no ordinary user make a link, and a jail on a Mac has no /tmp of its own. There the file itself goes
# as each run begins and ends.
OWN_SECRETS = "/tmp/haskap-goose-secrets.yaml"
# Haskap's notes on its schedules: {job: {"from" (the Haskap run it was made in), "workspace"
# (that run's working copy), "was" (the one its folder was in before), "since" (when Haskap first saw it), "tried"
# (its last start), "does" (a digest of what it does), "parts" (what that is of: recipes.Look), "off" (whether it was
# off), "quiet" (whether it was off before it waited, or the person turned it off since: then nothing is said when its time
# comes), "changed" ({"runs", "at", "files", "own"}: the runs that were going on when it was changed, which of its parts
# were, and which of those its own scheduled run wrote, until the person turned it on), "agreed" (the person turned it on
# themself), "gone" (since when goose's list lacks it: one that comes back under its name is a changed one)}}.
NOTES = "haskap-schedules.json"
# The runs going on on a project ([{"run", "workspace"}], the one that began last at the end), in the project's
# folder: whatever Haskap finds there while a run is still going is of a run on that project.
LATEST, GOING = "haskap-latest-run.json", 50
# What each scheduled run was given of the project's data, in a folder of the project's that no run is given (take).
GIVEN = "haskap-given"
# How many changed files are named of a job.
NAMED = 20
# The addresses of the remote MCP servers the person's tasks named (Haskap's own file: no run may
# write it).
SERVERS = "haskap-servers.json"
# The line of a scheduled run's task that names its job: as it is, or in quotes as JSON writes it (_line).
_LINE = re.compile(r"^\s*job:\s*(.+?)\s*$", re.IGNORECASE)


# Of its data, what is the person's in every project; and the ids of the scheduled jobs of when every
# project's were together that a project's own folder has now (Haskap's own file there).
PERSONS, TAKEN = ("apps", "projects"), "haskap-jobs-taken.json"
SESSIONS = "sessions/sessions.db"
# In its sessions database, the column of each table that says whose session a row is, and the tables
# whose rows are only counted.
_OF, _COUNTED = {"sessions": "id", "*": "session_id"}, ("messages", "usage_ledger")
# (The chats an earlier version of it had sessions in, each with a name: those of the sessions copied.)
_THEN = ("DELETE FROM threads WHERE id NOT IN (SELECT thread_id FROM sessions WHERE thread_id IS NOT NULL)",)


# Every column with a session's id.
_IDS = {"sessions": ("id", "parent_session_id"), "*": ("session_id",)}


# ---- What is each project's

# Returns: The folder of its home that holds the project's own data (in ``root``, the name of the folder
#   goose is given as its own there, whose folder ``inside`` is its data folder), made; the person's own
#   part of it as every project has it.
def own(at: own_sessions.Place, root: str, inside: str) -> Path:
    rel = f"{root}/{inside}"
    folder = own_sessions.own(at, lambda at, making: _bring(at, making, rel))
    for part in PERSONS:
        own_sessions.newer(_folder(at.home, at.home / rel), _folder(folder, folder / rel), part)
    return folder


# Gives every project what a run changed of the person's part of its data ``rel`` in the project's folder
#   ``mine``.
def ended(at: own_sessions.Place, mine: Path, rel: str) -> None:
    if not mine.is_dir():
        return
    shared = _folder(at.home, at.home / rel)
    with passed_on.around(at, passed_on.Things("apps of goose", shared, PERSONS[0], lambda f, _all: Path(f).stem or f),
                          passed_on.Files("What goose notes of your projects", shared, PERSONS[1])):
        for part in PERSONS:
            own_sessions.shared_again(_folder(mine, mine / rel), shared, part)


# Copies to ``folder`` what was the project's of the data ``rel`` when every project's was together: its
# sessions (those that worked in a working copy of it, and their sub-agents') and scheduled jobs.
def _bring(at: own_sessions.Place, folder: Path, rel: str) -> None:
    old = at.home / rel
    found = own_sessions.rows(old / SESSIONS, "sessions", "SELECT id, working_dir FROM sessions")
    _sessions(old, folder / rel, [str(i) for i, where in found if own_sessions.worked_in(at, str(where))])
    notes = _json(at.home / NOTES, dict)
    _jobs_of(at, folder, rel, [j for j, n in notes.items() if isinstance(n, dict)
                               and own_sessions.worked_in(at, str(n.get("workspace") or ""))])


# Copies the sessions ``ids`` of data folder ``old``, with their sub-agents', to ``new``, which has none.
def _sessions(old: Path, new: Path, ids: list[str]) -> None:
    parents = dict(own_sessions.rows(old / SESSIONS, "sessions", "SELECT id, parent_session_id FROM sessions"))
    for _ in parents:
        more = [i for i, p in parents.items() if p in ids and i not in ids]
        if not more:
            break
        ids = [*ids, *more]
    if ids:
        (new / SESSIONS).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        own_sessions.only_of(old / SESSIONS, new / SESSIONS, _OF, ids, _THEN)


# Copies the scheduled jobs ``ids`` of when every project's were together to the project's folder
#   ``folder``, where they are listed and started from then on.
def _jobs_of(at: own_sessions.Place, folder: Path, rel: str, ids: list[str]) -> None:
    old, here = at.home / rel, own_sessions.own_folder(at) / rel
    new, notes, took = _json(folder / rel / SCHEDULE, list), _json(folder / NOTES, dict), []
    for j in _jobs(old):
        jid, source = str(j["id"]), Path(str(j.get("source") or ""))
        if jid not in ids:
            continue
        if source.is_relative_to(old):
            own_sessions.brought(old, source.relative_to(old).as_posix(), folder / rel)
            j["source"] = str(here / source.relative_to(old))
        new.append(j)
        took.append(jid)
        notes[jid] = _json(at.home / NOTES, dict).get(jid) or {}
    if took:
        _write(_folder(folder, folder / rel) / SCHEDULE, json.dumps(new, indent=2))
        _write(folder / NOTES, json.dumps(notes, indent=1))
        _write(folder / TAKEN, json.dumps(sorted({*_json(folder / TAKEN, list), *took})))


# Returns: What its sessions database ``db`` holds, for what a run on a machine brings back.
def database(db: Path) -> KeptDatabase:
    return KeptDatabase(db, _OF, (*_COUNTED, "thread_messages"), _IDS)


# Brings the project's folder ``mine`` the session named or with the id ``which`` that is kept elsewhere
#   (own_sessions.elsewhere; the one changed last), under a new id when another there has its.
def fetch(at: own_sessions.Place, mine: Path, rel: str, which: str) -> None:
    # (Its times are whole seconds: of two alike the home of when every project's were together is the earlier.)
    found = [(str(when), place != at.home, str(sid), place / rel) for place in own_sessions.elsewhere(at, mine)
             for sid, when in own_sessions.rows(place / rel / SESSIONS, "sessions", (
                 "SELECT id, updated_at FROM sessions WHERE id = ? OR name = ? "
                 "ORDER BY updated_at DESC, id DESC LIMIT 1"), (which, which))]
    if not found:
        return
    _changed, _later, sid, source = max(found)
    making = anchored.folder(at.home, own_sessions.APART, mode=0o700) / f"{own_sessions.MAKING}{at.name}-{uuid.uuid4().hex}"
    making.mkdir(mode=0o700)
    try:
        _sessions(source, making, [sid])
        extra, to = making / SESSIONS, _folder(mine, mine / rel / "sessions") / "sessions.db"
        if not to.is_file():
            anchored.put_file(making, SESSIONS, mine, to.relative_to(mine).as_posix())
            return
        had = {str(i) for (i,) in own_sessions.rows(to, "sessions", "SELECT id FROM sessions")}
        run_database_change.renamed(extra, had, _IDS)
        run_database_change.add(extra, to, tuple(_COUNTED))
    finally:
        own_sessions.remove(making)


# ---- Its configuration and the person's own folder

# Returns: ``path``, made a folder; a link a run left at it or at a folder between it and ``home``
#   taken away first, so nothing outside is read or written through one.
def _folder(home: Path, path: Path) -> Path:
    return own_sessions.folder(Path(home), Path(path).relative_to(home).as_posix())


# Makes the kept folders ready under ``home`` and links them into ``scratch``, goose's home
#   folder in a run: as they are where it writes them (``writes``), else its configuration as a
#   copy.
# Returns: (its configuration folder's parent (XDG_CONFIG_HOME), the kept folders the run reads,
#   those it writes).
def linked(home: Path, scratch: Path, writes: bool
           ) -> tuple[Path, tuple[Path, ...], tuple[Path, ...]]:
    config, agents = Path(home) / CONFIG, _folder(home, Path(home) / AGENTS)
    _folder(home, config / "goose")
    forget_keys(home)
    link = Path(scratch) / ".agents"
    if link.is_symlink():
        link.unlink()
    if not link.exists():
        link.symlink_to(agents, target_is_directory=True)
    if writes:
        return config, (), (config, agents)
    copy = Path(scratch) / "config"
    file_lock.rmtree(copy, ignore_errors=True)
    anchored.put_tree(home, scratch, copy.name, CONFIG)
    return copy, (agents,), ()


# Takes the keys goose wrote in its kept configuration away, and on Linux has those of each run from now on kept by itself.
def forget_keys(home: Path) -> None:
    _folder(home, Path(home) / CONFIG / "goose")
    with anchored.parent_of(home, f"{CONFIG}/goose/{SECRETS}", create=True) as (at, name):
        # (One that is right stays: another goose may be at work with it. Windows reads no link this way.)
        with contextlib.suppress(OSError):
            if sys.platform == "linux" and os.readlink(name, dir_fd=at) == OWN_SECRETS:
                return
        with contextlib.suppress(FileNotFoundError):
            anchored.remove_at(at, name)
        if sys.platform == "linux":
            with contextlib.suppress(FileExistsError):
                anchored.symlink_at(at, name, OWN_SECRETS)


# Remembers ``urls``, the remote MCP servers a task of the person's named.
# Returns: Every one their tasks named.
def named_servers(home: Path, urls=()) -> set[str]:
    path = Path(home) / SERVERS
    had = {str(u) for u in _json(path, list)}
    if not set(urls) <= had:
        _write(path, json.dumps(sorted(had | set(urls)), indent=1))
    return had | set(urls)


# Makes the configuration copy in ``config`` ready for a run that is given Haskap's tools on its
#   command line: Haskap's own entries left out, and each remote server that is not in ``named``
#   turned off. ``given``: the remote servers the run is given on its command line too.
# Returns: (the addresses of those left on, what is turned off, each said).
def ready(config: Path, named: set[str], given=()) -> tuple[list[str], list[str]]:
    path = Path(config) / "goose" / "config.yaml"
    doc = _yaml(path)
    old = doc.get("extensions")
    if not isinstance(old, dict):
        return [], []
    urls, said, out = [], [], {}
    for name, x in old.items():
        if str(name).startswith("haskap") or not isinstance(x, dict):
            continue
        uri = str(x.get("uri") or "") if x.get("type") in ("streamable_http", "sse") else ""
        if uri and x.get("enabled") and (uri not in named or uri in given):
            x = {**x, "enabled": False}
            if uri not in given:
                said.append(f"its MCP server {name} ({uri}): name it once on an mcp: line")
        elif uri and x.get("enabled"):
            urls.append(uri)
        out[name] = x
    if out != old:
        doc["extensions"] = out
        _write(path, _dumped(doc))
    return urls, said


# Writes in goose's configuration under ``config`` that its Telegram gateway answers ``who`` alone
#   (their Telegram user ids), each in ``workspace``, the run's working copy: the folder of its own
#   goose gives each person there is a link to it.
def gateway(config: Path, who: list[str], workspace: Path) -> None:
    path = Path(config) / "goose" / "config.yaml"
    chats = _folder(Path(config), Path(config) / "goose" / "gateway" / "telegram")
    for person in who:
        at = chats / person
        if not person.isdigit() or at.is_dir() and not at.is_symlink():
            continue
        with anchored.own_way(config, at.relative_to(config).as_posix()) as (held, name):
            anchored.remove_at(held, name)
            anchored.link_at(held, name, workspace)
    doc = _yaml(path)
    had = doc.get("gateway_configs")
    doc["gateway_configs"] = [x for x in (had if isinstance(had, list) else [])
                              if not (isinstance(x, dict) and x.get("gateway_type") == "telegram")] \
        + [{"gateway_type": "telegram", "max_sessions": 0, "allowed_user_ids": who}]
    _write(path, _dumped(doc))


# Returns: The settings in ``path``, {} for none that can be read.
def _yaml(path: Path) -> dict:
    import yaml

    try:
        doc = yaml.safe_load(_text(path))
    except (OSError, ValueError, RecursionError, yaml.YAMLError):
        doc = None
    return doc if isinstance(doc, dict) else {}


# Returns: ``doc`` as goose's settings file holds it.
def _dumped(doc: dict) -> str:
    import yaml

    return yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)


# Returns: What the file ``path`` holds.  Errors: OSError for a link, a pipe, or none.
def _text(path: Path) -> str:
    got = anchored.read_bytes(path.parent, path.name)
    if got is None:
        raise FileNotFoundError(path)
    return got.decode("utf-8")


# Writes in goose's configuration under ``config`` what each of its sessions there starts with:
#   its platform extensions ``builtins`` the first time (what the person turns off stays off),
#   and Haskap's tools ``servers`` ({name: its entry}), each value of theirs by its variable's
#   name.
def extensions(config: Path, builtins, servers: dict) -> None:
    path = Path(config) / "goose" / "config.yaml"
    doc = _yaml(path)
    old = doc.get("extensions")
    old = {k: v for k, v in (old if isinstance(old, dict) else {}).items()
           if not str(k).startswith("haskap")}
    for name in builtins:
        old.setdefault(name, {"enabled": True, "type": "platform", "name": name,
                              "description": "", "bundled": True})
    for name, s in servers.items():
        old[name] = {"enabled": True, "type": "stdio", "name": name, "description": "",
                     "cmd": s["command"], "args": list(s["args"]), "envs": {},
                     "env_keys": sorted(s["env"]), "timeout": 3600}
    doc["extensions"] = old
    _write(path, _dumped(doc))


# Writes ``text`` in ``path`` whole.
def _write(path: Path, text: str) -> None:
    # (A run could write in its folder: a link left there is replaced, never followed.)
    anchored.put_bytes(path.parent, path.name, text.encode("utf-8"), mode=0o600)


# ---- Its schedules

def _json(path: Path, kind: type):
    try:
        got = json.loads(_text(path))
    except (OSError, ValueError, RecursionError):
        return kind()
    return got if isinstance(got, kind) else kind()


# Returns: The jobs goose keeps in ``data``, its data folder, as it wrote them. A run writes them: one whose name has
#   a line break, or another character nobody sees, is none, as its name becomes a line of a run's task.
def _jobs(data: Path) -> list[dict]:
    return _named(_json(Path(data) / SCHEDULE, list))


# Returns: Of ``found``, a list goose wrote, its jobs.
def _named(found: list) -> list[dict]:
    return [j for j in found
            if isinstance(j, dict) and j.get("id") and str(j["id"]).isprintable()]


# Holds the notes of ``home`` to itself, across processes.
@contextlib.contextmanager
def _alone(home: Path):
    held = anchored.lock_file(home, NOTES + ".lock")
    try:
        file_lock.flock(held, file_lock.LOCK_EX)
        yield
    finally:
        os.close(held)


# Notes the jobs of ``data`` Haskap has not seen: made in run ``run``, on the working copy
#   ``workspace`` ("" for neither known: then of the run that began last there); those changed since they were seen last
#   are marked so.
# Returns: The notes on those goose has.
def noted(home: Path, data: Path, run: str = "", workspace: str = "") -> dict:
    if not (Path(home) / NOTES).exists() and not (Path(data) / SCHEDULE).exists():
        return {}
    with _alone(home):
        found, notes, _looks = _noted(home, data, run, workspace)
        return {str(j["id"]): notes[str(j["id"])] for j in _named(found)}


# (Called while the notes are held.) ``own``: the files a scheduled run wrote that count as changed all the same.
# Returns: (goose's list as it is now, the notes, also on jobs that are gone, and of each job in the list what recipes.look
#   tells).
def _noted(home: Path, data: Path, run: str = "", workspace: str = "", own=()) -> tuple[list, dict, dict]:
    path, looks = Path(home) / NOTES, {}
    notes = {i: n for i, n in _json(path, dict).items() if isinstance(n, dict)}
    try:
        got = anchored.read_bytes(Path(data), SCHEDULE)
        found = json.loads(got) if got is not None else []
    except (OSError, ValueError, RecursionError):
        found = None
    if not isinstance(found, list):
        # (goose is just writing it, or a run spoiled it: that says nothing of its jobs.)
        return [], notes, {}
    going = [{"run": run, "workspace": workspace}] if run or workspace else []
    going = [r for r in _going(home) if r not in going] + going
    new = {i: {**n, "gone": n.get("gone") or time.time()} for i, n in notes.items()}
    for i in dict.fromkeys(str(j["id"]) for j in _named(found)):
        them = [j for j in _named(found) if str(j["id"]) == i]
        n = notes[i] if i in notes else {**_maker(them, going), "since": time.time()}
        looks[i] = recipes.look(them, Path(data), (n.get("workspace"), n.get("was")))
        does, parts, off = looks[i].digest, looks[i].parts, all(j.get("paused") for j in them)
        # (The one run that goes on may go on working on what it made, until the person had a say in it.)
        its_own = len(going) == 1 and any(going[0].values()) and not n.get("agreed") and (
            going[0] == {"run": n.get("from"), "workspace": n.get("workspace")})
        had = n["parts"] if isinstance(n.get("parts"), dict) else parts
        files = [*looks[i].unread, *(p for p in sorted({*had, *parts}) if had.get(p) != parts.get(p))]
        before = n["changed"] if isinstance(n.get("changed"), dict) else {}
        if before and not does and not files:
            pass
        elif not does or (n.get("off") and not off) or (
                ("gone" in n or n.get("does", does) != does) and not its_own):
            n = {**n, "changed": {"runs": [r["run"] for r in going], "at": time.time(),
                                  "files": list(dict.fromkeys((*before.get("files", ()), *files)))[:NAMED],
                                  "own": list(dict.fromkeys((*before.get("own", ()), *(f for f in files if f in own))))[:NAMED]}}
        before = notes.get(i)
        quiet = off if before is None else bool(before.get("quiet", before.get("off"))) if waits(before) else \
            bool(before.get("off", off)) if waits(n) else off
        new[i] = {**{k: v for k, v in n.items() if k != "gone"}, "does": does, "parts": parts, "off": off, "quiet": quiet}
    if new != notes:
        _write(path, json.dumps(new, indent=1))
    return found, new, looks


# Returns: The runs going on on the project of ``home`` as Haskap noted them as they began, and the last one even when
#   it ended: what it left may not have been seen yet.
def _going(home: Path) -> list[dict]:
    found = [{"run": str(r.get("run") or ""), "workspace": str(r.get("workspace") or "")}
             for r in _json(Path(home) / LATEST, list) if isinstance(r, dict)]
    return [r for r in found[:-1] if _runs(r["run"])] + found[-1:]


# Returns: Whether run ``run`` is running. (The adapter of a custom entry, a copy of this one, sees no run from its
#   sandbox: one it cannot tell of may be, so what changed meanwhile waits for the person.)
def _runs(run: str) -> bool:
    from harness.host import cli, runs

    if os.environ.get("HASKAP_SANDBOX") == "1":
        return bool(run)
    return bool(run) and (runs.describe(Path(cli.runs_root()) / run) or {}).get("state") == "running"


# Returns: Which of the runs ``going`` made the jobs ``them``, new in the list, as a job's note says it: the one in whose
#   working copy their recipe was, else the last one.
def _maker(them: list[dict], going: list[dict]) -> dict:
    by = [r for r in going if any(recipes.inside(str(j.get("recipe_base_dir") or ""), (r["workspace"],)) is not None
                                  for j in them)] or going or [{"run": "", "workspace": ""}]
    return {"from": by[-1]["run"], "workspace": by[-1]["workspace"]}


# Returns: Why the job noted as ``n`` waits for the person: "changed" (a run changed it), "project" (nobody noted
#   which it was made in), or "" for one that does not.
def waits(n: dict) -> str:
    if n.get("changed"):
        return "changed"
    return "" if n.get("from") or n.get("workspace") or n.get("agreed") else "project"


# Notes that run ``run`` begins, on the working copy ``workspace``, with ``data``, its project's: what an earlier one
#   that was cut off left is seen first, and a job that waits is off for goose too, which starts what is due itself
#   while it runs.
def begins(home: Path, data: Path, run: str, workspace: str) -> None:
    with _alone(home):
        going = _going(home)
        if (Path(home) / NOTES).exists() or (Path(data) / SCHEDULE).exists():
            found, notes, _looks = _noted(home, data)
            held = [j for j in _named(found) if not j.get("paused") and waits(notes[str(j["id"])])]
            for j in held:
                j["paused"] = True
            if held:
                _write(Path(data) / SCHEDULE, json.dumps(found, indent=2))
        _write(Path(home) / LATEST, json.dumps(
            [*(r for r in going if r["run"] != run or not run), {"run": run, "workspace": workspace}][-GOING:]))


# Returns: The Unix time ``text`` (goose's own: ISO 8601, UTC) names, 0 for none.
def _when(text) -> float:
    try:
        return datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", str(text))).timestamp()
    except (ValueError, OverflowError):
        return 0.0


# Returns: Its jobs as Haskap's schedules show and fire them (harness.entries.schedules): each
#   on its cron line, read in this computer's time zone as goose reads it (one with seconds to
#   the minute). "run": the run each goes on from, whose project it works on, and its task;
#   "does": what it does, as a digest the person's turning it on names (turn); "waits": why one waits
#   for the person (waits), "why": what of it changed ([{"file" ("" for its own values: its times, its parameters, its
#   folder), "own" (whether its own run wrote it)}]), and "shows" what they are shown of it then, "held": whether it would have
#   started but for that; "unknown": the paths it
#   names that Haskap cannot tell (recipes.Look).
def jobs(home: Path, data: Path) -> list[dict]:
    from harness.record import schedule_times

    if not (Path(home) / NOTES).exists() and not (Path(data) / SCHEDULE).exists():
        return []
    with _alone(home):
        found, notes, looks = _noted(home, data)
    out = []
    for j in _named(found):
        jid, line = str(j["id"]), str(j.get("cron") or "").split()
        n = notes[jid]
        after = max(_when(j.get("last_run")), float(n.get("since") or 0),
                    float(n.get("tried") or 0))
        try:
            at = schedule_times.following({"every": "cron", "cron": " ".join(line[-5:])}, after)
        except ValueError:
            at = None
        iso = datetime.fromtimestamp(at, UTC).isoformat() if at else ""
        why = waits(n)
        out.append({"id": jid, "name": jid, "schedule": " ".join(line),
                    "next": iso, "next_run_at": iso, "enabled": not j.get("paused") and not why,
                    "does": n["does"], "unknown": looks[jid].unknown,
                    **({"waits": why, "why": _why(n), "shows": looks[jid].shown(), "held": not n.get("quiet")}
                       if why else {}),
                    "created_at": datetime.fromtimestamp(float(n.get("since") or 0),
                                                         UTC).isoformat(),
                    "last_run_at": j.get("last_run") or "",
                    "run": {"from": str(n.get("from") or ""), "task": f"job: {_line(jid)}"}})
    return out


# Returns: What of the job noted as ``n`` changed since the person saw it, as ``jobs`` says it.
def _why(n: dict) -> list[dict]:
    got = n.get("changed") if isinstance(n.get("changed"), dict) else {}
    return [{"file": recipes.plain(str(f)), "own": f in got.get("own", ())} for f in got.get("files", ())]


# Returns: The name ``jid`` of a job as a line of a run's task says it: one a line would not show as it is, in quotes.
def _line(jid: str) -> str:
    return json.dumps(jid) if jid != jid.strip() or jid.startswith('"') else jid


# Turns job ``jid`` off or on, as goose's own pause and resume do. One that waits for the person goes on
#   once they turned it on. ``seen``: the digest of what they were shown of it ("does" of ``jobs``).
# Returns: Its name.  Errors: ValueError for one it does not have, and, to turn it on, for one that is no longer as
#   they saw it or that cannot be read.
def turn(home: Path, data: Path, jid: str, on: bool, seen: str = "") -> str:
    if jid not in {str(j["id"]) for j in _jobs(data)}:
        raise ValueError("goose has no such scheduled job")
    with _alone(home):
        found, notes, looks = _noted(home, data)
        if jid not in looks:
            raise ValueError("goose has no such scheduled job")
        n = notes[jid]
        if on and not n["does"]:
            raise ValueError("Haskap cannot read all that this job does (a file of it is a link, or too large), so it "
                             "stays off: take it out and set it again")
        if on and (seen or waits(n)) and seen != n["does"]:
            raise ValueError("this job was changed again: read what it says now, then turn it on")
        for j in _named(found):
            if str(j["id"]) == jid:
                j["paused"] = not on
        # (Its next time counts from now: what it missed while off is not made up for.)
        if not on:
            notes[jid] = {**n, "off": True, "quiet": True}
        else:
            # (What the person agrees to is what was read above, its "does" and "parts": nothing is read again.)
            notes[jid] = {**{k: v for k, v in n.items() if k != "changed"}, "since": time.time(),
                          "off": False, "quiet": False, "agreed": True}
        # (Stopped between the two, a job is off, or waits: it never goes on unasked.)
        _write(Path(data) / SCHEDULE, json.dumps(found, indent=2))
        _write(Path(home) / NOTES, json.dumps(notes, indent=1))
    return jid


# Returns: Its jobs in home ``home``, each project's own and those no project has taken yet (``rel``: its
#   data folder there), as ``jobs`` gives them; a project's by "<the project's name>:<its id>".
def all_jobs(home: Path, rel: str) -> list[dict]:
    out, taken = [], set()
    for mine in _projects(home):
        taken |= {str(i) for i in _json(mine / TAKEN, list)}
        out += [{**j, "id": f"{mine.name}:{j['id']}"} for j in jobs(mine, _folder(mine, mine / rel))]
    return [*(j for j in jobs(home, _folder(home, Path(home) / rel)) if j["id"] not in taken), *out]


# Turns the job ``jid`` of all_jobs off or on (``seen``: turn).
# Returns: Its name.  Errors: ValueError for one it does not have.
def turn_one(home: Path, rel: str, jid: str, on: bool, seen: str = "") -> str:
    project, _, name = jid.partition(":")
    mine = next((p for p in _projects(home) if name and p.name == project), None)
    if mine is not None:
        return turn(mine, _folder(mine, mine / rel), name, on, seen)
    return turn(home, _folder(home, Path(home) / rel), jid, on, seen)


def _projects(home: Path) -> list[Path]:
    apart = Path(home) / own_sessions.APART
    return sorted(p for p in apart.iterdir() if p.is_dir() and not p.is_symlink()
                  and not p.name.startswith(own_sessions.MAKING)) if apart.is_dir() else []


# Takes the job a scheduled run's task ``text`` names, in the run's working copy ``workspace``:
#   its recipe's folder, where it finds the files it names, is given as this copy's; what the run is to
#   be told is added to ``said``. ``home``: the project's folder, its data in ``rel`` of it (own).
#   ``view``: what makes the run's own view of that data, as it was read here, of (the list of jobs, the
#   files they name), and tells what it put there (taken.given), which is kept here for gave_back.
# Returns: The job's id.  Errors: ValueError for none, one it does not have, one that is off or waits.
def take(at: own_sessions.Place, home: Path, rel: str, text: str, workspace: Path, said: list[str], view) -> str:
    data = Path(home) / rel
    m = next((m for line in text.splitlines() if (m := _LINE.match(line))), None)
    if m is None:
        raise ValueError("a scheduled run of goose names its job")
    jid = m.group(1)
    if jid.startswith('"'):
        try:
            jid = str(json.loads(jid))
        except (ValueError, RecursionError):
            raise ValueError("a scheduled run of goose names its job") from None
    with _alone(home):
        found, notes, looks = _noted(home, data)
        if jid not in looks and jid not in notes:
            _jobs_of(at, home, rel, [jid])
            found, notes, looks = _noted(home, data)
        if jid not in looks:
            raise ValueError(f"goose has no scheduled job {jid!r}: it was removed")
        if waits(notes[jid]):
            raise ValueError(f"goose's scheduled job {jid!r} waits for you: turn it on on goose's page first")
        if notes[jid]["off"]:
            raise ValueError(f"goose's scheduled job {jid!r} is turned off: turn it on on goose's page first")
        now, places = str(workspace), (notes[jid].get("workspace"), notes[jid].get("was"))
        was = places[0]
        for j in _named(found):
            if str(j["id"]) == jid:
                base = str(j.get("recipe_base_dir") or "")
                inner = recipes.inside(base, places)
                if inner is not None:
                    j["recipe_base_dir"], was = now + inner, base[:len(base) - len(inner)]
                j["currently_running"] = False
                if not looks[jid].files.get(recipes.where(str(j.get("source") or ""), data) or ""):
                    said.append(f"The recipe of its job {jid} is not a file in the project's own folder of goose's, so "
                                "Haskap did not read it: goose runs the job as its list says.")
        # (Another job that is due meanwhile goose starts itself: as it was read here too.)
        try:
            put = view(found, {name: text for look in (*looks.values(), looks[jid]) for name, text in look.files.items()})
            _keep_given(home, jid, put)
        except OSError as exc:
            raise ValueError(f"goose's folder was changed while Haskap read it ({exc}): start the job again") from None
        # (The notes first, with both working copies: its folder is known in either when Haskap is stopped between.)
        _write(Path(home) / NOTES, json.dumps(
            notes | {jid: {**notes[jid], "workspace": now, "was": was, "tried": time.time()}}, indent=1))
        _write(data / SCHEDULE, json.dumps(found, indent=2))
    return jid


# Returns: Where what the run with ``scratch`` was given is noted, in the project's folder ``home``.
def _given_at(home: Path, scratch: Path | str) -> str:
    return f"{GIVEN}/{hashlib.sha256(str(scratch).encode('utf-8', 'surrogateescape')).hexdigest()[:32]}.json"


# Notes what a scheduled run for job ``jid`` was given, ``put`` (taken.given), and forgets what runs were that were cut off
#   and whose own folder is gone.
def _keep_given(home: Path, jid: str, put: dict) -> None:
    for old in anchored.names_in(home, GIVEN):
        if not os.path.isdir(str(_json(Path(home) / GIVEN / old, dict).get("scratch") or "")):
            anchored.remove(home, f"{GIVEN}/{old}")
    anchored.folder(home, GIVEN, mode=0o700)
    anchored.put_bytes(home, _given_at(home, put["scratch"]), json.dumps({**put, "jid": jid}).encode(), mode=0o600)


# Gives back to the project's data ``data`` what a scheduled run wrote in its own view of it in ``scratch`` (take). What of
#   it is its job's own to write (_agreed) is from then on what the person agreed to.
# Returns: What the person is told of it, "" for nothing.
def gave_back(home: Path, data: Path, scratch: Path) -> str:
    with _alone(home):
        put = _json(Path(home) / _given_at(home, scratch), dict)
        if not put:
            return ""
        # (What changed before is seen first, for what it is.)
        _noted(home, data)
        try:
            got = taken.back(scratch, data, SCHEDULE, _json(Path(data) / SCHEDULE, list), put)
            if got.jobs is not None:
                _write(Path(data) / SCHEDULE, json.dumps(got.jobs, indent=2))
        except (OSError, ValueError, RecursionError, KeyError, TypeError) as exc:
            return f" Some of what it changed in goose's own folder was not kept ({exc})."
        _agreed(home, data, str(put.get("jid") or ""), got.wrote)
        _noted(home, data, own={*got.wrote, *got.joined})
        anchored.remove(home, _given_at(home, scratch))
    return "".join(got.said)


# Notes of ``wrote``, the files that a scheduled run of job ``jid`` wrote and Haskap brought back ({where: their text}), as
#   agreed to what that job names and no job starts or loads, or may: in each job that names it, and that waits for nobody.
def _agreed(home: Path, data: Path, jid: str, wrote: dict[str, str | None]) -> None:
    notes = {i: n for i, n in _json(Path(home) / NOTES, dict).items() if isinstance(n, dict)}
    jobs, looks = _jobs(data), {}
    for i in dict.fromkeys(str(j["id"]) for j in jobs):
        n = notes.get(i) or {}
        looks[i] = recipes.look([j for j in jobs if str(j["id"]) == i], Path(data), (n.get("workspace"), n.get("was")))
    started = {x for look in looks.values() for x in look.starts}
    its = {at: "none" if text is None else recipes.part(text) for at, text in wrote.items()
           if jid in looks and at in looks[jid].files and at not in started}
    for i, look in looks.items():
        n = notes.get(i) or {}
        if n.get("changed") or not isinstance(n.get("parts"), dict):
            continue
        # (As it stands there now: bytes another wrote meanwhile are not what the run did.)
        new = {at: what for at, what in its.items() if look.parts.get(at) == what}
        if new.items() - n["parts"].items():
            parts = {**n["parts"], **new}
            notes[i] = {**n, "parts": parts, "does": recipes.digest(parts)}
    _write(Path(home) / NOTES, json.dumps(notes, indent=1))


# Returns: The folder goose keeps its data in in a kept data folder ``root``, no link in the way.
def data(home: Path, root: Path) -> Path:
    return _folder(home, Path(root) / "goose")
