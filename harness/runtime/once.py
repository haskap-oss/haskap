# harness/runtime/once.py
# Purpose: What one answer asks of this computer again and again (a settings file, whether it has a
#   GPU, which connections there are) is asked once for that answer. The catalog's page asks each of
#   its 115 cards the same things.
# Used by: harness.ui.entries_routes (the catalog), plan_runs, agents_routes, agents_page and server (the pages whose
#   answers ask much), harness.entries.support, packs, sizes, stars, install, accounts, services,
#   harness.providers.accounts (the connections), harness.runtime.request_limit, harness.runtime.toolchains; ``ever`` by
#   harness.runtime.memory_limit and container.
#
# But for ``ever``, only inside ``answer()``, on the thread that is in it, and only for what is read there: the next
# answer asks again, so nothing here is ever older than the answer it is in. Outside it, ``of`` is
# the call itself.

from __future__ import annotations

import contextlib
import functools
import threading
from collections.abc import Callable

_HERE = threading.local()


# Within the block, on this thread, what ``of`` asks is asked once. Blocks nest: the outermost one's
# answers are used until it ends.
@contextlib.contextmanager
def answer():
    if getattr(_HERE, "kept", None) is not None:
        yield
        return
    _HERE.kept = {}
    try:
        yield
    finally:
        _HERE.kept = None


# Returns: ``ask``, a question to this computer whose answer stays what it is, so that it is asked once for this process,
#   also when it is asked again while it is being answered.
def ever(ask: Callable[[], str]):
    lock, kept = threading.Lock(), functools.cache(ask)

    @functools.wraps(ask)
    def asked() -> str:
        with lock:
            return kept()

    asked.cache_clear = kept.cache_clear
    return asked


# Returns: ``read(*args)``, inside an answer() as it was first read there. ``args`` can be hashed,
#   and what is returned is not changed by who is given it. Errors: read's own, asked again next time.
def of(read, *args):
    kept = getattr(_HERE, "kept", None)
    if kept is None:
        return read(*args)
    key = (read, *args)
    if key not in kept:
        kept[key] = read(*args)
    return kept[key]


# Returns: ``read(thing, *args)`` as ``of`` does, for a ``thing`` that is known by being the same one (a
#   manifest).
def about(read, thing, *args):
    kept = getattr(_HERE, "kept", None)
    if kept is None:
        return read(thing, *args)
    # (Kept with what is read of it, so that no other thing is taken for it.)
    key = (read, id(thing), *args)
    if key not in kept:
        kept[key] = (thing, read(thing, *args))
    return kept[key][1]
