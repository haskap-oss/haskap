# harness/haskap_agents/archive_store.py
# Purpose: The archive of the conversations (harness.haskap_agents.archive) as a LangGraph store, for LangMem's search
#   tool. A module of its own because it loads LangGraph, which no page waits for.
# Used by: harness.haskap_agents.recall (store), tests/haskap_agents/test_recall.py.

from __future__ import annotations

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

from harness.haskap_agents.archive import Archive, Kept


def _dt(t: float) -> datetime:
    return datetime.fromtimestamp(t, tz=UTC)


# Returns: ``got`` as LangGraph's Item, or its SearchItem (``more``: its score).
def _item(got: Kept, kind=Item, **more):
    return kind(namespace=got.namespace, key=got.key, value=got.value, created_at=_dt(got.created),
                updated_at=_dt(got.updated), **more)


# A LangGraph store (BaseStore) over the archive in the file ``path`` (``archive`` when it is open already). Search
#   takes a namespace prefix, a filter (equal top-level values) and a query; with no query, the newest first.
class ArchiveStore(BaseStore):
    def __init__(self, path: Path, archive: Archive | None = None):
        self.archive = archive or Archive(path)

    def batch(self, ops: Iterable) -> list:
        ops = list(ops)
        # Read by the model before the store is locked: a new message is kept meanwhile.
        near = {i: self.archive.near(op.namespace_prefix, op.query) for i, op in enumerate(ops)
                if isinstance(op, SearchOp) and op.query}
        with self.archive.held() as db:
            return [self._op(db, op, near.get(i)) for i, op in enumerate(ops)]

    async def abatch(self, ops: Iterable) -> list:
        return self.batch(list(ops))

    def _op(self, db, op, near: list[int] | None = None):
        if isinstance(op, GetOp):
            got = self.archive.get(db, op.namespace, op.key)
            return None if got is None else _item(got)
        if isinstance(op, PutOp):
            return self.archive.put(db, op.namespace, op.key, op.value, index=op.index is not False)
        if isinstance(op, SearchOp):
            return [_item(got, SearchItem, score=got.score) for got in self.archive.search(
                db, op.namespace_prefix, op.query, near, only=op.filter, limit=op.limit, offset=op.offset)]
        if isinstance(op, ListNamespacesOp):
            seen = list(dict.fromkeys(t if op.max_depth is None else t[:op.max_depth]
                                      for t in self.archive.namespaces(db)))
            return seen[op.offset:op.offset + op.limit]
        raise ValueError(f"unknown store operation {type(op).__name__}")
