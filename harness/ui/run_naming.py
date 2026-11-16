# harness/ui/run_naming.py
# Purpose: Names runs and conversations one way for every view: the conversation a run belongs to, its number there, how it relates to earlier runs, where its work continues, and a conversation's automatic title.
# Used by: harness.ui.server (GET /api/runs rows, a run's live view), harness.ui.conversation_list,
#   harness.ui.conversation_care.
# Read from authoritative records only, never from a model, and no record is changed:
# - A run's conversation is the session its audit log links (spec_session_linked); else the
#   conversation of the run it revises or continues (revision_started, run_start.resumed_from);
#   else, for a run that ended before the link is written (the link follows the working copy,
#   so a run refused at its start checks has none), the one conversation whose ticket its
#   run_start names. A run with none of these is a run started without a conversation (from a
#   terminal): it is named by its task, and no conversation is made up for it.
# - Runs are numbered per conversation in the order they started: Run 1, Run 2, ...
# - A run's relation: "revision" (Request changes; the stored revision number less one,
#   harness.record.revision.shown_number), "continued" (a new run that continues an earlier
#   one: a resume, a continuation after a limit, a take-up after a restart), "resumed" (the
#   same run taken over again in place by another window: control_reattached), "attempt" (the
#   task started again from scratch) or "first".
# - A run that a later run continues (and that later run did not refuse to start) is
#   "continued in" the newest such run, and waits for nothing.
# - A conversation's automatic title is the person's opening request, made concise
#   (harness.decide.conversations.request_title), else its ticket's headline; a title the
#   person gave is kept; a clarification is "Changes to" its original conversation's title.
# Light: run facts are harness.ui.conversation_list.run_facts (kept per run, read on as a log
# grows) and conversations are their session header lines.

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from harness.decide import conversations as conv

KINDS = ("first", "attempt", "revision", "continued", "resumed")
# The run part of the breadcrumb of a conversation turn's record (the Task Planner writing a task).
TURN_LABEL = "Task writing"
# A run named in a recorded reason ("held by run run-1a2b3c4d5e6f").
_RUN_IN_TEXT = re.compile(r"\brun (run-[A-Za-z0-9][\w.-]*[A-Za-z0-9])")
UNTITLED = "Untitled conversation"
# The deepest chain of runs (or clarifications) followed to find a conversation.
_DEPTH = 64


# Returns: {run id: facts} of every run whose start is recorded (spec turns included), from the
#   state's run roots (the first place that has it).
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


# Returns: path as it resolves now (a recorded path mapped to where it is, harness.paths).
def _resolved(path: str) -> str:
    from harness import paths as _paths

    try:
        return str(Path(_paths.recorded_file(path)).resolve())
    except (OSError, ValueError):
        return str(path)


# Returns: {resolved ticket path: session id} for each ticket exactly one conversation's header
#   names (ticket_path).
def _ticket_owners(heads: dict[str, dict]) -> dict[str, str]:
    seen: dict[str, list[str]] = {}
    for sid, h in heads.items():
        t = str(h.get("ticket_path") or "")
        if t:
            seen.setdefault(_resolved(t), []).append(sid)
    return {t: sids[0] for t, sids in seen.items() if len(sids) == 1}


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


# Returns: The words of a relation after "Run n": "Revision 2", "Continued from Run 1",
#   "New attempt"; "" for a first run and for a run only taken over again in place (kind
#   "resumed": the same run, its control reattached after a restart, not a later one).
def relation_words(rel: dict) -> str:
    kind = rel.get("kind")
    if kind == "revision":
        return f"Revision {rel['revision']}" if rel.get("revision") else "Revision"
    if kind == "continued":
        n = rel.get("from_run_number")
        return f"Continued from Run {n}" if n else "Continued from the earlier run"
    if kind == "attempt":
        return "New attempt"
    return ""


# Returns: The label of run number n with relation rel: "Run 3 · Revision 2", "Run 1".
def label_of(n: int, rel: dict) -> str:
    words = relation_words(rel)
    return f"Run {n}" + (f" · {words}" if words else "")


# Names every run of facts (facts_of) against the conversations whose header lines are heads
#   (harness.ui.conversation_list.session_heads).
# Returns: {run id: {"conversation_id" ("" for a run with none), "run_number" (None without a
#   conversation), "relation" {"kind" (KINDS), "revision" (shown number or None),
#   "from_run_number", "from_run_id"}, "continued_in_run_id", "continued_in_run_number",
#   "revised_in_run_id", "revised_in_run_number" (its newest revision run), "display_label"
#   ("Run 2 · Revision 1"; the task title for a run with no conversation)}}. A spec turn (a
#   conversation turn's record) is not a run here and is left out; a record an unsupported
#   development version made (facts "unsupported") belongs to no conversation and has no number.
def name_runs(facts: dict[str, dict], heads: dict[str, dict]) -> dict[str, dict]:
    from harness.record.revision import shown_number

    runs = {rid: f for rid, f in facts.items() if not f.get("spec_turn_of")}
    tickets = _ticket_owners(heads)
    owner: dict[str, str] = {}

    # Returns: The conversation of run rid (see the header), followed through what it revises
    #   or continues.
    def conversation(rid: str, depth: int = 0) -> str:
        if rid in owner:
            return owner[rid]
        f = runs.get(rid)
        if f is None or depth > _DEPTH or f.get("unsupported"):
            return ""
        got = f.get("session_id") or ""
        parent = f.get("revision_of") or f.get("resumed_from") or ""
        if not got and parent and parent != rid and parent in runs:
            got = conversation(parent, depth + 1)
        if not got and not f.get("copied") and f.get("ticket_path"):
            got = tickets.get(_resolved(f["ticket_path"]), "")
        owner[rid] = got
        return got

    by_conv: dict[str, list[str]] = {}
    for rid in runs:
        c = conversation(rid)
        if c:
            by_conv.setdefault(c, []).append(rid)
    number: dict[str, int] = {}
    for ids in by_conv.values():
        ids.sort(key=lambda r: (_when(runs[r].get("started") or ""), r))
        for i, r in enumerate(ids, 1):
            number[r] = i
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
        c = owner.get(rid, "")
        parent = f.get("revision_of") or f.get("resumed_from") or ""
        rel = {"kind": "first", "revision": None,
               "from_run_number": number.get(parent) if parent and c
               and owner.get(parent) == c else None,
               "from_run_id": parent}
        if f.get("revision_of"):
            rel.update(kind="revision", revision=shown_number(f.get("revision")) or None)
        elif f.get("resumed_from"):
            rel["kind"] = "continued"
        elif f.get("reattached"):
            rel["kind"] = "resumed"
        elif number.get(rid, 1) > 1:
            rel["kind"] = "attempt"
        went, rev = newest(later.get(rid) or []), newest(revised.get(rid) or [])
        out[rid] = {"conversation_id": c, "run_number": number.get(rid),
                    "relation": rel, "continued_in_run_id": went,
                    "continued_in_run_number": number.get(went) if went else None,
                    "revised_in_run_id": rev,
                    "revised_in_run_number": number.get(rev) if rev else None,
                    "display_label": label_of(number[rid], rel) if rid in number
                    else task_title(f)}
    return out


# Returns: title(cid), the title shown for conversation cid: the title its person gave; for a
#   clarification, "Changes to" its original conversation's title; else a stored automatic one
#   with no original to follow; else auto(cid); else UNTITLED.
# Inputs: recs (the conversations store's records by id), auto(cid) (the automatic title of a
#   conversation, "" when none), run_owner(run id) (the conversation of a run, "" when none).
def make_titler(recs: dict, auto: Callable[[str], str],
                run_owner: Callable[[str], str]) -> Callable[[str], str]:
    def title(cid: str, depth: int = 0) -> str:
        r = recs.get(cid) or {}
        if r.get("title") and r.get("title_source") == "user":
            return r["title"]
        cl = next((x for x in r.get("relations") or [] if x.get("kind") == "clarification"),
                  None)
        if cl and depth < 3:
            of = cl.get("of") or {}
            target = (run_owner(of.get("id", "")) or of.get("id", "")) \
                if of.get("kind") == "run" else of.get("id", "")
            base = title(target, depth + 1) if target and target != cid else ""
            if base and base != UNTITLED:
                return f'Changes to "{base}"'
        return r.get("title") or auto(cid) or UNTITLED
    return title


# Returns: The automatic title of a conversation whose header line is h: its opening request
#   made concise, else its ticket's headline; "".
def session_auto(h: dict | None) -> str:
    from harness.ui import conversation_list

    if not h:
        return ""
    return conv.request_title(str(h.get("objective") or "")) or conv.request_title(
        conversation_list.ticket_headline(str(h.get("ticket_path") or "")))


# Adds each run's naming (name_runs) to the GET /api/runs rows, and leaves a run continued in a
#   later run waiting for nothing: its resume action is dropped and the later run named
#   ("resumed_as"), as the run page's resumed_later does for one run.
# Returns: rows, changed in place.
def name_rows(state, rows: list[dict]) -> list[dict]:
    from harness.record.run_dirs import RESUMES
    from harness.ui import conversation_list

    names = name_runs(facts_of(state), conversation_list.session_heads(state.tickets_root))
    for row in rows:
        n = names.get(row.get("run_id") or "") or {}
        row.update(conversation_id=n.get("conversation_id") or "",
                   run_number=n.get("run_number"), relation=n.get("relation"),
                   continued_in_run_id=n.get("continued_in_run_id") or "",
                   continued_in_run_number=n.get("continued_in_run_number"),
                   revised_in_run_id=n.get("revised_in_run_id") or "",
                   revised_in_run_number=n.get("revised_in_run_number"),
                   display_label=n.get("display_label") or "")
        phase = row.get("phase") if isinstance(row.get("phase"), dict) else None
        if row["continued_in_run_id"] and phase is not None and not row.get("live") \
                and phase.get("action") in RESUMES:
            row["phase"] = {**{k: v for k, v in phase.items() if k != "also"}, "action": "",
                            "resumed_as": row["continued_in_run_id"],
                            "next": "Resumed as a later run: its work continues there."}
    return rows


# Returns: (title, names, recs, store, heads, facts): title(cid) as the sidebar titles
#   conversation cid (make_titler over the store, session header lines and run facts), the runs'
#   names (name_runs), the store's records and the store, the session header lines and the runs'
#   facts (facts_of).
def _context(state):
    from harness.ui import conversation_list

    facts = facts_of(state)
    heads = conversation_list.session_heads(state.tickets_root)
    names = name_runs(facts, heads)
    store = conv.read_all(state.tickets_root)

    # Returns: The automatic title of conversation cid (a session's, else a run's own).
    def auto(cid: str) -> str:
        if cid in heads:
            return session_auto(heads[cid])
        return task_title(facts[cid]) if cid in facts else ""

    title = make_titler(store["conversations"], auto,
                        lambda rid: (names.get(rid) or {}).get("conversation_id") or "")
    return title, names, store["conversations"], store, heads, facts


# Returns: The title shown for conversation cid, as the sidebar shows it (make_titler), read
#   lightly: the store, the header lines of cid and of a conversation it is a clarification of,
#   and the facts of the runs named on the way.
def conversation_title(state, cid: str) -> str:
    from harness.decide import spec_session

    heads: dict[str, dict | None] = {}

    # Returns: The header line of session sid, or None.
    def head(sid: str) -> dict | None:
        if sid not in heads:
            try:
                heads[sid] = spec_session.header(state.tickets_root, sid)
            except (spec_session.SessionError, OSError, ValueError):
                heads[sid] = None
        return heads[sid]

    # Returns: The automatic title of conversation c (a session's, else a run's own).
    def auto(c: str) -> str:
        h = head(c)
        return session_auto(h) if h else task_title(_facts_of_run(state, c))

    return make_titler(conv.read_all(state.tickets_root)["conversations"], auto,
                       lambda rid: owner_of(state, rid))(cid)


# Returns: The facts of run rid (harness.ui.conversation_list.run_facts; {} when it is not found).
def _facts_of_run(state, rid: str) -> dict:
    from harness.record import run_dirs
    from harness.ui import conversation_list

    found = run_dirs.find_run(state.roots, rid) if rid else None
    return conversation_list.run_facts(found[1]) if found else {}


# Returns: The conversation of run rid, read lightly: its link, else the one of the run it revises
#   or continues (as name_runs follows it); "" when none. The conversation may be in Trash or
#   deleted: its id is still returned.
def owner_of(state, rid: str) -> str:
    for _ in range(_DEPTH):
        f = _facts_of_run(state, rid)
        if f.get("session_id") or not f:
            return f.get("session_id") or ""
        rid = f.get("revision_of") or f.get("resumed_from") or ""
        if not rid:
            return ""
    return ""


# Returns: Run run_id's naming (name_runs) with what its page's breadcrumb shows: "title" (its
#   conversation's title; for a run with no conversation, its own entry's title, its task),
#   "project" ({"id", "name"} of the project that conversation is in, or None); for a
#   conversation turn's record (a spec turn) its conversation with TURN_LABEL; None for a run
#   whose start is not recorded.
def for_run(state, run_id: str) -> dict | None:
    title, names, recs, store, heads, facts = _context(state)
    got = names.get(run_id)
    turn = (facts.get(run_id) or {}).get("spec_turn_of") or ""
    if got is None and turn in heads:
        # A conversation turn's record (writing the task): its conversation, no number.
        got = {"conversation_id": turn, "run_number": None, "relation": None,
               "continued_in_run_id": "", "continued_in_run_number": None,
               "revised_in_run_id": "", "revised_in_run_number": None,
               "display_label": TURN_LABEL}
    if got is None:
        return None
    cid = got["conversation_id"] if got["conversation_id"] in heads else ""
    entry = cid or run_id
    pid = (recs.get(entry) or {}).get("project_id") or ""
    project = store["projects"].get(pid) if pid else None
    return {**got, "conversation_id": cid, "title": title(entry),
            "project": {"id": pid, "name": project["name"]} if project else None}


# Returns: text with each run it names ("run run-1a2b3c4d5e6f", as recorded reasons say) named as
#   the sidebar names it: 'Run 2 of "<conversation title>"', or the task title of a run with no
#   conversation; a run that is not known keeps its id.
def named_text(state, text: str) -> str:
    if not _RUN_IN_TEXT.search(text or ""):
        return text
    title, names, *_ = _context(state)

    # Returns: The name of the run a match names.
    def name(m: re.Match) -> str:
        n = names.get(m.group(1))
        if not n:
            return m.group(0)
        if n["conversation_id"] and n["run_number"]:
            return f'Run {n["run_number"]} of "{title(n["conversation_id"])}"'
        return f'the run "{n["display_label"] or title(m.group(1))}"'
    return _RUN_IN_TEXT.sub(name, text)
