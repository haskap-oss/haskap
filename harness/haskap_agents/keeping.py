# harness/haskap_agents/keeping.py
# Purpose: One writer at a time of what is kept of a conversation (its record, its ledger, its summary and its part of the
#   archive), and none once the person deleted it for good: what still goes on for it then (a run's ledger, a summary being
#   written) brings nothing of it back.
# Used by: harness.haskap_agents.conversation (save, delete), ledger (each write), recall (the archive and the summary).
#
#   kept(cid, root)      held around a write: nothing else of ``cid`` is written and it is not deleted in between
#                        (Deleted when it was deleted for good: nothing is written)
#   gone(cid, root)      whether it was deleted for good while Haskap runs
#   delete(cid, root)    from now on nothing of it is kept; ``back`` takes that back (its file could not be removed)
#
# Order of locks: a conversation's own (``mu``) or its ledger's first, then this one, then the archive's.

from __future__ import annotations

import contextlib
import threading
from pathlib import Path


class Deleted(RuntimeError):
    """The conversation was deleted for good: nothing of it is kept any more."""


class _Kept:
    __slots__ = ("gone", "mu")

    def __init__(self) -> None:
        self.mu = threading.RLock()
        self.gone = False


_MU = threading.Lock()
_ALL: dict[tuple[str, str], _Kept] = {}


def _of(cid: str, root: Path | None) -> _Kept:
    from harness.haskap_agents import conversation

    key = (str(conversation.store(root)), str(cid))
    with _MU:
        return _ALL.setdefault(key, _Kept())


# While held, nothing else writes what is kept of conversation ``cid``, and it is not deleted in between.
# Errors: Deleted when it was deleted for good.
@contextlib.contextmanager
def kept(cid: str, root: Path | None):
    it = _of(cid, root)
    with it.mu:
        if it.gone:
            raise Deleted("the conversation was deleted")
        yield it


# Returns: Whether conversation ``cid`` was deleted for good.
def gone(cid: str, root: Path | None) -> bool:
    return _of(cid, root).gone


# From now on nothing of conversation ``cid`` is kept (a write going on ends first).
def delete(cid: str, root: Path | None) -> None:
    it = _of(cid, root)
    with it.mu:
        it.gone = True


# Conversation ``cid`` is still there: its record could not be deleted.
def back(cid: str, root: Path | None) -> None:
    it = _of(cid, root)
    with it.mu:
        it.gone = False


__all__ = ("Deleted", "back", "delete", "gone", "kept")
