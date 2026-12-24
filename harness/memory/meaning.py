# harness/memory/meaning.py
# Purpose: Finds what a request is about by its meaning, not only its words ("the price shows
#   19.989999" finds "Amounts are stored as integer cents", in any language): ranks texts kept in
#   one of Haskap's own SQLite files with the search model Haskap already installs for its tools
#   (harness.tool_search: Qwen3-Embedding-0.6B, pinned, in its confined worker with no network),
#   and puts that ranking together with one by words.
# Used by: harness.memory (which facts of a project a reader is given), harness.haskap_agents.
#   recall (search_memory: the archive of conversations), tests/memory/test_meaning.py.
#
# Why this and not a memory engine: Hindsight 1.4.1 was tested against it on 2026-12-24
# (docs/guides/entries.md, "How Haskap's memory finds things").
#
# A text's vector is kept beside the text, in table ``vectors`` of the same file (``schema``),
# and goes with it: a trigger deletes it when the text's row is deleted. It is kept as 1024
# signed bytes (1 KB), with the model that made it and the digest of the text, so a changed text
# or another model is read again. Texts are read when they are first searched, not when they are
# kept, so a computer that never searches never loads the model: one search reads the newest
# ones for at most READ_SECONDS, and what is left is read behind it for the next search (its
# words are searched meanwhile), a few at a time with a rest after each, so the computer and a
# search meanwhile keep half of the processor.
#
# Where the model is not installed or cannot run, or the computer has too little memory free to
# load it, ``order`` answers None and the caller goes by words alone.

from __future__ import annotations

import array
import hashlib
import logging
import math
import operator
import sqlite3
import threading
import time
from collections.abc import Callable, Hashable, Sequence
from contextlib import AbstractContextManager

log = logging.getLogger(__name__)

# Reciprocal rank fusion of the two rankings. Words weigh little: enough to settle between texts
# as near in meaning by a name both hold, where more of them brought in texts that only share
# common words (measured: docs/guides/entries.md).
RRF_K = 60
MEANING_WEIGHT = 10.0
# The texts read at a time (behind a search: fewer, so that another search need not wait long),
# and how long one search spends on ones not read before.
BATCH = 16
BEHIND = 4
READ_SECONDS = 15.0
# Memory that must be free to load the model for a search (it takes about 1.2 GB, and its worker
# is only kept beside worker.KEEP_FREE_MB).
LOAD_MB = 1500

# An open connection to the file that holds the texts, committed and closed at its end.
Open = Callable[[], AbstractContextManager[sqlite3.Connection]]

# Files whose texts are being read behind a search, by their name.
_READING: set[str] = set()
_MU = threading.Lock()


# Returns: The SQL that keeps vectors beside ``table`` (its rows named by their rowid).
def schema(table: str) -> str:
    return (
        "CREATE TABLE IF NOT EXISTS vectors (item INTEGER PRIMARY KEY, model TEXT NOT NULL, "
        " digest TEXT NOT NULL, vector BLOB NOT NULL);"
        f"CREATE TRIGGER IF NOT EXISTS {table}_vector_gone AFTER DELETE ON {table} BEGIN "
        " DELETE FROM vectors WHERE item=old.rowid; END;")


# Returns: The search model's embedder when it can be used now, or None. With ``wait`` False only
#   when its worker is loaded already.
def _embedder(wait: bool):
    from harness.haskap_agents import tool_search
    from harness.tool_search import worker

    embed, _why = tool_search.model_embedder()
    if embed is None:
        return None
    if worker.shared(embed.rt).alive():
        return embed
    free = worker.available_mb()
    if not wait or (free is not None and free < worker.KEEP_FREE_MB + LOAD_MB):
        return None
    return embed


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


# Returns: Unit vector ``v`` as signed bytes, its largest value at 127.
def _packed(v: Sequence[float]) -> bytes:
    top = max((abs(x) for x in v), default=0.0) or 1.0
    return array.array("b", [round(127 * x / top) for x in v]).tobytes()


# Returns: The cosine of two packed vectors.
def _cosine(a: array.array, b: array.array) -> float:
    size = math.sqrt(sum(map(operator.mul, a, a)) * sum(map(operator.mul, b, b)))
    return sum(map(operator.mul, a, b)) / size if size else 0.0


# Reads ``rows`` with the model and keeps their vectors, BATCH at a time, until ``until`` (a
#   monotonic time); None: all of them, BEHIND at a time, with a rest as long as each took.
#   A text deleted meanwhile keeps nothing.
# Returns: The vectors read, by row.
def _read(open_db: Open, table: str, embed, rows: Sequence[tuple[int, str]],
          until: float | None) -> dict[int, array.array]:
    out: dict[int, array.array] = {}
    size = BEHIND if until is None else BATCH
    for i in range(0, len(rows), size):
        began = time.monotonic()
        if until is not None and began >= until:
            break
        some = rows[i:i + size]
        packed = [_packed(v) for v in embed([t for _, t in some], query=False)]
        with open_db() as db:
            for (item, text), blob in zip(some, packed, strict=True):
                db.execute(
                    f"INSERT OR REPLACE INTO vectors SELECT rowid, ?, ?, ? FROM {table} "
                    "WHERE rowid=?", (embed.name, _digest(text), blob, item))
        out.update({item: array.array("b", blob)
                    for (item, _), blob in zip(some, packed, strict=True)})
        if until is None:
            time.sleep(time.monotonic() - began)
    return out


# Reads ``rows`` behind the search that left them, one thread for each file.
def _read_behind(open_db: Open, table: str, embed, rows: list[tuple[int, str]],
                 name: str) -> None:
    with _MU:
        if name in _READING:
            return
        _READING.add(name)

    def work() -> None:
        try:
            _read(open_db, table, embed, rows, None)
        except Exception as exc:  # noqa: BLE001 - the next search reads them
            log.info("texts of %s were not all read: %s", table, exc)
        finally:
            with _MU:
                _READING.discard(name)

    threading.Thread(target=work, name="haskap-memory-reader", daemon=True).start()


# Returns: The rows of ``rows`` ((rowid, text), the ones to read first at the front) nearest in
#   meaning to ``query``, best first, without the ones not read yet; None when the model cannot
#   be used now. ``open_db`` opens the file they are kept in (``name``), in ``table``. With
#   ``wait`` False the model is not loaded for it and nothing new is read before answering.
def order(open_db: Open, table: str, name: str, rows: Sequence[tuple[int, str]], query: str, *,
          wait: bool = True) -> list[int] | None:
    if not rows or not str(query or "").strip():
        return None
    try:
        embed = _embedder(wait)
        if embed is None:
            return None
        q = array.array("b", _packed(embed([query], query=True)[0]))
        with open_db() as db:
            kept = {r[0]: (r[1], r[2]) for r in db.execute(
                "SELECT item, digest, vector FROM vectors WHERE model=?", (embed.name,))}
        have = {item: array.array("b", kept[item][1]) for item, text in rows
                if item in kept and kept[item][0] == _digest(text)}
        new = [r for r in rows if r[0] not in have]
        if new and wait:
            have.update(_read(open_db, table, embed, new, time.monotonic() + READ_SECONDS))
            new = [r for r in new if r[0] not in have]
        if new:
            _read_behind(open_db, table, embed, new, name)
        near = {item: _cosine(q, v) for item, v in have.items()}
    except Exception as exc:  # noqa: BLE001 - the words are still searched
        log.info("memory is searched by words only: %s", exc)
        return None
    return sorted(near, key=lambda item: -near[item])


# Returns: Two rankings as one, best first (reciprocal rank fusion, the one by meaning weighing
#   MEANING_WEIGHT to 1); ``words`` alone when ``meaning`` is None.
def together(meaning: Sequence[Hashable] | None, words: Sequence[Hashable]) -> list:
    if meaning is None:
        return list(words)
    score: dict[Hashable, float] = {}
    for ranking, weight in ((meaning, MEANING_WEIGHT), (words, 1.0)):
        for place, item in enumerate(ranking):
            score[item] = score.get(item, 0.0) + weight / (RRF_K + place)
    return sorted(score, key=lambda item: -score[item])


__all__ = ("order", "schema", "together")
