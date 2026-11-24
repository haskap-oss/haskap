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
# KEPT it had}], oldest first, at most MOST: the oldest beyond that are dropped). A conversation
# started before these were recorded has neither: its plans already replaced are not kept, and
# the one it holds now is placed by what the conversation did (``_proposed``). Pure functions on
# the record (the caller holds its lock), no files: the record's own save keeps them.

from __future__ import annotations

import copy

# The most earlier versions a conversation keeps.
MOST = 20
# What an earlier version's card shows, as the record held it when the plan was replaced.
KEPT = ("task", "plan", "alternatives", "from_workflow", "library", "setup", "connection")
# The workflow Haskap made for that version itself (the one built from the steps is built again).
OWN_WORKFLOW = ("workflow", "workflow_from", "workflow_task_version", "workflow_notes")


# Returns: The version of the plan on record ``doc`` (0: none).
def version_of(doc: dict) -> int:
    return int((doc.get("task") or {}).get("version") or 0)


# Returns: When the plan on record ``doc`` was proposed (epoch seconds): as recorded, else, for a
#   conversation from before that was recorded, the last propose_task that was taken (``turns``,
#   harness.haskap_agents.activity's view), else Haskap's last reply, else None.
def _proposed(doc: dict, turns: list[dict] | None) -> float | None:
    if isinstance(doc.get("plan_at"), int | float):
        return doc["plan_at"]
    done = [a.get("t1") or a.get("t0") for t in turns or [] for a in t.get("actions") or []
            if a.get("tool") == "propose_task" and a.get("state") == "done"]
    said = [m.get("at") for m in doc.get("messages") or []
            if m.get("who") == "planner" and not m.get("opening")]
    return next((x for x in reversed([*said, *done]) if isinstance(x, int | float)), None)


# Keeps the plan on record ``doc`` (its lock held), which is about to be replaced at ``now``.
#   turns: the conversation's activity, read only when when it was proposed is not recorded.
def keep(doc: dict, now: float, turns=None) -> None:
    version = version_of(doc)
    if not version:
        return
    at = _proposed(doc, turns() if callable(turns) and "plan_at" not in doc else None)
    rec = {"version": version, "at": at, "until": now,
           **{k: copy.deepcopy(doc[k]) for k in KEPT if doc.get(k) not in (None, [], {})}}
    if doc.get("workflow_from") == "haskap" and doc.get("workflow"):
        rec.update({k: copy.deepcopy(doc.get(k)) for k in OWN_WORKFLOW})
    kept = [r for r in doc.get("plan_history") or []
            if isinstance(r, dict) and r.get("version") != version]
    doc["plan_history"] = [*kept, rec][-MOST:]


# Returns: The earlier versions kept on record ``doc``, for the page's collapsed cards: [{"version",
#   "at", "title", "steps" (how many)}], oldest first.
def briefs(doc: dict) -> list[dict]:
    return [{"version": int(r.get("version") or 0), "at": r.get("at"),
             "title": str((r.get("task") or {}).get("title") or ""),
             "steps": len(r.get("plan") or [])}
            for r in doc.get("plan_history") or [] if isinstance(r, dict) and r.get("task")]


# Returns: Conversation view ``v`` as it stood with version ``version`` of its plan, its runs only
#   those started from that version; None when that version is not kept on record ``doc``.
def as_of(v: dict, doc: dict, version: int) -> dict | None:
    rec = next((r for r in doc.get("plan_history") or []
                if isinstance(r, dict) and r.get("version") == version and r.get("task")), None)
    if rec is None:
        return None
    out = dict(v)
    for k in (*KEPT, *OWN_WORKFLOW):
        out[k] = copy.deepcopy(rec.get(k))
    out["plan"] = out["plan"] or []
    out["plan_at"] = rec.get("at")
    out["plan_saved"] = None
    out["runs"] = [r for r in v.get("runs") or []
                   if isinstance(r, dict) and r.get("task_version") == version]
    return out
