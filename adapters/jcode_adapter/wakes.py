# adapters/jcode_adapter/wakes.py
# Purpose: The wake-ups jcode sets itself with its schedule tool, kept after the run that set them
#   and fired by Haskap at their time (harness.entries.schedules, entry point ``wake``). jcode
#   keeps them in a queue file its own background server reads (crates/jcode-app-core/src/ambient);
#   here that server ends with its run, so:
#   * each run has a queue of its own (``begin``), so a server of its swarm fires only what that
#     run set. The wake-ups of its project's earlier runs are in it for its tool to list and cancel,
#     marked as for the "ambient" agent, which that server leaves alone;
#   * Haskap reads each queue back (``collect``): a new wake-up is taken into jobs.json, one
#     cancelled there is dropped. Those files are Haskap's: no sandbox holds them;
#   * at its time the ``wake`` run goes on with the session that set it, as jcode's server would,
#     told its task in upstream's words (``message``); one set to "spawn" starts a session of its
#     own from that one's messages (``spawned``), one for "ambient" is done by the agent of its
#     ambient mode when that looks after the project (ambient.py), else in a fresh session.
# Used by: adapters/jcode_adapter/runner.py, tests/entries/test_jcode_wakes.py.

from __future__ import annotations

import contextlib
import json
import re
import secrets
import time
from datetime import UTC, datetime
from pathlib import Path

from harness.runtime import file_lock

FOLDER = "ambient"
# Haskap's list of its wake-ups: {"jobs": {id: {"item" (as jcode wrote it), "from" (the Haskap run
# it was set in), "project" (what tells that run's project apart: ambient.project), "folder" (that run's
# queue folder), "on", "taken" (when it was fired, else 0),
# "session" (the one it went on in, once fired)}}}.
JOBS = "jobs.json"
# A fired wake-up is kept this long, so that asking for changes to what it did still finds it.
KEEP_TAKEN = 30 * 86400
_ID = re.compile(r"^sched_[0-9a-f]{1,64}$")
_LINE = re.compile(r"^\s*wake\s*:\s*(\S+)\s*$", re.IGNORECASE)


# Holds the list's lock, across processes.
def _locked(folder: Path):
    from harness.entries import file_lock

    folder.mkdir(parents=True, exist_ok=True)
    return file_lock.held(folder / "jobs.lock")


# Returns: ``text``'s JSON object, {} when it is not one.
def _json(text: str | None) -> dict:
    try:
        got = json.loads(text or "")
    except (ValueError, RecursionError):
        got = None
    return got if isinstance(got, dict) else {}


def _load(folder: Path) -> dict:
    from adapters.jcode_adapter.runner import _read

    doc = _json(_read(folder / JOBS))
    return doc if isinstance(doc.get("jobs"), dict) else {"jobs": {}}


def _save(path: Path, doc) -> None:
    from adapters.jcode_adapter.runner import _replace

    _replace(path, json.dumps(doc, indent=1))


# Returns: The time a wake-up is set for (Unix), or None when it cannot be read.
def _due(item: dict) -> float | None:
    try:
        return datetime.fromisoformat(str(item.get("scheduled_for"))).timestamp()
    except (ValueError, OverflowError):
        return None


# Returns: The id of the Haskap run whose folder ``scratch`` is in ("" for none).
def run_of(scratch: Path) -> str:
    return next((p.name for p in Path(scratch).parents if (p / "host" / "run.json").is_file()),
                "")


# Returns: Whether the run that wrote ``note`` is over: it said so (``end``), or its process is
#   gone.
def _over(note: dict) -> bool:
    if note.get("over"):
        return True
    where = next((p for p in Path(str(note.get("scratch"))).parents
                  if (p / "host" / "run.json").is_file()), None)
    if where is None:
        return not Path(str(note.get("scratch"))).exists()
    from harness.host import runs

    d = runs.describe(where)
    return d is None or d["state"] != "running"


# Reads each run's queue into ``doc`` (the list): what it set, less what it cancelled; a run that
# is over leaves its queue folder.
def _gather(folder: Path, doc: dict) -> None:
    from adapters.jcode_adapter.runner import _read

    jobs = doc["jobs"]
    for path in sorted((folder / "runs").glob("*.json")):
        note = _json(_read(path))
        given = [str(x) for x in note.get("given") or []]
        # (Its state asked first: what it wrote before it ended is then in its queue.)
        over = _over(note)
        try:
            read = json.loads(_read(folder / "runs" / path.stem / "queue.json") or "")
        except (ValueError, RecursionError):
            read = None
        # (A queue that cannot be read cancels nothing.)
        known = isinstance(read, list)
        queue = {str(x["id"]): x for x in (read if known else [])
                 if isinstance(x, dict) and _ID.match(str(x.get("id"))) and _due(x) is not None}
        for jid in given if known else ():
            if jid not in queue and not jobs.get(jid, {}).get("taken"):
                jobs.pop(jid, None)
        for jid, item in queue.items():
            if jid not in given and jid not in jobs:
                jobs[jid] = {"item": item, "from": str(note.get("run") or ""),
                             "project": str(note.get("project") or ""),
                             "folder": path.stem, "on": True, "taken": 0}
        for jid, j in list(jobs.items()):
            if j.get("folder") == path.stem:
                if known and jid not in queue and not j.get("taken"):
                    # Cancelled by the run that set it, or fired in it by its own server.
                    jobs.pop(jid)
                elif over:
                    j["folder"] = ""
        if over:
            file_lock.rmtree(folder / "runs" / path.stem, ignore_errors=True)
            path.unlink(missing_ok=True)
    for jid in [i for i, j in jobs.items()
                if j.get("taken") and j["taken"] < time.time() - KEEP_TAKEN]:
        jobs.pop(jid)


# Returns: The list as it is now, every run's queue read into it: {id: job}.
def collect(kept: Path) -> dict[str, dict]:
    folder = Path(kept) / FOLDER
    if not folder.is_dir():
        return {}
    with _locked(folder):
        doc = _load(folder)
        was = json.dumps(doc)
        _gather(folder, doc)
        if json.dumps(doc) != was:
            _save(folder / JOBS, doc)
    return doc["jobs"]


# Returns: A folder for the run whose scratch is ``scratch`` to keep its queue in, with the
#   wake-ups of its project that wait in it for its tool to list and cancel. ``cycle``: a cycle of its ambient mode,
#   whose agent is given what is due for it instead.
def begin(kept: Path, scratch: Path, cycle: bool = False) -> Path:
    from adapters.jcode_adapter import ambient

    folder = Path(kept) / FOLDER
    project = ambient.project(scratch)[0]
    waiting = ambient.due(kept, project) if cycle else {
        jid: j for jid, j in collect(kept).items()
        if not j.get("taken") and j.get("project") == project}
    key = secrets.token_hex(8)
    own = folder / "runs" / key
    own.mkdir(parents=True)
    (own / "queue.json").write_text(json.dumps(
        [{**j["item"], "target": {"kind": "ambient"}} for j in waiting.values()], indent=1),
        encoding="utf-8")
    _save(folder / "runs" / f"{key}.json", {
        "scratch": str(scratch), "run": run_of(scratch), "project": project,
        "given": list(waiting), "cycle": project if cycle else ""})
    return own


# Notes that the run whose queue folder is ``own`` is over, and reads its queue.
# Returns: For a cycle of its ambient mode: how it went and its summary (ambient.end); else ("", "").
def end(kept: Path, own: Path) -> tuple[str, str]:
    from adapters.jcode_adapter import ambient
    from adapters.jcode_adapter.runner import _read

    path = Path(kept) / FOLDER / "runs" / f"{Path(own).name}.json"
    note, went = _json(_read(path)), ("", "")
    if note:
        if note.get("cycle") and not note.get("over"):
            went = ambient.end(kept, own, str(note["cycle"]))
        _save(path, {**note, "over": True})
    collect(kept)
    if went[0]:
        # (What was due for that cycle has been done in it.)
        for jid in note.get("given") or []:
            with contextlib.suppress(ValueError):
                take(kept, str(jid))
    return went


# Returns: The wake-ups that wait, soonest first, as Haskap's schedules show and fire them
#   (harness.entries.schedules): "run" says which run of Haskap's one goes on from, and the task
#   its own run is given; "next" is empty while the run that set it is still going, since that
#   run's own server may fire it. The projects its ambient mode looks after are among them.
def jobs(kept: Path) -> list[dict]:
    from adapters.jcode_adapter import ambient

    out, mine, projects = [], [], ambient.watched(kept)
    for jid, j in collect(kept).items():
        item = j["item"]
        if j.get("taken"):
            continue
        if ambient.its_own(j, projects):
            mine.append(j)
            continue
        out.append({
            "id": jid, "name": str(item.get("task_description") or item.get("context") or jid),
            "schedule": "once", "next_run_at": str(item.get("scheduled_for")),
            "next": "" if j.get("folder") else str(item.get("scheduled_for")),
            "enabled": j.get("on") is not False, "created_at": str(item.get("created_at") or ""),
            "run": {"from": str(j.get("from") or ""), "task": f"wake: {jid}"}})
    busy = any((Path(kept) / FOLDER / "runs").glob("*.json"))
    return sorted(out + ambient.jobs(kept, mine, busy), key=lambda r: _due({"scheduled_for": r["next_run_at"]}) or 0.0)


# Turns wake-up ``jid`` off or on: turned off it waits, and fires once it is on again.
# Returns: What it is for.  Errors: ValueError for one it does not have.
def turn(kept: Path, jid: str, on: bool) -> str:
    from adapters.jcode_adapter import ambient

    if jid.startswith(ambient.PREFIX):
        return ambient.turn(kept, jid, on)
    folder = Path(kept) / FOLDER
    collect(kept)
    with _locked(folder):
        doc = _load(folder)
        j = doc["jobs"].get(jid)
        if j is None or j.get("taken"):
            raise ValueError("jcode has no such wake-up")
        j["on"] = bool(on)
        _save(folder / JOBS, doc)
    return str(j["item"].get("task_description") or j["item"].get("context") or jid)


# Returns: (the wake-up a task's first line names or "", the rest of the task: the person's note
#   when they asked for changes to what it did).
def read_task(text: str) -> tuple[str, str]:
    first, _, rest = text.strip().partition("\n")
    m = _LINE.match(first)
    return (m.group(1), rest.strip()) if m else ("", text.strip())


# Takes wake-up ``jid`` for a run, so it fires once.
# Returns: Its job ("again": whether it had been taken before, for a change asked of it).
# Errors: ValueError for one it does not have.
def take(kept: Path, jid: str) -> dict:
    folder = Path(kept) / FOLDER
    collect(kept)
    with _locked(folder):
        doc = _load(folder)
        j = doc["jobs"].get(jid)
        if j is None:
            raise ValueError(f"jcode has no wake-up {jid!r}: it was cancelled or is done")
        again = bool(j.get("taken"))
        j["taken"] = j.get("taken") or time.time()
        _save(folder / JOBS, doc)
    return {**j, "again": again}


# Keeps the session wake-up ``jid`` went on in, for a change asked of it.
def went_on_in(kept: Path, jid: str, session: str) -> None:
    folder = Path(kept) / FOLDER
    with _locked(folder):
        doc = _load(folder)
        if jid in doc["jobs"]:
            doc["jobs"][jid]["session"] = session
            _save(folder / JOBS, doc)


# Returns: What jcode is told when a wake-up is due, as its server words it (crates/
#   jcode-app-core/src/ambient/prompt.rs, format_scheduled_session_message), in the new working
#   copy ``workspace``.
def message(item: dict, workspace: Path) -> str:
    was = str(item.get("working_dir") or "")
    files = [str(f) for f in item.get("relevant_files") or []]
    if was:
        files = [str(workspace) + f[len(was):] if f.startswith(was + "/") else f for f in files]
    lines = ["[Scheduled task]", "A scheduled task for this session is now due.", "",
             f"Task: {item.get('task_description') or item.get('context') or ''}",
             f"Working directory: {workspace}"]
    if files:
        lines.append(f"Relevant files: {', '.join(files)}")
    if item.get("git_branch"):
        lines.append(f"Branch: {item['git_branch']}")
    if item.get("additional_context"):
        lines += ["", str(item["additional_context"])]
    return "\n".join(lines)


# Returns: The kept session wake-up ``job`` goes on in: the one that set it, a new one with that
#   one's messages for "spawn", "" for a fresh one ("ambient", or a session no longer kept).
def session_of(own: Path, job: dict) -> str:
    from adapters.jcode_adapter import runner

    target = job["item"].get("target") if isinstance(job["item"].get("target"), dict) else {}
    sid = str(job.get("session") or target.get("session_id") or target.get("parent_session_id")
              or "")
    folder = Path(own) / "sessions"
    if not runner._SESSION.match(sid) or runner._session(folder / f"{sid}.json") is None:
        return ""
    if target.get("kind") != "spawn" or job.get("session"):
        return sid
    return spawned(folder, sid, job["item"])


# Returns: A new session in ``folder`` with the messages of ``parent``, as jcode's server makes
#   one for a wake-up set to "spawn" (ambient/runner.rs, spawn_session_for_scheduled_item).
def spawned(folder: Path, parent: str, item: dict) -> str:
    from adapters.jcode_adapter import runner

    now = datetime.now(UTC)
    sid = f"session_wake_{int(now.timestamp() * 1000)}_{secrets.token_hex(8)}"
    doc = runner._session(folder / f"{parent}.json") or {}
    title = str(item.get("task_description") or "Scheduled task")
    runner._replace(folder / f"{sid}.json", json.dumps({
        **doc, "id": sid, "parent_id": parent, "title": title, "created_at": now.isoformat()}))
    # What the parent had not yet written into its file goes with it.
    journal = runner._read(folder / f"{parent}.journal.jsonl")
    if journal is not None:
        lines = []
        for line in journal.splitlines():
            x = _json(line)
            if isinstance(x.get("meta"), dict):
                x["meta"].update({"parent_id": parent, "title": title})
            lines.append(json.dumps(x))
        runner._replace(folder / f"{sid}.journal.jsonl", "".join(x + "\n" for x in lines))
    return sid
