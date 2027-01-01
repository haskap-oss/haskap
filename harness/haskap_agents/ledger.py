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

from harness.platform import native
from harness.record.jsonl import MAX_ARTIFACT
from harness.runtime.data_copy import deepcopy

# What is worked out of a ledger and of a run's records: harness/platform/shared/native/src/haskap_agents/ledger.rs
#   (its text: ledger_text.rs).
_LEDGER = native.part("ledger")

VERSION = 1
# The most characters of the ledger given at the top of a turn.
LEDGER_CHARS = 6000
# The most of what Haskap did as it drove a run that is kept with it.
DROVE = 8
# A session is given the ledger whole, then what changed; whole again after this many turns.
WHOLE_EVERY = 12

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


# (Nothing is written of a conversation deleted for good: a run of it still going on brings nothing of it back.)
def _write(cid: str, led: dict, root: Path | None) -> None:
    from harness.haskap_agents import keeping
    from harness.runtime import private_json

    with contextlib.suppress(keeping.Deleted), keeping.kept(cid, root):
        private_json.write_json(_path(cid, root), led)


# ----------------------------------------------------------------- the API

# Returns: The ledger of conversation ``cid`` (a copy).
def of(cid: str, *, root: Path | None = None) -> dict:
    with _lock(cid):
        return _read(cid, root)


# Applies ``event`` to the ledger of ``cid`` and saves it when it changed.
# Returns: The ledger after it (a copy); its "last" names what the event made (a standing
#   request's or decision's id), when it made one.
# Errors: ValueError for an event that is not one.
def update(cid: str, event: dict, *, root: Path | None = None) -> dict:
    return update_many(cid, [event], root=root)


# Applies ``events`` in order (one read and at most one write).
def update_many(cid: str, events: list[dict], *, root: Path | None = None) -> dict:
    return _applied(cid, lambda led: events, root)[0]


# Applies the events ``of_it`` gives for the ledger of ``cid``, in order, and saves it when they changed it.
# Returns: (the ledger after them, whether they changed it).
def _applied(cid: str, of_it, root: Path | None) -> tuple[dict, bool]:
    folder(cid, root)                       # (an id that is not a conversation's is refused)
    with _lock(cid):
        led = _read(cid, root)
        changed = _LEDGER.apply(led, of_it(led))
        if changed:
            led["updated"] = _now()
            _write(cid, led, root)
        return led, changed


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


# Returns: The minutes from ISO time ``a`` to ``b``, None when one is no time.
def _minutes(a: str, b: str) -> float | None:
    from datetime import datetime

    try:
        t0 = datetime.fromisoformat(str(a))
        t1 = datetime.fromisoformat(str(b))
    except ValueError:
        return None
    return round((t1 - t0).total_seconds() / 60, 1)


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
    _applied(conv.id, lambda led: _LEDGER.from_record(d, led), conv.root)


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
    usage = []
    with contextlib.suppress(Exception):     # spend per step is shown when it can be read
        from harness.host import estimate

        usage = estimate.usage_of(folder)["steps"]
    # (What was decided before it went back to a step is the run's it went back in: harness.host.go_back.)
    told = _LEDGER.of_run(folder, desc["run_id"], usage, _tries(folder), MAX_ARTIFACT)
    ev["steps"] = told["steps"]
    ev["drove"] = [*told["raced"], *_drove(folder)][-DROVE:]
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
    ev["deliverables"], ev["decisions"] = dels, told["decisions"]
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


# Returns: The attempts at each step of run ``folder`` that two agents try (harness.host.race): {attempt: (step, which)}.
def _tries(folder: Path) -> dict:
    from harness.host import workflow as hw

    try:
        return hw.attempts(json.loads((Path(folder) / "host" / "workflow.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {}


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


# Runs whose records say nothing the ledger does not hold: {(ledger, run folder): (the ledger's stamp, the records')}.
_HELD: dict[tuple[str, str], tuple] = {}
HELD_RUNS = 200


# Returns: What changes when the file at ``path`` is written anew.
def _stamp(path: Path) -> tuple[int, int, int]:
    s = path.stat()
    return s.st_ino, s.st_size, s.st_mtime_ns


# Brings the ledger of ``cid`` up to host run ``folder`` (see run_event) and archives the run's
#   record and its deliverables (harness.haskap_agents.recall); nothing is read again while the
#   run's records are unchanged, and nothing is written when they say nothing new (a run at work
#   records each thing it does: most of it is not the ledger's).
# Returns: Whether the ledger changed.
# Errors: ValueError for an id that is not a conversation's.
def sync_run(cid: str, folder: Path, *, root: Path | None = None) -> bool:
    folder, path = Path(folder), _path(cid, root)
    sig, key = _LEDGER.signature(folder), (str(path), str(folder))
    with contextlib.suppress(OSError):
        if _HELD.get(key) == (_stamp(path), sig):
            return False
    have = next((r for r in of(cid, root=root)["runs"] if r["run_id"] == folder.name), None)
    if have is not None and have.get("sig") == sig:
        return False
    ev = run_event(folder)
    if ev is None:
        return False

    def news(led: dict) -> list[dict]:
        was = next((r.get("sig") for r in led["runs"] if r["run_id"] == ev["run_id"]), None)
        if was is not None and not _LEDGER.apply(deepcopy(led), [{**ev, "sig": was}]):
            return []
        return [{**ev, "sig": sig}]

    with _lock(cid):
        _led, changed = _applied(cid, news, root)
        if not changed:
            with contextlib.suppress(OSError):
                if len(_HELD) >= HELD_RUNS:
                    _HELD.clear()
                _HELD[key] = (_stamp(path), sig)
            return False
    with contextlib.suppress(Exception):    # the archive is a convenience; the ledger is kept
        from harness.haskap_agents import recall

        recall.archive_run(cid, ev, root=root)
    return True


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

# Returns: The ledger of ``cid`` as a compact text block for the top of a turn, at most ``cap``
#   characters: the oldest finished details are said in one line first, then left out (with a
#   count), then the oldest decisions are counted instead of listed; the task and the standing
#   requests are always kept. "" while the ledger holds nothing worth saying.
def text(cid: str, *, root: Path | None = None, cap: int = LEDGER_CHARS) -> str:
    from harness.record import redaction

    return redaction.hiding()(render(of(cid, root=root), cap=cap))


# Returns: Ledger ``led`` as text, as ``text`` says.
def render(led: dict, *, cap: int = LEDGER_CHARS) -> str:
    return _LEDGER.render(led, cap)


# Returns: What changed from ledger text ``old`` to ``new``: the parts with anything new in them, only
#   their new and changed items, and the items that are gone; the standing requests always whole
#   (they hold for every plan). Only a line that says so, with them, when nothing did.
def changes(old: str, new: str) -> str:
    return _LEDGER.changes(old, new)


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
