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
#     the project it was made in, whose run and folder Haskap notes (NOTES).
# Used by: adapters/goose_adapter/runner.py; tests/entries/test_goose_own_runs.py.

from __future__ import annotations

import json
import re
import shutil
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from adapters._shared import own_sessions, passed_on
from harness.runtime import anchored, run_database_change

CONFIG, AGENTS = "config", "agents"
# goose's own files: its schedules, and its keys where it has no keyring.
SCHEDULE, SECRETS = "schedule.json", "secrets.yaml"
# Haskap's notes on its schedules: {job: {"from" (the Haskap run it was made in), "workspace"
# (that run's working copy), "since" (when Haskap first saw it), "tried" (its last start)}}.
NOTES = "haskap-schedules.json"
# The addresses of the remote MCP servers the person's tasks named (Haskap's own file: no run may
# write it).
SERVERS = "haskap-servers.json"
# The line of a scheduled run's task that names its job.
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
        run_database_change.renamed(extra, had, {"sessions": ("id", "parent_session_id"),
                                          "*": ("session_id",)})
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
    shutil.rmtree(copy, ignore_errors=True)
    anchored.put_tree(home, scratch, copy.name, CONFIG)
    return copy, (agents,), ()


# Takes the keys goose wrote in its kept configuration away.
def forget_keys(home: Path) -> None:
    _folder(home, Path(home) / CONFIG / "goose")
    anchored.remove(home, f"{CONFIG}/goose/{SECRETS}")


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
    return [j for j in _json(Path(data) / SCHEDULE, list)
            if isinstance(j, dict) and j.get("id") and str(j["id"]).isprintable()]


# Notes the jobs of ``data`` Haskap has not seen: made in run ``run``, on the working copy
#   ``workspace`` ("" for neither known); those gone are forgotten.
# Returns: The notes.
def noted(home: Path, data: Path, run: str = "", workspace: str = "") -> dict:
    path = Path(home) / NOTES
    if not path.exists() and not (Path(data) / SCHEDULE).exists():
        return {}
    notes, ids = _json(path, dict), {str(j["id"]) for j in _jobs(data)}
    new = {i: notes[i] if isinstance(notes.get(i), dict) else
           {"from": run, "workspace": workspace, "since": time.time()} for i in sorted(ids)}
    if new != notes:
        _write(path, json.dumps(new, indent=1))
    return new


# Returns: The Unix time ``text`` (goose's own: ISO 8601, UTC) names, 0 for none.
def _when(text) -> float:
    try:
        return datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", str(text))).timestamp()
    except (ValueError, OverflowError):
        return 0.0


# Returns: Its jobs as Haskap's schedules show and fire them (harness.entries.schedules): each
#   on its cron line, read in this computer's time zone as goose reads it (one with seconds to
#   the minute). "run": the run each goes on from, whose project it works on, and its task.
def jobs(home: Path, data: Path) -> list[dict]:
    from harness.record import schedule_times

    notes, out = noted(home, data), []
    for j in _jobs(data):
        jid, line = str(j["id"]), str(j.get("cron") or "").split()
        n = notes[jid]
        after = max(_when(j.get("last_run")), float(n.get("since") or 0),
                    float(n.get("tried") or 0))
        try:
            at = schedule_times.following({"every": "cron", "cron": " ".join(line[-5:])}, after)
        except ValueError:
            at = None
        iso = datetime.fromtimestamp(at, UTC).isoformat() if at else ""
        out.append({"id": jid, "name": jid, "schedule": " ".join(line),
                    "next": iso, "next_run_at": iso, "enabled": not j.get("paused"),
                    "created_at": datetime.fromtimestamp(float(n.get("since") or 0),
                                                         UTC).isoformat(),
                    "last_run_at": j.get("last_run") or "",
                    "run": {"from": str(n.get("from") or ""), "task": f"job: {jid}"}})
    return out


# Turns job ``jid`` off or on, as goose's own pause and resume do.
# Returns: Its name.  Errors: ValueError for one it does not have.
def turn(home: Path, data: Path, jid: str, on: bool) -> str:
    found = _json(Path(data) / SCHEDULE, list)
    job = next((j for j in found if isinstance(j, dict) and str(j.get("id")) == jid), None)
    if job is None or not jid.isprintable():
        raise ValueError("goose has no such scheduled job")
    job["paused"] = not on
    _write(Path(data) / SCHEDULE, json.dumps(found, indent=2))
    if on:
        # (Its next time counts from now: what it missed while off is not made up for.)
        notes = noted(home, data)
        notes[jid] = {**notes[jid], "since": time.time()}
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


# Turns the job ``jid`` of all_jobs off or on.
# Returns: Its name.  Errors: ValueError for one it does not have.
def turn_one(home: Path, rel: str, jid: str, on: bool) -> str:
    project, _, name = jid.partition(":")
    mine = next((p for p in _projects(home) if name and p.name == project), None)
    if mine is not None:
        return turn(mine, _folder(mine, mine / rel), name, on)
    return turn(home, _folder(home, Path(home) / rel), jid, on)


def _projects(home: Path) -> list[Path]:
    apart = Path(home) / own_sessions.APART
    return sorted(p for p in apart.iterdir() if p.is_dir() and not p.is_symlink()
                  and not p.name.startswith(own_sessions.MAKING)) if apart.is_dir() else []


# Takes the job a scheduled run's task ``text`` names, in the run's working copy ``workspace``:
#   its recipe's folder, where it finds the files it names, is given as this copy's; what the run is to
#   be told is added to ``said``. ``home``: the project's folder, its data in ``rel`` of it (own).
# Returns: The job's id.  Errors: ValueError for none, or one it does not have.
def take(at: own_sessions.Place, home: Path, rel: str, text: str, workspace: Path, said: list[str]) -> str:
    data = Path(home) / rel
    m = next((m for line in text.splitlines() if (m := _LINE.match(line))), None)
    if m is None:
        raise ValueError("a scheduled run of goose names its job")
    jid = m.group(1)
    if jid not in noted(home, data):
        _jobs_of(at, home, rel, [jid])
    notes = noted(home, data)
    if jid not in notes:
        raise ValueError(f"goose has no scheduled job {jid!r}: it was removed")
    was, found = str(notes[jid].get("workspace") or ""), _json(Path(data) / SCHEDULE, list)
    for j in found:
        if isinstance(j, dict) and str(j.get("id")) == jid:
            base = str(j.get("recipe_base_dir") or "")
            if was and (base == was or base.startswith(was + "/")):
                j["recipe_base_dir"] = str(workspace) + base[len(was):]
            j["currently_running"] = False
            if not _unmodelled(str(j.get("source") or ""), Path(data)):
                said.append(f"The recipe of its job {jid} is not a file in goose's own folder, so Haskap did not "
                            "read it: goose runs the job as its list says.")
    _write(Path(data) / SCHEDULE, json.dumps(found, indent=2))
    notes[jid] = {**notes[jid], "workspace": str(workspace), "tried": time.time()}
    _write(Path(home) / NOTES, json.dumps(notes, indent=1))
    return jid


# Takes the model a scheduled recipe names out of goose's own copy of it, the file ``source`` names in
#   ``data``: a run's model is the one chosen in Haskap, as in every other run. (A run writes that name: it is
#   taken as it is spelled, below ``data``, and read and written from there with no link followed.)
# Returns: Whether it names such a file.
def _unmodelled(source: str, data: Path) -> bool:
    rel = next((Path(source).relative_to(d) for d in dict.fromkeys((data, data.resolve()))
                if Path(source).is_relative_to(d)), None)
    if rel is None or ".." in rel.parts or not rel.parts:
        return False
    try:
        text = (anchored.read_bytes(data, rel.as_posix()) or b"").decode("utf-8")
    except (OSError, ValueError):
        return False
    if rel.suffix == ".json":
        try:
            doc = json.loads(text)
        except (ValueError, RecursionError):
            doc = None
        if not isinstance(doc, dict):
            return bool(text)
        had = doc.get("settings") if isinstance(doc.get("settings"), dict) else {}
        left = {k: v for k, v in had.items() if k not in ("goose_provider", "goose_model")}
        new = json.dumps({**doc, "settings": left}, indent=2) if left != had else text
    else:
        new = re.sub(r"(?m)^[ \t]+goose_(?:provider|model)[ \t]*:.*\n?", "", text)
        new = re.sub(r"(?m)^settings:[ \t]*\n(?![ \t])", "", new)
    if new != text:
        anchored.put_bytes(data, rel.as_posix(), new.encode("utf-8"), mode=0o600)
    return bool(text)


# Returns: The folder goose keeps its data in in a kept data folder ``root``, no link in the way.
def data(home: Path, root: Path) -> Path:
    return _folder(home, Path(root) / "goose")
