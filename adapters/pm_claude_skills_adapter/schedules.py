# adapters/pm_claude_skills_adapter/schedules.py
# Purpose: The schedules its CLI sets (`nightwatch install`, `subscribe`), kept after the run that set
#   them and started by Haskap at their times (harness.entries.schedules, entry point ``scheduled``):
#   * a run writes them in a table (shim/schedules.mjs) in a folder of its project's alone (kept_by_project.py). Haskap
#     reads it as data and holds what it took from it in a file of its own that no sandbox has;
#   * a schedule belongs to the run whose working copy it was set in, and is taken only when that run is one on this
#     project that could have written it: it was running since Haskap last looked;
#   * what the person turned on or off is remembered with its exact text, also once a run took it away. Anything else that
#     comes to stand under its name waits for the person, who reads what it says and turns it on; one they turned off
#     stays off. Until they said something of it, the run that set a schedule may go on working on it while it is the only
#     one on the project; what another run makes of it waits too;
#   * a run says which schedules were set, changed or taken away while it went (begins, ended);
#   * at its time a run on that project is told to run the schedule's command (``task``), and what it
#     changes waits for the person's decision.
# Used by: adapters/pm_claude_skills_adapter/runner.py, kept_by_project.py, tests/entries/test_pm_claude_skills.py.

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import time
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath

from harness.entries import pack_kept, project_names
from harness.record import schedule_times
from harness.runtime import anchored

# The folder of a project's its runs write their table in, and that table. What Haskap holds: {"looked": when it last read
# the tables; "jobs": {"<project>:<name>": {"set" (as the run wrote it), "from" (the run it goes on from; "" when it was not
# taken), "by" (the run that wrote it), "on", "made", "since" (its times count from here), "last" (when it last started, or
# 0), "waits" ("changed"; "several": set while every project's were together and a run on another project was going; or ""),
# "said" (what the person turned on or off: {"set": its text}, {} for nothing yet), "gone" (since when it is not in the
# table)}}; "runs": {a run's folder: what stood in its project's table as it began}}.
FOLDER = ".config/pm-skills-schedules"
TABLE = f"{FOLDER}/schedules.json"
KEPT = "haskap-schedules.json"
ENTRY = "pm-claude-skills"
NIGHTWATCH = "nightwatch"
SUBSCRIPTION = "sub-"
_NAME = re.compile(r"^(nightwatch|sub-[a-z0-9][a-z0-9-]{0,127})\Z")
_MAX = 1 << 20
# How long a schedule's id may be for its page to name it (harness.ui.entry_setup_routes).
_ID = 128


# Returns: The JSON object in file ``rel`` of ``root``, {} when it is none: never through a link, which could lead to a
#   file of the person's.
def _object(root: Path, rel: str) -> dict:
    try:
        got = json.loads((anchored.read_bytes(root, rel, _MAX + 1) or b"{}").decode("utf-8", "replace"))
    except (OSError, ValueError, RecursionError):
        return {}
    return got if isinstance(got, dict) else {}


# Returns: Schedule ``row`` of the table as its CLI writes one, or None.
def _clean(name: str, row) -> dict | None:
    args = row.get("args") if isinstance(row, dict) else None
    if not _NAME.match(name) or not isinstance(args, list) or not args \
            or not all(isinstance(a, str) for a in args):
        return None
    try:
        rule = schedule_times.clean({"every": "cron", "cron": row.get("cron")})
    except schedule_times.ScheduleTimeError:
        return None
    return {"cron": rule["cron"], "cwd": str(row.get("cwd") or ""), "args": args}


# Returns: (the run whose working copy folder ``cwd`` is in, or "", the folder inside that copy).
def _place(cwd: str) -> tuple[str, str]:
    from harness.host import cli

    path = (PureWindowsPath if os.name == "nt" else PurePosixPath)(cwd)
    try:
        parts = path.relative_to(Path(cli.runs_root()).resolve()).parts
    except ValueError:
        return "", ""
    if ".." in parts or "workspace" not in parts[1:]:
        return "", ""
    return parts[0], "/".join(parts[parts.index("workspace", 1) + 1:])


# Returns: Whether run ``run_id`` was running at some time since ``looked``.
def _ran_since(run_id: str, looked: float) -> bool:
    from harness.host import cli, runs

    folder = Path(cli.runs_root()) / run_id
    d = runs.describe(folder)
    if d is None:
        return False
    if d["state"] == "running":
        return True
    try:
        ended = datetime.fromisoformat(str(d["status"].get("at"))).timestamp()
    except ValueError:
        ended = max((p.stat().st_mtime for p in (folder / "host").glob("*.json")), default=0.0)
    return ended >= looked


# Returns: The project run ``run_id`` is on (harness.entries.project_names), "" for no such run.
def _project(run_id: str) -> str:
    from harness.host import cli, run_files, runs

    folder = Path(cli.runs_root()) / run_id
    d = runs.describe(folder)
    if d is None:
        return ""
    return str(_object(folder, f"{run_files.HOST_DIR}/{run_files.RUN_FILE}").get("project") or "") \
        or project_names.of(d.get("repo"))


# Returns: When run ``run_id`` began, 0 when nobody knows.
def _began(run_id: str) -> float:
    from harness.host import cli, run_files

    said = _object(Path(cli.runs_root()) / run_id, f"{run_files.HOST_DIR}/{run_files.RUN_FILE}").get("started")
    try:
        return datetime.fromisoformat(str(said)).timestamp()
    except ValueError:
        return 0.0


# Returns: Whether a run of this entry other than ``run_id`` was running at some time since ``looked``: one on its project;
#   or, with ``until``, one on another that began before then.
def _others(run_id: str, looked: float, until: float | None = None) -> bool:
    from harness.host import cli

    root, ours = Path(cli.runs_root()), _project(run_id)
    for folder in root.iterdir() if root.is_dir() else ():
        nodes = _object(folder, "host/workflow.json").get("nodes")
        if folder.name != run_id and isinstance(nodes, list) and any(
                isinstance(n, dict) and n.get("entry") == ENTRY for n in nodes) \
                and _ran_since(folder.name, looked) and (_project(folder.name) != ours) == (until is not None) \
                and (until is None or _began(folder.name) <= until):
            return True
    return False


# Returns: What Haskap holds of its schedules, by project and name, the tables read into it; those that are gone too.
def collect(home: Path) -> dict[str, dict]:
    home = Path(home)
    if not (home / KEPT).is_file() and not pack_kept.names(home, pack_kept.FOLDER):
        return {}
    with _locked(home):
        return _collected(home)["jobs"]


# (Called while it is locked.) Returns: All that Haskap holds, as it is now.
def _collected(home: Path) -> dict:
    kept = _object(home, KEPT)
    jobs = kept.get("jobs") if isinstance(kept.get("jobs"), dict) else {}
    jobs = {k: v for k, v in jobs.items() if isinstance(v, dict)}
    now, looked = time.time(), float(kept.get("looked") or 0)
    for name in [k for k in jobs if ":" not in k]:
        # (Of when every project's were in one table, which any run could write in.)
        j = jobs.pop(name)
        if j.get("from"):
            project = _project(str(j["from"])) or project_names.NONE
            by, made = _place(j["set"]["cwd"])[0] or j["from"], float(j.get("made") or 0)
            several = not _project(by) or _others(by, min(_began(by) or made, made), made)
            jobs[f"{project}:{name}"] = {**j, "by": by, "waits": j.get("waits") or ("several" if several else ""),
                                         "said": {} if j.get("on") is not False else {"set": j["set"]}}
    for project in pack_kept.names(home, pack_kept.FOLDER):
        if not pack_kept.NAME.fullmatch(project):
            continue
        rows = _object(home / pack_kept.FOLDER / project, TABLE).items()
        found = {name: job for name, row in rows if (job := _clean(name, row)) is not None}
        for key in [k for k in jobs if k.rpartition(":")[0] == project and k.rpartition(":")[2] not in found]:
            if jobs[key].get("from"):
                jobs[key] = {**jobs[key], "gone": jobs[key].get("gone") or now}
            else:
                del jobs[key]
        for name, job in found.items():
            key = f"{project}:{name}"
            jobs[key] = _taken(jobs.get(key), job, project, now, looked)
    doc = {**kept, "looked": now, "jobs": jobs}
    _save(home, doc)
    return doc


# Returns: What Haskap holds of schedule ``job``, as it stands in the table of ``project``; ``had``: what it held of that
#   name there, None for nothing.
def _taken(had: dict | None, job: dict, project: str, now: float, looked: float) -> dict:
    if had is not None and had.get("set") == job:
        return {k: v for k, v in had.items() if k != "gone"}
    run_id = _place(job["cwd"])[0]
    mine = bool(run_id) and _project(run_id) == project and _ran_since(run_id, looked)
    new = {"set": job, "made": now, "since": now, "last": 0, "on": True, "waits": "", "said": {},
           "from": run_id if mine else "", "by": run_id if mine else ""}
    if had is None or not had.get("from"):
        return new
    new |= {"from": new["from"] or had["from"], "last": had.get("last") or 0, "on": had.get("on") is not False,
            "said": had.get("said") or {}, "waits": had.get("waits") or ""}
    if new["said"].get("set") == job:
        # (What the person last turned on or off, as it was.)
        return {**new, "waits": ""}
    # (The run that set it may go on working on it.)
    its_own = mine and not new["said"] and "gone" not in had and had.get("by") == run_id and not _others(run_id, looked)
    return new if its_own else {**new, "waits": "changed"}


def _save(home: Path, doc: dict) -> None:
    anchored.put_bytes(home, KEPT, json.dumps(doc, indent=1).encode(), mode=0o600)


# Holds what Haskap holds of its schedules, across processes.
def _locked(home: Path):
    from harness.entries import file_lock

    return file_lock.held(Path(home) / (KEPT + ".lock"))


# Writes in folder ``making``, which becomes the one of the project it is named for, the table of the schedules that Haskap
#   holds of it from when every project's were in one.
def brought(home: Path, making: Path) -> None:
    if not (home / KEPT).is_file():
        return
    with _locked(home):
        rows = {name: j["set"] for name, j in _of(_collected(home), making.name.removeprefix(pack_kept.MAKING)).items()}
    if rows:
        anchored.put_bytes(making, TABLE, json.dumps(rows, indent=1).encode(), mode=0o600)


# Returns: The id by which its page names the schedule held as ``key``.
def _id(key: str) -> str:
    project, _, name = key.rpartition(":")
    return key if len(key) <= _ID else f"{project}:{hashlib.sha256(name.encode()).hexdigest()[:32]}"


# Returns: A digest of what schedule ``job`` does, which the person's turning it on names.
def _does(job: dict) -> str:
    return hashlib.sha256(json.dumps([job["set"]["cron"], command(job)]).encode()).hexdigest()


# Changes schedule ``jid`` by ``change`` (job -> what of it is another). Returns: (its name, it).
# Errors: ValueError for one it does not have.
def _change(home: Path, jid: str, change) -> tuple[str, dict]:
    with _locked(home):
        doc = _collected(Path(home))
        key = next((k for k, j in doc["jobs"].items() if _id(k) == jid and j.get("from") and "gone" not in j), None)
        if key is None:
            raise ValueError("PM Claude Skills has no such schedule")
        job = doc["jobs"][key]
        job.update(change(job))
        _save(Path(home), doc)
    return key.rpartition(":")[2], job


# Turns schedule ``jid`` off or on: turned on, it starts at its next time from now. ``seen``: the digest of what the person
#   was shown of it ("does" of ``jobs``).
# Returns: What it is for.  Errors: ValueError also for one that is no longer as they saw it.
def turn(home: Path, jid: str, on: bool, seen: str = "") -> str:
    def change(job: dict) -> dict:
        if on and (seen or job.get("waits")) and seen != _does(job):
            raise ValueError("this schedule was changed again: read what it says now, then turn it on")
        return {"on": bool(on), "said": {"set": job["set"]}, **({"since": time.time(), "waits": ""} if on else {})}

    return _title(*_change(home, jid, change))


# Notes that schedule ``jid`` was started as run ``run_id``, on whose project the next one goes on.
def started(home: Path, jid: str, run_id: str) -> None:
    _change(home, jid, lambda _job: {"last": time.time(), **({"from": run_id} if run_id else {})})


# ---- What a run did with them

# Returns: Of all that Haskap holds, ``doc``, the schedules ``project`` has: {name: what it holds of it}.
def _of(doc: dict, project: str) -> dict[str, dict]:
    return {k.rpartition(":")[2]: j for k, j in doc["jobs"].items()
            if k.rpartition(":")[0] == project and j.get("from") and "gone" not in j}


# Notes what schedules ``project`` has as the run in ``run_dir`` begins.
def begins(home: Path, project: str, run_dir: str) -> None:
    with _locked(home):
        doc = _collected(Path(home))
        runs = {k: v for k, v in (doc.get("runs") or {}).items() if os.path.isdir(k)}
        doc["runs"] = {**runs, run_dir: {n: _words(j) for n, j in _of(doc, project).items()}}
        _save(Path(home), doc)


# Returns: What the person is told, a sentence each, of the schedules of ``project`` that were set, changed or taken away
#   while the run in ``run_dir`` was going.
def ended(home: Path, project: str, run_dir: str) -> list[str]:
    with _locked(home):
        doc = _collected(Path(home))
        had = (doc.get("runs") or {}).pop(run_dir, None)
        _save(Path(home), doc)
    if had is None:
        return []
    now, said = _of(doc, project), []
    for name, job in now.items():
        title, words = _title(name, job), _words(job)
        if name not in had:
            one = f"PM Claude Skills' schedule \u201c{title}\u201d was set during this run: {words}."
        elif words != had[name]:
            one = (f"PM Claude Skills' schedule \u201c{title}\u201d was changed during this run. Before: {had[name]}. "
                   f"Now: {words}.")
        else:
            continue
        said.append(one + (" It is turned off." if job.get("on") is False else
                           " It starts only once you turn it on in Setup." if job.get("waits") else ""))
    return [*said, *(f"PM Claude Skills' schedule \u201c{name}\u201d was taken away during this run. It was: {words}."
                     for name, words in had.items() if name not in now)]


# Returns: When schedule ``job`` starts and what, as a run's words show it.
def _words(job: dict) -> str:
    text = "".join(c if c.isprintable() else "\u00b7" for c in f"{job['set']['cron']}, {command(job)}")
    return text if len(text) <= 400 else text[:400] + "\u2026"


# Returns: What schedule ``name`` is for, in words.
def _title(name: str, job: dict) -> str:
    if name == NIGHTWATCH:
        return "Nightwatch: works on the project overnight"
    args = job["set"]["args"]
    given = args[args.index("--input") + 1:][:1] if "--input" in args else []
    return name[len(SUBSCRIPTION):] + (f", on {given[0]}" if given else "")


# Returns: Its command, as it is run in the new working copy.
def command(job: dict) -> str:
    cwd = job["set"]["cwd"]
    folder = _place(cwd)[1]
    args = [a[len(cwd) + 1:] if a.startswith(cwd + os.sep) else a for a in job["set"]["args"]]
    line = shlex.join(["pm-claude-skills", *args])
    return f"cd {shlex.quote(folder)} && {line}" if folder else line


# Returns: What the run of a schedule is asked to do.
def task(job: dict) -> str:
    return ("This is a schedule of PM Claude Skills, set in an earlier run, and it is due now. Run "
            f"its command:\n\n    {command(job)}\n\nIf it writes out standing orders, carry them "
            "out yourself, in order. If it says a key is missing, do that one cycle yourself: "
            "follow the skill on its input and write the files the command would have written. "
            "Leave the schedule itself as it is.")


# Returns: Its schedules as Haskap shows and starts them (harness.entries.schedules); one that waits with what it does.
def jobs(home: Path) -> list[dict]:
    out, held = [], {k: j for k, j in sorted(collect(home).items()) if j.get("from") and "gone" not in j}
    several = len({k.rpartition(":")[0] for k in held}) > 1
    for key, j in held.items():
        project, _, name = key.rpartition(":")
        rule = {"every": "cron", "cron": j["set"]["cron"]}
        at = schedule_times.following(rule, max(float(j["since"]), float(j["last"])))
        minute, hour, _d, _m, day = j["set"]["cron"].split()
        when = f"{int(hour):02d}:{int(minute):02d}" if minute.isdigit() and hour.isdigit() else ""
        words = {"*": f"daily {when}"}.get(day) or (
            f"{schedule_times.DAY_NAMES[(int(day) - 1) % 7]} {when}" if day.isdigit() else "")
        # (Whose it is, when more than one project has some.)
        whose = f" ({project.rpartition('-')[0]})" if several else ""
        out.append({"id": _id(key), "name": _title(name, j) + whose, "does": _does(j),
                    "enabled": j.get("on") is not False and not j.get("waits"),
                    **({"waits": j["waits"], "held": j.get("on") is not False,
                        "shows": {"says": f"cron: {j['set']['cron']}", "starts": command(j)}} if j.get("waits") else {}),
                    "schedule": words if when else j["set"]["cron"], "next": at, "next_run_at": at,
                    "created_at": j["made"], "last_run_at": j["last"] or None,
                    "run": {"from": j["from"], "task": task(j)}})
    return out
