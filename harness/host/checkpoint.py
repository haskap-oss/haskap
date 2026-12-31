# harness/host/checkpoint.py
# Purpose: LangGraph's checkpointer for a host run, kept as one JSON file in the run folder
#   (host/checkpoint.json): LangGraph's in-memory saver, its newest checkpoint written out
#   after every checkpoint and every node's writes (temporary file, fsync, rename, so a crash
#   leaves the last complete file), and read back when the run is resumed in another process.
# Used by: harness.host.graph, tests/host.
#
# Values are serialized by LangGraph's JsonPlusSerializer in its strict mode: no pickle,
# and only LangGraph's own safe types are rebuilt from the file, so a changed file cannot
# make the host construct arbitrary objects. The host's state holds JSON data only.
#
# The file holds the newest checkpoint of each thread, which is all a run goes on from: with every
# earlier one in it, it grew by the whole state at each step and was written again each time. (What a
# person goes back to is kept beside it: harness.host.step_starts.)
#
# The file is written in the run's disk line, after the records written before it. A run waits for that
# line before a step does anything (harness.host.graph), so LangGraph itself does not.

from __future__ import annotations

import base64
import json
import threading
from collections import defaultdict
from pathlib import Path
from typing import Any

import harness.runtime.late_parts  # noqa: F401 - before LangGraph, which then loads less

# isort: split
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

from harness.platform import native

FILE_FORMAT = "haskap-host-checkpoint/1"


# Returns: LangGraph's serializer with pickle and unlisted types refused.
def strict_serde() -> JsonPlusSerializer:
    return JsonPlusSerializer(pickle_fallback=False, allowed_json_modules=None,
                              allowed_msgpack_modules=None)


def _typed(v: tuple[str, bytes]) -> list:
    return [v[0], base64.b64encode(v[1]).decode("ascii")]


def _untyped(v: list) -> tuple[str, bytes]:
    return (str(v[0]), base64.b64decode(v[1]))


# A checkpointer whose every change is asked to be written to ``path``.
class FileSaver(InMemorySaver):

    # Reads ``path`` when it exists. ``disk`` is the disk line of its run (harness.record.audit.AuditLog.disk);
    #   without one, each change is safe in the file before LangGraph goes on.
    # Errors: ValueError when the file exists but is not a host checkpoint file.
    def __init__(self, path: Path, disk=None) -> None:
        super().__init__(serde=strict_serde())
        self.path = Path(path)
        self._own = disk is None
        self._disk = native.part("disk_line").DiskLine() if disk is None else disk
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
    # resume after a crash in the same step. (LangGraph's next checkpoint comes right after it, and
    # holds them: the file is written once for both, or with what the run waits for before that.)
    def put_writes(self, config, writes, task_id, task_path=""):
        with self._io:
            super().put_writes(config, writes, task_id, task_path)
            self._save(soon=False)

    # Deletes a thread, then the file.
    def delete_thread(self, thread_id: str) -> None:
        with self._io:
            super().delete_thread(thread_id)
            self._save()

    # Returns: The newest checkpoint of each thread (and namespace) as storage has them, and the keys of
    #   the values it stands on.
    def _newest(self) -> tuple[list, set]:
        rows, values = [], set()
        for t, by_ns in self.storage.items():
            for ns, by_id in by_ns.items():
                if by_id:
                    cid = max(by_id)
                    c, m, parent = by_id[cid]
                    rows.append((t, ns, cid, c, m, parent))
                    versions = self.serde.loads_typed(c)["channel_versions"]
                    values.update((t, ns, k, v) for k, v in versions.items())
        return rows, values

    # Has the newest checkpoints, their writes and values written to the file: at once, or where ``soon`` is
    #   false with what comes next.
    def _save(self, *, soon: bool = True) -> None:
        rows, values = self._newest()
        now = {r[:3] for r in rows}
        doc = {
            "format": FILE_FORMAT,
            "storage": [[t, ns, cid, _typed(c), _typed(m), parent]
                        for t, ns, cid, c, m, parent in rows],
            "writes": [[list(outer), list(inner), [w[0], w[1], _typed(w[2]), w[3]]]
                       for outer, by_inner in self.writes.items() if outer in now
                       for inner, w in by_inner.items()],
            "blobs": [[list(k), _typed(v)] for k, v in self.blobs.items() if k in values],
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._disk.replace(self.path, json.dumps(doc).encode(), folder=True, soon=soon)
        if self._own:
            self._disk.wait()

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
