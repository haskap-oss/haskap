# harness/haskap_agents/archive.py
# Purpose: The archive of the conversations with Haskap (harness.haskap_agents.recall) in its SQLite file: items by
#   namespace and key, found by words and by meaning.
# Used by: harness.haskap_agents.recall (what is archived and forgotten), harness.haskap_agents.archive_store (the
#   same as a LangGraph store, for LangMem's search).

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

from harness.memory import meaning
from harness.runtime import text_words

# The most items one search looks at (the newest), and the most words of a query it uses.
MOST = 2000
MAX_TERMS = 24


# One item: ``created`` and ``updated`` are times as time.time() has them, ``score`` how well a search found it.
class Kept(NamedTuple):
    namespace: tuple[str, ...]
    key: str
    value: dict
    created: float
    updated: float
    score: float | None = None


# Items by namespace and key in one SQLite file, their text (the value's "content") indexed for a search by words
#   (FTS5, porter stemming, ranked by BM25; Chinese, Japanese and Korean as pairs of characters) and one by meaning
#   (harness.memory.meaning), the two rankings put together. No server. ``held`` gives the file open for several
#   changes made together, which the others are given.
class Archive:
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

    # Yields: The open file, one user at a time.
    @contextlib.contextmanager
    def held(self):
        with self._mu, self._db() as db:
            yield db

    @contextlib.contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=30)
        try:
            db.execute("PRAGMA secure_delete=ON")     # what is forgotten is overwritten
            # (The journal makes a cut write whole again: no write waits for the disk, forget's checkpoint does.)
            db.execute("PRAGMA synchronous=NORMAL")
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

    def get(self, db, namespace: Iterable[str], key: str) -> Kept | None:
        row = db.execute("SELECT value, created, updated FROM items WHERE ns=? AND key=?",
                         (self._ns(namespace), key)).fetchone()
        return None if row is None else Kept(tuple(namespace), key, json.loads(row[0]), row[1], row[2])

    # Keeps ``value`` (None: removes the item), found by its words unless ``index`` is False.
    def put(self, db, namespace: Iterable[str], key: str, value: dict | None, *, index: bool = True) -> None:
        ns = self._ns(namespace)
        # Only for an item kept before: the index is read whole to find it.
        if db.execute("SELECT 1 FROM items WHERE ns=? AND key=?", (ns, key)).fetchone():
            db.execute("DELETE FROM items_fts WHERE ns=? AND key=?", (ns, key))
        if value is None:
            db.execute("DELETE FROM items WHERE ns=? AND key=?", (ns, key))
            return
        now = time.time()
        db.execute("INSERT INTO items (ns, key, value, created, updated) VALUES (?,?,?,?,?) "
                   "ON CONFLICT(ns, key) DO UPDATE SET value=excluded.value, "
                   "updated=excluded.updated", (ns, key, json.dumps(value), now, now))
        if index:
            text = str(value.get("content") or "")
            pairs = " ".join(w for w in text_words.words(text) if text_words.is_cjk(w))
            db.execute("INSERT INTO items_fts (content, ns, key) VALUES (?,?,?)",
                       (f"{text}\n{pairs}" if pairs else text, ns, key))

    # Returns: Every namespace something is kept in, in order.
    def namespaces(self, db) -> list[tuple[str, ...]]:
        return [self._tuple(ns) for (ns,) in db.execute("SELECT DISTINCT ns FROM items ORDER BY ns")]

    # Returns: The items under namespace ``prefix`` nearest in meaning to ``query``, by rowid, best
    #   first (the newest MOST looked at), or None when only words are searched.
    def near(self, prefix: Iterable[str], query: str) -> list[int] | None:
        prefix = self._ns(prefix)
        with self._db() as db:
            rows = [(item, str(json.loads(value).get("content") or "")) for item, value in
                    db.execute("SELECT rowid, value FROM items WHERE substr(ns, 1, ?) = ? "
                               "ORDER BY updated DESC, rowid DESC LIMIT ?",
                               (len(prefix), prefix, MOST))]
        return meaning.order(self._db, "items", str(self.path), [r for r in rows if r[1]],
                             query)

    # Returns: The items under namespace ``prefix`` whose values hold all of ``only``: with a ``query`` the best
    #   first, ``near`` being those nearest to it in meaning, with none the newest first.
    def search(self, db, prefix: Iterable[str], query: str | None, near: list[int] | None = None, *,
               only: dict | None = None, limit: int = 10, offset: int = 0) -> list[Kept]:
        prefix = self._ns(prefix)
        terms = _terms(query or "")
        rows = {}
        if terms:
            rows = {r[0]: r for r in db.execute(
                "SELECT i.rowid, i.ns, i.key, i.value, i.created, i.updated "
                "FROM items_fts JOIN items i ON i.ns = items_fts.ns AND i.key = items_fts.key "
                "WHERE items_fts MATCH ? AND substr(i.ns, 1, ?) = ? ORDER BY bm25(items_fts) "
                "LIMIT ?", (" OR ".join(terms), len(prefix), prefix, MOST))}
        if near is not None or not query:
            found = list(rows)
            rows.update({r[0]: r for r in db.execute(
                "SELECT rowid, ns, key, value, created, updated FROM items "
                "WHERE substr(ns, 1, ?) = ? ORDER BY updated DESC LIMIT ?",
                (len(prefix), prefix, MOST))})
            order = [i for i in meaning.together(near, found) if i in rows] if query else rows
        else:
            order = rows
        out = []
        for item in order:
            _, ns, key, value, created, updated = rows[item]
            v = json.loads(value)
            if only and any(v.get(k) != want for k, want in only.items()):
                continue
            # The score is the item's place among those found: 1 for the best, then 1/2, 1/3.
            out.append(Kept(self._tuple(ns), key, v, created, updated, 1 / (len(out) + 1) if query else None))
        return out[offset:offset + limit]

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
