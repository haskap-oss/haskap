# harness/ui/run_naming.py
# Purpose: Names runs one way for every view: how a run relates to earlier runs, where its work continues, and its title.
# Used by: harness.ui.conversation_list, harness.ui.conversation_care,
#   harness.context (project_index, project_sources).
# Read from authoritative records only, never from a model, and no record is changed:
# - A run is its own entry (a run started from a terminal): it is named by its task, and no
#   conversation is made up for it.
# - A run's relation: "revision" (Request changes; the stored revision number less one,
#   harness.record.revision.shown_number), "continued" (a new run that continues an earlier
#   one: a resume, a continuation after a limit, a take-up after a restart), "resumed" (the
#   same run taken over again in place by another window: control_reattached) or "first".
# - A run that a later run continues (and that later run did not refuse to start) is
#   "continued in" the newest such run, and waits for nothing.
# - A run's title is its request, made concise (harness.record.conversations.request_title),
#   else its ticket's headline; a title the person gave is kept.
# Light: run facts are harness.ui.conversation_list.run_facts (kept per run, read on as a log
# grows).

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from harness.record import conversations as conv
from harness.ui.words import tr

KINDS = ("first", "revision", "continued", "resumed")
UNTITLED = "Untitled conversation"


# Returns: {run id: facts} of every run whose start is recorded, from the state's run roots (the
#   first place that has it).
def facts_of(state) -> dict[str, dict]:
    from harness.record import run_dirs
    from harness.ui import conversation_list

    out: dict[str, dict] = {}
    for _source, d in run_dirs.run_dirs(state.roots):
        if d.name in out:
            continue
        f = conversation_list.run_facts(d)
        if f.get("start"):
            out[d.name] = f
    return out


# Returns: A sort key for a recorded start time: earlier first, an unreadable one last.
def _when(ts: str) -> tuple[int, float]:
    try:
        return 0, datetime.fromisoformat(str(ts)).timestamp()
    except (TypeError, ValueError):
        return 1, 0.0


# Returns: A run's task title from its facts: its request made concise, else its ticket's
#   headline; "" when it has neither.
def task_title(f: dict) -> str:
    from harness.ui import conversation_list

    return conv.request_title(str(f.get("objective") or "")) \
        or conv.request_title(conversation_list.ticket_headline(str(f.get("ticket_path") or "")))


# Names every run of facts (facts_of).
# Returns: {run id: {"relation" {"kind" (KINDS), "revision" (shown number or None),
#   "from_run_id"}, "continued_in_run_id", "revised_in_run_id" (its newest revision run),
#   "display_label" (its task title)}}. A record an unsupported development version made
#   (facts "unsupported") is named like any other.
def name_runs(facts: dict[str, dict]) -> dict[str, dict]:
    from harness.record.revision import shown_number

    runs = facts
    later: dict[str, list[str]] = {}
    revised: dict[str, list[str]] = {}
    for rid, f in runs.items():
        if f.get("resumed_from") and not f.get("revision_of") and not f.get("refused"):
            later.setdefault(f["resumed_from"], []).append(rid)
        if f.get("revision_of"):
            revised.setdefault(f["revision_of"], []).append(rid)

    # Returns: The newest of the runs ids ("" for none).
    def newest(ids: list[str]) -> str:
        return max(ids, key=lambda r: (_when(runs[r].get("started") or ""), r)) if ids else ""

    out: dict[str, dict] = {}
    for rid, f in runs.items():
        rel = {"kind": "first", "revision": None,
               "from_run_id": f.get("revision_of") or f.get("resumed_from") or ""}
        if f.get("revision_of"):
            rel.update(kind="revision", revision=shown_number(f.get("revision")) or None)
        elif f.get("resumed_from"):
            rel["kind"] = "continued"
        elif f.get("reattached"):
            rel["kind"] = "resumed"
        out[rid] = {"relation": rel, "continued_in_run_id": newest(later.get(rid) or []),
                    "revised_in_run_id": newest(revised.get(rid) or []),
                    "display_label": task_title(f)}
    return out


# Returns: title(cid), the title shown for conversation cid: the title its person gave, else a
#   stored automatic one, else auto(cid), else UNTITLED.
# Inputs: recs (the conversations store's records by id), auto(cid) (the automatic title of a
#   conversation, "" when none).
def make_titler(recs: dict, auto: Callable[[str], str]) -> Callable[[str], str]:
    def title(cid: str) -> str:
        r = recs.get(cid) or {}
        if r.get("title") and r.get("title_source") == "user":
            return r["title"]
        return r.get("title") or auto(cid) or tr("Untitled conversation")
    return title


# Returns: The title shown for conversation cid (a run's own entry), as the sidebar shows it
#   (make_titler over the store and the run's facts).
def conversation_title(state, cid: str) -> str:
    return make_titler(conv.read_all(state.tickets_root)["conversations"],
                       lambda c: task_title(_facts_of_run(state, c)))(cid)


# Returns: The facts of run rid (harness.ui.conversation_list.run_facts; {} when it is not found).
def _facts_of_run(state, rid: str) -> dict:
    from harness.record import run_dirs
    from harness.ui import conversation_list

    found = run_dirs.find_run(state.roots, rid) if rid else None
    return conversation_list.run_facts(found[1]) if found else {}


# Returns: Run run_id's naming (name_runs) with what its page's breadcrumb shows: "title" (its
#   own entry's title, its task) and "project" ({"id", "name"} of the project its entry is in,
#   or None); None for a run whose start is not recorded.
def for_run(state, run_id: str) -> dict | None:
    got = name_runs(facts_of(state)).get(run_id)
    if got is None:
        return None
    store = conv.read_all(state.tickets_root)
    pid = (store["conversations"].get(run_id) or {}).get("project_id") or ""
    project = store["projects"].get(pid) if pid else None
    return {**got, "title": conversation_title(state, run_id),
            "project": {"id": pid, "name": project["name"]} if project else None}
