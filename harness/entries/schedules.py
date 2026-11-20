# harness/entries/schedules.py
# Purpose: Fires the scheduled jobs an installed catalog entry keeps in the home Haskap holds for it
#   (Hermes Agent's cron jobs): when one is due, Haskap starts a run of the entry's scheduled
#   entry point (`scheduled: true`, Hermes Agent's `cron`, which runs its own due jobs) as it
#   starts any run from the entry's page (harness.ui.host_runs.start): the same controls, a grant
#   of its own on a connection the entry works on, the default spending limit, recorded in the
#   runs list like any run. Which jobs are due, and each job's next time, are the entry's own
#   (its jobs file, which its run advances under its own lock), so a job fires once.
# Used by: harness.ui.server (UIState's run-control loop, every TICK_SECONDS),
#   tests/entries/test_entry_schedules.py.

from __future__ import annotations

import time
from datetime import datetime

# How often the run-control loop asks.
TICK_SECONDS = 60.0


# Returns: The Unix time ``value`` (an ISO 8601 text or a number) names, or None.
def _when(value) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


# Returns: [(entry, its scheduled entry point id, [the due jobs])] for every installed entry with
#   a scheduled entry point whose home holds an enabled job due at ``now``.
def due(now: float | None = None) -> list[tuple]:
    from harness.entries import registry, setup

    now = time.time() if now is None else now
    out = []
    for e in registry.entries().values():
        point = next((p.id for p in e.manifest.entry_points if getattr(p, "scheduled", False)),
                     None)
        if point is None or not e.manifest.sandbox.home:
            continue
        s = setup.setup_of(e)
        if s is None:
            continue
        jobs = [j for j in s["schedules"] if j.get("enabled")
                and (_when(j.get("next")) or float("inf")) <= now]
        if jobs:
            out.append((e, point, jobs))
    return out


# Returns: The connection reference an unattended run of ``entry_id`` starts on: the first one
#   its start form says works now, or "" for none.
def _model_for(state, entry_id: str) -> str:
    from harness.ui import host_runs

    status, form = host_runs.start_form(state, entry_id)
    if status != 200:
        return ""
    return next((c["ref"] for c in form.get("connections") or () if c.get("works")), "")


# Starts a run for each entry with a job due now (one per entry and due time: the request id
# names them, so a second tick starts nothing new for the same time).
# Returns: [(entry id, run id or "", why not)] for each entry with due jobs.
def tick(state, now: float | None = None) -> list[tuple[str, str, str]]:
    from harness.ui import host_runs

    out = []
    for e, point, jobs in due(now):
        model = _model_for(state, e.id)
        if not model:
            out.append((e.id, "", "no connection it works on can run it now"))
            continue
        first = min(str(j.get("next")) for j in jobs)
        status, got = host_runs.start(state, e.id, {
            "entry_point": point, "model": model, "works_on": "nothing",
            "request_id": f"schedule-{e.id}-{first}"[:128]})
        out.append((e.id, str(got.get("run_id") or ""),
                    "" if status in (200, 202) else str(got.get("error") or status)))
    return out
