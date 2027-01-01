# harness/ui/step_details.py
# Purpose: What a step of a run's live graph shows when it is clicked (page/graph.js's details
#   panel), for each step of a host run's workflow that runs a catalog entry, an entry's
#   extracted agent or a host agent's turn: its state and time, with how long it usually takes
#   (Haskap's estimate of it, else your past runs of the same entry point, else its manifest's
#   measured usage: harness.host.step_time); the machine it runs on; its agent, its model and the connection paying for it;
#   what it spent (dollars billed, its requests, and how much of the plan's usage limit is used
#   where the provider reported it); the pinned tool doing the work and its progress; what it
#   takes and what it makes; and why a setting is what it is when one of your standing requests
#   ("you asked on <date>") or Spread models chose it, from the conversation's ledger
#   (harness.haskap_agents.ledger). Read from the run's own records and Haskap's local files
#   only: nothing is sent anywhere and no provider is asked.
# Used by: harness.ui.host_runs (run_graph: GET /api/entry-runs/<id>/graph), harness.ui.plan_runs
#   (model_name, for the plan card's steps),
#   tests/ui/test_step_details.py.
#
# Each step's card gains "start", "end", "elapsed_s" and (known) "seconds", as in its "details":
#   {"node", "name", "kind" (entry | extracted | agent), "state" (the step's), "start", "end",
#    "elapsed_s", "usual": {"seconds", "basis" ("Haskap's estimate" | "your runs" |
#    "Haskap's tests"), "runs"} | null,
#    "machine": {"id", "name"}, "asked": [{"id", "text", "said" (YYYY-MM-DD)}] (the standing
#    requests that decided where it runs), "agent", "model": {"ref", "name"} | {},
#    "connection": {"id", "name"} | {}, "model_why" (Spread's reason, "" when Spread did not
#    choose it), "spread",
#    "calls_model", "billing" ("plan" | "api" | ""), "requests", "usd",
#    "limit": {"percent", "window"} | null (only while it works: a finished step keeps its own
#    numbers), "using": {"name", "version", "progress", "now"} | null,
#    "makes": [{"name", "made", "in_progress", "count", "expected"}]}
#   and its "takes" are added to (your request, what the steps it uses made).

from __future__ import annotations

import threading
import time
from pathlib import Path

from harness.platform import native
from harness.ui.words import _WORDS, N_, tr

# What a step's details are said with (harness/platform/shared/native/src/ui/step_details.rs, which puts them on the
# cards of a run's graph; what things are called is said here).
DETAIL_WORDS = {
    # What its tool does now.
    "now_search": N_("searching the web"),
    "now_fetch": N_("reading a web page"),
    "now_browser": N_("using its browser"),
    "now_tool": N_("running {tool}"),
    # How far it is.
    "made_of": N_("{count} of {expected} {name} made"),
    "steps_now": N_("{done} of {total} steps done, now {step}"),
    "steps_done": N_("{done} of {total} steps done"),
    "agent_from": N_("{agent}, from {name}"),
    # What it takes.
    "your_request": N_("Your request"),
    "what_made": N_("What “{name}” made"),
}
DETAILS = native.part("step_details").Details(native.part("words").Sentences(DETAIL_WORDS, _WORDS))
# How long a plan's usage reading is kept before it is read again.
LIMIT_TTL_S = 10.0

_LOCK = threading.Lock()
# Connection -> (when read, its plan limit).
_LIMITS: dict[str, tuple[float, dict | None]] = {}


# ------------------------------------------------------------------ what it spent

# Returns: {node: {"requests", "usd" (None when no request had a price)}} of run ``folder``'s
#   steps: every request sent on the calls their entry runs were given (its own and its
#   commands' safety checks), over every time the step ran.
def spend(folder: Path, runs: dict[str, list[dict]]) -> dict[str, dict]:
    from harness.host import estimate

    return estimate.spent_on(Path(folder), {node: [g for r in rs for g in r["grants"]] for node, rs in runs.items()})


# Returns: The usage readings of connection ``route`` Haskap keeps, as Settings, Models shows
#   them (harness.providers.quota's last read, and the windows its runtime reported with
#   Haskap's last request): [(read at, windows)], stale ones left out. Local files only.
def _limit_readings(route: str) -> list[tuple[float, list[dict]]]:
    from harness.providers import quota, usage_windows

    out = []
    if route in quota.ROUTES:
        r = quota.reading(route)
        if r.get("read_at") and not r.get("stale"):
            out.append((float(r["read_at"]), list(r.get("windows") or [])))
    if route in usage_windows.REPORTED_BY:
        rep = usage_windows.reported(route)
        if rep.get("source") == "provider" and rep.get("read_at") and not rep.get("stale"):
            out.append((float(rep["read_at"]), list(rep.get("windows") or [])))
    return out


# Returns: How much of connection ``route``'s plan usage limit is used, from its newest reading
#   that is not stale: {"percent", "window" (its name: "5-hour window")} of the window most used;
#   None when Haskap knows none. Read again at most every LIMIT_TTL_S.
def plan_limit(route: str) -> dict | None:
    if not route:
        return None
    with _LOCK:
        hit = _LIMITS.get(route)
    if hit is not None and time.monotonic() - hit[0] < LIMIT_TTL_S:
        return hit[1]
    got = None
    try:
        readings = _limit_readings(route)
    except Exception:  # noqa: BLE001 - a reading that cannot be had is not known
        readings = []
    if readings:
        windows = [w for w in max(readings, key=lambda x: x[0])[1]
                   if isinstance(w.get("used_percent"), int | float)
                   and not isinstance(w.get("used_percent"), bool)
                   and not w.get("reset_passed")]
        if windows:
            w = max(windows, key=lambda x: float(x["used_percent"]))
            got = {"percent": round(float(w["used_percent"])), "window": str(w.get("name") or "")}
    with _LOCK:
        _LIMITS[route] = (time.monotonic(), got)
    return got


# ------------------------------------------------------------------ words

# Returns: What machine ``mid`` is called: "This computer" for this computer, "This computer
#   (Incus)" for its Incus, else its label on Settings, Machines (its id when it has none).
def machine_name(mid: str) -> str:
    if not mid or mid == "local":
        return tr("This computer")
    try:
        from harness.machines import registry

        if mid == registry.LOCAL_ID:
            return tr("This computer (Incus)")
        found = next((m for m in registry.load() if m.get("id") == mid), None)
    except Exception:  # noqa: BLE001 - unreadable settings: its id is shown
        found = None
    return str((found or {}).get("label") or mid)


# Returns: What model reference ``ref`` ("route/model") is called ("Opus 5.5").
def model_name(ref: str) -> str:
    from harness import providers

    try:
        from harness.haskap_agents import spread

        name = spread.name_of(ref)
    except Exception:  # noqa: BLE001 - its id made readable
        name = ""
    if name and name != ref:
        return name
    from harness.ui import model_picker

    return model_picker.pretty(providers.split(ref)[1] or ref)


# Returns: The connection ``route`` as a person names it ("Claude subscription").
def connection_name(route: str) -> str:
    from harness.ui import troubleshooting

    return troubleshooting.connection_of(route)


# Returns: The connection's billing: "plan" (no price per request), "api" (per token) or "".
def billing(ref: str) -> str:
    from harness.host import estimate

    return estimate.billing_of(ref) if ref else ""


# ------------------------------------------------------------------ the steps

def _manifest(entry: str):
    if not entry:
        return None
    try:
        from harness.entries import registry

        e = registry.get(entry)
    except ValueError:
        e = None
    return e.manifest if e is not None else None


# Returns: The plan steps of conversation ``cid``'s ledger, by the node each runs as (the
#   plan's own workflow), and by entry for an entry only one step runs (Haskap's own workflow).
def ledger_steps(cid: str) -> dict[str, dict]:
    if not cid:
        return {}
    try:
        from harness.haskap_agents import ledger, planner

        steps = (ledger.of(cid).get("plan") or {}).get("steps") or []
        out = {}
        entries: dict[str, list[dict]] = {}
        for p in steps:
            out[planner._nid(p)] = p
            entries.setdefault(p.get("entry") or "", []).append(p)
        for entry, ps in entries.items():
            if entry and len(ps) == 1:
                out.setdefault("entry:" + entry, ps[0])
        return out
    except Exception:  # noqa: BLE001 - the ledger is Haskap's notes, never the graph's
        return {}


__all__ = ("DETAILS", "billing", "connection_name", "ledger_steps", "machine_name", "model_name",
           "plan_limit", "spend")
