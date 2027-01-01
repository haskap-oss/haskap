# adapters/_shared/run_events.py
# Purpose: What an agent wrote of its run, one JSON document a line, read once and a line at a time when the run is over:
#   a long run's is hundreds of MB, and its adapter needs the last of a few events and how many there were of others.
#   Lines without the kinds asked for are not even parsed. The run could write the file: no link is followed, and a line
#   that is more than Haskap reads of one document (own_sessions.readable) is passed over.
# Used by: the runners of the host agents (claude_code, copilot_cli, gemini_cli, hermes_agent, jcode, kimi_cli, opencode,
#   pi, qwen_code, roo_cli); tests/entries/test_run_events.py.

from __future__ import annotations

import errno
import json
import os
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path

from adapters._shared import own_sessions
from harness.runtime import anchored

# How much is read at once.
PIECE = 1 << 16


# Yields: The lines of ``f``, which nothing was read of yet, each without what ends it; not one that is more than is read
#   of one document, and none with a hole in it (a run can make a file of any size of those; no document has one).
def _lines(f) -> Iterator[bytes]:
    f, at, kept, size, whole = f.raw, 0, [], 0, True
    while True:
        if hasattr(os, "SEEK_DATA"):
            try:
                if (data := os.lseek(f.fileno(), at, os.SEEK_DATA)) != at:
                    at, kept, whole = data, [], False
            except OSError as e:
                # (No data from here on: nothing at all, or a hole.)
                if e.errno == errno.ENXIO and f.read(1):
                    return
        piece = f.read(PIECE)
        if not piece:
            break
        at += len(piece)
        for n, part in enumerate(piece.split(b"\n")):
            if n:
                if whole:
                    yield b"".join(kept).rstrip()
                kept, size, whole = [], 0, True
            size += len(part)
            whole = whole and size <= own_sessions.REMEMBERED
            if whole:
                kept.append(part)
            else:
                kept = []
    if whole and size:
        yield b"".join(kept).rstrip()


# Yields: The JSON objects in the file ``path``, in order; of ``kinds`` only, where some are given: those with one of them
#   somewhere as a word of its own. None for a file that is not there. ``broken`` is called with each line that is no JSON
#   (each line is parsed then).
def each(path: Path, *kinds: str, broken: Callable[[str], object] | None = None) -> Iterator[dict]:
    words = [json.dumps(k).encode() for k in kinds] if broken is None else []
    try:
        with anchored.opened(Path(path).parent, Path(path).name) as f:
            for line in _lines(f):
                if not line or words and not any(w in line for w in words) or not own_sessions.readable(line):
                    continue
                try:
                    e = json.loads(line.decode("utf-8", "replace"))
                except (ValueError, RecursionError):
                    if broken is not None:
                        broken(line.decode("utf-8", "replace").strip())
                    continue
                if isinstance(e, dict):
                    yield e
    except OSError:
        return


# The events of ``kinds`` in the file ``path``, by kind: what each is by ``kind`` (its "type" when not given; none of them
# when that gives another).
class Tally:

    # ``piece``: what an event says of the agent's closing words, those after the last event of the kind ``breaks``.
    def __init__(self, path: Path, *kinds: str, kind: Callable[[dict], object] = lambda e: e.get("type"),
                 breaks: str = "", piece: Callable[[dict], object] | None = None,
                 broken: Callable[[str], object] | None = None) -> None:
        self.count: Counter[str] = Counter()
        self._first: dict[str, dict] = {}
        self._last: dict[str, dict] = {}
        said, room = [], own_sessions.REMEMBERED
        for e in each(path, *kinds, broken=broken):
            k = kind(e)
            if not isinstance(k, str) or k not in kinds:
                continue
            self.count[k] += 1
            self._first.setdefault(k, e)
            self._last[k] = e
            if k == breaks:
                said, room = [], own_sessions.REMEMBERED
            elif piece is not None and room > 0 and (got := piece(e)):
                said.append(str(got)[:room])
                room -= len(said[-1])
        # What the agent said after the last of ``breaks``.
        self.said = "".join(said).strip()

    # Returns: The first or the last event of ``kind``, {} for none.
    def first(self, kind: str) -> dict:
        return self._first.get(kind, {})

    def last(self, kind: str) -> dict:
        return self._last.get(kind, {})
