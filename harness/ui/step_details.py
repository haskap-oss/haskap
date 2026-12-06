# harness/ui/step_details.py
# Purpose: What a step of a run's live graph shows when it is clicked (page/graph.js's details
#   panel), for each step of a host run's workflow that runs a catalog entry, an entry's
#   extracted agent or a host agent's turn: its state and time, with how long it usually takes
#   (your past runs of the same entry point, else the minutes its manifest's measured usage
#   records); the machine it runs on; its agent, its model and the connection paying for it;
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
# Each step card (the step's own card, and each card of its entry's own steps) gains "details":
#   {"node", "name", "kind" (entry | extracted | agent), "state" (the step's), "start", "end",
#    "elapsed_s", "usual": {"seconds", "basis" ("your runs" | "Haskap's tests"), "runs"} | null,
#    "machine": {"id", "name"}, "asked": [{"id", "text", "said" (YYYY-MM-DD)}] (the standing
#    requests that decided where it runs), "agent", "model": {"ref", "name"} | {},
#    "connection": {"id", "name"} | {}, "model_why" (Spread's reason, "" when Spread did not
#    choose it; "Spread off for this agent" when its agent's own pill is off), "spread",
#    "spread_off", "calls_model", "billing" ("plan" | "api" | ""), "requests", "usd",
#    "limit": {"percent", "window"} | null (only while it works: a finished step keeps its own
#    numbers), "using": {"name", "version", "progress", "now"} | null,
#    "makes": [{"name", "made", "in_progress", "count", "expected"}]}
#   and its "takes" are added to (your request, what the steps it uses made).

from __future__ import annotations

import contextlib
import statistics
import threading
import time
from datetime import datetime
from pathlib import Path

from harness.ui.words import tr

# The workflow nodes that are steps with details of their own.
STEP_KINDS = ("entry", "extracted", "agent")
# How long the past runs' times and a plan's usage reading are kept before they are read again.
USUAL_TTL_S = 30.0
LIMIT_TTL_S = 10.0
# The most past runs read for a usual time.
MAX_PAST = 300

_LOCK = threading.Lock()
# Past run folder -> (its audit's size and time, its completed steps' times).
_TIMES: dict[str, tuple[tuple, list[dict]]] = {}
# Host runs folder -> (when read, every completed step's time under it, by run).
_PAST: dict[str, tuple[float, list[tuple[str, list[dict]]]]] = {}
# Connection -> (when read, its plan limit).
_LIMITS: dict[str, tuple[float, dict | None]] = {}


def _jsonl(path: Path) -> list[dict]:
    from harness.host import estimate

    return estimate._jsonl(Path(path))


# Returns: Epoch seconds of ISO time ``iso``, or None.
def _epoch(iso) -> float | None:
    try:
        return datetime.fromisoformat(str(iso)).timestamp()
    except ValueError:
        return None


# Returns: Each step's entry runs in run records ``audit``, by its node, oldest first: [{"start",
#   "end", "status", "entry", "entry_point", "model", "machine", "grants"}].
def runs_by_node(audit: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for r in audit:
        ev, node = r.get("event"), str(r.get("state") or "")
        if ev == "adapter_started":
            grants = [str(r.get("grant_id") or "")] + [
                str(c.get("grant_id") or "") for c in r.get("connections") or ()
                if isinstance(c, dict)]
            out.setdefault(node, []).append({
                "start": str(r.get("ts") or ""), "end": "", "status": "",
                "entry": str(r.get("entry_id") or ""),
                "entry_point": str(r.get("entry_point") or ""),
                "model": str(r.get("model") or ""), "machine": str(r.get("machine") or ""),
                "grants": [g for g in grants if g]})
        elif ev == "adapter_finished":
            run = next((x for x in reversed(out.get(node, [])) if not x["end"]), None)
            if run is not None:
                run["end"], run["status"] = str(r.get("ts") or ""), str(r.get("status") or "")
    return out


# ------------------------------------------------------------------ how long it usually takes

# Returns: The completed entry runs of past run ``folder``: [{"entry", "entry_point", "model",
#   "seconds"}], cached by its audit's size and time.
def _times_of(folder: Path) -> list[dict]:
    path = Path(folder) / "audit.jsonl"
    try:
        st = path.stat()
    except OSError:
        return []
    sig = (st.st_size, st.st_mtime_ns)
    with _LOCK:
        hit = _TIMES.get(str(folder))
    if hit is not None and hit[0] == sig:
        return hit[1]
    out = []
    for runs in runs_by_node(_jsonl(path)).values():
        for r in runs:
            a, b = _epoch(r["start"]), _epoch(r["end"])
            if r["status"] == "completed" and a is not None and b is not None and b >= a:
                out.append({"entry": r["entry"], "entry_point": r["entry_point"],
                            "model": r["model"], "seconds": b - a})
    with _LOCK:
        _TIMES[str(folder)] = (sig, out)
    return out


# Returns: [(run id, its completed entry runs)] of the newest MAX_PAST runs under ``root``
#   (read again at most every USUAL_TTL_S).
def _past(root: Path) -> list[tuple[str, list[dict]]]:
    key = str(root)
    with _LOCK:
        hit = _PAST.get(key)
    if hit is not None and time.monotonic() - hit[0] < USUAL_TTL_S:
        return hit[1]
    found = []
    try:
        for d in Path(root).iterdir():
            if d.name.startswith(".") or d.is_symlink() or not d.is_dir():
                continue
            with contextlib.suppress(OSError):
                found.append(((d / "audit.jsonl").stat().st_mtime, d))
    except OSError:
        found = []
    found.sort(key=lambda x: x[0], reverse=True)
    out = [(d.name, _times_of(d)) for _t, d in found[:MAX_PAST]]
    with _LOCK:
        _PAST[key] = (time.monotonic(), out)
    return out


def _family(model: str) -> str:
    from harness.review.families import model_family

    return model_family(model)


# Returns: How long ``entry``'s ``entry_point`` usually takes on ``model``: {"seconds" (the
#   median), "basis", "runs"} from your past runs under ``root`` (other than run ``skip``; the
#   same model first, then any), else from the minutes its manifest's measured usage records
#   (the same model, then family, then any); None when neither knows.
def usual(root: Path | None, skip: str, entry: str, entry_point: str, model: str,
          manifest=None) -> dict | None:
    if root is not None:
        mine = [t for rid, ts in _past(root) if rid != skip for t in ts
                if t["entry"] == entry and t["entry_point"] == entry_point]
        pick = [t for t in mine if t["model"] == model] or mine
        if pick:
            return {"seconds": round(statistics.median(t["seconds"] for t in pick), 1),
                    "basis": "your runs", "runs": len(pick)}
    if manifest is not None:
        timed = [u for u in manifest.usage if u.entry_point == entry_point and u.minutes]
        fam = _family(model) if model else ""
        pick = [u for u in timed if u.model == model] or [
            u for u in timed if fam and _family(u.model) == fam] or timed
        if pick:
            mid = statistics.median((u.minutes[0] + u.minutes[1]) / 2 for u in pick)
            return {"seconds": round(mid * 60, 1), "basis": "Haskap's tests",
                    "runs": sum(u.runs for u in pick)}
    return None


# ------------------------------------------------------------------ what it spent

# Returns: {node: {"requests", "usd" (None when no request had a price)}} of run ``folder``'s
#   steps: every request sent on the calls their entry runs were given (its own and its
#   commands' safety checks), over every time the step ran.
def spend(folder: Path, runs: dict[str, list[dict]]) -> dict[str, dict]:
    from harness.host import estimate

    rows = [r for r in _jsonl(Path(folder) / "proxy.jsonl") if estimate._sent(r.get("status"))]
    call_of = {str(r.get("grant_id") or ""): str(r.get("call_id") or "") for r in rows}
    by_call: dict[str, list[dict]] = {}
    for r in rows:
        by_call.setdefault(str(r.get("call_id") or ""), []).append(r)
    out = {}
    for node, rs in runs.items():
        calls = {call_of[g] for r in rs for g in r["grants"] if call_of.get(g)}
        mine = [x for c in calls for x in by_call.get(c, [])]
        out[node] = {"requests": len(mine), "usd": estimate._usd(mine)}
    return out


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


# Returns: What the step is doing now, said of the tool it used last (``tool``).
def _now(tool: str) -> str:
    return {"search": tr("searching the web"), "fetch": tr("reading a web page"),
            "browser": tr("using its browser")}.get(tool) or tr("running {tool}", tool=tool)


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


def _mod(mods: list, kind: str, step: str) -> dict:
    own = next((m for m in mods if isinstance(m, dict) and m.get("kind") == kind
                and m.get("step") == step), None)
    return (own or {}).get("settings") or {}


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


# Returns: Step ``nid``'s name as a person knows it: its entry's name, its extracted agent's, or
#   its host agent's turn's label.
def _name(n: dict, m) -> str:
    if n.get("type") == "extracted":
        return str(n.get("agent") or "") or (m.name if m else str(n.get("entry") or ""))
    if n.get("type") == "agent":
        return str(n.get("label") or n.get("agent") or n.get("id") or "")
    return m.name if m is not None else str(n.get("label") or n.get("entry") or "")


# Returns: Its progress in words, where its records say it: what it is making against what is
#   expected ("3 of 6 slides made"), else how many of its entry's own steps are done ("2 of 5
#   steps done, now Review").
def _progress(nid: str, step_live: dict, makes: list[dict], own_labels: dict[str, str],
              working: bool) -> str:
    for d in makes:
        if d["in_progress"] and d["expected"]:
            return tr("{count} of {expected} {name} made", count=d["count"],
                      expected=d["expected"], name=d["name"])
    own = step_live.get("own") or {}
    if own_labels:
        done = sum(1 for k in own_labels if own.get(k) == "completed")
        cur = step_live.get("current") or ""
        if working and cur in own_labels:
            return tr("{done} of {total} steps done, now {step}", done=done,
                      total=len(own_labels), step=own_labels[cur])
        return tr("{done} of {total} steps done", done=done, total=len(own_labels))
    return ""


# Adds "details" to each step card of run graph ``g`` (see the header) and to its "takes".
# Inputs: ``folder`` the run's folder; ``wf`` its workflow; ``audit`` its records; ``live``
#   harness.entries.signals.collect of it; ``states`` each workflow node's state; ``groups``
#   its deliverables by step (harness.host.deliverables.of_run); ``cid`` the conversation whose
#   plan started it ("" for none); ``root`` the host runs folder (for the usual times).
def add(g: dict, *, folder: Path, wf: dict, audit: list[dict], live: dict, states: dict,
        groups: list[dict], cid: str = "", root: Path | None = None) -> None:
    from harness import providers

    folder = Path(folder)
    by_id = {str(n.get("id")): n for n in wf.get("nodes") or [] if isinstance(n, dict)}
    settings = {}
    with contextlib.suppress(Exception):
        from harness.host import graph as hg

        got = hg.read_json(folder / hg.HOST_DIR / "run.json")
        settings = got if isinstance(got, dict) else {}
    mods = [m for m in settings.get("modifiers") or [] if isinstance(m, dict)]
    runs = runs_by_node(audit)
    try:
        spent = spend(folder, runs)
    except Exception:  # noqa: BLE001 - spend that cannot be read is not shown
        spent = {}
    plan = ledger_steps(cid)
    made = {gr.get("node"): gr.get("deliverables") or [] for gr in groups or []}
    events_of: dict[str, list[dict]] = {}
    for ev in live.get("events") or []:
        if ev.get("node"):
            events_of.setdefault(ev["node"], []).append(ev)
    now = time.time()
    views: dict[str, dict] = {}
    for nid, n in by_id.items():
        if n.get("type") not in STEP_KINDS:
            continue
        entry = str(n.get("entry") or "")
        m = _manifest(entry) if n.get("type") != "agent" else None
        rs = runs.get(nid) or []
        last = rs[-1] if rs else None
        from harness.entries.manifest import calls_model

        calls = not (m is not None and m.models is not None
                     and not calls_model(m, str(n.get("entry_point") or "")
                                         or (m.entry_points[0].id if m.entry_points else "")))
        # Its model: what its entry was started on, else what the run will start it on.
        ref = (last or {}).get("model") or _mod(mods, "model", nid).get("model") \
            or str(n.get("model") or "") or str(settings.get("model") or "")
        ref = ref if calls else ""
        route = providers.split(ref)[0] if ref else ""
        # Its machine: where its entry was started, else where the run will start it.
        if last is not None:
            mid = last["machine"]
        else:
            mid = str(_mod(mods, "machine", nid).get("machine") or n.get("machine")
                      or settings.get("machine") or "")
        state = states.get(nid, "planned")
        start, end = (last or {}).get("start", ""), (last or {}).get("end", "")
        a, b = _epoch(start), _epoch(end)
        working = state == "working" or (bool(start) and not end)
        elapsed = (b - a) if a is not None and b is not None else (
            now - a if a is not None and working else None)
        p = plan.get(nid) or plan.get("entry:" + entry) or {}
        asked = [{"id": str(x.get("id") or ""), "text": str(x.get("text") or ""),
                  "said": str(x.get("said") or "")}
                 for x in p.get("asked") or [] if isinstance(x, dict) and x.get("said")]
        sp = spent.get(nid) if rs else None
        bill = billing(ref)
        makes = [{"name": str(d.get("name") or ""),
                  "made": bool(d.get("items")) and not d.get("in_progress"),
                  "in_progress": bool(d.get("in_progress")), "count": len(d.get("items") or []),
                  "expected": (d.get("progress") or {}).get("expected")}
                 for d in made.get(nid, [])]
        own_labels = {}
        prefix = nid + "/own:"
        for c in g.get("nodes") or []:
            if str(c.get("id", "")).startswith(prefix):
                own_labels[c["id"][len(prefix):]] = str(c.get("label") or "")
        step_live = (live.get("steps") or {}).get(nid) or {}
        using = None
        if m is not None:
            tools = [e for e in events_of.get(nid, []) if e.get("kind") == "tool" and e.get("tool")]
            tool = str(tools[-1]["tool"]) if tools and working else ""
            using = {"name": m.name, "version": m.upstream.tag or m.upstream.commit[:12],
                     "progress": _progress(nid, step_live, makes, own_labels, working),
                     "now": _now(tool) if tool else ""}
        agent = ""
        if n.get("type") == "extracted":
            agent = tr("{agent}, from {name}", agent=n.get("agent"), name=m.name) \
                if m is not None else str(n.get("agent"))
        elif n.get("type") == "agent":
            agent = str(n.get("label") or n.get("agent") or "")
        elif m is not None and calls:
            agent = m.name
        views[nid] = {
            "node": nid, "name": _name(n, m), "kind": str(n.get("type")), "state": state,
            "start": start, "end": end,
            "elapsed_s": round(elapsed, 1) if elapsed is not None else None,
            "usual": usual(root, folder.name, entry, str(n.get("entry_point") or
                                                       (last or {}).get("entry_point") or ""),
                           ref, m) if m is not None else None,
            "machine": {"id": "" if mid == "local" else mid, "name": machine_name(mid)},
            "asked": asked, "agent": agent, "calls_model": calls,
            "model": {"ref": ref, "name": model_name(ref)} if ref else {},
            "connection": {"id": route, "name": connection_name(route)} if route else {},
            "spread": bool(p.get("spread")),
            # Its agent's own Spread models pill is off: said where the reason is.
            "spread_off": bool(p.get("spread_off")) and not p.get("spread"),
            "model_why": str(p.get("model_why") or "")
            if p.get("spread") or p.get("spread_off") else "",
            "billing": bill,
            "requests": sp["requests"] if sp else None, "usd": sp["usd"] if sp else None,
            "limit": plan_limit(route) if working and bill == "plan" else None,
            "using": using, "makes": makes}
        # What it takes: your request, and what each earlier step it uses made.
        takes = [tr("Your request")]
        for i in n.get("inputs") or []:
            src = by_id.get(i)
            if src is not None and src.get("type") in STEP_KINDS:
                takes.append(tr("What “{name}” made",
                                name=_name(src, _manifest(str(src.get("entry") or "")))))
        views[nid]["takes"] = takes
    for c in g.get("nodes") or []:
        cid_ = str(c.get("id") or "")
        nid = cid_[3:] if cid_.startswith("wf:") else cid_.split("/", 1)[0] if "/" in cid_ else ""
        v = views.get(nid)
        if v is None:
            continue
        c["details"] = {k: x for k, x in v.items() if k != "takes"}
        have = [t for t in c.get("takes") or [] if isinstance(t, str)]
        c["takes"] = have + [t for t in v["takes"] if t not in have]


__all__ = ("add", "billing", "connection_name", "ledger_steps", "machine_name", "model_name",
           "plan_limit", "runs_by_node", "spend", "usual")
