# harness/haskap_agents/recall.py
# Purpose: What Haskap recalls of a long conversation beyond its ledger
#   (harness.haskap_agents.ledger): the rolling summary, and the searchable archive.
#   - The rolling summary: the messages older than the recent window (the last
#     conversation.HANDOFF_MESSAGES) fold into one kept summary, a few at a time, each fold
#     extending the summary with only what is new (LangMem's summarize_messages and
#     RunningSummary, langmem.short_term). A new session is given it after the ledger, then the
#     recent messages: it replaces cutting the transcript off.
#   - The archive: every message, every run record and every deliverable summary, in a LangGraph
#     store kept in SQLite beside the conversations (archive.Archive: search by meaning, with
#     the search model Haskap runs on this computer (harness.memory.meaning), and by words, FTS5
#     with BM25 ranking, in any language), searched with LangMem's memory search tool
#     (create_search_memory_tool) through Haskap's search_memory tool ("what did we decide about
#     streaming last week?").
# Used by: harness.haskap_agents.conversation (each turn: archive, fold, the summary for a new
#   session), harness.haskap_agents.planner (the search_memory tool), harness.haskap_agents.
#   ledger (run records), tests/haskap_agents/test_recall.py and test_memory_restart.py.
#
# API:
#   summary(cid, root=None)          the kept summary: {text, through, folded, folds, requests,
#                                    updated} ({"text": ""} before the first fold)
#   fold(conv, opener=None, force=)  folds what slid out of the recent window into the summary
#                                    (with ``force`` all of it now; else only once FOLD_EVERY
#                                    messages wait); returns the summary. Never raises.
#   fold_behind(conv, opener=None)   the same beside the conversation, once FOLD_EVERY messages wait
#   rest(idle)                       closes the archives nobody used for ``idle`` seconds
#   summary_block(conv)              the summary as text for a new session ("" when none)
#   archive_new(conv)                archives the conversation's messages not archived yet
#   archive(cid, kind, key, text, meta=None, root=None)   archives one record (idempotent)
#   archive_run(cid, run_event, root=None)                archives a run and its deliverables
#   forget(cid, root=None)           deletes all of the above of a conversation (Delete forever)
#   search(cid, query, scope=, limit=, root=None)         [{kind, who, said, text, cid, score}]
#   search_spec(conv)                the search_memory tool for Haskap's session
#
# Model calls: a fold is written by the conversation's own model, through the same path as its
# turns: a session of the conversation's connection opened by harness.haskap_agents.hosting
# (a plan's own client, or Haskap's proxy on a key, under the conversation's spending limit),
# held back by the same checks as a turn (the plan's usage limit, the request allowance, the
# spending limit), its requests added to the conversation's own. LangMem works in a process of its
# own that ends with the work (harness.haskap_agents.langmem_work), is given no provider of its own
# (its model asks that session), its search's embeddings are made on this computer, and LangSmith
# tracing is off around every call: nothing here sends anything anywhere else.
#
# Stored: <conversations>/<cid>.memory/summary.json (0600), and
# <conversations>/archive.sqlite3 (0600; namespaces ("haskap", cid, kind)).

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

from harness.haskap_agents import langmem_work, ledger, tools
from harness.haskap_agents.archive import Archive
from harness.runtime import file_lock

if TYPE_CHECKING:
    from harness.haskap_agents.archive_store import ArchiveStore

# Fold once this many messages wait beyond the recent window (a new session folds them all).
FOLD_EVERY = 40
# The most messages one fold call summarises.
FOLD_CHUNK = 30
# The tokens budgeted for the summary (LangMem's max_summary_tokens), and the most characters
# of it given to a new session.
SUMMARY_TOKENS = 700
SUMMARY_CHARS = 6000
# How long one fold call may take.
FOLD_SECONDS = 300.0
# What a found record shows at most.
HIT_CHARS = 600
SUMMARIZER = "summarizer.md"
_WHO = {"person": "Person", "planner": "Haskap", "haskap": "Haskap (system)",
        "system": "System", "card": "Guest verdict", "sources": "Research report"}

_MU = threading.Lock()
_ARCHIVES: dict[str, Archive] = {}
_FOLDING: dict[str, threading.Lock] = {}
# The conversations deleted for good while Haskap runs: a fold still going on keeps nothing of them (_KEEPING is held by
# who keeps something for one, and by who deletes it).
_GONE: set[str] = set()
_KEEPING = threading.RLock()
# LangMem's search tool, in a process kept for a moment after a search.
_SEARCHER = langmem_work.Searcher()


# Returns: ArchiveStore, imported when it is first asked for: it loads LangGraph, which no page waits for.
def __getattr__(name: str):
    if name == "ArchiveStore":
        from harness.haskap_agents.archive_store import ArchiveStore

        return ArchiveStore
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# Returns: The archive of the conversations in ``root``.
def _archive(root: Path | None = None) -> Archive:
    from harness.haskap_agents import conversation

    path = conversation.store(root) / "archive.sqlite3"
    with _MU:
        if str(path) not in _ARCHIVES:
            _ARCHIVES[str(path)] = Archive(path)
        return _ARCHIVES[str(path)]


# Returns: The same as a LangGraph store.
def store(root: Path | None = None) -> ArchiveStore:
    from harness.haskap_agents.archive_store import ArchiveStore

    kept = _archive(root)
    return ArchiveStore(kept.path, kept)


# Archives one record of conversation ``cid``: ``kind`` (message, run, deliverable, summary),
#   ``key`` (its id within the kind), its ``text`` and ``meta`` (who, at...). Archiving the same
#   key again replaces it.
def archive(cid: str, kind: str, key: str, text: str, meta: dict | None = None, *,
            root: Path | None = None) -> None:
    _archive_all(cid, [(kind, key, text)], meta, root)


# Archives ``records`` [(kind, key, text)] of conversation ``cid`` (see archive), in one write of the file.
def _archive_all(cid: str, records: list[tuple[str, str, str]], meta: dict | None, root: Path | None) -> None:
    kept = _archive(root)
    with kept.held() as db:
        for kind, key, text in records:
            at = float((meta or {}).get("at") or time.time())
            kept.put(db, ("haskap", cid, kind), str(key), {
                "content": str(text or ""), "kind": kind, "cid": cid, "at": at,
                "said": ledger.said(at), **{k: v for k, v in (meta or {}).items() if k != "at"}})


# Closes the archives nobody has used for ``idle`` seconds.
def rest(idle: float = 0.0) -> None:
    with _MU:
        kept = list(_ARCHIVES.values())
    for archive_ in kept:
        archive_.rest(idle)


def _meta_get(cid: str, root: Path | None) -> dict:
    kept = _archive(root)
    with kept.held() as db:
        got = kept.get(db, ("haskap-meta", cid), "archived")
    return dict(got.value) if got is not None else {}


# Archives the messages of conversation ``conv`` not archived yet (each by its place in the
#   conversation); a turn's stop line is not archived.
# Returns: How many were archived.
def archive_new(conv) -> int:
    with conv.mu:
        msgs = list(conv.doc.get("messages") or [])
    done = int(_meta_get(conv.id, conv.root).get("through", -1))
    new = []
    for i in range(done + 1, len(msgs)):
        m = msgs[i]
        if m.get("stop") or not str(m.get("text") or "").strip():
            continue
        who = str(m.get("name") or _WHO.get(m.get("who"), m.get("who")))
        at = float(m.get("at") or time.time())
        new.append((str(i), {
            "content": f"[{who}] {m['text']}", "kind": "message", "cid": conv.id, "at": at,
            "said": ledger.said(at), "who": who}))
    if len(msgs) - 1 > done:
        kept = _archive(conv.root)
        with kept.held() as db:
            for key, value in new:
                kept.put(db, ("haskap", conv.id, "message"), key, value)
            kept.put(db, ("haskap-meta", conv.id), "archived", {"through": len(msgs) - 1}, index=False)
    return len(new)


# Archives a run of conversation ``cid`` (a ledger run event, harness.haskap_agents.ledger.
#   run_event): its record in words, and each deliverable's summary.
def archive_run(cid: str, ev: dict, *, root: Path | None = None) -> None:
    rid = str(ev.get("run_id") or "")
    steps = "; ".join(f"{s.get('entry')} {s.get('state')}" for s in ev.get("steps") or [])
    text = (f"Run {rid} of the plan: {ev.get('state')}"
            + (f" ({ev.get('outcome')})" if ev.get("outcome") else "")
            + (f", on {ev.get('model')}" if ev.get("model") else "")
            + (f", spent ${float(ev['spent_usd']):.2f}" if isinstance(ev.get("spent_usd"),
                                                                      int | float) else "")
            + (f". Steps: {steps}" if steps else "")
            + "".join(f". Your decision: {d.get('decision')} {d.get('note') or ''}".rstrip()
                      for d in ev.get("decisions") or [])
            + (f". Pull request #{ev['pull_request'].get('number')} "
               f"{ev['pull_request'].get('state')}" if ev.get("pull_request") else "") + ".")
    _archive_all(cid, [("run", rid, text), *(
        ("deliverable", f"{rid}:{d.get('id')}:{d.get('version')}",
         (f"Deliverable {d.get('name')} ({d.get('kind')}), version {d.get('version')} of "
         f"run {rid}, made by {d.get('entry')}: {d.get('check') or 'not checked'}; "
         f"{d.get('where')}")) for d in ev.get("deliverables") or [])],
        {"who": "Haskap", "run_id": rid}, root)


# Deletes what is kept of conversation ``cid`` here, for good: its messages, run records and
#   deliverable summaries in the archive, and the folder of its ledger and rolling summary.
def forget(cid: str, *, root: Path | None = None) -> None:
    there = ledger.folder(cid, root)
    with _KEEPING:
        _GONE.add(cid)
    for namespace in (("haskap", cid), ("haskap-meta", cid)):
        _archive(root).forget(namespace)
    if there.is_dir() and not there.is_symlink():
        file_lock.rmtree(there, ignore_errors=True)


# Returns: The records of conversation ``cid`` (``scope`` "conversation"), or of every
#   conversation ("all"), that best match ``query``, best first: [{kind, who, said, text, cid,
#   score}], found with LangMem's memory search tool over the archive.
def search(cid: str, query: str, *, scope: str = "conversation", limit: int = 8,
           root: Path | None = None) -> list[dict]:
    namespace = ("haskap", cid) if scope != "all" else ("haskap",)
    kept = _archive(root)

    # What the tool asks of its store (harness.haskap_agents.archive_store has the same for LangGraph).
    def answer(_name: str, given: dict) -> list:
        near = kept.near(given["prefix"], given["query"]) if given["query"] else None
        with kept.held() as db:
            return [list(got) for got in kept.search(db, given["prefix"], given["query"], near, only=given["only"],
                                                     limit=given["limit"], offset=given["offset"])]

    found = _SEARCHER.work({"do": "search", "namespace": namespace, "query": str(query or ""),
                            "limit": max(1, min(int(limit), 20))}, answer)
    out = []
    for m in found:
        v = m.get("value") or {}
        out.append({"kind": v.get("kind"), "who": v.get("who") or "", "said": v.get("said"),
                    "text": str(v.get("content") or "")[:HIT_CHARS], "cid": v.get("cid"),
                    "score": m.get("score")})
    return out


SEARCH_SCHEMA = tools._obj({
    "query": {**tools._STR, "description": "What to recall, in a few words, any language (\"streaming "
              "decision\", \"which machine for tests\")"},
    "scope": {"type": "string", "enum": ["conversation", "all"],
              "description": (
                  "conversation (the default), or all: every conversation the person "
                  "had with Haskap")},
    "limit": {"type": "integer", "minimum": 1, "maximum": 20}}, ["query"])


# Returns: The search_memory tool of conversation ``conv``: it searches the archive (every
#   message, run record and deliverable summary) by meaning and by words.
def search_spec(conv) -> tools.Spec:
    def search_memory(a: dict) -> tuple[str, bool]:
        q = " ".join(str(a.get("query") or "").split())
        if not q:
            return "Give what to recall, in a few words.", True
        archive_new(conv)
        try:
            hits = search(conv.id, q, scope=str(a.get("scope") or "conversation"),
                          limit=int(a.get("limit") or 8), root=conv.root)
        except (sqlite3.Error, ValueError) as exc:
            return f"The archive could not be searched: {exc}", True
        if not hits:
            return ("Nothing in the archive matches those words; try other words for the same "
                    "thing."), False
        return json.dumps({"results": [{k: h[k] for k in ("said", "kind", "text")}
                                       | ({"conversation": h["cid"]} if h["cid"] != conv.id
                                          else {}) for h in hits]}, indent=1), False

    return tools.Spec("search_memory", (
        "Search everything said and done in this conversation, by meaning and "
        "by words, with dates: for a detail older than what you can see. The nearest come "
        "first, even when none fits."), SEARCH_SCHEMA, search_memory)


# ----------------------------------------------------------------- the rolling summary

def _summary_path(cid: str, root: Path | None) -> Path:
    return ledger.folder(cid, root) / "summary.json"


# Returns: The kept summary of conversation ``cid``: {text, through (the place of the last
#   message folded in, -1 for none), folded (how many), folds, requests, updated}.
def summary(cid: str, *, root: Path | None = None) -> dict:
    out = {"text": "", "through": -1, "folded": 0, "folds": 0, "requests": 0, "updated": None}
    try:
        got = json.loads(_summary_path(cid, root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return out
    if isinstance(got, dict):
        out.update({k: got[k] for k in out if k in got})
    return out


def _save_summary(cid: str, doc: dict, root: Path | None) -> None:
    from harness.runtime import private_json

    private_json.write_json(_summary_path(cid, root), doc)


# Returns: The messages a summary is made of: (place in the conversation, message) for each one
#   Haskap is shown (no guest's own words, no stop lines).
def _spoken(conv) -> list[tuple[int, dict]]:
    with conv.mu:
        msgs = list(conv.doc.get("messages") or [])
    return [(i, m) for i, m in enumerate(msgs)
            if m.get("who") != "guest" and not m.get("stop") and str(m.get("text") or "").strip()]


# Returns: Message ``m`` at place ``i`` as a fold is given it: [place, whether Haskap said it, its words].
def _line(i: int, m: dict) -> list:
    who = m.get("who")
    return [i, who == "planner", f"[{ledger.said(m.get('at'))} {_WHO.get(who, who)}] {m['text']}"]


# Folds the messages of conversation ``conv`` that slid out of the recent window into its kept
#   summary (LangMem's summarize_messages, a chunk at a time, each extending the running
#   summary), on the conversation's own connection (see the module's header). With ``force``,
#   everything waiting is folded now; else only once FOLD_EVERY messages wait. Nothing is sent
#   while a turn of the conversation would not be (its plan's usage limit, its request
#   allowance, its spending limit); a fold that fails keeps the summary as it was.
# Returns: The summary (see ``summary``).
def fold(conv, opener=None, *, force: bool = False) -> dict:
    from harness.haskap_agents import conversation

    with _MU:
        lock = _FOLDING.setdefault(conv.id, threading.Lock())
    with lock:
        kept = summary(conv.id, root=conv.root)
        spoken = _spoken(conv)
        window = conversation.HANDOFF_MESSAGES
        older = spoken[:-window] if len(spoken) > window else []
        waiting = [(i, m) for i, m in older if i > kept["through"]]
        if not waiting or (not force and len(waiting) < FOLD_EVERY):
            return kept
        if conv._held(False) is not None:
            return kept
        try:
            return _fold(conv, opener, kept, spoken, len(older))
        except Exception:  # noqa: BLE001 - a summary that could not be made keeps the last one
            return summary(conv.id, root=conv.root)


# As fold, on a thread of its own once FOLD_EVERY messages wait: no turn waits for a summary only a new session is given.
# Returns: The thread, or None when nothing is to be folded.
def fold_behind(conv, opener=None) -> threading.Thread | None:
    from harness.haskap_agents import conversation

    through = summary(conv.id, root=conv.root)["through"]
    older = _spoken(conv)[:-conversation.HANDOFF_MESSAGES]
    if sum(1 for i, _m in older if i > through) < FOLD_EVERY:
        return None
    thread = threading.Thread(target=fold, args=(conv, opener), daemon=True, name=f"fold-{conv.id}")
    thread.start()
    return thread


# While held, what is kept for conversation ``cid`` is not deleted in between.
# Errors: RuntimeError when it was deleted for good.
@contextlib.contextmanager
def _kept_for(cid: str):
    with _KEEPING:
        if cid in _GONE:
            raise RuntimeError("the conversation was deleted")
        yield


def _fold(conv, opener, kept: dict, spoken: list, n_older: int) -> dict:
    from harness.haskap_agents import conversation, hosting

    server = tools.Server([])
    session = None
    used = {"requests": 0}

    def ask(text: str) -> str:
        nonlocal session
        if session is None:
            session = hosting.open_session(conv.doc["connection"],
                                           conversation.skill(SUMMARIZER), server.path, opener,
                                           place=conv.place(), limit=conv.spend_allowance(),
                                           agent="summarizer")
        left = None if conv.on_plan() else max(conv.request_allowance()
                                               - conv.requests_used() - used["requests"], 1)
        r = session.turn(text=text, images=[], output_schema=None, effort=None,
                         timeout=FOLD_SECONDS, cancelled=lambda: conv.id in _GONE,
                         max_requests=left)
        r = r if isinstance(r, dict) else {}
        used["requests"] += int(r.get("requests") or 0)
        if r.get("status") != "completed" or not str(r.get("text") or "").strip():
            raise RuntimeError("the summary was not written")
        return str(r["text"]).strip()

    # What the fold asks (harness.haskap_agents.langmem_work): the model's words, and to keep the summary so far.
    def answer(name: str, given: dict):
        nonlocal kept
        if name == "model":
            return ask(given["text"])
        with _kept_for(conv.id):
            _save_summary(conv.id, {
                "version": 1, "text": given["text"], "through": given["through"],
                "folded": sum(1 for i, _m in spoken if i <= given["through"]),
                "folds": kept["folds"] + 1, "requests": kept["requests"] + used["requests"],
                "updated": time.time()}, conv.root)
        kept = summary(conv.id, root=conv.root)
        return True

    try:
        langmem_work.work({"do": "fold", "messages": [_line(i, m) for i, m in spoken],
                           "older": n_older, "text": kept["text"], "through": kept["through"],
                           "chunk": FOLD_CHUNK, "tokens": SUMMARY_TOKENS}, answer)
    finally:
        server.close()
        if session is not None:
            with contextlib.suppress(Exception):    # closing never fails the conversation
                session.close()
        if used["requests"]:
            with conv.mu:
                usage = conv.doc.setdefault("usage", {})
                usage["requests"] = int(usage.get("requests") or 0) + used["requests"]
                usage["summary_requests"] = (int(usage.get("summary_requests") or 0)
                                             + used["requests"])
            with contextlib.suppress(OSError, RuntimeError), _kept_for(conv.id):
                conv.save()
    if kept["text"]:
        with _kept_for(conv.id):
            archive(conv.id, "summary", "rolling", kept["text"], {"who": "Haskap"}, root=conv.root)
    return summary(conv.id, root=conv.root)


# Returns: The kept summary of conversation ``conv`` as text for a new session, given after the
#   ledger ("" when nothing has been folded yet).
def summary_block(conv) -> str:
    s = summary(conv.id, root=conv.root)
    if not s["text"]:
        return ""
    text = s["text"] if len(s["text"]) <= SUMMARY_CHARS else s["text"][:SUMMARY_CHARS] + " ..."
    return (f"[Summary of the earlier conversation: its first {s['folded']} messages, kept by "
            f"Haskap; search_memory finds their details.]\n{text}\n\n")


__all__ = ("ArchiveStore", "archive", "archive_new", "archive_run", "fold", "search",
           "search_spec", "store", "summary", "summary_block")
