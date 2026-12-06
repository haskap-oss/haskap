# harness/context/project_index.py
# Purpose: The derived local index of project context items (SQLite, full text with FTS5): discovery of conversations and runs, incremental extraction by fingerprint, search restricted to the conversations a caller names.
# Used by: harness.context.project_indexer, harness.context.project_context,
#   harness.ui.project_context_view.
# One file, <tickets>/context/index.sqlite3 (folder 0700, file 0600, WAL), for every project:
# items carry their conversation id, and which conversations may be searched is decided by
# the caller at query time from the conversations store (membership, Trash, sharing), never
# stored here. So a move, a project deletion, Trash, restore or a sharing switch changes what
# is found at once with no write here. The index is derived: deleting it loses nothing, and a
# file that does not read (or another schema) is moved aside as
# index.sqlite3.damaged-<time> and built again from the records.
# Tables: meta (schema, fts, scanned_at, pending), sources (one per session or run: its
# fingerprint when extracted and as last seen, the extractor version, its state ok /
# unsupported / damaged / missing), runs (each run's facts and owner conversation, so a
# later scan in another process need not read every log again), items (Item fields, the
# keys an item supersedes and the key that supersedes it), supersessions (old, new),
# forgotten (conversations deleted permanently: never indexed again) and items_fts (FTS5,
# porter stemming, accents dropped) or, where SQLite has no FTS5, terms (term, item, count)
# with a BM25 computed here: the same ranking API either way. Search is in any language: a
# query's words are letters and digits of any script; Chinese, Japanese and Korean, which FTS5
# would read as one word per run of characters, are indexed as their pairs of characters
# (items.pairs, a column of items_fts) and searched by them (harness.runtime.text_words); the
# fallback's words drop accents too and stem English endings.
# scan: discovers sessions and runs (a stat per file; a session's header line and a run's
# start facts are read only when their file changed), names each run's conversation by the
# sidebar's rule (harness.context.project_sources.owners_of; a permanently deleted
# conversation's runs are never indexed), and extracts again only the sources whose
# fingerprint or extractor version changed, one short transaction each, within a time
# budget. Nothing here asks a model or the network, or runs git.

from __future__ import annotations

import contextlib
import json
import math
import os
import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from harness.context import project_sources as ps
from harness.runtime import text_words

SCHEMA = "2"
DIR = "context"
FILE = "index.sqlite3"
# Damaged copies kept beside the index (the newest ones).
KEEP_DAMAGED = 2
_TOKENIZE = "porter unicode61 remove_diacritics 2"
_ITEM_COLS = ("key", "conversation_id", "source", "kind", "status", "title", "text", "ts",
              "run_id", "candidate_id", "message_id", "ticket", "artifact", "repo", "conditions",
              "supersedes", "superseded_by")
_FTS: dict[str, bool] = {}
_CHUNK = 500


# Returns: True when this SQLite has FTS5 with the porter tokenizer (probed once).
def _fts5_available() -> bool:
    if "ok" not in _FTS:
        try:
            db = sqlite3.connect(":memory:")
            db.execute(f"CREATE VIRTUAL TABLE t USING fts5(x, tokenize='{_TOKENIZE}')")
            db.close()
            _FTS["ok"] = True
        except sqlite3.Error:
            _FTS["ok"] = False
    return _FTS["ok"]


# Returns: The index file of a tickets root.
def path_of(tickets_root: Path) -> Path:
    return Path(tickets_root) / DIR / FILE


# Returns: The current UTC time, ISO, to the second.
def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# Returns: True for an error that says the database is busy (try later), not damaged.
def _transient(exc: sqlite3.Error) -> bool:
    words = str(exc).lower()
    return isinstance(exc, sqlite3.OperationalError) and ("locked" in words or "busy" in words)


# The schema or the file does not read as this version's index: it is rebuilt.
class _Damaged(Exception):
    pass


_SCHEMA_SQL = """
CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE sources(source TEXT PRIMARY KEY, kind TEXT, conversation_id TEXT, root TEXT,
    fingerprint TEXT DEFAULT '', extractor INTEGER DEFAULT 0, state TEXT DEFAULT '',
    title TEXT DEFAULT '', indexed_at TEXT DEFAULT '', problem TEXT DEFAULT '',
    seen TEXT DEFAULT '', info TEXT DEFAULT '{}', touched REAL DEFAULT 0);
CREATE INDEX sources_cid ON sources(conversation_id);
CREATE TABLE runs(run_id TEXT PRIMARY KEY, root TEXT, owner TEXT, session_id TEXT, parent TEXT,
    started TEXT, ticket TEXT, unsupported INTEGER, refused INTEGER, fingerprint TEXT,
    facts TEXT);
CREATE INDEX runs_owner ON runs(owner);
CREATE TABLE items(id INTEGER PRIMARY KEY, key TEXT UNIQUE, source TEXT, conversation_id TEXT,
    kind TEXT, status TEXT, title TEXT, text TEXT, ts TEXT, run_id TEXT, candidate_id TEXT,
    message_id TEXT, ticket TEXT, artifact TEXT, repo TEXT, conditions TEXT,
    supersedes TEXT, superseded_by TEXT DEFAULT '', nterms INTEGER DEFAULT 0,
    pairs TEXT DEFAULT '');
CREATE INDEX items_cid ON items(conversation_id);
CREATE INDEX items_source ON items(source);
CREATE TABLE supersessions(old TEXT, new TEXT, source TEXT, ts TEXT);
CREATE INDEX sup_old ON supersessions(old);
CREATE INDEX sup_source ON supersessions(source);
CREATE TABLE forgotten(cid TEXT PRIMARY KEY, at TEXT);
"""
_FTS_SQL = f"""
CREATE VIRTUAL TABLE items_fts USING fts5(title, text, pairs, content='items',
    content_rowid='id', tokenize='{_TOKENIZE}');
CREATE TRIGGER items_ai AFTER INSERT ON items BEGIN
  INSERT INTO items_fts(rowid, title, text, pairs) VALUES (new.id, new.title, new.text, new.pairs);
END;
CREATE TRIGGER items_ad AFTER DELETE ON items BEGIN
  INSERT INTO items_fts(items_fts, rowid, title, text, pairs)
    VALUES ('delete', old.id, old.title, old.text, old.pairs);
END;
CREATE TRIGGER items_au AFTER UPDATE OF title, text, pairs ON items BEGIN
  INSERT INTO items_fts(items_fts, rowid, title, text, pairs)
    VALUES ('delete', old.id, old.title, old.text, old.pairs);
  INSERT INTO items_fts(rowid, title, text, pairs) VALUES (new.id, new.title, new.text, new.pairs);
END;
"""
_TERMS_SQL = """
CREATE TABLE terms(term TEXT, id INTEGER, tf INTEGER);
CREATE INDEX terms_term ON terms(term);
CREATE INDEX terms_id ON terms(id);
"""


# Returns: word stems for the fallback search: lowercase letters and digits, two or more,
#   accents dropped from a word in Latin letters (as FTS5's remove_diacritics: "configuración"
#   meets "configuracion"), with a few English endings taken off (so "tests", "tested" and
#   "testing" meet "test"); a word of another script as it is.
def _stem(word: str) -> str:
    word = text_words.latin_folded(word)
    if not word.isascii():
        return word
    for end in ("ing", "ed", "es", "s"):
        if len(word) > len(end) + 2 and word.endswith(end):
            return word[:-len(end)]
    return word


# Returns: The stems of text (fallback search), in any language (harness.runtime.text_words:
#   Chinese, Japanese and Korean as pairs of characters); English endings and Latin accents
#   taken off (_stem).
def _tokens(text: str) -> list[str]:
    return [_stem(w) for w in text_words.words(text) if len(w) >= 2 or text_words.is_cjk(w)]


# Returns: What items.pairs keeps of an item's text for FTS5: its Chinese, Japanese and Korean
#   words as pairs of characters, one space between ("" for text with none).
def _pairs(text: str) -> str:
    return " ".join(w for w in text_words.words(text) if text_words.is_cjk(w))


# Returns: The query's terms: its words of any script, each letters and digits only (no search
#   syntax from any text reaches MATCH; Chinese, Japanese and Korean as pairs of characters),
#   at most 24, in order.
def _clean_terms(terms: Iterable[str]) -> list[str]:
    out: list[str] = []
    for t in terms:
        for w in text_words.words(t):
            if w not in out:
                out.append(w)
    return out[:24]


# Returns: An item row as a dict (supersedes as a list).
def _row_dict(row: sqlite3.Row) -> dict:
    d = {k: row[k] for k in _ITEM_COLS}
    try:
        d["supersedes"] = list(json.loads(d["supersedes"] or "[]"))
    except ValueError:
        d["supersedes"] = []
    d["superseded_by"] = d["superseded_by"] or ""
    return d


# The index of one tickets root (module description). An instance may be shared between
# threads (one lock); each process opens its own.
class Index:
    # Not opened: use Index.open.
    def __init__(self, tickets_root: Path, path: Path) -> None:
        self.tickets_root = Path(tickets_root)
        self.path = path
        self._db: sqlite3.Connection | None = None
        self._ino = 0
        self._lock = threading.RLock()
        self.fts = _fts5_available()
        self.problem = ""
        # Why the file was last rebuilt in this process ("" when it was not).
        self.repaired = ""

    # Opens (creating or repairing) the index of tickets_root. Never raises for a damaged or
    # foreign file: it is moved aside and built again. A folder that cannot be written leaves
    # the index unavailable (state()["problem"]), every query empty.
    # Errors: harness.paths.RealDataRefused under a test writing outside its root.
    @classmethod
    def open(cls, tickets_root: Path) -> Index:
        from harness import paths as _paths

        path = path_of(tickets_root)
        _paths.guard_write(path)
        idx = cls(tickets_root, path)
        with idx._lock:
            try:
                idx._connect()
            except _Damaged as exc:
                idx._repair(str(exc))
            except OSError as exc:
                idx.problem = f"the index cannot be opened: {exc.strerror or exc}"
                idx._db = None
        return idx

    # Closes the connection.
    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                with contextlib.suppress(sqlite3.Error):
                    self._db.close()
            self._db = None

    # Opens the file and checks its schema.
    # Errors: _Damaged for a file that does not read as this version's index; OSError for a
    #   folder that cannot be made.
    def _connect(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with contextlib.suppress(OSError):
            os.chmod(self.path.parent, 0o700)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        os.close(fd)
        try:
            db = sqlite3.connect(str(self.path), timeout=5.0, isolation_level=None,
                                 check_same_thread=False)
        except sqlite3.Error as exc:
            raise _Damaged(str(exc)) from None
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            have = {r[0] for r in db.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")}
            if "meta" not in have:
                if have:
                    raise _Damaged("not this version's index")
                self._create(db)
            else:
                meta = dict(db.execute("SELECT k, v FROM meta").fetchall())
                if meta.get("schema") != SCHEMA:
                    raise _Damaged(f"index schema {meta.get('schema')!r}, this version uses {SCHEMA}")
                if meta.get("fts") != ("1" if self.fts else "0"):
                    raise _Damaged("the index was made with another full-text search")
                db.execute("SELECT 1 FROM items LIMIT 1").fetchone()
        except _Damaged:
            db.close()
            raise
        except sqlite3.OperationalError as exc:
            db.close()
            if _transient(exc):
                raise OSError(str(exc)) from None
            raise _Damaged(str(exc)) from None
        except sqlite3.DatabaseError as exc:
            db.close()
            raise _Damaged(str(exc)) from None
        self._db = db
        self._ino = os.stat(self.path).st_ino
        self.problem = ""

    # Creates the schema in an empty database.
    def _create(self, db: sqlite3.Connection) -> None:
        db.execute("BEGIN IMMEDIATE")
        try:
            have = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "meta" not in have:
                for stmt in _statements(_SCHEMA_SQL + (_FTS_SQL if self.fts else _TERMS_SQL)):
                    db.execute(stmt)
                db.executemany("INSERT INTO meta(k, v) VALUES (?, ?)",
                               [("schema", SCHEMA), ("fts", "1" if self.fts else "0"),
                                ("created", _now())])
            db.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                db.execute("ROLLBACK")
            raise

    # Moves a damaged file aside (index.sqlite3.damaged-<time>, its -wal and -shm with it),
    # keeps the newest KEEP_DAMAGED such copies, and opens a new index.
    def _repair(self, why: str) -> None:
        if self._db is not None:
            with contextlib.suppress(sqlite3.Error):
                self._db.close()
            self._db = None
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        for suffix in ("", "-wal", "-shm"):
            src = Path(str(self.path) + suffix)
            if src.exists():
                with contextlib.suppress(OSError):
                    os.replace(src, Path(f"{self.path}.damaged-{stamp}{suffix}"))
        olds = sorted(self.path.parent.glob(f"{FILE}.damaged-*"), key=lambda p: p.name)
        stamps = sorted({p.name.split(".damaged-", 1)[1].split("-")[0] for p in olds})
        for p in olds:
            if p.name.split(".damaged-", 1)[1].split("-")[0] not in stamps[-KEEP_DAMAGED:]:
                with contextlib.suppress(OSError):
                    p.unlink()
        try:
            self._connect()
            self.problem = ""
            self.repaired = why
        except (_Damaged, OSError) as exc:
            self._db = None
            self.problem = f"the index could not be rebuilt: {exc}"

    # Runs fn(db) under the lock; a busy database gives default, a damaged one is rebuilt and
    # gives default.
    def _use(self, fn, default):
        with self._lock:
            if self._db is None:
                return default
            try:
                return fn(self._db)
            except sqlite3.Error as exc:
                with contextlib.suppress(sqlite3.Error):
                    if self._db.in_transaction:
                        self._db.execute("ROLLBACK")
                if _transient(exc):
                    self.problem = f"the index is busy: {exc}"
                    return default
                self._repair(str(exc))
                return default

    # ------------------------------------------------------------------ state

    # Returns: {"ready" (every known source is extracted as it is now, after a full scan),
    #   "indexed", "known" (sources), "building" (work remains), "fts", "problem"}.
    def state(self) -> dict:
        # Reads the counts.
        def read(db):
            known = db.execute("SELECT count(*) FROM sources").fetchone()[0]
            indexed = db.execute(
                "SELECT count(*) FROM sources WHERE fingerprint = seen AND extractor = ?",
                (ps.EXTRACTOR,)).fetchone()[0]
            scanned = db.execute("SELECT v FROM meta WHERE k='scanned_at'").fetchone()
            return {"ready": bool(scanned) and indexed == known, "indexed": indexed,
                    "known": known, "building": not scanned or indexed < known,
                    "fts": self.fts, "problem": self.problem}
        return self._use(read, None) or {"ready": False, "indexed": 0, "known": 0,
                                         "building": False, "fts": self.fts,
                                         "problem": self.problem or "the index is not available"}

    # ------------------------------------------------------------------ scan

    # Brings the index up to date with the records (module description).
    # Inputs: roots are the run roots [(label, path)] ("live" first wins); only, when given,
    #   limits extraction to the sources of these conversations (discovery is always whole);
    #   budget_s bounds the time spent extracting (at least one source is done).
    # Returns: {"changed", "removed", "pending" (stale sources left, of those in scope),
    #   "seconds"}.
    def scan(self, tickets_root: Path, roots, *, budget_s: float = 2.0,
             only: set[str] | None = None) -> dict:
        t0 = time.monotonic()
        with self._lock:
            self._reopen_if_replaced()
            try:
                out = self._scan(Path(tickets_root), list(roots), t0, budget_s, only)
            except sqlite3.Error as exc:
                with contextlib.suppress(sqlite3.Error):
                    if self._db is not None and self._db.in_transaction:
                        self._db.execute("ROLLBACK")
                if _transient(exc):
                    self.problem = f"the index is busy: {exc}"
                    out = {"changed": 0, "removed": 0, "pending": -1}
                else:
                    self._repair(str(exc))
                    out = {"changed": 0, "removed": 0, "pending": -1}
        out["seconds"] = round(time.monotonic() - t0, 3)
        return out

    # Reopens the file when another process replaced it (a rebuild moved the old one aside).
    def _reopen_if_replaced(self) -> None:
        try:
            ino = os.stat(self.path).st_ino
        except OSError:
            ino = -1
        if self._db is None or ino != self._ino:
            self.close()
            try:
                self._connect()
            except _Damaged as exc:
                self._repair(str(exc))
            except OSError as exc:
                self.problem = f"the index cannot be opened: {exc.strerror or exc}"

    # The scan itself, under the lock (scan).
    def _scan(self, root: Path, roots: list, t0: float, budget_s: float,
              only: set[str] | None) -> dict:
        from harness.decide import conversation_trash, spec_session

        db = self._db
        if db is None:
            return {"changed": 0, "removed": 0, "pending": -1}
        gone = conversation_trash.deleted_ids(root)
        forgotten = {r[0] for r in db.execute("SELECT cid FROM forgotten")}
        new_gone = gone - forgotten
        forgotten |= gone
        stored = {r["source"]: r for r in db.execute("SELECT * FROM sources")}
        stored_runs = {r["run_id"]: r for r in db.execute("SELECT * FROM runs")}

        # Sessions: a stat each; the header line only when the file changed.
        found: dict[str, dict] = {}
        heads: dict[str, dict] = {}
        try:
            files = sorted(spec_session.sessions_root(root).glob("*.jsonl"))
        except OSError:
            files = []
        for f in files:
            sid = f.stem
            if sid in forgotten or not spec_session._ID.match(sid):
                continue
            sig = ps.file_sig(f)
            if sig == "-":
                continue
            row = stored.get(f"session:{sid}")
            info = _json(row["info"]) if row is not None else {}
            if info.get("sig") != sig:
                info = _session_info(root, sid, sig)
            if info.get("ok"):
                heads[sid] = {"ticket_path": info.get("ticket_path") or ""}
            found[f"session:{sid}"] = {"kind": "session", "cid": sid, "root": "", "info": info,
                                       "title": info.get("title") or "", "mtime": _mtime(sig)}

        # Runs: a stat of each log; its start facts only when it changed.
        facts: dict[str, dict] = {}
        where: dict[str, tuple[str, Path]] = {}
        changed_runs: dict[str, dict] = {}
        for label, d in _run_dirs(roots):
            rid = d.name
            asig = ps.file_sig(d / "audit.jsonl")
            row = stored_runs.get(rid)
            f = _json(row["facts"]) if row is not None and row["fingerprint"] == asig \
                and row["root"] == label else None
            if f is None:
                from harness.ui import conversation_list

                f = conversation_list.run_facts(d)
                if not f.get("start"):
                    continue
                f = {**f, "_ticket": ps.resolved(str(f.get("ticket_path") or ""))}
                changed_runs[rid] = {"label": label, "sig": asig, "facts": f}
            facts[rid] = f
            where[rid] = (label, d)
        owner = ps.owners_of(facts, heads, forgotten)
        run_tickets = {facts[rid].get("_ticket") or "" for rid in owner} - {""}
        for rid, cid in owner.items():
            label, d = where[rid]
            fp = ps.digest(cid, *(ps.file_sig(p) for p in ps.run_files(d)))
            from harness.ui import run_naming

            found[f"run:{rid}"] = {"kind": "run", "cid": cid, "root": label, "seen": fp,
                                   "info": {"dir": str(d)}, "title": run_naming.task_title(
                                       facts[rid]), "mtime": _mtime(ps.file_sig(d / "audit.jsonl"))}
        for src, x in found.items():
            if x["kind"] != "session":
                continue
            info = x["info"]
            if info.get("ok"):
                tickets = info.get("tickets") or []
                x["seen"] = ps.digest(info["sig"], *(ps.file_sig(Path(t)) for t in tickets),
                                      *sorted(t for t in tickets if t in run_tickets))
            else:
                x["seen"] = ps.digest(info.get("sig"), info.get("state"))

        removed = 0
        db.execute("BEGIN IMMEDIATE")
        try:
            for cid in sorted(new_gone):
                db.execute("INSERT OR IGNORE INTO forgotten(cid, at) VALUES (?, ?)", (cid, _now()))
            for src in [s for s in stored if s not in found]:
                removed += self._drop_source(db, src)
            for rid in [r for r in stored_runs if r not in owner]:
                db.execute("DELETE FROM runs WHERE run_id = ?", (rid,))
            for rid, cid in owner.items():
                f = facts[rid]
                c = changed_runs.get(rid)
                old = stored_runs.get(rid)
                if c is None and old is not None and old["owner"] == cid:
                    continue
                db.execute(
                    "INSERT INTO runs(run_id, root, owner, session_id, parent, started, ticket, "
                    "unsupported, refused, fingerprint, facts) VALUES (?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(run_id) DO UPDATE SET root=excluded.root, owner=excluded.owner, "
                    "session_id=excluded.session_id, parent=excluded.parent, "
                    "started=excluded.started, ticket=excluded.ticket, "
                    "unsupported=excluded.unsupported, refused=excluded.refused, "
                    "fingerprint=excluded.fingerprint, facts=excluded.facts",
                    (rid, where[rid][0], cid, f.get("session_id") or "",
                     f.get("revision_of") or f.get("resumed_from") or "", f.get("started") or "",
                     f.get("_ticket") or "", int(bool(f.get("unsupported"))),
                     int(bool(f.get("refused"))),
                     c["sig"] if c else (old["fingerprint"] if old is not None else ""),
                     json.dumps(f)))
            for src, x in found.items():
                old = stored.get(src)
                info = json.dumps(x["info"])
                if old is not None and old["seen"] == x["seen"] and old["conversation_id"] == x["cid"] \
                        and old["info"] == info and old["title"] == x["title"]:
                    continue
                db.execute(
                    "INSERT INTO sources(source, kind, conversation_id, root, seen, info, title, "
                    "touched) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(source) DO UPDATE SET "
                    "kind=excluded.kind, conversation_id=excluded.conversation_id, "
                    "root=excluded.root, seen=excluded.seen, info=excluded.info, "
                    "title=excluded.title, touched=excluded.touched",
                    (src, x["kind"], x["cid"], x["root"], x["seen"], info, x["title"], x["mtime"]))
                if old is not None and old["conversation_id"] != x["cid"]:
                    db.execute("UPDATE items SET conversation_id = ? WHERE source = ?",
                               (x["cid"], src))
            if only is None:
                db.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('scanned_at', ?)", (_now(),))
            db.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                db.execute("ROLLBACK")
            raise

        # Extraction: the stale sources in scope, newest first, within the budget.
        rows = {r["source"]: r for r in db.execute(
            "SELECT source, fingerprint, extractor, seen FROM sources")}
        stale = [s for s, x in found.items()
                 if (rows[s]["fingerprint"] != x["seen"] or rows[s]["extractor"] != ps.EXTRACTOR)
                 and (only is None or x["cid"] in only)]
        stale.sort(key=lambda s: -found[s]["mtime"])
        changed = 0
        for src in stale:
            if changed and time.monotonic() - t0 > budget_s:
                break
            x = found[src]
            if x["kind"] == "session":
                items, state = ps.extract_session(root, x["cid"], run_tickets=run_tickets)
            else:
                items, state = ps.extract_run(Path(x["info"]["dir"]), x["cid"])
            self._write_source(db, src, x["seen"], state, items)
            changed += 1
        return {"changed": changed, "removed": removed, "pending": len(stale) - changed}

    # Replaces one source's items in one transaction and records its fingerprint and state.
    def _write_source(self, db: sqlite3.Connection, src: str, seen: str, state: str,
                      items: list[ps.Item]) -> None:
        db.execute("BEGIN IMMEDIATE")
        try:
            row = db.execute("SELECT 1 FROM sources WHERE source = ?", (src,)).fetchone()
            if row is None:  # forgotten meanwhile (another writer)
                db.execute("COMMIT")
                return
            olds = self._delete_items(db, src)
            keys = []
            for it in items:
                d = it.as_dict()
                cur = db.execute(
                    "INSERT OR REPLACE INTO items(key, source, conversation_id, kind, status, "
                    "title, text, ts, run_id, candidate_id, message_id, ticket, artifact, repo, "
                    "conditions, supersedes, nterms, pairs) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (d["key"], src, d["conversation_id"], d["kind"], d["status"], d["title"],
                     d["text"], d["ts"], d["run_id"], d["candidate_id"], d["message_id"],
                     d["ticket"], d["artifact"], d["repo"], d["conditions"],
                     json.dumps(d["supersedes"]), 0, _pairs(f"{it.title} {it.text}")))
                keys.append(it.key)
                if not self.fts:
                    toks = _tokens(f"{it.title} {it.text}")
                    db.executemany("INSERT INTO terms(term, id, tf) VALUES (?, ?, ?)",
                                   [(t, cur.lastrowid, n) for t, n in Counter(toks).items()])
                    db.execute("UPDATE items SET nterms = ? WHERE id = ?",
                               (len(toks), cur.lastrowid))
                for old in it.supersedes:
                    if old != it.key:
                        db.execute("INSERT INTO supersessions(old, new, source, ts) "
                                   "VALUES (?, ?, ?, ?)", (old, it.key, src, it.ts))
                        olds.add(old)
            self._refresh_superseded(db, olds | set(keys))
            db.execute("UPDATE sources SET fingerprint = ?, extractor = ?, state = ?, "
                       "indexed_at = ?, problem = '' WHERE source = ?",
                       (seen, ps.EXTRACTOR, state, _now(), src))
            db.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                db.execute("ROLLBACK")
            raise

    # Deletes a source's items, their terms and the supersessions they made (inside a
    # transaction). Returns: the keys whose superseded_by may change.
    def _delete_items(self, db: sqlite3.Connection, src: str) -> set[str]:
        olds = {r[0] for r in db.execute("SELECT old FROM supersessions WHERE source = ?", (src,))}
        db.execute("DELETE FROM supersessions WHERE source = ?", (src,))
        if not self.fts:
            db.execute("DELETE FROM terms WHERE id IN (SELECT id FROM items WHERE source = ?)",
                       (src,))
        db.execute("DELETE FROM items WHERE source = ?", (src,))
        return olds

    # Sets superseded_by of the items keyed by keys from the supersessions (the newest).
    def _refresh_superseded(self, db: sqlite3.Connection, keys: set[str]) -> None:
        keys = list(keys)
        for i in range(0, len(keys), _CHUNK):
            part = keys[i:i + _CHUNK]
            db.execute(
                "UPDATE items SET superseded_by = COALESCE((SELECT s.new FROM supersessions s "
                "WHERE s.old = items.key ORDER BY s.ts DESC, s.new DESC LIMIT 1), '') "
                f"WHERE key IN ({','.join('?' * len(part))})", part)

    # Drops one source (inside a transaction). Returns: the item rows removed.
    def _drop_source(self, db: sqlite3.Connection, src: str) -> int:
        n = db.execute("SELECT count(*) FROM items WHERE source = ?", (src,)).fetchone()[0]
        olds = self._delete_items(db, src)
        db.execute("DELETE FROM sources WHERE source = ?", (src,))
        self._refresh_superseded(db, olds)
        return n

    # Forgets a conversation deleted permanently: its session's and its runs' items and
    # sources, its runs, and keeps its id so no later scan indexes it again.
    # Returns: the item rows removed.
    def forget_conversation(self, cid: str) -> int:
        # The forgetting, in one transaction.
        def run(db):
            db.execute("BEGIN IMMEDIATE")
            try:
                srcs = [r[0] for r in db.execute(
                    "SELECT source FROM sources WHERE conversation_id = ? OR source = ? "
                    "OR source IN (SELECT 'run:' || run_id FROM runs WHERE owner = ? "
                    "OR session_id = ?)", (cid, f"session:{cid}", cid, cid))]
                n = sum(self._drop_source(db, s) for s in srcs)
                db.execute("DELETE FROM runs WHERE owner = ? OR session_id = ?", (cid, cid))
                db.execute("INSERT OR IGNORE INTO forgotten(cid, at) VALUES (?, ?)", (cid, _now()))
                db.execute("COMMIT")
                return n
            except BaseException:
                with contextlib.suppress(sqlite3.Error):
                    db.execute("ROLLBACK")
                raise
        return self._use(run, 0)

    # ------------------------------------------------------------------ queries

    # Fills the connection's temporary table of the conversations a query may read.
    def _eligible(self, db: sqlite3.Connection, conversation_ids: Iterable[str]) -> None:
        db.execute("CREATE TEMP TABLE IF NOT EXISTS elig(cid TEXT PRIMARY KEY)")
        db.execute("DELETE FROM temp.elig")
        db.executemany("INSERT OR IGNORE INTO temp.elig(cid) VALUES (?)",
                       [(str(c),) for c in conversation_ids])

    # Returns: The items of the named conversations that match any of terms, best first (at most
    #   limit): item dicts with "bm25" (lower is better, as SQLite's bm25) and "matched" (the
    #   terms found in the item). No conversation outside conversation_ids is ever read.
    def candidates(self, terms: list[str], conversation_ids: set[str], *,
                   limit: int = 200) -> list[dict]:
        words = _clean_terms(terms)
        if not words or not conversation_ids:
            return []

        # The search, under the lock.
        def run(db):
            self._eligible(db, conversation_ids)
            if self.fts:
                q = " OR ".join(f'"{w}"' for w in words)
                rows = db.execute(
                    "SELECT items.*, bm25(items_fts, 2.0, 1.0, 1.0) AS score FROM items_fts "
                    "JOIN items ON items.id = items_fts.rowid "
                    "WHERE items_fts MATCH ? AND items.conversation_id IN (SELECT cid FROM temp.elig) "
                    "ORDER BY score LIMIT ?", (q, int(limit))).fetchall()
                scored = [(r, float(r["score"])) for r in rows]
            else:
                scored = self._fallback(db, words, int(limit))
            out = []
            for r, score in scored:
                d = _row_dict(r)
                d["bm25"] = score
                d["matched"] = _matched(words, f"{d['title']} {d['text']}")
                out.append(d)
            return out
        return self._use(run, [])

    # Returns: [(row, bm25)] best first, by a BM25 over the eligible items (no FTS5).
    def _fallback(self, db: sqlite3.Connection, words: list[str], limit: int) -> list:
        stems = sorted({_stem(w) for w in words})
        n_docs = db.execute("SELECT count(*), avg(nterms) FROM items WHERE conversation_id IN "
                            "(SELECT cid FROM temp.elig)").fetchone()
        total, avg = int(n_docs[0] or 0), float(n_docs[1] or 1.0) or 1.0
        if not total:
            return []
        hits = db.execute(
            f"SELECT t.term, t.id, t.tf, i.nterms FROM terms t JOIN items i ON i.id = t.id "
            f"WHERE t.term IN ({','.join('?' * len(stems))}) "
            "AND i.conversation_id IN (SELECT cid FROM temp.elig)", stems).fetchall()
        df = Counter(h[0] for h in hits)
        score: dict[int, float] = {}
        for term, iid, tf, nterms in hits:
            idf = math.log(1 + (total - df[term] + 0.5) / (df[term] + 0.5))
            k = 1.2 * (1 - 0.75 + 0.75 * (nterms or 1) / avg)
            score[iid] = score.get(iid, 0.0) - idf * tf * 2.2 / (tf + k)
        best = sorted(score.items(), key=lambda kv: kv[1])[:limit]
        if not best:
            return []
        ids = [i for i, _ in best]
        rows = {r["id"]: r for r in db.execute(
            f"SELECT * FROM items WHERE id IN ({','.join('?' * len(ids))})", ids)}
        return [(rows[i], s) for i, s in best if i in rows]

    # Returns: The named conversations' items, newest first (kinds, when given, limit them).
    def items_of(self, conversation_ids: set[str], *, kinds=None, limit: int = 500,
                 offset: int = 0) -> list[dict]:
        if not conversation_ids:
            return []

        # The listing, under the lock.
        def run(db):
            self._eligible(db, conversation_ids)
            sql = "SELECT * FROM items WHERE conversation_id IN (SELECT cid FROM temp.elig)"
            args: list = []
            if kinds:
                kinds_l = list(kinds)
                sql += f" AND kind IN ({','.join('?' * len(kinds_l))})"
                args += kinds_l
            sql += " ORDER BY ts DESC, key LIMIT ? OFFSET ?"
            return [_row_dict(r) for r in db.execute(sql, [*args, int(limit), int(offset)])]
        return self._use(run, [])

    # Returns: The item with key, or None.
    def item(self, key: str) -> dict | None:
        # The lookup, under the lock.
        def run(db):
            r = db.execute("SELECT * FROM items WHERE key = ?", (key,)).fetchone()
            return _row_dict(r) if r is not None else None
        return self._use(run, None)

    # Returns: {conversation id: automatic title} of the named conversations (a session's
    #   opening request or ticket headline; a run conversation's task), as indexed.
    def titles(self, conversation_ids) -> dict[str, str]:
        # The lookup, under the lock.
        def run(db):
            self._eligible(db, conversation_ids)
            return {r[0]: r[1] or "" for r in db.execute(
                "SELECT conversation_id, title FROM sources WHERE conversation_id IN "
                "(SELECT cid FROM temp.elig) AND (kind = 'session' OR "
                "source = 'run:' || conversation_id)")}
        return self._use(run, {})

    # Returns: {conversation id: state of its own source ("ok", "unsupported", "damaged",
    #   "missing", or "" before its first extraction)}.
    def source_states(self, conversation_ids) -> dict[str, str]:
        # The lookup, under the lock.
        def run(db):
            self._eligible(db, conversation_ids)
            return {r[0]: r[1] or "" for r in db.execute(
                "SELECT conversation_id, CASE WHEN kind = 'session' THEN "
                "COALESCE(NULLIF(state, ''), json_extract(info, '$.state'), '') ELSE state END "
                "FROM sources WHERE conversation_id IN (SELECT cid FROM temp.elig) AND "
                "(kind = 'session' OR source = 'run:' || conversation_id)")}
        return self._use(run, {})

    # Returns: The ids of the runs conversation cid owns, oldest first.
    def runs_of(self, cid: str) -> list[str]:
        # The lookup, under the lock.
        def run(db):
            return [r[0] for r in db.execute(
                "SELECT run_id FROM runs WHERE owner = ? ORDER BY started, run_id", (cid,))]
        return self._use(run, [])


# Returns: The SQL statements of a script (split on ";" at line ends; triggers kept whole).
def _statements(script: str) -> list[str]:
    out, cur = [], []
    for line in script.strip().splitlines():
        cur.append(line)
        text = "\n".join(cur).strip()
        if text.endswith(";") and (not text.upper().startswith("CREATE TRIGGER")
                                   or text.upper().endswith("END;")):
            out.append(text)
            cur = []
    return out


# Returns: The JSON object in text, {} when it does not read.
def _json(text) -> dict:
    try:
        v = json.loads(text or "{}")
    except (TypeError, ValueError):
        return {}
    return v if isinstance(v, dict) else {}


# Returns: The modification time (seconds) in a file signature, 0 for none.
def _mtime(sig: str) -> float:
    try:
        return int(sig.rsplit(":", 1)[1]) / 1e9
    except (IndexError, ValueError):
        return 0.0


# Returns: The terms of words found in text (by stem).
def _matched(words: list[str], text: str) -> list[str]:
    have = set(_tokens(text))
    low = str(text or "").lower()
    return [w for w in words if _stem(w) in have or w in low]


# Returns: The run folders of roots as harness.record.run_dirs.run_dirs finds them (a live one wins
#   over its archived copy), without sorting by time.
def _run_dirs(roots) -> list[tuple[str, Path]]:
    seen: dict[str, tuple[str, Path]] = {}
    for label, root in roots:
        try:
            entries = list(os.scandir(root))
        except OSError:
            continue
        for e in entries:
            try:
                if e.is_symlink() or not e.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            d = Path(e.path)
            if not (d / "audit.jsonl").is_file():
                continue
            if e.name not in seen or label == "live":
                seen[e.name] = (label, d)
    return list(seen.values())


# Returns: What the index keeps of a session's header line: {"sig", "ok", "state",
#   "ticket_path", "tickets" (resolved paths of every version), "title"}.
def _session_info(root: Path, sid: str, sig: str) -> dict:
    from harness.decide import spec_session
    from harness.ui import run_naming

    try:
        head = spec_session.header(root, sid)
    except spec_session.UnsupportedSession:
        return {"sig": sig, "ok": False, "state": "unsupported"}
    except (spec_session.SessionError, OSError, ValueError):
        return {"sig": sig, "ok": False, "state": "damaged"}
    try:
        title = run_naming.session_auto(head)
    except Exception:  # noqa: BLE001 - no title from a header that does not read
        title = ""
    return {"sig": sig, "ok": True, "state": "", "ticket_path": str(head.get("ticket_path") or ""),
            "tickets": ps.session_tickets(head), "title": title}
