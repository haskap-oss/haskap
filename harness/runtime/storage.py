# harness/runtime/storage.py
# Purpose: Maps a path named in a run's records to where it is now, after Haskap's folder moved.
# Used by: harness.cli, harness.paths, harness.runtime.own_data, harness.runtime.root_move.
# Records are evidence and are never rewritten: a run, its archive and its sessions name
# places by the absolute path they had when the record was written. When Haskap's folder
# was moved since (the checkout moved, harness.runtime.root_move.relocation_pairs pairs each
# earlier path of the folder with the current one), current_path maps a recorded path to
# the current place when that exists, else returns the path as recorded. Nothing is moved
# here. A sandboxed command cannot read the folder's root marker; its supervisor passes the
# pairs in the environment (moves_env, HASKAP_STORAGE_MOVES).

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from pathlib import Path

# Set by the supervisor of a sandboxed command, which can read the root marker:
# the folder's relocation pairs, for the command inside, which cannot.
MOVES_ENV = "HASKAP_STORAGE_MOVES"


# Returns value with the old prefix of the first matching pair replaced by its new one, or
# value unchanged. A pair matches value itself or a path under it ("/"-separated, or on
# Windows also by its own, a backslash, as the paths recorded there are written).
def map_path(value: str, pairs) -> str:
    for old, new in pairs:
        if value == old or value.startswith((old + "/", old + os.sep)):
            return new + value[len(old):]
    return value


# Returns the environment entry that hands the folder's relocation pairs to a sandboxed
# command: {HASKAP_STORAGE_MOVES: JSON with "relocated"}.
# Returns: {} when there are no pairs. The value holds paths only, no secret.
# harness.cli adds it to a sandboxed command's environment.
def moves_env() -> dict[str, str]:
    from harness.runtime import root_move

    relocated = root_move.relocation_pairs()
    if not relocated:
        return {}
    return {MOVES_ENV: json.dumps({"relocated": relocated})}


# Returns the pairs stored under the key which in HASKAP_STORAGE_MOVES, or None when the
# variable is unset or empty, is not JSON, lacks that key, or holds a malformed pair.
def _handed(which: str) -> list[tuple[str, str]] | None:
    raw = os.environ.get(MOVES_ENV)
    if not raw:
        return None
    try:
        return [(str(a), str(b)) for a, b in json.loads(raw)[which]]
    except (ValueError, KeyError, TypeError):
        return None


# Returns where a recorded path is now.
# Returns: The path mapped through the folder's relocation pairs when that place exists
#   (checked with lexists); else the path as recorded. An empty value is returned as
#   Path(recorded).
def current_path(recorded: str | Path) -> Path:
    return current_paths([recorded])[0]


# current_path for each of recorded: where Haskap's folder was moved, all are looked at together.
def current_paths(recorded: Iterable[str | Path]) -> list[Path]:
    from harness.runtime import root_move

    given = list(recorded)
    texts = [str(path) for path in given]
    pairs = root_move.relocation_pairs() if any(texts) else []
    mapped = [map_path(text, pairs) if text else text for text in texts]
    moved = [(i, now) for i, now in enumerate(mapped) if now != texts[i]]
    out = [Path(path) for path in given]
    if moved:
        from harness.platform import native

        there = native.part("own_data").there([now for _, now in moved], False)
        for (i, now), is_there in zip(moved, there, strict=True):
            if is_there:
                out[i] = Path(now)
    return out
