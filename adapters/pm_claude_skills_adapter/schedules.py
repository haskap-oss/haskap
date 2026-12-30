# adapters/pm_claude_skills_adapter/schedules.py
# Purpose: The schedules its CLI sets (`nightwatch install`, `subscribe`), kept after the run that set
#   them and started by Haskap at their times (harness.entries.schedules, entry point ``scheduled``):
#   * a run writes them in a table in the folder its runs keep (shim/schedules.mjs). Haskap reads it
#     as data and holds what it took from it in a file of its own that no sandbox has: which run
#     set each, whether the person turned it off, and when it last started;
#   * a schedule belongs to the run whose working copy it was set in, and is taken only when that
#     run could have written it: it was running since Haskap last looked. A run therefore cannot set
#     one for another run's project;
#   * at its time a run on that project is told to run the schedule's command (``task``), and what it
#     changes waits for the person's decision.
# Used by: adapters/pm_claude_skills_adapter/runner.py, tests/entries/test_pm_claude_skills.py.

from __future__ import annotations

import json
import os
import re
import shlex
import stat
import time
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath

from harness.record import schedule_times

# The table its runs write, and what Haskap holds: {"looked": when it last read the table, "jobs":
# {name: {"set" (as the run wrote it), "from" (that run; "" when it was not taken), "on", "made",
# "since" (its times count from here), "last" (when it last started, or 0)}}}.
TABLE = ".config/pm-skills/schedules.json"
KEPT = "haskap-schedules.json"
NIGHTWATCH = "nightwatch"
SUBSCRIPTION = "sub-"
_NAME = re.compile(r"^(nightwatch|sub-[a-z0-9][a-z0-9-]{0,127})\Z")
_MAX = 1 << 20


# Returns: The JSON object in ``path``, {} when it is none: never through a link, which could lead to a
#   file of the person's.
def _object(path: Path) -> dict:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return {}
    with open(fd, encoding="utf-8", errors="replace") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            return {}
        try:
            got = json.loads(f.read(_MAX))
        except (ValueError, RecursionError):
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


# Returns: What Haskap holds of its schedules, the table read into it.
def collect(home: Path) -> dict[str, dict]:
    home = Path(home)
    if not (home / TABLE).is_file() and not (home / KEPT).is_file():
        return {}
    with _locked(home):
        kept = _object(home / KEPT)
        was = kept.get("jobs") if isinstance(kept.get("jobs"), dict) else {}
        now, looked = time.time(), float(kept.get("looked") or 0)
        jobs = {}
        for name, row in _object(home / TABLE).items():
            job = _clean(name, row)
            if job is None:
                continue
            if name in was and was[name].get("set") == job:
                jobs[name] = was[name]
                continue
            run_id = _place(job["cwd"])[0]
            mine = bool(run_id) and _ran_since(run_id, looked)
            jobs[name] = {"set": job, "from": run_id if mine else "", "on": True, "made": now,
                          "since": now, "last": 0}
        _save(home, {"looked": now, "jobs": jobs})
    return jobs


def _save(home: Path, doc: dict) -> None:
    from harness.runtime import file_lock

    new = home / (KEPT + ".new")
    new.write_text(json.dumps(doc, indent=1), encoding="utf-8")
    file_lock.replace(new, home / KEPT)


# Holds what Haskap holds of its schedules, across processes.
def _locked(home: Path):
    from harness.entries import file_lock

    return file_lock.held(Path(home) / (KEPT + ".lock"))


# Changes schedule ``name`` by ``change``. Returns: It.  Errors: ValueError for one it does not have.
def _change(home: Path, name: str, **change) -> dict:
    collect(home)
    with _locked(home):
        doc = _object(Path(home) / KEPT)
        job = (doc.get("jobs") or {}).get(name)
        if job is None or not job.get("from"):
            raise ValueError("PM Claude Skills has no such schedule")
        job.update(change)
        _save(Path(home), doc)
    return job


# Turns schedule ``name`` off or on: turned on, it starts at its next time from now.
# Returns: What it is for.
def turn(home: Path, name: str, on: bool) -> str:
    return _title(name, _change(home, name, on=bool(on), **({"since": time.time()} if on else {})))


# Notes that schedule ``name`` was started as run ``run_id``, on whose project the next one goes on.
def started(home: Path, name: str, run_id: str) -> None:
    _change(home, name, last=time.time(), **({"from": run_id} if run_id else {}))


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


# Returns: Its schedules as Haskap shows and starts them (harness.entries.schedules).
def jobs(home: Path) -> list[dict]:
    out = []
    for name, j in sorted(collect(home).items()):
        if not j.get("from"):
            continue
        rule = {"every": "cron", "cron": j["set"]["cron"]}
        at = schedule_times.following(rule, max(float(j["since"]), float(j["last"])))
        minute, hour, _d, _m, day = j["set"]["cron"].split()
        when = f"{int(hour):02d}:{int(minute):02d}" if minute.isdigit() and hour.isdigit() else ""
        words = {"*": f"daily {when}"}.get(day) or (
            f"{schedule_times.DAY_NAMES[(int(day) - 1) % 7]} {when}" if day.isdigit() else "")
        out.append({"id": name, "name": _title(name, j), "enabled": j.get("on") is not False,
                    "schedule": words if when else j["set"]["cron"], "next": at, "next_run_at": at,
                    "created_at": j["made"], "last_run_at": j["last"] or None,
                    "run": {"from": j["from"], "task": task(j)}})
    return out
