# harness/haskap_agents/plan_versions.py
# Purpose: The earlier versions of a conversation's plan. A plan Haskap proposes replaces the one
#   before it on the conversation's record (its "task", "plan", "workflow", ...), which stays the
#   only plan anything reads, starts or is told of; what it replaced is kept here, as it stood
#   then, for its card, which stays in the chat where it was proposed, read only.
# Used by: harness.haskap_agents.planner (propose_task keeps the plan it replaces; a
#   conversation's view lists what is kept; plan_version reads one), harness.ui.plan_runs (an
#   earlier version's card), tests/haskap_agents/test_plan_versions.py.
#
# On the record: "plan_at" (when the plan on it was proposed, epoch seconds) and "plan_history"
# ([{"version", "at" (when it was proposed), "until" (when it was replaced), and the fields of
# KEPT it had}], oldest first, at most MOST: the oldest beyond that are dropped). Pure functions on
# the record (the caller holds its lock), no files: the record's own save keeps them.

from __future__ import annotations

from harness.runtime.data_copy import deepcopy

# The most earlier versions a conversation keeps.
MOST = 20
# What an earlier version's card shows, as the record held it when the plan was replaced.
KEPT = ("task", "plan", "alternatives", "from_workflow", "library", "setup", "connection",
        "plan_spread")
# The workflow Haskap made for that version itself (the one built from the steps is built again).
OWN_WORKFLOW = ("workflow", "workflow_from", "workflow_task_version", "workflow_notes")


# Returns: The version of the plan on record ``doc`` (0: none).
def version_of(doc: dict) -> int:
    return int((doc.get("task") or {}).get("version") or 0)


# Keeps the plan on record ``doc`` (its lock held), which is about to be replaced at ``now``.
def keep(doc: dict, now: float) -> None:
    version = version_of(doc)
    if not version:
        return
    at = doc.get("plan_at") if isinstance(doc.get("plan_at"), int | float) else None
    rec = {"version": version, "at": at, "until": now,
           **{k: deepcopy(doc[k]) for k in KEPT if doc.get(k) not in (None, [], {})}}
    if doc.get("workflow_from") == "haskap" and doc.get("workflow"):
        rec.update({k: deepcopy(doc.get(k)) for k in OWN_WORKFLOW})
    kept = [r for r in doc.get("plan_history") or []
            if isinstance(r, dict) and r.get("version") != version]
    doc["plan_history"] = [*kept, rec][-MOST:]


# Returns: What plan step ``s`` is called: its title, else its entry's id.
def _name(s: dict) -> str:
    return str(s.get("title") or s.get("entry") or "")


# Returns: What plan steps ``new`` do otherwise than ``old``: [{"kind": "add" | "drop" | "change",
#   "step" (what it is called)}], in the plan's order, what was left out last. A step is the one of
#   the same name, else of the same route and entry; its own words, entry, route, model or
#   machine make it a changed one.
def changes(old: list[dict], new: list[dict]) -> list[dict]:
    left, out = [s for s in old if isinstance(s, dict)], []
    same = ("title", "does", "entry", "entry_point", "route", "machine")
    news = [s for s in new if isinstance(s, dict)]
    pair: dict[int, dict] = {}
    for alike in (lambda a, b: _name(a) == _name(b) and a.get("entry") == b.get("entry"),
                  lambda a, b: a.get("route") and (a.get("route"), a.get("entry")) == (b.get("route"),
                                                                                       b.get("entry"))):
        for k, s in enumerate(news):
            was = None if k in pair else next((o for o in left if alike(o, s)), None)
            if was is not None:
                pair[k] = was
                left.remove(was)
    for k, s in enumerate(news):
        if k not in pair:
            out.append({"kind": "add", "step": _name(s)})
        elif any(pair[k].get(f) != s.get(f) for f in same):
            out.append({"kind": "change", "step": _name(s)})
    return [*out, *({"kind": "drop", "step": _name(s)} for s in left)]


# Returns: The earlier versions kept on record ``doc``, for the page's collapsed cards and the
#   Workspace panel's Plan: [{"version", "at", "title", "steps" (how many), "changes" (from the kept
#   version before it; None for the first)}], oldest first.
def briefs(doc: dict) -> list[dict]:
    kept = [r for r in doc.get("plan_history") or [] if isinstance(r, dict) and r.get("task")]
    return [{"version": int(r.get("version") or 0), "at": r.get("at"),
             "title": str((r.get("task") or {}).get("title") or ""),
             "steps": len(r.get("plan") or []),
             "changes": changes(kept[k - 1].get("plan") or [], r.get("plan") or []) if k else None}
            for k, r in enumerate(kept)]


# Returns: What the plan on record ``doc`` changed from the version before it; None when none is kept.
def last_changes(doc: dict) -> list[dict] | None:
    kept = [r for r in doc.get("plan_history") or [] if isinstance(r, dict) and r.get("task")]
    return changes(kept[-1].get("plan") or [], doc.get("plan") or []) if kept else None


# Returns: Conversation view ``v`` as it stood with version ``version`` of its plan, its runs only
#   those started from that version; None when that version is not kept on record ``doc``.
def as_of(v: dict, doc: dict, version: int) -> dict | None:
    rec = next((r for r in doc.get("plan_history") or []
                if isinstance(r, dict) and r.get("version") == version and r.get("task")), None)
    if rec is None:
        return None
    out = dict(v)
    for k in (*KEPT, *OWN_WORKFLOW):
        out[k] = deepcopy(rec.get(k))
    out["plan"] = out["plan"] or []
    out["plan_at"] = rec.get("at")
    out["plan_saved"] = None
    out["runs"] = [r for r in v.get("runs") or []
                   if isinstance(r, dict) and r.get("task_version") == version]
    return out
