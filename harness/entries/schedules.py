# harness/entries/schedules.py
# Purpose: Fires the scheduled jobs an installed catalog entry keeps in the home Haskap holds for it
#   (Hermes Agent's cron jobs): when one is due, Haskap starts a run of the entry's scheduled
#   entry point (`scheduled: true`, Hermes Agent's `cron`, which runs its own due jobs) in the
#   background (harness.ui.host_runs.start, purpose "scheduled": every control of a run, a grant
#   of its own on a connection the entry works on, no decision step afterwards, its report and
#   Activity kept, listed in the sidebar's Background group), on what is left of its scheduled
#   jobs' own spending limit across their runs (set on its Setup; at the limit nothing starts and
#   a run that reached it pauses, said once on its Setup and in a corner notification, and it
#   goes on when the limit is raised). A job skipped because no connection can run it is said
#   the same way. Which jobs are due, and each job's next time, are the entry's own (its jobs
#   file, which its run advances under its own lock), so a job fires once. Its Setup lists each
#   job in words (jobs_view: its name, when it runs, its next time "tomorrow 09:00", who added it
#   and during which run) with Turn off or on (turn_job, through its adapter, as its own pause
#   and resume do). A job that waits for the person (its adapter's "waits": "changed", a run changed it, "why" what of
#   it; "several", a run on another project could have set it; "project", nobody noted which it was made in) says so with
#   what it does as it is ("shows"), and starts once they turned it on, which names just what they were shown ("does", a
#   digest of it). When its time comes meanwhile, that it did not start is said once as a skipped one is ("held"; not of
#   one they had turned off).
#   A job may go on from a run of the entry's (jcode's wake-ups, its adapter's listing gives it a
#   "run": {"from": that run's id, "task"}): it is given a run of its own, with that task, on what
#   that run worked on (``works_on``), and a change it makes waits for the person's decision as
#   any run's does. One whose project is gone is said, and waits.
#   An entry with no program of its own that moves a job on to its next time (PM Claude Skills)
#   is told which run a job was started as (its adapter's home_job_started).
# Used by: harness.ui.server (UIState's run-control loop, every TICK_SECONDS),
#   harness.ui.entry_setup_routes (jobs_view, turn_job), tests/entries/test_entry_services.py,
#   tests/entries/test_entry_setup.py.

from __future__ import annotations

import hashlib
import inspect
import math
import re
import time
from datetime import datetime
from pathlib import Path

from harness.entries import project_names
from harness.entries.refusals import EntryRefused
from harness.ui.words import saying

# How often the run-control loop asks.
TICK_SECONDS = 60.0


# A bare count of seconds, or of milliseconds when it is past year 33658 in seconds
# (a jobs file that stored the time the way JavaScript does).
_NUMERIC = re.compile(r"-?\d+(?:\.\d+)?")


# Returns: ``n`` as Unix seconds. A magnitude of 1e12 or more is milliseconds.
def _unix(n: float) -> float | None:
    if math.isnan(n) or math.isinf(n):
        return None
    if abs(n) >= 10**12:
        n /= 1000.0
    return n


# Returns: The Unix time ``value`` names, or None. A number, a numeric text, or an ISO 8601
#   text (a trailing Z is UTC). A time with no zone is this computer's own wall-clock time, as
#   Hermes Agent reads one it wrote (its cron/jobs.py _ensure_aware: "read as system-local").
def _when(value) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return _unix(float(value))
    text = str(value).strip()
    if not text:
        return None
    if _NUMERIC.fullmatch(text):
        return _unix(float(text))
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    # (A datetime without a zone gives its timestamp in this computer's zone.)
    return parsed.timestamp()


# Returns: [(entry, its scheduled entry point id, [the due jobs])] for every installed entry with
#   a scheduled entry point whose home holds an enabled job due at ``now``.
def due(now: float | None = None) -> list[tuple]:
    from harness.entries import setup

    now = time.time() if now is None else now
    out = []
    for e in setup.every_entry(naming=("scheduled",)):
        point = next((p.id for p in e.manifest.entry_points if getattr(p, "scheduled", False)),
                     None)
        if point is None or not e.manifest.sandbox.home or not setup._installed(e):
            continue
        _ready(e)
        listed = setup.listing(e, setup.home_path(e))["schedules"]
        if any(j.get("before") for j in listed):
            _say_before(e, point, now)
        _say_held(e, point, listed, now)
        jobs = []
        for j in listed:
            next_at = _when(j.get("next"))
            if j.get("enabled") and not j.get("waits") and next_at is not None and next_at <= now:
                jobs.append(j)
        if jobs:
            out.append((e, point, jobs))
    return out


# Makes what the runs on no project see of a home whose projects are apart now (harness.entries.project_homes), while
#   there is something from before, and those on each project a job was set on then: the jobs go on there.
def _ready(entry) -> None:
    from harness.entries import project_homes, setup

    home = setup.home_path(entry)
    names = [n for n, _at in project_homes.views(entry, home)] if home is not None else []
    if project_homes.EARLIER not in names or not setup._installed(entry):
        return
    [old] = setup._for_each(entry, [(project_homes.EARLIER, home)], "listing", lambda at: setup._listing_of(entry, at))
    for name in {project_names.NONE, *setup._set_on(entry, old["schedules"]).values()}.difference(names):
        project_homes.given(entry, name)


# Says once that jobs of ``entry``'s, started by its entry point ``point``, wait with what it kept before each project had its
#   own (setup._jobs_once).
def _say_before(entry, point: str, now: float) -> None:
    from harness.entries import services

    with services._LOCK:
        doc = services._load(entry.id, point)
        if not doc.get("before_said"):
            doc["before_said"] = True
            services._event(doc, "skipped", saying(
                "{name}'s scheduled jobs wait for you: they were set before each project had its own of what it keeps, and a "
                "run on any of your projects may have changed them. Turn them on in its Setup.",
                name=services.short_name(entry)), "", now)
            services._save(entry.id, point, doc)


# Says of each of ``jobs``, those of ``entry``, that waits for the person and would have started at its time but for that
#   (its adapter's "held"), that it did not: once while it waits.
def _say_held(entry, point: str, jobs: list, now: float) -> None:
    from harness.entries import services

    held = {str(j.get("id") or ""): j for j in jobs if j.get("waits") and j.get("held")}
    with services._LOCK:
        doc = services._load(entry.id, point)
        had = dict.fromkeys(i for i in doc.get("held") or () if i in held)
        new = [i for i, j in held.items() if i not in had and (at := _when(j.get("next"))) is not None and at <= now]
        for i in new:
            services._event(doc, "skipped", saying(
                "{name}'s scheduled job \u201c{job}\u201d did not start: it waits for you. Read what it does now, and turn it "
                "on in its Setup.", name=services.short_name(entry), job=str(held[i].get("name") or i)[:120]), "", now)
        if [*had, *new] != (doc.get("held") or []):
            services._save(entry.id, point, {**doc, "held": [*had, *new]})


# Returns: The connection reference an unattended run of ``entry_id`` starts on: the first one
#   its start form says works now, or "" for none.
def _model_for(state, entry_id: str) -> str:
    from harness.ui import host_runs

    status, form = host_runs.start_form(state, entry_id)
    if status != 200:
        return ""
    return next((c["ref"] for c in form.get("connections") or () if c.get("works")), "")


# Returns: Time ``ts`` (a Unix time) as a person reads it, in this computer's time zone: "today
#   14:30", "tomorrow 09:00", "Mon 09:00" within a week, else "3 Dec 09:00"; "" for none.
def plain_time(ts, now: float | None = None) -> str:
    if ts is None:
        return ""
    now = time.time() if now is None else now
    try:
        t = datetime.fromtimestamp(float(ts))
    except (OverflowError, OSError, ValueError):
        return ""
    today = datetime.fromtimestamp(now).date()
    days = (t.date() - today).days
    hm = t.strftime("%H:%M")
    if days == 0:
        return f"today {hm}"
    if days == 1:
        return f"tomorrow {hm}"
    if days == -1:
        return f"yesterday {hm}"
    if 1 < days < 7:
        return f"{t.strftime('%a')} {hm}"
    return f"{t.day} {t.strftime('%b')} {hm}"


# Starts a run for each entry with a job due now (one per entry and due time: the request id
# names them, so a second tick starts nothing new for the same time), on what is left of its
# scheduled jobs' own spending limit (harness.entries.services.choice: across their runs; at
# the limit nothing starts, and it says so once, in its Setup and a corner notification). A job
# skipped because no connection can run it is said the same way ("Skipped at 09:00: no
# connection can run it"). A run paused at that limit goes on once the person raises it.
# Returns: [(entry id, run id or "", why not)] for each entry with due jobs.
def tick(state, now: float | None = None) -> list[tuple[str, str, str]]:
    from harness.entries import services

    now = time.time() if now is None else now
    out = []
    # (Also a custom entry's run that began before the Experiments were turned off: it ends as it would.)
    for e, point in services.background(hidden=True):
        if getattr(point, "scheduled", False):
            with services._LOCK:
                doc = services._load(e.id, point.id)
                _follow(state, e, point.id, doc, now)
                services._save(e.id, point.id, doc)
    for e, point, jobs in due(now):
        with services._LOCK:
            doc = services._load(e.id, point)
            got = _start(state, e, point, jobs, doc, now)
            services._save(e.id, point, doc)
        out.append(got)
    return out


# Keeps what its scheduled runs spent up to date, says once when one paused at its limit, and
# lets that one go on when the limit was raised.
def _follow(state, e, point: str, doc: dict, now: float) -> None:
    from harness.entries import services
    from harness.ui import host_runs

    for run in doc["runs"][-5:]:
        d = services._describe(state, run)
        if d is not None and d.get("spent_usd") is not None:
            doc["spent"][run] = d["spent_usd"]
        if not services._at_limit(d):
            continue
        want = services.choice(e.id, point)
        left = round(want["max_usd"] - services._spent(doc), 2)
        if doc.get("limit_said") != run:
            doc["limit_said"] = run
            services._event(doc, "limit", saying(
                "{name}'s scheduled jobs paused at their ${limit} spending limit. Raise it on its "
                "page to let them run.", name=services.short_name(e),
                limit=f"{want['max_usd']:.2f}"), run, now)
        if left >= 0.01:
            code, _got = host_runs.resume(state, run, {
                "max_usd": round(float(d.get("spent_usd") or 0) + left, 2)})
            if code < 300:
                doc["limit_said"] = ""


# Returns: What the run a job goes on from (``run_id``, a run of entry ``entry_id``) worked on: the
#   project's folder, where the person said it was moved to if they did, "" for none, or None when that folder is
#   gone, or another project is there now. Read from that run's own record: an adapter names a run, never a folder.
# Errors: harness.entries.project_names.NoteUnread.
def works_on(state, entry_id: str, run_id: str) -> Path | str | None:
    from harness.host import runs
    from harness.ui import host_runs

    if not run_id or run_id != Path(run_id).name:
        return ""
    folder = host_runs.root_of(state) / run_id
    nodes = (host_runs._read(folder / "host" / "workflow.json") or {}).get("nodes")
    if not any(isinstance(n, dict) and n.get("entry") == entry_id for n in nodes or ()):
        return ""
    return project_names.now_in({"repo": (runs.describe(folder) or {}).get("repo"),
                                 **(host_runs._read(folder / "host" / "run.json") or {})})


# Returns: (the due jobs one run does, soonest first: those that go on from no run together, one
#   that does by itself; what that run's start is given for it). A job whose project is gone is
#   passed over, said once. Of an entry that keeps each project's things apart, one run does one
#   project's jobs, with what it keeps for that project ("kept_for", setup.listing's).
def _group(state, e, jobs: list, doc: dict, now: float) -> tuple[list, dict]:
    from harness.entries import services

    alone = sorted((j for j in jobs if isinstance(j.get("run"), dict)), key=_soonest)
    rest = [j for j in jobs if not isinstance(j.get("run"), dict)]
    then = min(rest, key=_soonest) if rest else None
    due = {j.get("id") for j in alone}
    said, places = dict.fromkeys(i for i in doc.get("gone") or () if i in due), {}
    try:
        for first in alone:
            if then is not None and _soonest(then) <= _soonest(first):
                break
            whose, run = first.get("kept_for"), str(first["run"].get("from") or "")
            if run not in places:
                places[run] = works_on(state, e.id, run)
            where = places[run]
            if where and whose and project_names.named(where) != whose:
                # (It says it goes on from a run on another project than the one it was set in.)
                where = None
            if where is not None:
                return [first], {"task": str(first["run"].get("task") or ""),
                                 # (What the run that set it may not change, this one may not either.)
                                 **({"works_on": "project", "on": where, "from_run": run} if where
                                    else _kept_for(whose))}
            if first.get("id") not in said:
                said[first.get("id")] = None
                services._event(doc, "skipped", saying(
                    "{name}'s scheduled job \u201c{job}\u201d did not start: the project it was set in is no "
                    "longer where it was.", name=services.short_name(e),
                    job=str(first.get("name") or first.get("id"))[:120]), "", now)
    finally:
        doc["gone"] = list(said)
    if then is None:
        return [], {}
    whose = then.get("kept_for")
    return [j for j in rest if j.get("kept_for") == whose], _kept_for(whose)


# Returns: What a run's start is given to do the jobs kept for project ``whose`` (None or "": nothing).
def _kept_for(whose: str | None) -> dict:
    return {"kept_for": project_names.KeptFor(whose)} if whose and whose != project_names.NONE else {}


# Tells an adapter that keeps its jobs' times with Haskap's help (its runner's home_job_started: a job
# that no program of its own moves on) that ``jobs`` were started as run ``run``.
def _say_started(entry, jobs: list, run: str) -> None:
    from harness.entries import setup

    fn = getattr(setup._adapter_module(entry), "home_job_started", None)
    for j in jobs if fn is not None else ():
        fn(*setup._place_of(entry, str(j.get("id") or "")), run)


# Returns: What sorts ``job`` by its next time.
def _soonest(job: dict) -> tuple:
    t = _when(job.get("next"))
    return (float("inf") if t is None else t, str(job.get("next")))


def _start(state, e, point: str, jobs: list, doc: dict, now: float) -> tuple[str, str, str]:
    from harness.entries import services
    from harness.ui import host_runs

    # One scheduled run at a time: a second would be given all that is left of the one
    # limit while the first still spends from it. The job stays due and goes in the next run.
    if any((services._describe(state, r) or {}).get("state") == "running"
           for r in doc["runs"][-5:]):
        return (e.id, "", "an earlier scheduled run is still going")
    name = services.short_name(e)
    try:
        jobs, given = _group(state, e, jobs, doc, now)
    except project_names.NoteUnread as exc:
        first = min(jobs, key=_soonest).get("next")
        if doc.get("skipped_for") != str(first):
            doc["skipped_for"] = str(first)
            services._event(doc, "skipped", saying("Skipped at {at}: {why}", why=exc.say,
                                                   at=plain_time(_when(first), now).split(" ")[-1] or str(first)), "", now)
        return (e.id, "", "nobody can tell which project is in which folder")
    if not jobs:
        return (e.id, "", "what its due jobs work on is gone")
    earliest = min(jobs, key=_soonest)
    first_at = _when(earliest.get("next"))
    first = str(earliest.get("next"))
    at = plain_time(first_at, now).split(" ")[-1] or first
    want = services.choice(e.id, point)
    left = round(want["max_usd"] - services._spent(doc), 2)
    if left < 0.01:
        if doc.get("skipped_for") != first:
            doc["skipped_for"] = first
            services._event(doc, "skipped", saying(
                "Skipped at {at}: {name}'s scheduled jobs reached their ${limit} spending limit. "
                "Raise it on its page.", at=at, name=name, limit=f"{want['max_usd']:.2f}"),
                "", now)
        return (e.id, "", "its scheduled jobs reached their spending limit")
    model = _model_for(state, e.id)
    if not model:
        if doc.get("skipped_for") != first:
            doc["skipped_for"] = first
            services._event(doc, "skipped", saying(
                "Skipped at {at}: no connection can run {name}'s scheduled jobs. Connect one in "
                "Settings, Models.", at=at, name=name), "", now)
        return (e.id, "", "no connection it works on can run it now")
    asked = f"schedule-{e.id}-{first}" + (f"-{earliest.get('id')}" if given else "")
    if len(asked) > 128:
        # (A start is known by its first 128 letters: two jobs with long names are not one.)
        asked = f"schedule-{e.id}-"[:63] + "-" + hashlib.sha256(asked.encode("utf-8", "replace")).hexdigest()
    status, got = host_runs.start(state, e.id, {
        "entry_point": point, "model": model, "works_on": "nothing", "purpose": "scheduled",
        "max_usd": left, **given, "request_id": asked})
    run = str(got.get("run_id") or "")
    if status in (200, 202) and run and not got.get("repeated"):
        doc["runs"].append(run)
        doc["spent"][run] = 0.0
        doc["skipped_for"] = ""
    if status in (200, 202) and run:
        _say_started(e, jobs, run)
    elif status not in (200, 202) and doc.get("skipped_for") != first:
        doc["skipped_for"] = first
        services._event(doc, "skipped", saying(
            "Skipped at {at}: {why}", at=at,
            why=got.get("error_en") or got.get("error") or status), "", now)
    return (e.id, run, "" if status in (200, 202) else str(got.get("error") or status))


# Returns: Entry ``entry``'s scheduled jobs as its Setup shows them: [{"id", "name" (its own,
#   or what it does), "when" (its schedule in its words), "next" ("tomorrow 09:00"), "on",
#   "added" ("Added by Hermes from Telegram during its run of 3 Dec 09:12"), "last" (how its
#   last run went), "waits" (why it waits for the person, "" for one that does not), "unknown" (what of it Haskap cannot
#   tell, in words), "changed" (when it was changed, and what it did before and does now, "" for one that was not), "shows" (what it does
#   then: {"starts", "says" (its adapter's texts, as they are), "notes" (sentences)}), "seen" (what turning it
#   on names)}], with its scheduled entry point's {"max_usd", "spent_usd", "events"} as
#   "limit", and a sentence for each job that was taken away as "taken". What changed is its adapter's to say
#   (home_jobs_changed).
def jobs_view(state, entry) -> dict:
    from harness.entries import services, setup

    home = setup.home_path(entry)
    rows = _every_job(entry, home) if home is not None else []
    point = next((p for p in entry.manifest.entry_points if getattr(p, "scheduled", False)),
                 None)
    name = services.short_name(entry)
    runs = _entry_runs(state, entry.id)
    changed, taken = _changed(entry, home)
    out = []
    for j in rows:
        jid = str(j.get("id") or "")
        on = j.get("enabled", True) is not False and not j.get("waits")
        made = _when(j.get("created_at"))
        origin = j.get("origin") if isinstance(j.get("origin"), dict) else {}
        where = str(origin.get("platform") or origin.get("source") or "").strip()
        during = next((r for r in runs if r["start"] <= (made or 0) <= r["end"]), None)
        added = f"Added by {name}" + (f" from {where.title()}" if where else "") + (
            f" during its run of {plain_time(during['start'])}" if during else (
                f" {plain_time(made)}" if made else ""))
        last = str(j.get("last_status") or "")
        out.append({"id": jid, "name": str(j.get("name") or j.get("prompt") or jid)[:120],
                    "when": _schedule_words(j), "on": on,
                    "next": plain_time(_when(j.get("next_run_at"))) if on else "",
                    "added": added + "." + _with_before(j, name), "waits": _waits(j), "unknown": _unknown(j),
                    "changed": changed.get(jid, ""),
                    "shows": _shows(j, name), "seen": str(j.get("does") or ""),
                    "last": (f"Last ran {plain_time(_when(j.get('last_run_at')))}"
                             + (f": {last}" if last else "") + ".") if j.get("last_run_at")
                    else ""})
    limit = {}
    if point is not None:
        with services._LOCK:
            doc = services._load(entry.id, point.id)
        want = services.choice(entry.id, point.id)
        limit = {"point": point.id, "max_usd": want["max_usd"],
                 "spent_usd": services._spent(doc),
                 "events": list(reversed(doc["events"][-5:]))}
    return {"jobs": out, "limit": limit, "taken": taken}


# Returns: ({a job's id: a sentence on when it was changed, and what it did before and does now}, a sentence for each job
#   that was taken away) of entry ``entry``, by its adapter's home_jobs_changed.
def _changed(entry, home) -> tuple[dict[str, str], list[str]]:
    from harness.entries import setup
    from harness.ui.words import tr

    fn = getattr(setup._adapter_module(entry), "home_jobs_changed", None) if home is not None else None
    try:
        got = fn(home) if fn is not None else {}
    except (OSError, ValueError):
        got = {}
    return {i: tr("Changed {when}. Before: {before}. Now: {now}.", when=plain_time(c["at"]), before=c["before"], now=c["now"])
            for i, c in (got.get("changed") or {}).items()}, [
        tr("The job \u201c{job}\u201d was taken away {when}. It was: {before}.", job=c["name"], when=plain_time(c["at"]),
           before=c["before"]) for c in reversed(got.get("taken") or [])]


# Returns: Why job ``j`` waits for the person, in words, "" for one that does not.
def _waits(j: dict) -> str:
    from harness.ui.words import tr

    why = j.get("waits")
    if why == "changed":
        out = tr("This job was changed since you last saw it, so it starts only once you turn it on.")
        rows = [r for r in j.get("why") or () if isinstance(r, dict)]
        files = [str(r.get("file") or "") or tr("when it runs or what it is given") for r in rows]
        if files:
            out += " " + tr("Changed: {what}.", what=", ".join(files))
        if own := [str(r.get("file") or "") for r in rows if r.get("own")]:
            out += " " + tr("Its own run wrote {files}. A job goes on by itself only after writing a file that just its "
                            "instructions name and that no command starts or loads, and Haskap is not sure of this one.",
                            files=", ".join(own))
        return out
    if why == "several":
        return tr("Runs on several projects were going when this job was set, so it starts only once you turn it on.")
    if why == "project":
        return tr("Haskap does not know which project this job was set in, so it starts only once you turn it on, and "
                  "then on no project.")
    return ""


# Returns: What job ``j`` names that Haskap cannot tell (its adapter's "unknown"), in words, "" for nothing.
def _unknown(j: dict) -> str:
    from harness.ui.words import tr

    found = j.get("unknown")
    if not isinstance(found, list) or not found:
        return ""
    return tr("It names files in a way Haskap cannot read ({what}), so Haskap does not see when a run changes them.",
              what=", ".join(str(x) for x in found))


# Returns: What job ``j`` of ``name``'s that waits is shown to do (its adapter's "shows"), {} for one that does not wait.
def _shows(j: dict, name: str) -> dict:
    from harness.ui.words import tr

    got = j.get("shows")
    if not j.get("waits") or not isinstance(got, dict):
        return {}
    notes = [tr("This is not all of it: {n} more characters are not shown here.", n=got["more"])] if got.get("more") else []
    if got.get("nested"):
        notes.append(tr("{name} does only what stands under \u201crecipe:\u201d in it.", name=name))
    if got.get("whole"):
        notes.append(tr("Haskap cannot tell all that it starts, so read the whole of it."))
    return {"starts": str(got.get("starts") or ""), "says": str(got.get("says") or ""), "notes": notes}


# Returns: What is said of job ``j`` of ``name`` when it waits with what was kept before each project had its own, "" else.
def _with_before(j: dict, name: str) -> str:
    from harness.ui.words import tr

    if "before" not in j:
        return ""
    project = str(j["id"]).partition(":")[0]
    if project == project_names.NONE:
        return " " + tr("It was set before each project had its own of what {name} keeps, so it waits for you. Turning it on "
                        "gives {name}\u2019s runs on no project all it had kept until then, its other jobs from then too. A "
                        "run on any of your projects may have written that.", name=name)
    return " " + tr("It was set before each project had its own of what {name} keeps, so it waits for you. Turning it on "
                    "gives {name}\u2019s runs on the project {project} all it had kept until then, its other jobs from then "
                    "too. A run on any of your projects may have written that.", name=name,
                    project=project.rpartition("-")[0])


# Returns: Entry ``entry``'s jobs in its home ``home``, those of each project it keeps apart together, by the ids
#   setup.listing gives them.
def _every_job(entry, home) -> list[dict]:
    from harness.entries import setup

    views = setup._views(entry, home)
    if len(views) == 1 and not views[0][0]:
        return _jobs(entry, home)
    got = setup._for_each(entry, views, "jobs", lambda at: {"schedules": _jobs(entry, at)})
    return [{**j, "id": f"{name}:{j.get('id') or ''}"}
            for name, one in setup._jobs_once(entry, views, got) for j in one["schedules"]]


# Returns: Entry ``entry``'s jobs in its home: its adapter's own list (home_jobs), else the jobs file
#   Hermes Agent keeps.
def _jobs(entry, home) -> list[dict]:
    import json

    from adapters._shared.injail import plain_file
    from harness.entries import setup

    fn = getattr(setup._adapter_module(entry), "home_jobs", None)
    if fn is not None:
        return setup.plain_jobs(entry, fn(home))
    try:
        data = json.loads(plain_file.read_text(home / "cron" / "jobs.json", within=home))
    except (OSError, ValueError):
        return []
    jobs = data.get("jobs") if isinstance(data, dict) else data
    return setup.plain_jobs(entry, jobs)


def _schedule_words(j: dict) -> str:
    s = j.get("schedule")
    if isinstance(s, dict):
        return str(s.get("display") or j.get("schedule_display") or s.get("expr") or "")
    return str(j.get("schedule_display") or s or "")


# Returns: Entry ``entry_id``'s runs as windows: [{"run_id", "start", "end"}] (Unix times).
def _entry_runs(state, entry_id: str) -> list[dict]:
    from harness.host import runs
    from harness.ui import host_runs

    out = []
    try:
        listed = runs.list_runs(host_runs.root_of(state))[:200]
    except Exception:  # noqa: BLE001 - no runs folder: none
        return out
    for r in listed:
        node = host_runs._entry_node(host_runs._read(Path(r["folder"]) / "host" / "workflow.json"))
        if node.get("entry") != entry_id:
            continue
        start = _when(r.get("started"))
        if start is None:
            continue
        end = time.time() if r.get("state") == "running" else _when(
            (r.get("status") or {}).get("at")) or start + 86400
        out.append({"run_id": r["run_id"], "start": start, "end": end})
    return out


# Turns job ``job_id`` of entry ``entry``'s scheduled jobs off or on, through its adapter
# (its runner's home_turn_job: in its own jobs file under its own lock, as its own pause and
# resume do). Turning on one that waits with what was kept before each project had its own (setup._jobs_once) is the
# person's yes to that. ``seen``: what the person was shown of it (jobs_view's "seen"), for an adapter that says so.
# Returns: Its name.  Errors: ValueError for a job it does not have, and for one that is no longer as they saw it.
def turn_job(entry, job_id: str, on: bool, seen: str = "") -> str:
    from harness.entries import project_homes, setup

    home = setup.home_path(entry)
    fn = getattr(setup._adapter_module(entry), "home_turn_job", None) if home else None
    if fn is None:
        raise EntryRefused("it keeps no scheduled jobs here")
    if on and any(j["id"] == job_id and "before" in j for j in _every_job(entry, home)):
        project_homes.use(entry, job_id.partition(":")[0])
    said = [str(seen or "")] if "seen" in inspect.signature(fn).parameters else []
    return str(fn(*setup._place_of(entry, str(job_id or "")), bool(on), *said))
