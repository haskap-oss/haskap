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

from harness.record import conversations as conv
from harness.ui.words import tr

KINDS = ("first", "revision", "continued", "resumed")
UNTITLED = "Untitled conversation"


# Returns: A run's task title from its facts: its request made concise, else its ticket's
#   headline; "" when it has neither.
def task_title(f: dict) -> str:
    from harness.ui import conversation_list

    return conv.request_title(str(f.get("objective") or "")) \
        or conv.request_title(conversation_list.ticket_headline(str(f.get("ticket_path") or "")))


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


