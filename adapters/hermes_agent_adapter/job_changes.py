# adapters/hermes_agent_adapter/job_changes.py
# Purpose: Says which of Hermes Agent's scheduled jobs were set, changed or taken away, each with when it runs and what it
#   does before and now. Its jobs file is in the home that every run writes in, whatever project it is on, and a job
#   starts by itself: nothing is held back, but no change goes unsaid. Said twice:
#   * at a run's end (ended), against what stood there as the run began, kept in its scratch where its jail cannot write;
#   * on its page (told), against what Haskap saw at its last look (look: each minute, and around what the person does
#     there), noted beside the home, where no run writes.
# Used by: adapters/hermes_agent_adapter/runner.py, kept.py, tests/entries/test_hermes_agent_jobs.py.

from __future__ import annotations

import json
import time
from pathlib import Path

from adapters._shared.injail import plain_file
from adapters.hermes_agent_adapter import added
from harness.runtime import anchored

# What stood there as the run began, in its scratch (sealed); what Haskap saw last, beside the home: {"jobs": {id: {"name",
# "words", "over"}}, "changed": {id: {"at", "before", "now"}}, "taken": [{"name", "at", "before"}]}.
BEGAN, SEEN = "cron-began.json", "cron-seen.json"
# How many of those taken away its page names, the last ones; how many a run's end names; and how much of a job's text is
# shown at once.
TAKEN, NAMED, SHOWN = 20, 50, 300
# What of a job moves on by itself as it runs (the pinned source's cron/jobs.py); the words begin with its time and prompt.
_MOVES = frozenset((
    "id", "name", "schedule", "schedule_display", "prompt", "enabled", "state", "paused_at", "paused_reason", "created_at",
    "next_run_at", "failure_streak", "monitor_state", "skill", "run_claim", "fire_claim", "pending_slot", "manual_run_at",
    "manual_run_restore_at", "preflight_alerted", "canonical_completions", "repeat"))


# Returns: The jobs in home ``home``, by id: {"name", "words" (all of what it does, when, and whether it is off), "over"
#   (whether it has run for the last time)}.
def now(home: Path) -> dict[str, dict]:
    from adapters.hermes_agent_adapter import kept

    _data, rows = kept._jobs_doc(home)
    return {str(j["id"]): {"name": _line(j.get("name") or j["id"])[:80], "words": _words(j),
                           "over": j.get("state") == "completed"} for j in rows if j.get("id")}


def _line(text) -> str:
    return "".join(c if c.isprintable() else " " for c in str(text)).strip()


def _words(job: dict) -> str:
    schedule = job.get("schedule")
    when = (schedule.get("display") or schedule.get("expr") if isinstance(schedule, dict) else schedule) or ""
    off = job.get("enabled", True) is False and job.get("state") != "completed"
    repeat = job.get("repeat")
    more = {k: v for k, v in job.items() if k not in _MOVES and not k.startswith("last_") and v not in (None, "", [], {}, False)}
    if isinstance(repeat, dict) and repeat.get("times"):
        more["times"] = repeat["times"]
    if isinstance(schedule, dict) and schedule.get("expr") and schedule["expr"] != when:
        more["cron"] = schedule["expr"]
    said = [f"{when}{', turned off' if off else ''}: {job.get('prompt') or ''}".strip(),
            *(f"{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, sort_keys=True)}"
              for k, v in sorted(more.items()))]
    return _line("; ".join(said))


# Returns: (``before``, ``now``) as they are shown, each cut, with the first place where they differ in both.
def _shown(before: str, after: str = "") -> tuple[str, str]:
    at = next((i for i, (a, b) in enumerate(zip(before, after, strict=False)) if a != b), min(len(before), len(after)))
    start = max(0, at - 80) if after and at > SHOWN // 2 else 0

    def cut(text: str) -> str:
        part = text[start:start + SHOWN]
        return ("\u2026" if start else "") + part + ("\u2026" if start + SHOWN < len(text) else "")

    return cut(before), cut(after)


# Notes in the run's folder ``scratch`` which jobs there are as it begins; started again, it began when it did first.
def begins(home: Path, scratch: Path) -> None:
    if anchored.read_bytes(scratch, BEGAN) is None:
        anchored.put_bytes(scratch, BEGAN, json.dumps(now(home)).encode(), mode=0o600)


# Returns: A sentence for each job that was set, changed or taken away since the run with folder ``scratch`` began.
def ended(home: Path, scratch: Path) -> list[str]:
    try:
        had = json.loads(anchored.read_bytes(scratch, BEGAN) or b"null")
    except (OSError, ValueError):
        return []
    if not isinstance(had, dict):
        return []
    have, said = now(home), []
    for jid, job in have.items():
        of = f"Its scheduled job \u201c{job['name']}\u201d was"
        if jid not in had:
            said.append(f"{of} set during this run: {_shown(job['words'])[0]}.")
        elif had[jid]["words"] != job["words"]:
            old, new = _shown(had[jid]["words"], job["words"])
            said.append(f"{of} changed during this run. Before: {old}. Now: {new}.")
    said += [f"Its scheduled job \u201c{job['name']}\u201d was taken away during this run. It was: "
             f"{_shown(job['words'])[0]}." for jid, job in had.items() if jid not in have and not job["over"]]
    more = len(said) - NAMED
    if more > 0:
        said = [*said[:NAMED], f"{more} more of its scheduled jobs were set, changed or taken away during this run: see its Setup."]
    return said


# Looks at the jobs in ``home`` and notes what changed since the last look. ``person``: what changed is the person's own doing.
# Returns: What is noted.  Errors: OSError where nothing can be noted beside the home.
def look(home: Path, person: bool = False) -> dict:
    beside = added.programs(home)
    with added._locked(home):
        try:
            doc = json.loads(plain_file.read_bytes(beside / SEEN, within=beside, most=added.MOST * 8))
            had, changed, taken = dict(doc["jobs"]), dict(doc["changed"]), list(doc["taken"])
        except (OSError, ValueError, KeyError, TypeError):
            doc, had, changed, taken = None, {}, {}, []
        have, at = now(home), time.time()
        for jid in had if doc is not None else ():
            if jid not in have:
                changed.pop(jid, None)
                if not person and not had[jid]["over"]:
                    taken.append({"name": had[jid]["name"], "at": at, "before": _shown(had[jid]["words"])[0]})
            elif had[jid]["words"] != have[jid]["words"]:
                old, this = _shown(had[jid]["words"], have[jid]["words"])
                changed[jid] = {"at": at, "before": old, "now": this}
                if person:
                    del changed[jid]
        new = {"jobs": have, "changed": changed, "taken": taken[-TAKEN:]}
        if new != doc:
            anchored.put_bytes(beside, SEEN, json.dumps(new).encode(), mode=0o600)
    return new
