# harness/host/checkpoint.py
# Purpose: LangGraph's checkpointer for a host run, kept as one JSON file in the run folder
#   (host/checkpoint.json): LangGraph's in-memory saver, written out whole after every
#   checkpoint and every node's writes (temporary file, fsync, rename, so a crash leaves
#   the last complete file), and read back when the run is resumed in another process.
# Used by: harness.host.graph, tests/host.
#
# Values are serialized by LangGraph's JsonPlusSerializer in its strict mode: no pickle,
# and only LangGraph's own safe types are rebuilt from the file, so a changed file cannot
# make the host construct arbitrary objects. The host's state holds JSON data only.

from __future__ import annotations

import base64
import json
import os
import tempfile
import threading
from collections import defaultdict
from pathlib import Path
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

from harness.runtime import file_lock

FILE_FORMAT = "haskap-host-checkpoint/1"


# Returns: LangGraph's serializer with pickle and unlisted types refused.
def strict_serde() -> JsonPlusSerializer:
    return JsonPlusSerializer(pickle_fallback=False, allowed_json_modules=None,
                              allowed_msgpack_modules=None)


def _typed(v: tuple[str, bytes]) -> list:
    return [v[0], base64.b64encode(v[1]).decode("ascii")]


def _untyped(v: list) -> tuple[str, bytes]:
    return (str(v[0]), base64.b64decode(v[1]))


# A checkpointer whose every change is persisted to ``path`` before LangGraph goes on.
class FileSaver(InMemorySaver):

    # Reads ``path`` when it exists.
    # Errors: ValueError when the file exists but is not a host checkpoint file.
    def __init__(self, path: Path) -> None:
        super().__init__(serde=strict_serde())
        self.path = Path(path)
        self._io = threading.RLock()
        if self.path.exists():
            self._load()

    # Saves a checkpoint, then the file.
    def put(self, config, checkpoint, metadata, new_versions):
        with self._io:
            out = super().put(config, checkpoint, metadata, new_versions)
            self._save()
        return out

    # Saves a node's writes, then the file: a node that finished is not run again by a
    # resume after a crash in the same step.
    def put_writes(self, config, writes, task_id, task_path=""):
        with self._io:
            super().put_writes(config, writes, task_id, task_path)
            self._save()

    # Deletes a thread, then the file.
    def delete_thread(self, thread_id: str) -> None:
        with self._io:
            super().delete_thread(thread_id)
            self._save()

    # Writes every checkpoint, write and value to the file (temporary file, fsync, rename).
    def _save(self) -> None:
        doc = {
            "format": FILE_FORMAT,
            "storage": [[t, ns, cid, _typed(c), _typed(m), parent]
                        for t, by_ns in self.storage.items()
                        for ns, by_id in by_ns.items()
                        for cid, (c, m, parent) in by_id.items()],
            "writes": [[list(outer), list(inner), [w[0], w[1], _typed(w[2]), w[3]]]
                       for outer, by_inner in self.writes.items()
                       for inner, w in by_inner.items()],
            "blobs": [[list(k), _typed(v)] for k, v in self.blobs.items()],
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # A name mkstemp makes up and creates itself: a link planted at a guessed
        # temporary name is never written through onto its target.
        fd, tmp = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(doc, f)
                f.flush()
                os.fsync(f.fileno())
            file_lock.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        file_lock.fsync_dir(self.path.parent)

    # Reads the file into the saver's maps.
    def _load(self) -> None:
        try:
            doc: dict[str, Any] = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"{self.path} cannot be read: {exc}") from exc
        if not isinstance(doc, dict) or doc.get("format") != FILE_FORMAT:
            raise ValueError(f"{self.path} is not a host checkpoint file")
        self.storage = defaultdict(lambda: defaultdict(dict))
        for t, ns, cid, c, m, parent in doc.get("storage") or ():
            self.storage[t][ns][cid] = (_untyped(c), _untyped(m), parent)
        self.writes = defaultdict(dict)
        for outer, inner, w in doc.get("writes") or ():
            self.writes[tuple(outer)][(inner[0], int(inner[1]))] = (
                w[0], w[1], _untyped(w[2]), w[3])
        self.blobs = {}
        for k, v in doc.get("blobs") or ():
            self.blobs[tuple(k)] = _untyped(v)
