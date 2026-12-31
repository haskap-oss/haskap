# harness/haskap_agents/ledger.py
# Purpose: A conversation's ledger: one short structured record of what matters in a
#   conversation with Haskap, kept by Haskap's code (never by the model) and given to Haskap at
#   the top of every turn, never compacted. It holds the task; every decision and every standing
#   request, each with when it was said; the plan, each step with its agent, model, connection
#   and machine and why each was chosen; each step's state, spend, requests and time; every
#   deliverable (name, kind, version, checks, where it is); the pull request and its checks;
#   open questions; and who is in the chat (each agent with its model).
# Used by: harness.haskap_agents.conversation (sync on every save, the text at every turn),
#   harness.haskap_agents.planner and standing (standing requests, decisions, plan reasons),
#   harness.haskap_agents.recall (the archive of run records), harness.ui.host_runs (a run's
#   events, sync_run), harness.haskap_agents.workspace (its workspace section, kept current by
#   Haskap's workspace tools), tests/haskap_agents/test_ledger.py and test_memory_restart.py.
#
# API (each takes ``root``, the conversations' folder; None is Haskap's own):
#   of(cid)               the ledger, a copy (an empty one before anything happened)
#   update(cid, event)    applies one event (below) and saves; returns the ledger
#   text(cid, cap=...)    the ledger as a compact text block for a turn, at most ``cap``
#                         characters; "" while it holds nothing worth saying
#   standing(cid)         the standing requests in force: [{id, text, said, at, ...}]
#   forget(cid, id)       ends standing request ``id``; returns it, or None for no such one
#   sync(conv)            brings the ledger up to the conversation's record (its task, plan,
#                         answered and open questions, guests, model): called on every save
#   sync_run(cid, folder) brings the ledger up to a run of the conversation's plan (its
#                         steps, spend, deliverables, decisions, pull request), from the run's
#                         own records; cheap when nothing changed
#
# Stored as <conversations>/<cid>.memory/ledger.json (0600, written atomically):
#   {version: 1, cid, created, updated, events (how many applied),
#    task: {version, title, goal, request, done_when[], kill_criteria[]} | null,
#    decisions: [{id: "d3", key, text, by: person|haskap, source, sets?, said: "YYYY-MM-DD",
#                 at}],
#    standing: [{id: "r2", text, said, at, by: person, status: active|forgotten,
#                forgotten_at?}],
#    proposed: [{text, said, at}]   (what the classifier flagged in the person's last message,
#                                    for Haskap to confirm with remember_request this turn),
#    plan: {task_version, steps: [{n, entry, agent, does, model, connection, machine,
#            why: {model, machine}, asked: [{id, text, said}], spread, model_why, state,
#            spend_usd, requests, started, ended, minutes}]} | null,
#    runs: [{run_id, state, outcome, model, spent_usd, max_usd, started, at, sig,
#            steps: [{node, entry, state, requests, usd, started, ended}]}],
#    deliverables: [{id, run_id, entry, name, kind, version, check, where, at}],
#    pull_request: {run_id, repo, number, url, state, draft, branch, checks: [..], at} | null,
#    approvals: [{key, run_id, what, decision, note, at, said}],
#    questions: [{key, text, state: open|answered, answer, at}],
#    chat: [{id, name, model, connection, joined, left}],
#    seen: {connection, memory},
#    library: [{id, name, words, by: person|haskap, read, said}]   (the Library items held for the
#                                    next run),
#    inputs: [{run_id, node, step, entry, item, name, item_kind, port, at, said}],
#    workspace: {files, bytes, lines: [...]} | null   (what is in Haskap's own workspace,
#                                    harness.haskap_agents.workspace.Workspace.summary)}
#
# Events, each a dict with "kind" (and "at", epoch seconds, defaulting to now):
#   task {task}; plan {task_version, steps, setup, connection}; decision {text, key?, by?,
#   source?, sets?}; standing {text, by?} (returns its id in the ledger's "last" field);
#   forget {id}; proposed {items: [{text, said, at}]}; proposed_clear {};
#   question {key, text, state, answer?}; run {run_id, state, outcome, model, spent_usd,
#   max_usd, started, steps, deliverables, decisions, pull_request, sig}; deliverable {...};
#   approval {key, run_id, what, decision, note}; pull_request {...};
#   agent_joined {id, name, model, connection}; agent_left {id};
#   roster {agents: [{id, name, model, connection}]} (joins and leaves to match);
#   library {items: [{id, name, words, by, at}]} (the Library items held for the next run);
#   input {run_id, node, step, entry, item, name, item_kind, port} (a Library item given to a
#   step of a run, as an input of that step);
#   workspace {summary} (what Haskap's workspace holds now, kept current by its tools).
# Applying an event already applied (the same key, the same state) changes nothing.

from __future__ import annotations

import contextlib
import json
import threading
import time
from pathlib import Path

from harness.runtime.data_copy import deepcopy

VERSION = 1
# The most characters of the ledger given at the top of a turn.
LEDGER_CHARS = 6000
# The most of what Haskap did as it drove a run that is kept with it.
DROVE = 8
# A session is given the ledger whole, then what changed; whole again after this many turns.
WHOLE_EVERY = 12
# Terminal states of a run and of a step: what is finished, and so summarised first.
RUN_DONE = frozenset({"ended", "stopped", "interrupted", "failed", "completed"})
STEP_DONE = frozenset({"completed", "failed", "stopped", "passed", "skipped", "blocked"})

_LOCKS: dict[str, threading.RLock] = {}
_MU = threading.Lock()


def _now() -> float:
    return round(time.time(), 3)


# Returns: The local date of epoch ``at``, YYYY-MM-DD: how "when it was said" reads.
def said(at: float | None = None) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(at if at is not None else time.time()))


def _lock(cid: str) -> threading.RLock:
    with _MU:
        return _LOCKS.setdefault(cid, threading.RLock())


# Returns: The folder a conversation's memory is kept in, beside its record.
# Errors: ValueError for an id that is not a conversation's.
def folder(cid: str, root: Path | None = None) -> Path:
    from harness.haskap_agents import conversation

    if not isinstance(cid, str) or not conversation._ID.match(cid):
        raise ValueError(f"{cid!r} is not a conversation")
    return conversation.store(root) / f"{cid}.memory"


def _path(cid: str, root: Path | None) -> Path:
    return folder(cid, root) / "ledger.json"


# Returns: An empty ledger for ``cid``.
def blank(cid: str) -> dict:
    return {"version": VERSION, "cid": cid, "created": _now(), "updated": _now(), "events": 0,
            "task": None, "decisions": [], "standing": [], "proposed": [], "plan": None,
            "runs": [], "deliverables": [], "pull_request": None, "approvals": [],
            "questions": [], "chat": [], "seen": {}, "library": [], "inputs": [],
            "workspace": None}


def _read(cid: str, root: Path | None) -> dict:
    try:
        doc = json.loads(_path(cid, root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return blank(cid)
    if not isinstance(doc, dict) or doc.get("cid") != cid:
        return blank(cid)
    base = blank(cid)
    base.update({k: v for k, v in doc.items() if k in base or k == "last"})
    return base


def _write(cid: str, led: dict, root: Path | None) -> None:
    from harness.runtime import private_json

    private_json.write_json(_path(cid, root), led)


# ----------------------------------------------------------------- the API

# Returns: The ledger of conversation ``cid`` (a copy).
def of(cid: str, *, root: Path | None = None) -> dict:
    with _lock(cid):
        return deepcopy(_read(cid, root))


# Applies ``event`` to the ledger of ``cid`` and saves it when it changed.
# Returns: The ledger after it (a copy); its "last" names what the event made (a standing
#   request's or decision's id), when it made one.
# Errors: ValueError for an event that is not one.
def update(cid: str, event: dict, *, root: Path | None = None) -> dict:
    return update_many(cid, [event], root=root)


# Applies ``events`` in order (one read and at most one write).
def update_many(cid: str, events: list[dict], *, root: Path | None = None) -> dict:
    folder(cid, root)                       # (an id that is not a conversation's is refused)
    with _lock(cid):
        led = _read(cid, root)
        changed = False
        for ev in events:
            if not isinstance(ev, dict) or ev.get("kind") not in _APPLY:
                raise ValueError(f"not a ledger event: {ev!r}"[:200])
            at = ev.get("at") if isinstance(ev.get("at"), int | float) else _now()
            if _APPLY[ev["kind"]](led, ev, float(at)):
                changed = True
                led["events"] = int(led.get("events") or 0) + 1
        if changed:
            led["updated"] = _now()
            _write(cid, led, root)
        return deepcopy(led)


# Returns: The standing requests of ``cid`` in force, oldest first.
def standing(cid: str, *, root: Path | None = None) -> list[dict]:
    return [r for r in of(cid, root=root)["standing"] if r.get("status") == "active"]


# Ends standing request ``request_id`` of ``cid``: it is kept, marked forgotten, and no longer
#   given to Haskap as one to follow.
# Returns: The request as it is now, or None when ``cid`` has no such request in force.
def forget(cid: str, request_id: str, *, root: Path | None = None) -> dict | None:
    with _lock(cid):
        live = {r["id"] for r in _read(cid, root)["standing"] if r.get("status") == "active"}
        if str(request_id or "") not in live:
            return None
        led = update(cid, {"kind": "forget", "id": str(request_id)}, root=root)
    return next(r for r in led["standing"] if r["id"] == request_id)


# ----------------------------------------------------------------- applying events

def _next_id(rows: list[dict], prefix: str) -> str:
    n = max((int(str(r.get("id") or "")[1:] or 0) for r in rows
             if str(r.get("id") or "")[1:].isdigit()), default=0)
    return f"{prefix}{n + 1}"


def _norm(text: str) -> str:
    return " ".join(str(text or "").lower().split()).strip(" .!?;:,\"'“”‘’")


def _task(led: dict, ev: dict, at: float) -> bool:
    from harness.record import saved_workflows

    t = ev.get("task") if isinstance(ev.get("task"), dict) else None
    new = None if t is None else {
        "version": int(t.get("version") or 0), "title": str(t.get("title") or ""),
        "goal": str(t.get("goal") or ""), "request": str(t.get("request") or "")[:600],
        "done_when": [str(x) for x in t.get("done_when") or []][:saved_workflows.MAX_LINES],
        "kill_criteria": [str(x) for x in t.get("kill_criteria") or []][:8]}
    if new == led.get("task"):
        return False
    led["task"] = new
    return True


def _decision(led: dict, ev: dict, at: float) -> bool:
    text = " ".join(str(ev.get("text") or "").split())[:400]
    if not text:
        return False
    key = str(ev.get("key") or "")
    rows = led["decisions"]
    if key and any(d.get("key") == key for d in rows):
        return False
    if not key and any(_norm(d["text"]) == _norm(text) for d in rows):
        return False
    row = {"id": _next_id(rows, "d"), "key": key, "text": text,
           "by": str(ev.get("by") or "person"), "source": str(ev.get("source") or ""),
           "said": said(at), "at": at}
    if ev.get("sets"):
        row["sets"] = str(ev["sets"])
    rows.append(row)
    led["last"] = row["id"]
    return True


def _standing(led: dict, ev: dict, at: float) -> bool:
    text = " ".join(str(ev.get("text") or "").split())[:300]
    if not text:
        return False
    rows = led["standing"]
    same = next((r for r in rows if r.get("status") == "active"
                 and _norm(r["text"]) == _norm(text)), None)
    if same is not None:
        led["last"] = same["id"]
        return False
    row = {"id": _next_id(rows, "r"), "text": text, "said": str(ev.get("said") or said(at)),
           "at": float(ev.get("said_at") or at), "kept": at,
           "by": str(ev.get("by") or "person"), "status": "active"}
    rows.append(row)
    led["proposed"] = [p for p in led.get("proposed") or [] if _norm(p.get("text")) not in
                       _norm(text) and _norm(text) not in _norm(p.get("text"))]
    led["last"] = row["id"]
    return True


def _forget(led: dict, ev: dict, at: float) -> bool:
    for r in led["standing"]:
        if r["id"] == ev.get("id") and r.get("status") == "active":
            r.update(status="forgotten", forgotten_at=at, forgotten=said(at))
            led["last"] = r["id"]
            return True
    return False


def _proposed(led: dict, ev: dict, at: float) -> bool:
    items = [{"text": " ".join(str(p.get("text") or "").split())[:300],
              "said": str(p.get("said") or said(at)), "at": float(p.get("at") or at)}
             for p in ev.get("items") or [] if isinstance(p, dict) and p.get("text")]
    have = {_norm(r["text"]) for r in led["standing"] if r.get("status") == "active"}
    items = [p for p in items if _norm(p["text"]) not in have]
    if items == led.get("proposed"):
        return False
    led["proposed"] = items
    return True


def _proposed_clear(led: dict, ev: dict, at: float) -> bool:
    if not led.get("proposed"):
        return False
    led["proposed"] = []
    return True


def _question(led: dict, ev: dict, at: float) -> bool:
    key = str(ev.get("key") or "")
    if not key:
        return False
    state = "answered" if ev.get("state") == "answered" else "open"
    row = next((q for q in led["questions"] if q["key"] == key), None)
    if row is None:
        led["questions"].append({"key": key, "text": str(ev.get("text") or "")[:300],
                                 "state": state, "answer": str(ev.get("answer") or "")[:300],
                                 "at": at})
        return True
    if row["state"] == state and (state == "open" or row.get("answer") == str(
            ev.get("answer") or "")[:300]):
        return False
    row.update(state=state, answer=str(ev.get("answer") or "")[:300], at=at)
    return True


# Returns: Why a plan step's model and machine were chosen, from the ledger's decisions (the
#   person's answers that set them), the step's own needs and the standing requests it follows.
def _why(led: dict, s: dict, setup: dict) -> dict:
    words = setup.get("words") or {}
    picked = {d.get("sets"): d for d in led["decisions"] if d.get("sets")}
    out = {}
    if s.get("spread") and s.get("model_why"):
        # Spread models picked it (harness.haskap_agents.spread.assign_steps).
        out["model"] = str(s["model_why"])
    elif s.get("saved_agent") and s.get("model_why"):
        # One of the person's saved agents, on its own list of models.
        out["model"] = str(s["model_why"])
    elif s.get("model"):
        out["model"] = "the plan step names it"
    elif setup.get("model"):
        d = picked.get("model")
        out["model"] = (f"you chose “{words.get('model') or setup['model']}”"
                        + (f" on {d['said']}" if d else ""))
    else:
        out["model"] = "chosen when the plan starts"
    asked = [a for a in s.get("asked") or [] if a.get("text")]
    if asked:
        out["machine"] = "; ".join(f"you asked on {a['said']}: “{a['text']}”" for a in asked)
    elif s.get("machine") and s.get("needs_words"):
        out["machine"] = f"it needs {s['needs_words']}"
    elif s.get("machine"):
        out["machine"] = "Haskap placed it there and checked it fits"
    elif setup.get("machine") and setup["machine"] != "local":
        d = picked.get("machine")
        out["machine"] = (f"you chose “{words.get('machine') or setup['machine']}”"
                          + (f" on {d['said']}" if d else ""))
    else:
        out["machine"] = "this PC, the default"
    return out


def _plan(led: dict, ev: dict, at: float) -> bool:
    setup = ev.get("setup") if isinstance(ev.get("setup"), dict) else {}
    conn = str(ev.get("connection") or "")
    old = {(s["n"], s["entry"]): s for s in (led.get("plan") or {}).get("steps") or []}
    steps = []
    for s in ev.get("steps") or []:
        if not isinstance(s, dict) or not s.get("entry"):
            continue
        model = str(s.get("model") or setup.get("model") or "")
        machine = str(s.get("machine_label") or s.get("machine") or "")
        if not machine and setup.get("machine") and setup["machine"] != "local":
            machine = str((setup.get("words") or {}).get("machine") or setup["machine"])
        row = {"n": int(s.get("n") or len(steps) + 1), "entry": str(s["entry"]),
               "agent": str(s.get("agent") or s["entry"]), "does": str(s.get("does") or "")[:240],
               "model": model, "connection": model.split("/", 1)[0] if model else
               (conn.split("/", 1)[0] if conn else ""),
               "machine": machine or "This PC",
               "asked": [{"id": str(a.get("id") or ""), "text": str(a.get("text") or ""),
                          "said": str(a.get("said") or "")}
                         for a in s.get("asked") or [] if isinstance(a, dict)],
               # Spread's pick and its reason, as the step records them (spread.assign_steps).
               "spread": bool(s.get("spread")), "model_why": str(s.get("model_why") or ""),
               "state": "planned", "spend_usd": None, "requests": None, "started": "",
               "ended": "", "minutes": None}
        row["why"] = _why(led, {**s, "asked": row["asked"]}, setup)
        prev = old.get((row["n"], row["entry"]))
        if prev is not None:
            for k in ("state", "spend_usd", "requests", "started", "ended", "minutes"):
                row[k] = prev.get(k, row[k])
        steps.append(row)
    new = {"task_version": int(ev.get("task_version") or 0), "steps": steps}
    if new == led.get("plan"):
        return False
    led["plan"] = new
    return True


def _minutes(a: str, b: str) -> float | None:
    from datetime import datetime

    try:
        t0 = datetime.fromisoformat(str(a))
        t1 = datetime.fromisoformat(str(b))
    except ValueError:
        return None
    return round((t1 - t0).total_seconds() / 60, 1)


def _run(led: dict, ev: dict, at: float) -> bool:
    rid = str(ev.get("run_id") or "")
    if not rid:
        return False
    rows = led["runs"]
    row = next((r for r in rows if r["run_id"] == rid), None)
    fields = {k: ev.get(k) for k in ("state", "outcome", "model", "spent_usd", "max_usd",
                                     "started", "sig") if k in ev}
    steps = [{"node": str(s.get("node") or ""), "entry": str(s.get("entry") or ""),
              "state": str(s.get("state") or ""), "requests": s.get("requests"),
              "usd": s.get("usd"), "started": str(s.get("started") or ""),
              "ended": str(s.get("ended") or "")}
             for s in ev.get("steps") or [] if isinstance(s, dict)]
    changed = False
    if row is None:
        row = {"run_id": rid, "state": "starting", "outcome": "", "model": "",
               "spent_usd": None, "max_usd": None, "started": "", "at": at, "sig": "",
               "steps": []}
        rows.append(row)
        changed = True
    for k, v in fields.items():
        if row.get(k) != v:
            row[k] = v
            changed = True
    if "drove" in ev and list(ev["drove"] or []) != (row.get("drove") or []):
        row["drove"] = list(ev["drove"] or [])
        changed = True
    if "steps" in ev and steps != row.get("steps"):
        row["steps"] = steps
        changed = True
    # Each plan step takes the state, spend, requests and time of the run's step for its entry
    # (the latest run's).
    if led.get("plan") and steps:
        from harness.haskap_agents.planner import _nid

        by_node = {s["node"]: s for s in steps}
        by_entry = {s["entry"]: s for s in steps}
        for p in led["plan"]["steps"]:
            s = by_node.get(_nid(p)) or by_entry.get(p["entry"])
            if s is None:
                continue
            new = {"state": s["state"] or p["state"], "spend_usd": s["usd"],
                   "requests": s["requests"], "started": s["started"], "ended": s["ended"],
                   "minutes": _minutes(s["started"], s["ended"]) if s["ended"] else None}
            if any(p.get(k) != v for k, v in new.items()):
                p.update(new)
                changed = True
    for d in ev.get("deliverables") or []:
        changed = _deliverable(led, {**d, "run_id": rid}, at) or changed
    for d in ev.get("decisions") or []:
        if isinstance(d, dict):
            changed = _approval(led, {**d, "run_id": rid}, at) or changed
    if isinstance(ev.get("pull_request"), dict):
        changed = _pull_request(led, {**ev["pull_request"], "run_id": rid}, at) or changed
    return changed


def _deliverable(led: dict, ev: dict, at: float) -> bool:
    did = str(ev.get("id") or ev.get("name") or "")
    if not did:
        return False
    rid = str(ev.get("run_id") or "")
    key = (rid, did)
    row = {"id": did, "run_id": rid, "entry": str(ev.get("entry") or ""),
           "name": str(ev.get("name") or did), "kind": str(ev.get("kind") or ""),
           "version": int(ev.get("version") or 1), "check": str(ev.get("check") or ""),
           "where": str(ev.get("where") or "")[:300]}
    rows = led["deliverables"]
    old = next((d for d in rows if (d["run_id"], d["id"]) == key), None)
    if old is not None:
        if all(old.get(k) == v for k, v in row.items()):
            return False
        old.update(row, at=at)
        return True
    rows.append({**row, "at": at})
    return True


def _approval(led: dict, ev: dict, at: float) -> bool:
    key = str(ev.get("key") or "")
    if not key or any(a.get("key") == key for a in led["approvals"]):
        return False
    row = {"key": key, "run_id": str(ev.get("run_id") or ""), "what": str(ev.get("what") or ""),
           "decision": str(ev.get("decision") or ""), "note": str(ev.get("note") or "")[:300],
           "at": at, "said": said(at)}
    led["approvals"].append(row)
    _decision(led, {"key": "approval:" + key, "by": "person", "source": "approval",
                    "text": f"{row['what'] or 'Run ' + row['run_id']}: {row['decision']}"
                    + (f" ({row['note']})" if row["note"] else "")}, at)
    return True


def _pull_request(led: dict, ev: dict, at: float) -> bool:
    row = {"run_id": str(ev.get("run_id") or ""), "repo": str(ev.get("repo") or ""),
           "number": ev.get("number"), "url": str(ev.get("url") or ""),
           "state": str(ev.get("state") or ""), "draft": bool(ev.get("draft")),
           "branch": str(ev.get("branch") or ""),
           "checks": [str(c)[:200] for c in ev.get("checks") or []][:10]}
    old = led.get("pull_request")
    if isinstance(old, dict) and all(old.get(k) == v for k, v in row.items()):
        return False
    led["pull_request"] = {**row, "at": at}
    return True


def _joined(led: dict, ev: dict, at: float) -> bool:
    aid = str(ev.get("id") or "")
    if not aid:
        return False
    row = next((a for a in led["chat"] if a["id"] == aid and not a.get("left")), None)
    fields = {"name": str(ev.get("name") or aid), "model": str(ev.get("model") or ""),
              "connection": str(ev.get("connection") or "")}
    if row is not None:
        if all(row.get(k) == v for k, v in fields.items()):
            return False
        row.update(fields)
        return True
    led["chat"].append({"id": aid, **fields, "joined": at, "left": None})
    return True


def _left(led: dict, ev: dict, at: float) -> bool:
    for a in led["chat"]:
        if a["id"] == ev.get("id") and not a.get("left"):
            a["left"] = at
            return True
    return False


def _roster(led: dict, ev: dict, at: float) -> bool:
    agents = [a for a in ev.get("agents") or [] if isinstance(a, dict) and a.get("id")]
    ids = {str(a["id"]) for a in agents}
    changed = False
    for a in agents:
        changed = _joined(led, a, at) or changed
    for a in list(led["chat"]):
        if not a.get("left") and a["id"] not in ids:
            changed = _left(led, {"id": a["id"]}, at) or changed
    return changed


# The Library items the conversation holds for its next run, as its record has them now.
def _library(led: dict, ev: dict, at: float) -> bool:
    rows = [{"id": str(x.get("id") or ""), "name": str(x.get("name") or ""),
             "words": str(x.get("words") or ""), "by": str(x.get("by") or "person"),
             "read": str(x.get("read") or ""),
             "said": said(x["at"]) if isinstance(x.get("at"), int | float) else ""}
            for x in ev.get("items") or [] if isinstance(x, dict) and x.get("id")]
    if rows == led["library"]:
        return False
    led["library"] = rows
    return True


# A Library item given to a step of a run, as an input of that step.
def _input(led: dict, ev: dict, at: float) -> bool:
    row = {"run_id": str(ev.get("run_id") or ""), "node": str(ev.get("node") or ""),
           "step": ev.get("step") if isinstance(ev.get("step"), int) else None,
           "entry": str(ev.get("entry") or ""), "item": str(ev.get("item") or ""),
           "name": str(ev.get("name") or ""), "item_kind": str(ev.get("item_kind") or ""),
           "port": str(ev.get("port") or "")}
    if not row["run_id"] or not row["item"] or any(
            (r["run_id"], r["node"], r["item"]) == (row["run_id"], row["node"], row["item"])
            for r in led["inputs"]):
        return False
    led["inputs"].append({**row, "at": at, "said": said(at)})
    return True


# What Haskap's workspace holds now (harness.haskap_agents.workspace.Workspace.summary), capped.
def _workspace(led: dict, ev: dict, at: float) -> bool:
    s = ev.get("summary") if isinstance(ev.get("summary"), dict) else {}
    lines = [" ".join(str(x).split())[:300] for x in s.get("lines") or []][:12]
    new = ({"files": int(s.get("files") or 0), "bytes": int(s.get("bytes") or 0),
            "lines": lines} if s.get("files") or lines else None)
    if new == led.get("workspace"):
        return False
    led["workspace"] = new
    return True


def _seen(led: dict, ev: dict, at: float) -> bool:
    key, value = str(ev.get("key") or ""), ev.get("value")
    if not key or led["seen"].get(key) == value:
        return False
    led["seen"][key] = value
    return True


_APPLY = {"task": _task, "decision": _decision, "standing": _standing, "forget": _forget,
          "proposed": _proposed, "proposed_clear": _proposed_clear, "question": _question,
          "plan": _plan, "run": _run, "deliverable": _deliverable, "approval": _approval,
          "pull_request": _pull_request, "agent_joined": _joined, "agent_left": _left,
          "roster": _roster, "seen": _seen, "library": _library,
          "input": _input, "workspace": _workspace}


# ----------------------------------------------------------------- from the conversation

# Brings the ledger of conversation ``conv`` (a harness.haskap_agents.conversation
#   Conversation) up to its record: the task, the plan (with the run's setup and the standing
#   requests each step follows), the person's answers (decisions) and the questions still open,
#   who is in the chat, and a change of Haskap's model or of project memory (decisions).
#   Nothing is sent anywhere; an unreadable part is left as it was.
def sync(conv) -> None:
    with conv.mu:
        d = deepcopy({k: conv.doc.get(k) for k in (
            "task", "plan", "surveys", "questions", "guests", "connection", "setup", "memory",
            "intent", "library")})
    cid = conv.id
    events: list[dict] = []
    conn = str(d.get("connection") or "")
    if d.get("task"):
        events.append({"kind": "task", "task": d["task"]})
    for s in d.get("surveys") or []:
        if not isinstance(s, dict):
            continue
        answers = s.get("answers") or []
        for i, q in enumerate(s.get("questions") or []):
            key = f"survey:{s.get('n')}:{q.get('n', i + 1)}"
            if s.get("rejected"):
                events.append({"kind": "question", "key": key, "text": q.get("question"),
                               "state": "answered", "answer": "(the person rejected these)"})
                continue
            a = answers[i] if i < len(answers) and isinstance(answers[i], dict) else None
            if a is None:
                events.append({"kind": "question", "key": key, "text": q.get("question"),
                               "state": "open"})
                continue
            events += [{"kind": "question", "key": key, "text": q.get("question"),
                        "state": "answered", "answer": a.get("label")},
                       {"kind": "decision", "key": key, "by": "person", "source": "answer",
                        "sets": str(q.get("sets") or ""),
                        "text": f"{q.get('question')} {a.get('label')}"}]
    for q in d.get("questions") or []:
        if isinstance(q, dict) and q.get("n"):
            key = f"question:{q['n']}"
            events.append({"kind": "question", "key": key, "text": q.get("question"),
                           "state": "answered" if q.get("answer") is not None else "open",
                           "answer": q.get("answer") or ""})
            if q.get("answer") is not None:
                events.append({"kind": "decision", "key": key, "by": "person",
                               "source": "answer",
                               "text": f"{q.get('question')} {q.get('answer')}"})
    if d.get("plan"):
        # (After the answers, whose dates say why a step's model and machine were chosen.)
        events.append({"kind": "plan", "task_version": (d.get("task") or {}).get("version"),
                       "steps": d["plan"], "setup": d.get("setup") or {}, "connection": conn})
    if isinstance(d.get("library"), list):
        events.append({"kind": "library", "items": d["library"]})
    agents = [{"id": "haskap", "name": "Haskap", "model": conn,
               "connection": conn.split("/", 1)[0]}]
    agents += [{"id": str(g.get("id")), "name": str(g.get("name") or g.get("id")),
                "model": str(g.get("connection") or ""),
                "connection": str(g.get("connection") or "").split("/", 1)[0]}
               for g in d.get("guests") or [] if isinstance(g, dict) and g.get("id")]
    events.append({"kind": "roster", "agents": agents})
    led = of(cid, root=conv.root)
    before = led["seen"].get("connection")
    if conn and before and before != conn:
        events.append({"kind": "decision", "key": f"model:{len(led['decisions'])}:{conn}",
                       "by": "person", "source": "model",
                       "text": f"Haskap's model changed to {conn}"})
    if conn:
        events.append({"kind": "seen", "key": "connection", "value": conn})
    mem = d.get("memory")
    if isinstance(mem, bool) and led["seen"].get("memory") != mem:
        if "memory" in led["seen"]:
            events.append({"kind": "decision", "key": f"memory:{len(led['decisions'])}",
                           "by": "person", "source": "memory",
                           "text": "Project memory turned " + ("on" if mem else "off")
                           + " for this conversation"})
        events.append({"kind": "seen", "key": "memory", "value": mem})
    update_many(cid, events, root=conv.root)


# Returns: The ledger event for host run ``folder`` (harness.host.runs' records: its state, its
#   steps with their spend and requests (harness.host.estimate), its deliverables
#   (harness.host.deliverables), the person's decisions on it and its pull request
#   (harness.host.publish)), or None when it is not a run.
def run_event(folder: Path) -> dict | None:
    from harness.host import runs

    folder = Path(folder)
    desc = runs.describe(folder)
    if desc is None:
        return None
    ev = {"kind": "run", "run_id": desc["run_id"], "state": desc.get("state") or "",
          "outcome": str((desc.get("status") or {}).get("outcome") or ""),
          "model": desc.get("model") or "", "spent_usd": desc.get("spent_usd"),
          "max_usd": desc.get("max_usd"), "started": desc.get("started") or ""}
    recs = _audit(folder)
    usage = {}
    with contextlib.suppress(Exception):     # spend per step is shown when it can be read
        from harness.host import estimate

        usage = {(s["node"], s["entry"]): s for s in estimate.usage_of(folder)["steps"]}
    steps: dict[str, dict] = {}
    for r in recs:
        node = str(r.get("state") or r.get("node") or "")
        if r.get("event") == "adapter_started":
            steps[node] = {"node": node, "entry": str(r.get("entry_id") or ""),
                           "state": "running", "started": str(r.get("ts") or ""), "ended": ""}
        elif r.get("event") == "adapter_finished" and node in steps:
            steps[node].update(state=str(r.get("status") or "ended"), ended=str(r.get("ts") or ""))
    for s in steps.values():
        u = usage.get((s["node"], s["entry"])) or {}
        s.update(requests=u.get("requests"), usd=u.get("usd"))
    steps, raced = _raced(folder, steps, recs)
    ev["steps"] = list(steps.values())
    ev["drove"] = [*raced, *_drove(folder)][-DROVE:]
    dels = []
    with contextlib.suppress(Exception):     # a run whose deliverables cannot be read has none
        from harness.host import deliverables

        for g in deliverables.of_run(folder)["groups"]:
            for x in g["deliverables"]:
                if x.get("pending"):
                    continue
                where = ", ".join(i.get("path") or i.get("name") or "" for i in x["items"][:3])
                dels.append({"id": x["id"], "entry": x["entry"], "name": x["name"],
                             "kind": x.get("kind_name") or x["kind"], "version": x["version"],
                             "check": x.get("check_words") or x.get("check") or "",
                             "where": f"run {desc['run_id']}: {where}" if where else
                             f"run {desc['run_id']}"})
    ev["deliverables"] = dels
    # (What was decided before it went back to a step is the run's it went back in: harness.host.go_back.)
    went = max((k for k, x in enumerate(recs) if x.get("event") == "host_went_back"), default=-1)
    recs = recs[went + 1:]
    ev["decisions"] = [{"key": f"{desc['run_id']}:{k}", "what": "Your decision on run "
                        + desc["run_id"], "decision": str(r.get("outcome") or ""),
                        "note": str(r.get("detail") or "")}
                       for k, r in enumerate(x for x in recs if x.get("event") == "host_step"
                                             and x.get("node_type") == "person")]
    if desc.get("applied"):
        with contextlib.suppress(Exception):    # publishing that cannot be read says nothing
            from harness.host import publish

            p = publish.view(folder)
            if p.get("pr"):
                checks = [d for d in p.get("done") or []]
                if p.get("last_failure"):
                    checks.append("last failure: " + str(p["last_failure"].get("error") or ""))
                state = p["pr"].get("state")
                # As Haskap last read it from GitHub (harness.ui.run_finish watches it).
                w = publish.watched(folder)
                if w.get("phase"):
                    from harness.ui import run_finish

                    state = run_finish.PHASE_WORDS.get(str(w["phase"]), state)
                    checks = run_finish.ledger_checks(w) + checks
                ev["pull_request"] = {"repo": p.get("repo"), "number": p["pr"].get("number"),
                                      "url": p["pr"].get("url"), "state": state,
                                      "draft": p["pr"].get("draft"), "branch": p.get("branch"),
                                      "checks": checks}
    return ev


def _audit(folder: Path) -> list[dict]:
    from harness.record.jsonl import read_steps

    try:
        return [r for r in read_steps(Path(folder) / "audit.jsonl") if isinstance(r, dict)]
    except (OSError, ValueError):
        return []


# Returns: What changes when run ``folder``'s records change (their sizes and times).
def _signature(folder: Path) -> str:
    parts = []
    for name in ("audit.jsonl", "host/status.json", "host/ledger.json", "proxy.jsonl",
                 "host/driving/log.jsonl", "host/proposals.json"):
        try:
            st = (Path(folder) / name).stat()
            parts.append(f"{st.st_size}:{st.st_mtime_ns}")
        except OSError:
            parts.append("-")
    return "|".join(parts)


# Returns: (steps ``steps`` of run ``folder`` with the two attempts at a step two agents try
#   (harness.host.race) as that one step: at work until one is picked, with what both spent; whose work
#   went on and why, by its records ``recs``, as _drove's rows).
def _raced(folder: Path, steps: dict[str, dict], recs: list[dict]) -> tuple[dict, list[dict]]:
    from harness.host import workflow as hw

    try:
        tries = hw.attempts(json.loads((Path(folder) / "host" / "workflow.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        tries = {}
    if not tries:
        return steps, []
    ended = {str(r.get("node")): r for r in recs if r.get("event") == "host_race"}
    out: dict[str, dict] = {}
    for node, s in steps.items():
        step, _which = tries.get(node, (node, ""))
        if step == node:
            out[node] = s
            continue
        end = ended.get(step)
        s = {**s, "node": step, "state": "running" if end is None else "completed" if end.get("winner") else "failed",
             "ended": str((end or {}).get("ts") or "")}
        was = out.get(step)
        if was is not None:
            both = {k: None if was[k] is None and s[k] is None else (was[k] or 0) + (s[k] or 0)
                    for k in ("requests", "usd")}
            s = {**was, **both, "state": s["state"], "ended": s["ended"]}
        out[step] = s
    return out, [{"at": step, "did": f"had two agents try it: {r.get('why') or ''}"[:500]}
                 for step, r in ended.items()]


# Returns: What Haskap did in run ``folder`` as it drove it (harness.haskap_agents.driving), the last
#   DROVE of its notes, changes, stops and raised limits: [{"at" (the step it had looked at), "did"}].
#   Each look is a session apart, so this is how Haskap in the chat knows what it did, and why.
def _drove(folder: Path) -> list[dict]:
    from harness.host import live_driving
    from harness.ui import run_changes

    out = []
    with contextlib.suppress(Exception):    # driving that cannot be read says nothing
        props = {p.get("id"): p for p in run_changes.proposals(folder)}
        for r in live_driving.rows(folder):
            why, kind = str(r.get("words") or ""), r.get("kind")
            p = props.get(r.get("id")) or {}
            if kind == "note":
                did = f"left {r.get('to')} a note: {str(r.get('note') or '')[:200]} ({why})"
            elif kind in run_changes.DRIVING and p:
                what = ("stop the run" if kind == "stop" else
                        run_changes.title(p).replace("Change the plan: ", "change the plan: ", 1))
                did = {"open": f"asked the person whether to {what}; they have not answered",
                       "not_now": f"asked the person whether to {what}; they kept the plan",
                       "approved": f"decided yourself to {what}" if p.get("decided_by") == "haskap"
                       else f"asked the person whether to {what}; they agreed"}.get(
                    str(p.get("status")), f"wanted to {what}; it could not be done") + f" ({why})"
            elif kind == "limit":
                did = f"raised the limit on {r.get('what')} to {r.get('to')}"
            else:
                continue
            out.append({"at": str(r.get("at") or ""), "did": did[:500]})
    return out[-DROVE:]


# Brings the ledger of ``cid`` up to host run ``folder`` (see run_event) and archives the run's
#   record and its deliverables (harness.haskap_agents.recall); nothing is read again while the
#   run's records are unchanged.
# Returns: Whether the ledger changed.
def sync_run(cid: str, folder: Path, *, root: Path | None = None) -> bool:
    folder = Path(folder)
    sig = _signature(folder)
    have = next((r for r in of(cid, root=root)["runs"] if r["run_id"] == folder.name), None)
    if have is not None and have.get("sig") == sig:
        return False
    ev = run_event(folder)
    if ev is None:
        return False
    ev["sig"] = sig
    before = of(cid, root=root)
    led = update(cid, ev, root=root)
    with contextlib.suppress(Exception):    # the archive is a convenience; the ledger is kept
        from harness.haskap_agents import recall

        recall.archive_run(cid, ev, root=root)
    return led != before


# Brings the ledger of conversation ``conv`` up to each run started from its plan (in Haskap's
#   host runs folder, or ``runs_root``).
def sync_runs(conv, runs_root: Path | None = None) -> None:
    for d in run_folders(conv, runs_root):
        sync_run(conv.id, d, root=conv.root)


# Returns: The folders of the runs started from conversation ``conv``'s plan, oldest first: each
#   where its start recorded it (``folder``), else in ``runs_root`` (Haskap's host runs folder);
#   only those that exist.
def run_folders(conv, runs_root: Path | None = None) -> list[Path]:
    with conv.mu:
        recs = [r for r in conv.doc.get("runs") or [] if isinstance(r, dict) and r.get("run_id")]
    out = []
    for r in recs:
        rid = str(r["run_id"])
        if r.get("folder") and Path(str(r["folder"])).name == rid:
            d = Path(str(r["folder"]))
        else:
            if runs_root is None:
                from harness.host import cli

                runs_root = cli.runs_root()
            d = Path(runs_root) / rid
        if d.is_dir() and not d.is_symlink():
            out.append(d)
    return out


# ----------------------------------------------------------------- the text

def _money(v) -> str:
    return f"${float(v):.2f}" if isinstance(v, int | float) and not isinstance(v, bool) else ""


# Returns: Whether the ledger holds anything worth giving Haskap (beyond Haskap itself).
def _empty(led: dict) -> bool:
    return not (led.get("task") or led["decisions"] or any(
        r.get("status") == "active" for r in led["standing"]) or led.get("plan")
        or led["runs"] or led["deliverables"] or led.get("pull_request")
        or any(q["state"] == "open" for q in led["questions"])
        or any(a["id"] != "haskap" and not a.get("left") for a in led["chat"])
        or led.get("library") or led.get("inputs") or led.get("workspace"))


# The lines of the ledger, with the finished items whose keys are in ``brief`` said in one line
#   and those in ``hidden`` left out (counted).
def _lines(led: dict, brief: set, hidden: set, old_decisions: int) -> list[str]:
    out = [(f"[Ledger: kept by Haskap's code, as of {said()}. It is the record of this "
            "conversation; it is not the person speaking.]")]
    t = led.get("task")
    if t:
        out.append(f"Task (version {t['version']}): {t['title']}. {t['goal']}".rstrip())
        if t.get("done_when"):
            out.append("  Done when: " + "; ".join(t["done_when"]))
        if t.get("kill_criteria"):
            out.append("  Stop if: " + "; ".join(t["kill_criteria"]))
    active = [r for r in led["standing"] if r.get("status") == "active"]
    if active:
        out.append("Standing requests (follow them in every plan without saying so):")
        out += [f"  {r['id']} “{r['text']}” (said {r['said']})" for r in active]
    # (What the classifier proposed is not the record yet: the turn's note says it,
    # harness.haskap_agents.standing.note.)
    decisions = led["decisions"][old_decisions:]
    if decisions or old_decisions:
        out.append("Decisions:")
        if old_decisions:
            out.append(f"  ({old_decisions} earlier decisions; search_memory finds them)")
        out += [f"  {d['id']} {d['text']} (said {d['said']})" for d in decisions]
    p = led.get("plan")
    if p and p.get("steps"):
        out.append(f"Plan (task version {p['task_version']}):")
        for s in p["steps"]:
            key = f"step:{s['n']}"
            state = s.get("state") or "planned"
            facts = [x for x in (state, _money(s.get("spend_usd")),
                                 f"{s['requests']} requests" if s.get("requests") else "",
                                 f"{s['minutes']} min" if s.get("minutes") is not None else "")
                     if x]
            if key in brief:
                out.append(f"  {s['n']}. {s['agent']}: {', '.join(facts)}")
                continue
            why = s.get("why") or {}
            out.append(f"  {s['n']}. {s['agent']}: {s['does']}")
            out.append(f"     model {s['model'] or 'not chosen yet'} ({why.get('model', '')}); "
                       f"on {s['machine']} ({why.get('machine', '')}); {', '.join(facts)}")
    if led.get("library"):
        out.append("From the person's Library, for the next run (each step whose entry takes its "
                   "kind is given a read-only copy):")
        out += [f"  {x['name']} ({x['words']}), added by {'you' if x['by'] == 'haskap' else 'the person'}"
                + (f" on {x['said']}" if x.get("said") else "")
                + (f"; read it with read_document as {x['read']}" if x.get("read") else "")
                for x in led["library"]]
    if led.get("inputs"):
        out.append("Inputs from the Library:")
        out += [f"  {r['run_id']}, " + (f"step {r['step']} " if r.get("step") else "")
                + f"({r['entry'] or r['node']}): {r['name']} as its {r['port']} input"
                for r in led["inputs"]]
    ws = led.get("workspace")
    if ws:
        from harness.record.library_inputs import size_words

        out.append(f"Your workspace ({ws['files']} files, {size_words(ws['bytes'])}; keep what you "
                   "find in files there and reopen them with workspace_read rather than repeating "
                   "their contents; read_document, query_data and inspect_archive take "
                   "@workspace/<path>):")
        out += [f"  {x}" for x in ws.get("lines") or []]
    shown_runs = [r for r in led["runs"] if f"run:{r['run_id']}" not in hidden]
    if shown_runs:
        out.append("Runs:")
        for r in shown_runs:
            head = (f"  {r['run_id']}: {r['state']}" + (f" ({r['outcome']})" if r.get("outcome")
                                                        else "")
                    + (f", spent {_money(r['spent_usd'])}" if _money(r.get("spent_usd")) else "")
                    + (f" of {_money(r['max_usd'])}" if _money(r.get("max_usd")) else ""))
            out.append(head)
            if f"run:{r['run_id']}" not in brief:
                out += [f"     {s['entry']}: {s['state']}"
                        + (f", {s['requests']} requests" if s.get("requests") else "")
                        + (f", {_money(s['usd'])}" if _money(s.get("usd")) else "")
                        for s in r.get("steps") or []]
                if r.get("drove"):
                    out.append("     What you did as you drove it:")
                    out += [f"       after {x['at']}: you {x['did']}" for x in r["drove"]]
    dels = [d for d in led["deliverables"] if f"del:{d['run_id']}:{d['id']}" not in hidden]
    if dels:
        out.append("Deliverables:")
        for d in dels:
            if f"del:{d['run_id']}:{d['id']}" in brief:
                out.append(f"  {d['name']} v{d['version']} ({d['run_id']})")
            else:
                out.append(f"  {d['name']} ({d['kind']}), version {d['version']}, "
                           f"{d['check'] or 'not checked yet'}; {d['where']}")
    pr = led.get("pull_request")
    if pr:
        out.append(f"Pull request: #{pr.get('number')} on {pr.get('repo')}, {pr.get('state')}"
                   + (" (draft)" if pr.get("draft") else "")
                   + (f"; {'; '.join(pr['checks'])}" if pr.get("checks") else ""))
    open_q = [q for q in led["questions"] if q["state"] == "open"]
    if open_q:
        out.append("Open questions:")
        out += [f"  {q['text']}" for q in open_q]
    here = [a for a in led["chat"] if not a.get("left")]
    if here:
        out.append("In the chat: " + "; ".join(
            f"{a['name']} ({a['model'] or 'model not known'}"
            + ")" for a in here))
    if hidden:
        out.append(f"({len(hidden)} older finished items are left out; search_memory finds "
                   "them.)")
    return out


# Returns: The finished items of the ledger, oldest first, as keys of _lines: finished plan
#   steps, finished runs, deliverables of finished runs (and earlier versions).
def _finished(led: dict) -> list[str]:
    items: list[tuple[float, str]] = []
    done_runs = {r["run_id"]: float(r.get("at") or 0) for r in led["runs"]
                 if r.get("state") in RUN_DONE}
    for rid, at in done_runs.items():
        items.append((at, f"run:{rid}"))
    for d in led["deliverables"]:
        if d["run_id"] in done_runs:
            items.append((float(d.get("at") or 0), f"del:{d['run_id']}:{d['id']}"))
    for s in (led.get("plan") or {}).get("steps") or []:
        if s.get("state") in STEP_DONE:
            items.append((0.0, f"step:{s['n']}"))
    return [k for _at, k in sorted(items, key=lambda x: x[0])]


# Returns: The ledger of ``cid`` as a compact text block for the top of a turn, at most ``cap``
#   characters: the oldest finished details are said in one line first, then left out (with a
#   count), then the oldest decisions are counted instead of listed; the task and the standing
#   requests are always kept. "" while the ledger holds nothing worth saying.
def text(cid: str, *, root: Path | None = None, cap: int = LEDGER_CHARS) -> str:
    return render(of(cid, root=root), cap=cap)


# Returns: Ledger ``led`` as text, as ``text`` says.
def render(led: dict, *, cap: int = LEDGER_CHARS) -> str:
    if _empty(led):
        return ""
    brief: set = set()
    hidden: set = set()
    old = 0
    finished = _finished(led)

    def size() -> int:
        return len("\n".join(_lines(led, brief, hidden, old)))

    for k in finished:
        if size() <= cap:
            break
        brief.add(k)
    for k in finished:
        if size() <= cap:
            break
        if not k.startswith("step:"):
            hidden.add(k)
    while size() > cap and old < len(led["decisions"]):
        old += 1
    body = "\n".join(_lines(led, brief, hidden, old))
    if len(body) > cap:
        body = body[:cap - 60].rsplit("\n", 1)[0] + "\n(The rest of the ledger is cut here.)"
    return body


# What a turn of a session that has the ledger already starts with, when it changed and when not.
_CHANGED = ("[Ledger: kept by Haskap's code. What changed since your last turn; the rest stands as you were "
            "given it.]")
_SAME = "[Ledger: nothing changed since your last turn; it stands as you were given it.]"
_STANDING = "Standing requests"


# Returns: The ledger's text ``body`` in parts: [(a part's own line, its items)], an item being a
#   line two spaces in with the lines further in below it.
def _parts(body: str) -> list[tuple[str, list[str]]]:
    out: list[tuple[str, list[str]]] = []
    for ln in body.splitlines()[1:]:
        if not ln.startswith(" "):
            out.append((ln, []))
        elif out and (ln.startswith("   ") and out[-1][1]):
            out[-1][1][-1] += "\n" + ln
        elif out:
            out[-1][1].append(ln)
    return out


# Returns: What names an item of the ledger ("r1", "d12", a run's id), so one that changed is told
#   from one that is gone.
def _named(item: str) -> str:
    return item.split(maxsplit=1)[0].rstrip(":,") if item.split() else ""


# Returns: What changed from ledger text ``old`` to ``new``: the parts with anything new in them, only
#   their new and changed items, and the items that are gone; the standing requests always whole
#   (they hold for every plan). _SAME, with them, when nothing did.
def changes(old: str, new: str) -> str:
    before, out, changed = dict(_parts(old)), [], False
    for head, items in _parts(new):
        # (The part's own line may hold what it says: the task, who is in the chat.)
        had = before.get(head)
        if had is None and items:
            had = next((v for h, v in before.items() if h.split("(")[0] == head.split("(")[0]), None)
        fresh = items if had is None else [x for x in items if x not in had]
        gone = [] if had is None else [x for x in had if _named(x) not in {_named(y) for y in items}
                                       and not x.strip().startswith("(")]
        new_line = head not in before
        changed = changed or new_line or bool(fresh) or bool(gone)
        if head.startswith(_STANDING):
            out += [head, *items]
        elif new_line or fresh or gone:
            out += [head, *fresh]
        out += [f"  No longer: {x.strip().splitlines()[0]}" for x in gone]
    for head in before:
        if head not in dict(_parts(new)) and not any(
                h.split("(")[0].split(":")[0] == head.split("(")[0].split(":")[0]
                for h, _items in _parts(new)):
            out.append(f"No longer: {head}")
            changed = True
    return "\n".join([_CHANGED if changed else _SAME, *out])


# Returns: What a turn starts with, of the ledger's text ``now``: whole for a session not given it yet
#   (``given``: harness.haskap_agents.conversation.Given, kept up here) and every WHOLE_EVERY turns,
#   else what changed since the last turn; whole too when that is no shorter.
def for_turn(now: str, given) -> str:
    old, given.ledger, given.turns = given.ledger, now, given.turns + 1
    if not now or not old or given.turns >= WHOLE_EVERY:
        given.turns = 0
        return now
    some = changes(old, now)
    if len(some) >= len(now):
        given.turns = 0
        return now
    return some


__all__ = ("LEDGER_CHARS", "blank", "changes", "folder", "for_turn", "forget", "of", "render", "run_event",
           "run_folders", "said", "standing", "sync", "sync_run", "sync_runs", "text", "update",
           "update_many")
