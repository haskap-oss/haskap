# harness/haskap_agents/recall.py
# Purpose: What Haskap recalls of a long conversation beyond its ledger
#   (harness.haskap_agents.ledger): the rolling summary, and the searchable archive.
#   - The rolling summary: the messages older than the recent window (the last
#     conversation.HANDOFF_MESSAGES) fold into one kept summary, a few at a time, each fold
#     extending the summary with only what is new (LangMem's summarize_messages and
#     RunningSummary, langmem.short_term). A new session is given it after the ledger, then the
#     recent messages: it replaces cutting the transcript off.
#   - The archive: every message, every run record and every deliverable summary, in a LangGraph
#     store kept in SQLite beside the conversations (``ArchiveStore``: search by meaning, with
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
# spending limit), its requests added to the conversation's own. LangMem is given no provider
# of its own (its model is ``_SessionModel``, a LangChain runnable over that session), its
# search's embeddings are made on this computer, and LangSmith tracing is off around every call: nothing here sends
# anything anywhere else.
#
# Stored: <conversations>/<cid>.memory/summary.json (0600), and
# <conversations>/archive.sqlite3 (0600; namespaces ("haskap", cid, kind)).

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import threading
import time
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from langgraph.store.base import (
    BaseStore,
    GetOp,
    Item,
    ListNamespacesOp,
    PutOp,
    SearchItem,
    SearchOp,
)

from harness.haskap_agents import ledger, tools
from harness.memory import meaning
from harness.runtime import file_lock, text_words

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
# The most items one search looks at (the newest), and the most words of a query it uses.
MOST = 2000
MAX_TERMS = 24
SUMMARIZER = "summarizer.md"
_WHO = {"person": "Person", "planner": "Haskap", "haskap": "Haskap (system)",
        "system": "System", "card": "Guest verdict", "sources": "Research report"}

_MU = threading.Lock()
_STORES: dict[str, ArchiveStore] = {}
_FOLDING: dict[str, threading.Lock] = {}


# ----------------------------------------------------------------- the archive store

# A LangGraph store (BaseStore) in one SQLite file: items by namespace and key, their text
#   (the value's "content") indexed for a search by words (FTS5, porter stemming, ranked by
#   BM25; Chinese, Japanese and Korean as pairs of characters) and one by meaning
#   (harness.memory.meaning), the two rankings put together. Search takes a namespace prefix, a
#   filter (equal top-level values) and a query; with no query, the newest first. No server.
class ArchiveStore(BaseStore):
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._mu = threading.Lock()
        with self._db() as db:
            db.executescript(
                "PRAGMA journal_mode=WAL;"
                "CREATE TABLE IF NOT EXISTS items (ns TEXT NOT NULL, key TEXT NOT NULL, "
                " value TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL, "
                " PRIMARY KEY (ns, key));"
                "CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(content, ns UNINDEXED,"
                " key UNINDEXED, tokenize='porter unicode61');" + meaning.schema("items"))
        with contextlib.suppress(OSError):
            os.chmod(self.path, 0o600)

    @contextlib.contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=30)
        try:
            db.execute("PRAGMA secure_delete=ON")     # what is forgotten is overwritten
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _ns(namespace: Iterable[str]) -> str:
        return "".join(str(p) + "\x1f" for p in namespace)

    @staticmethod
    def _tuple(ns: str) -> tuple[str, ...]:
        return tuple(ns.split("\x1f")[:-1])

    @staticmethod
    def _dt(t: float) -> datetime:
        return datetime.fromtimestamp(t, tz=UTC)

    def batch(self, ops: Iterable) -> list:
        ops = list(ops)
        # Read by the model before the store is locked: a new message is kept meanwhile.
        near = {i: self._near(op) for i, op in enumerate(ops)
                if isinstance(op, SearchOp) and op.query}
        with self._mu, self._db() as db:
            return [self._op(db, op, near.get(i)) for i, op in enumerate(ops)]

    async def abatch(self, ops: Iterable) -> list:
        return self.batch(list(ops))

    # Returns: The items under ``op``'s namespace nearest in meaning to its query, by rowid, best
    #   first (the newest MOST looked at), or None when only words are searched.
    def _near(self, op: SearchOp) -> list[int] | None:
        prefix = self._ns(op.namespace_prefix)
        with self._db() as db:
            rows = [(item, str(json.loads(value).get("content") or "")) for item, value in
                    db.execute("SELECT rowid, value FROM items WHERE substr(ns, 1, ?) = ? "
                               "ORDER BY updated DESC, rowid DESC LIMIT ?",
                               (len(prefix), prefix, MOST))]
        return meaning.order(self._db, "items", str(self.path), [r for r in rows if r[1]],
                             op.query)

    def _op(self, db, op, near: list[int] | None = None):
        if isinstance(op, GetOp):
            row = db.execute("SELECT value, created, updated FROM items WHERE ns=? AND key=?",
                             (self._ns(op.namespace), op.key)).fetchone()
            return None if row is None else Item(
                value=json.loads(row[0]), key=op.key, namespace=tuple(op.namespace),
                created_at=self._dt(row[1]), updated_at=self._dt(row[2]))
        if isinstance(op, PutOp):
            ns = self._ns(op.namespace)
            # Only for an item kept before: the index is read whole to find it.
            if db.execute("SELECT 1 FROM items WHERE ns=? AND key=?", (ns, op.key)).fetchone():
                db.execute("DELETE FROM items_fts WHERE ns=? AND key=?", (ns, op.key))
            if op.value is None:
                db.execute("DELETE FROM items WHERE ns=? AND key=?", (ns, op.key))
                return None
            now = time.time()
            db.execute("INSERT INTO items (ns, key, value, created, updated) VALUES (?,?,?,?,?) "
                       "ON CONFLICT(ns, key) DO UPDATE SET value=excluded.value, "
                       "updated=excluded.updated", (ns, op.key, json.dumps(op.value), now, now))
            if op.index is not False:
                text = str(op.value.get("content") or "")
                pairs = " ".join(w for w in text_words.words(text) if text_words.is_cjk(w))
                db.execute("INSERT INTO items_fts (content, ns, key) VALUES (?,?,?)",
                           (f"{text}\n{pairs}" if pairs else text, ns, op.key))
            return None
        if isinstance(op, SearchOp):
            return self._search(db, op, near)
        if isinstance(op, ListNamespacesOp):
            seen = []
            for (ns,) in db.execute("SELECT DISTINCT ns FROM items ORDER BY ns"):
                t = self._tuple(ns)
                if op.max_depth is not None:
                    t = t[:op.max_depth]
                if t not in seen:
                    seen.append(t)
            return seen[op.offset:op.offset + op.limit]
        raise ValueError(f"unknown store operation {type(op).__name__}")

    def _search(self, db, op: SearchOp, near: list[int] | None) -> list[SearchItem]:
        prefix = self._ns(op.namespace_prefix)
        terms = _terms(op.query or "")
        rows = {}
        if terms:
            rows = {r[0]: r for r in db.execute(
                "SELECT i.rowid, i.ns, i.key, i.value, i.created, i.updated "
                "FROM items_fts JOIN items i ON i.ns = items_fts.ns AND i.key = items_fts.key "
                "WHERE items_fts MATCH ? AND substr(i.ns, 1, ?) = ? ORDER BY bm25(items_fts) "
                "LIMIT ?", (" OR ".join(terms), len(prefix), prefix, MOST))}
        if near is not None or not op.query:
            found = list(rows)
            rows.update({r[0]: r for r in db.execute(
                "SELECT rowid, ns, key, value, created, updated FROM items "
                "WHERE substr(ns, 1, ?) = ? ORDER BY updated DESC LIMIT ?",
                (len(prefix), prefix, MOST))})
            order = [i for i in meaning.together(near, found) if i in rows] if op.query else rows
        else:
            order = rows
        out = []
        for item in order:
            _, ns, key, value, created, updated = rows[item]
            v = json.loads(value)
            if op.filter and any(v.get(k) != want for k, want in op.filter.items()):
                continue
            # The score is the item's place among those found: 1 for the best, then 1/2, 1/3.
            out.append(SearchItem(namespace=self._tuple(ns), key=key, value=v,
                                  created_at=self._dt(created), updated_at=self._dt(updated),
                                  score=1 / (len(out) + 1) if op.query else None))
        return out[op.offset:op.offset + op.limit]

    # Deletes every item under ``namespace``, with its words and its vector, and leaves none of
    #   their text in the file or its journal.
    def forget(self, namespace: Iterable[str]) -> None:
        ns = self._ns(namespace)
        with self._mu:
            with self._db() as db:
                db.execute("INSERT INTO items_fts(items_fts, rank) VALUES ('secure-delete', 1)")
                for table in ("items_fts", "items"):
                    db.execute(f"DELETE FROM {table} WHERE substr(ns, 1, ?) = ?", (len(ns), ns))
            with self._db() as db:
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)")


# Words of a search that say nothing about what is sought.
_QUIET = frozenset(("what", "did", "we", "do", "does", "the", "a", "an", "about", "of", "to",
                    "for", "on", "in", "is", "was", "were", "it", "that", "this", "and", "or",
                    "how", "why", "when", "who", "which", "i", "you", "me", "my", "our", "us",
                    "be", "with", "at", "last", "week", "day", "month", "ago", "yesterday",
                    "earlier", "there", "any", "have", "has", "had", "say", "said"))


# Returns: The search words of ``query``, of any script, as FTS5 terms (quoted: letters and
#   digits only), in order (harness.runtime.text_words: Chinese, Japanese and Korean as pairs of
#   characters).
def _terms(query: str) -> list[str]:
    words = [w for w in text_words.words(query)
             if w not in _QUIET and (len(w) > 1 or text_words.is_cjk(w))]
    return [f'"{w}"' for w in dict.fromkeys(words)][:MAX_TERMS]


# Returns: The langmem package, imported once (without the deprecation notice its dependency
#   trustcall prints for an import LangGraph 1.x moved).
def _langmem():
    import warnings

    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Importing Send from langgraph.constants")
        import langmem
        import langmem.short_term
    return langmem


# Returns: The archive store of the conversations in ``root``.
def store(root: Path | None = None) -> ArchiveStore:
    from harness.haskap_agents import conversation

    path = conversation.store(root) / "archive.sqlite3"
    with _MU:
        if str(path) not in _STORES:
            _STORES[str(path)] = ArchiveStore(path)
        return _STORES[str(path)]


# Archives one record of conversation ``cid``: ``kind`` (message, run, deliverable, summary),
#   ``key`` (its id within the kind), its ``text`` and ``meta`` (who, at...). Archiving the same
#   key again replaces it.
def archive(cid: str, kind: str, key: str, text: str, meta: dict | None = None, *,
            root: Path | None = None) -> None:
    at = float((meta or {}).get("at") or time.time())
    value = {"content": str(text or ""), "kind": kind, "cid": cid, "at": at,
             "said": ledger.said(at), **{k: v for k, v in (meta or {}).items() if k != "at"}}
    store(root).put(("haskap", cid, kind), str(key), value)


def _meta_get(cid: str, root: Path | None) -> dict:
    got = store(root).get(("haskap-meta", cid), "archived")
    return dict(got.value) if got is not None else {}


# Archives the messages of conversation ``conv`` not archived yet (each by its place in the
#   conversation); a turn's stop line is not archived.
# Returns: How many were archived.
def archive_new(conv) -> int:
    with conv.mu:
        msgs = list(conv.doc.get("messages") or [])
    done = int(_meta_get(conv.id, conv.root).get("through", -1))
    ops = []
    for i in range(done + 1, len(msgs)):
        m = msgs[i]
        if m.get("stop") or not str(m.get("text") or "").strip():
            continue
        who = str(m.get("name") or _WHO.get(m.get("who"), m.get("who")))
        at = float(m.get("at") or time.time())
        ops.append(PutOp(("haskap", conv.id, "message"), str(i), {
            "content": f"[{who}] {m['text']}", "kind": "message", "cid": conv.id, "at": at,
            "said": ledger.said(at), "who": who}))
    if len(msgs) - 1 > done:
        ops.append(PutOp(("haskap-meta", conv.id), "archived", {"through": len(msgs) - 1},
                         index=False))
        store(conv.root).batch(ops)
    return sum(1 for op in ops if op.index is not False)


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
    archive(cid, "run", rid, text, {"who": "Haskap", "run_id": rid}, root=root)
    for d in ev.get("deliverables") or []:
        archive(cid, "deliverable", f"{rid}:{d.get('id')}:{d.get('version')}",
                f"Deliverable {d.get('name')} ({d.get('kind')}), version {d.get('version')} of "
                f"run {rid}, made by {d.get('entry')}: {d.get('check') or 'not checked'}; "
                f"{d.get('where')}", {"who": "Haskap", "run_id": rid}, root=root)


# Deletes what is kept of conversation ``cid`` here, for good: its messages, run records and
#   deliverable summaries in the archive, and the folder of its ledger and rolling summary.
def forget(cid: str, *, root: Path | None = None) -> None:
    there = ledger.folder(cid, root)
    for namespace in (("haskap", cid), ("haskap-meta", cid)):
        store(root).forget(namespace)
    if there.is_dir() and not there.is_symlink():
        file_lock.rmtree(there, ignore_errors=True)


# Returns: The records of conversation ``cid`` (``scope`` "conversation"), or of every
#   conversation ("all"), that best match ``query``, best first: [{kind, who, said, text, cid,
#   score}], found with LangMem's memory search tool over the archive.
def search(cid: str, query: str, *, scope: str = "conversation", limit: int = 8,
           root: Path | None = None) -> list[dict]:
    create_search_memory_tool = _langmem().create_search_memory_tool

    namespace = ("haskap", cid) if scope != "all" else ("haskap",)
    tool = create_search_memory_tool(namespace=namespace, store=store(root))
    with _no_tracing():
        raw = tool.invoke({"query": str(query or ""), "limit": max(1, min(int(limit), 20))})
    found = json.loads(raw) if isinstance(raw, str) else []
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
        "by words, with the date of each: for a detail older than what you can see. The nearest "
        "come first, even when none is about it."), SEARCH_SCHEMA, search_memory)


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


def _lc(i: int, m: dict):
    from langchain_core.messages import AIMessage, HumanMessage

    who = m.get("who")
    text = f"[{ledger.said(m.get('at'))} {_WHO.get(who, who)}] {m['text']}"
    if who == "planner":
        return AIMessage(content=text, id=f"m{i}")
    return HumanMessage(content=text, id=f"m{i}")


@contextlib.contextmanager
def _no_tracing():
    import langsmith

    with langsmith.tracing_context(enabled=False):
        yield


_INITIAL = ("Summarise the conversation above between the person and Haskap for Haskap to "
            "read later. Keep every decision, every request the person made (above all those "
            "meant to hold from now on), every fact they gave and every question still open, "
            "each with the date it was said. Plain sentences, at most 350 words.")
_EXTEND = ("This is the summary of the conversation so far: {existing_summary}\n\nExtend it "
           "with the messages above: keep everything it holds that still matters, and add "
           "every new decision, request, fact and open question with the date it was said. "
           "Plain sentences, at most 350 words.")


def _prompts():
    from langchain_core.prompts.chat import ChatPromptTemplate

    return (ChatPromptTemplate.from_messages([("placeholder", "{messages}"), ("user", _INITIAL)]),
            ChatPromptTemplate.from_messages([("placeholder", "{messages}"), ("user", _EXTEND)]))


# The summarizer's model for LangMem: a LangChain runnable whose each call is one turn of a
# session on the conversation's own connection (``ask``: text -> text).
def _session_model(ask):
    from langchain_core.messages import AIMessage
    from langchain_core.runnables import RunnableLambda

    def call(value) -> AIMessage:
        msgs = value.to_messages() if hasattr(value, "to_messages") else list(value)
        body = "\n\n".join(str(getattr(m, "content", m)) for m in msgs)
        return AIMessage(content=ask(body))

    return RunnableLambda(call)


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


# Returns: The approximate tokens of ``msgs``, each message counted on its own and summed (so
#   the count of a list is the sum of its parts' counts, as _fold's chunks need).
def _tokens(msgs) -> int:
    from langchain_core.messages.utils import count_tokens_approximately

    return sum(count_tokens_approximately([m]) for m in msgs)


def _fold(conv, opener, kept: dict, spoken: list, n_older: int) -> dict:
    from langchain_core.messages import SystemMessage
    _langmem()
    from langmem.short_term import RunningSummary, summarize_messages

    from harness.haskap_agents import conversation, hosting

    lc = [_lc(i, m) for i, m in spoken]
    pos = next(k for k, (i, _m) in enumerate(spoken) if i > kept["through"])
    initial, extend = _prompts()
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
                         timeout=FOLD_SECONDS, cancelled=lambda: False, max_requests=left)
        r = r if isinstance(r, dict) else {}
        used["requests"] += int(r.get("requests") or 0)
        if r.get("status") != "completed" or not str(r.get("text") or "").strip():
            raise RuntimeError("the summary was not written")
        return str(r["text"]).strip()

    model = _session_model(ask)
    rs = None
    if kept["text"]:
        ids = {f"m{i}" for i, _m in spoken if i <= kept["through"]}
        rs = RunningSummary(summary=kept["text"], summarized_message_ids=ids,
                            last_summarized_message_id=f"m{kept['through']}")
    folded = 0
    try:
        with _no_tracing():
            while pos < n_older:
                # A chunk: at most FOLD_CHUNK messages that fit what LangMem passes the model.
                have = _tokens([SystemMessage(content=rs.summary)]) if rs else 0
                stop = pos + 1
                while (stop < min(pos + FOLD_CHUNK, n_older)
                       and _tokens(lc[pos:stop + 1]) <= _tokens(lc[stop + 1:]) + SUMMARY_TOKENS
                       - have):
                    stop += 1
                # Everything after the chunk is kept as it is (LangMem's remaining budget), so
                # it summarises exactly the chunk.
                res = summarize_messages(lc, running_summary=rs, model=model,
                                         max_tokens=_tokens(lc[stop:]) + SUMMARY_TOKENS + 1,
                                         max_tokens_before_summary=1,
                                         max_summary_tokens=SUMMARY_TOKENS,
                                         token_counter=_tokens,
                                         initial_summary_prompt=initial,
                                         existing_summary_prompt=extend)
                if res.running_summary is None or res.running_summary is rs:
                    break
                rs = res.running_summary
                done = int(rs.last_summarized_message_id[1:])
                folded = sum(1 for i, _m in spoken if i <= done)
                pos = next((k for k, (i, _m) in enumerate(spoken) if i > done), n_older)
                _save_summary(conv.id, {
                    "version": 1, "text": rs.summary, "through": done, "folded": folded,
                    "folds": kept["folds"] + 1, "requests": kept["requests"] + used["requests"],
                    "updated": time.time()}, conv.root)
                kept = summary(conv.id, root=conv.root)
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
            with contextlib.suppress(OSError):
                conv.save()
    if rs is not None:
        archive(conv.id, "summary", "rolling", rs.summary, {"who": "Haskap"}, root=conv.root)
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
