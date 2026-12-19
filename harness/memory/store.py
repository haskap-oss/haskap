# harness/memory/store.py
# Purpose: Where project memory is kept: the facts of each project, each with where it came
#   from (a run of Haskap's, or the person in a conversation or in Settings), the code version
#   it was true for, the files it refers to (each with its sha256 then) and whether it is out
#   of date. The interface (MemoryStore) is what the rest of Haskap uses, so an open-source
#   memory engine can be put behind it later; SqliteStore is today's store, one SQLite file in
#   Haskap's data folder.
# Used by: harness.memory (its API), harness.memory.harvest, tests/memory.
#
# What may be kept is decided here, not by the callers: a fact's kind fixes the only sources
# it may have (Haskap's own run records for what Haskap verified and for the person's
# decisions on a run; the person, in a conversation or in Settings, for what they asked to be
# remembered). There is no source for an agent, so nothing an agent says about itself or its
# work can be stored, whichever caller asks (ValueError). The person may edit or delete any
# fact; an edited fact is marked so, and harvesting never writes over the person's edit.
#
# A fact is identified by its project and its key (what it is about: "test_command:<command>",
# "build", "checks:<run>", ...), so finding the same thing again replaces it rather than
# adding a copy. A fact the person deleted is not brought back by harvesting the same run
# again (the deleted key and run are kept); a later run that verifies it again can.

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Protocol

# The kinds of fact, in the order they are shown: (name, group, the sources it may have).
#   group "fact": Haskap verified it from a run's records; "decision": the person's decision
#   on a run; "note": something the person asked Haskap to remember.
KINDS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "test_command": ("Test command that passed", "fact", ("run",)),
    "build": ("How the project builds", "fact", ("run",)),
    "protected_paths": ("Protected paths", "fact", ("run",)),
    "checks": ("Checks that passed or failed", "fact", ("run",)),
    "decision": ("Your decisions", "decision", ("run",)),
    "remembered": ("What you asked to remember", "note", ("conversation", "person")),
}
# The kinds whose facts guests are given by default (Haskap-verified facts only).
FACT_KINDS = tuple(k for k, v in KINDS.items() if v[1] == "fact")
# Limits of one fact.
MAX_TEXT = 2000
MAX_FILES = 50
SCHEMA = 1


# A fact's source: a run's records ({"type": "run", "run_id"}), a conversation's message
# ({"type": "conversation", "conversation", "message" (its number, 1 first), "at"}), or the
# person in Settings ({"type": "person", "at"}).
def check_source(kind: str, source: dict) -> str:
    if kind not in KINDS:
        return f"{kind!r} is not a kind of fact Haskap keeps"
    if not isinstance(source, dict):
        return "a fact needs its source"
    t = source.get("type")
    if t not in KINDS[kind][2]:
        return (f"a {KINDS[kind][0].lower()} fact can only come from "
                + " or ".join(KINDS[kind][2]) + f", not from {t!r}")
    if t == "run" and not str(source.get("run_id") or "").strip():
        return "a fact from a run names the run"
    if t == "conversation" and not (str(source.get("conversation") or "").strip()
                                    and isinstance(source.get("message"), int)):
        return "a fact from a conversation names the conversation and the message"
    return ""


# One fact.
@dataclass
class Fact:
    project: str
    kind: str
    key: str
    text: str
    source: dict
    # The commit the fact was true for ("" when the project is not a Git repository).
    code_version: str = ""
    # The files it refers to: [{"path" (relative to the project), "sha256" ("" when the
    # file did not exist)}].
    files: list = field(default_factory=list)
    # More of what was found, for the view (the command, the checks, the decision).
    data: dict = field(default_factory=dict)
    id: int = 0
    created: float = 0.0
    updated: float = 0.0
    # Out of date: {"at", "files": the paths that changed} once one of its files changed.
    stale: dict | None = None
    # When the person last edited it, and when they said it still holds.
    edited: float | None = None
    confirmed: float | None = None

    @property
    def ref(self) -> str:
        return f"m{self.id}"

    @property
    def group(self) -> str:
        return KINDS.get(self.kind, ("", "fact", ()))[1]

    def view(self) -> dict:
        out = asdict(self)
        out.update(ref=self.ref, group=self.group,
                   kind_name=KINDS.get(self.kind, (self.kind,))[0])
        return out


# What every memory store offers. Facts are always of one project (its resolved path).
class MemoryStore(Protocol):

    # Adds ``fact``, or replaces the project's fact with the same key (keeping the person's
    #   edit: an edited fact is not replaced). Returns: the fact as kept, or None when it was
    #   not kept (the person deleted it from this same source, or edited it).
    # Errors: ValueError when its kind or source is not one Haskap keeps.
    def put(self, fact: Fact) -> Fact | None: ...

    def get(self, fid: int) -> Fact | None: ...

    # Returns: The project's facts, newest first (``kinds`` to keep only some).
    def facts(self, project: str, *, kinds: tuple[str, ...] | None = None) -> list[Fact]: ...

    # Changes ``fields`` of fact ``fid`` (text, stale, files, code_version, edited,
    #   confirmed). Returns: the fact, or None when there is none.
    def update(self, fid: int, **fields) -> Fact | None: ...

    # Deletes fact ``fid``. Returns: whether there was one.
    def delete(self, fid: int) -> bool: ...

    # Returns: The facts of ``project`` that best match ``query``, best first.
    def recall(self, project: str, query: str, *, kinds: tuple[str, ...] | None = None,
               limit: int = 20) -> list[Fact]: ...

    # Whether a run's records were read already at ``mark`` (its status's time), and marking
    # them read.
    def seen(self, run_id: str, mark: str) -> bool: ...

    def mark_seen(self, run_id: str, mark: str, project: str) -> None: ...

    # Returns: The projects that have facts: [{"project", "count"}].
    def projects(self) -> list[dict]: ...

    # Returns: Each project's facts by kind, with when its newest changed: [{"project",
    #   "kinds": {kind: count}, "updated"}].
    def overview(self) -> list[dict]: ...

    # Returns: The projects with a fact whose text holds ``text`` (any case).
    def matching(self, text: str) -> set[str]: ...

    # Deletes every fact of ``project`` (every project's when None), each as delete() does.
    # Returns: How many were deleted.
    def forget(self, project: str | None = None) -> int: ...


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS facts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project TEXT NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL, text TEXT NOT NULL,
  source TEXT NOT NULL, code_version TEXT NOT NULL DEFAULT '', files TEXT NOT NULL DEFAULT '[]',
  data TEXT NOT NULL DEFAULT '{}', created REAL NOT NULL, updated REAL NOT NULL,
  stale TEXT, edited REAL, confirmed REAL,
  UNIQUE (project, key));
CREATE TABLE IF NOT EXISTS deleted (
  project TEXT NOT NULL, key TEXT NOT NULL, source TEXT NOT NULL, at REAL NOT NULL,
  PRIMARY KEY (project, key, source));
CREATE TABLE IF NOT EXISTS seen (
  run_id TEXT PRIMARY KEY, mark TEXT NOT NULL, project TEXT NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


# Returns: The words of ``text`` recall matches on (lower case, 2 characters or more; a
#   path's parts and the path itself), and its words in any other script
#   (harness.runtime.text_words: "Café" also as "café" and "cafe"; Chinese, Japanese and Korean
#   as pairs of characters, one alone as itself).
def words(text: str) -> set[str]:
    import re

    from harness.runtime import text_words

    out: set[str] = set()
    for tok in re.findall(r"[A-Za-z0-9_./*-]+", str(text or "").lower()):
        tok = tok.strip("./-")
        if len(tok) >= 2:
            out.add(tok)
        for part in re.split(r"[./_-]+", tok):
            if len(part) >= 2:
                out.add(part)
    for w in text_words.words(text):
        if not w.isascii() and (len(w) >= 2 or text_words.is_cjk(w)):
            out.add(w)
            out.add(text_words.latin_folded(w))
    return out - _STOP


_STOP = frozenset(("the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
                   "not", "but", "has", "have", "its", "into", "you", "your", "our", "can",
                   "will", "all", "any", "how", "what", "when", "which", "who", "why"))


def _source_key(source: dict) -> str:
    return json.dumps({k: source.get(k) for k in ("type", "run_id", "conversation", "message")},
                      sort_keys=True)


# Today's store: one SQLite file (WAL), opened anew for every call, so threads of the UI's
# server can share it.
class SqliteStore:

    def __init__(self, path: Path):
        self.path = Path(path)
        self._mu = threading.Lock()
        self._ready = False

    @contextlib.contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        if not self._ready:
            from harness.runtime import file_lock
            file_lock.mkdir_private(self.path.parent, parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=10)
        try:
            db.row_factory = sqlite3.Row
            if not self._ready:
                with self._mu:
                    db.execute("PRAGMA journal_mode=WAL")
                    db.executescript(_SCHEMA_SQL)
                    db.execute("INSERT OR IGNORE INTO meta VALUES ('schema', ?)", (str(SCHEMA),))
                    db.commit()
                    with contextlib.suppress(OSError):
                        self.path.chmod(0o600)
                    self._ready = True
            yield db
            db.commit()
        finally:
            db.close()

    @staticmethod
    def _fact(row: sqlite3.Row) -> Fact:
        return Fact(id=row["id"], project=row["project"], kind=row["kind"], key=row["key"],
                    text=row["text"], source=json.loads(row["source"]),
                    code_version=row["code_version"], files=json.loads(row["files"]),
                    data=json.loads(row["data"]), created=row["created"],
                    updated=row["updated"],
                    stale=json.loads(row["stale"]) if row["stale"] else None,
                    edited=row["edited"], confirmed=row["confirmed"])

    def put(self, fact: Fact) -> Fact | None:
        why = check_source(fact.kind, fact.source)
        if why:
            raise ValueError(why)
        text = str(fact.text or "").strip()
        if not text:
            raise ValueError("a fact needs its text")
        files = [{"path": str(f.get("path") or ""), "sha256": str(f.get("sha256") or "")}
                 for f in (fact.files or [])[:MAX_FILES] if isinstance(f, dict) and f.get("path")]
        now = time.time()
        with self._db() as db:
            if db.execute("SELECT 1 FROM deleted WHERE project=? AND key=? AND source=?",
                          (fact.project, fact.key, _source_key(fact.source))).fetchone():
                return None
            old = db.execute("SELECT * FROM facts WHERE project=? AND key=?",
                             (fact.project, fact.key)).fetchone()
            if old is not None and old["edited"] is not None:
                return None             # the person's edit stands
            args = (text[:MAX_TEXT], json.dumps(fact.source), fact.code_version,
                    json.dumps(files), json.dumps(fact.data or {}), now)
            if old is None:
                cur = db.execute(
                    "INSERT INTO facts (project, kind, key, text, source, code_version, files, "
                    "data, updated, created) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (fact.project, fact.kind, fact.key, *args, now))
                fid = int(cur.lastrowid)
            else:
                fid = int(old["id"])
                db.execute("UPDATE facts SET text=?, source=?, code_version=?, files=?, data=?, "
                           "updated=?, stale=NULL, confirmed=NULL WHERE id=?", (*args, fid))
            row = db.execute("SELECT * FROM facts WHERE id=?", (fid,)).fetchone()
        return self._fact(row)

    def get(self, fid: int) -> Fact | None:
        with self._db() as db:
            row = db.execute("SELECT * FROM facts WHERE id=?", (int(fid),)).fetchone()
        return self._fact(row) if row else None

    def facts(self, project: str, *, kinds: tuple[str, ...] | None = None) -> list[Fact]:
        with self._db() as db:
            rows = db.execute("SELECT * FROM facts WHERE project=? ORDER BY updated DESC, id DESC",
                              (project,)).fetchall()
        out = [self._fact(r) for r in rows]
        return [f for f in out if kinds is None or f.kind in kinds]

    def update(self, fid: int, **fields) -> Fact | None:
        allowed = {"text", "stale", "files", "code_version", "edited", "confirmed", "data"}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"a fact has no field {min(bad)!r} to change")
        if "text" in fields:
            fields["text"] = str(fields["text"] or "").strip()[:MAX_TEXT]
            if not fields["text"]:
                raise ValueError("a fact needs its text")
        sets, vals = [], []
        for k, v in fields.items():
            sets.append(f"{k}=?")
            vals.append(json.dumps(v) if k in ("stale", "files", "data") and v is not None
                        else v)
        with self._db() as db:
            if sets:
                db.execute(f"UPDATE facts SET {', '.join(sets)}, updated=? WHERE id=?",
                           (*vals, time.time(), int(fid)))
            row = db.execute("SELECT * FROM facts WHERE id=?", (int(fid),)).fetchone()
        return self._fact(row) if row else None

    def delete(self, fid: int) -> bool:
        with self._db() as db:
            row = db.execute("SELECT * FROM facts WHERE id=?", (int(fid),)).fetchone()
            if row is None:
                return False
            db.execute("INSERT OR REPLACE INTO deleted VALUES (?,?,?,?)",
                       (row["project"], row["key"], _source_key(json.loads(row["source"])),
                        time.time()))
            db.execute("DELETE FROM facts WHERE id=?", (int(fid),))
        return True

    # Ranks by the words a fact shares with the query, each weighted by how rare it is
    # among the project's facts (a few hundred at most: read whole), then the newest.
    def recall(self, project: str, query: str, *, kinds: tuple[str, ...] | None = None,
               limit: int = 20) -> list[Fact]:
        import math

        every = self.facts(project, kinds=kinds)
        if not every:
            return []
        q = words(query)
        bags = [words(f.text + " " + " ".join(x["path"] for x in f.files)) for f in every]
        n = len(every)
        df: dict[str, int] = {}
        for b in bags:
            for w in b:
                df[w] = df.get(w, 0) + 1
        scored = []
        for k, (f, b) in enumerate(zip(every, bags, strict=True)):
            score = sum(math.log(1 + n / df[w]) for w in q & b)
            scored.append((-score, k, f))
        scored.sort(key=lambda t: (t[0], t[1]))
        return [f for _s, _k, f in scored[:max(0, int(limit))]]

    def seen(self, run_id: str, mark: str) -> bool:
        with self._db() as db:
            row = db.execute("SELECT mark FROM seen WHERE run_id=?", (run_id,)).fetchone()
        return row is not None and row["mark"] == mark

    def mark_seen(self, run_id: str, mark: str, project: str) -> None:
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO seen VALUES (?,?,?,?)",
                       (run_id, mark, project, time.time()))

    def projects(self) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT project, COUNT(*) AS n FROM facts GROUP BY project "
                              "ORDER BY project").fetchall()
        return [{"project": r["project"], "count": int(r["n"])} for r in rows]

    def overview(self) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT project, kind, COUNT(*) AS n, MAX(updated) AS at FROM facts "
                              "GROUP BY project, kind ORDER BY project").fetchall()
        out: dict[str, dict] = {}
        for r in rows:
            row = out.setdefault(r["project"], {"project": r["project"], "kinds": {}, "updated": 0.0})
            row["kinds"][r["kind"]] = int(r["n"])
            row["updated"] = max(row["updated"], float(r["at"] or 0))
        return list(out.values())

    # SQLite's built-in lower handles ASCII only. Match the project's filter with
    # Unicode case folding, keeping every character in the search literal.
    def matching(self, text: str) -> set[str]:
        q = str(text or "").strip().casefold()
        if not q:
            return set()
        with self._db() as db:
            db.create_function("casefold", 1, str.casefold)
            rows = db.execute("SELECT DISTINCT project FROM facts WHERE instr(casefold(text), ?)",
                              (q,)).fetchall()
        return {r["project"] for r in rows}

    def forget(self, project: str | None = None) -> int:
        now = time.time()
        with self._db() as db:
            rows = (db.execute("SELECT * FROM facts").fetchall() if project is None else
                    db.execute("SELECT * FROM facts WHERE project=?", (project,)).fetchall())
            for row in rows:
                db.execute("INSERT OR REPLACE INTO deleted VALUES (?,?,?,?)",
                           (row["project"], row["key"], _source_key(json.loads(row["source"])), now))
                db.execute("DELETE FROM facts WHERE id=?", (int(row["id"]),))
        return len(rows)


__all__ = ("FACT_KINDS", "KINDS", "Fact", "MemoryStore", "SqliteStore", "check_source", "words")
