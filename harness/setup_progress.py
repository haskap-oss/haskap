# harness/setup_progress.py
# Purpose: The machine-readable progress of `./setup.sh --size` (harness setup run --size): a
#   JSON file in Haskap's state folder that the desktop app's startup window reads (through its
#   main process) to show one row per part and an overall bar.
# Used by: harness.setup_cli (`run --size`), ./setup.sh (which writes the first part, Haskap's
#   own Python environment, in the same format before Python exists),
#   tests/installation/test_setup_sizes.py.
#
# The file (PROGRESS in the state folder), replaced whole on each write (a rename, so a reader
# never sees half of it):
#   {"format": 1, "size": "medium", "state": "installing" | "done" | "stopped" | "failed",
#    "started": <epoch>, "updated": <epoch>,
#    "parts": [{"id", "name", "state": "waiting" | "active" | "done" | "failed", "bytes",
#               "done_bytes", "failed": <how many of its items did not install>}],
#    "done_bytes", "total_bytes", "percent"}
# Progress is what has actually happened: a part or catalog entry finished counts its whole
# size; the one being installed counts how much free disk space it has taken since it started
# (statvfs of the folder entries install into), never more than 95% of its size until it
# finishes. Nothing advances on a timer of its own.

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

PROGRESS = "setup-progress.json"
# How often the free space is read while something installs.
SAMPLE_SECONDS = 2.0
# The share of an item's size its partial progress may reach before it finishes.
CEILING = 0.95


# Returns: The progress file's path (harness.paths.state_dir()/PROGRESS).
def path() -> Path:
    from harness import paths

    return paths.state_dir() / PROGRESS


# Returns: The progress file as data, or None when it is missing or cannot be read.
def read(where: Path | None = None) -> dict | None:
    try:
        got = json.loads(Path(where or path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return got if isinstance(got, dict) else None


# Returns: The free disk space where catalog entries and tools are installed (the toolchains
#   root, or the nearest folder above it that exists), in bytes; None when it cannot be read.
def _free() -> int | None:
    from harness.entries import sizes

    try:
        return sizes.free_space()
    except OSError:
        return None


# The progress of one `run --size`, written to the file as it changes.
class Progress:
    # ``parts``: harness.setup_sizes.parts(size): [{"id", "name", "bytes"}] in install order.
    # ``free``: reads the free space (for tests); ``where``: the file (default path()).
    def __init__(self, size: str, parts: list[dict], *, where: Path | None = None,
                 free=_free, sample: float = SAMPLE_SECONDS):
        self.where = Path(where or path())
        self.size = size
        self.free = free
        self.sample = sample
        self.parts = [{"id": p["id"], "name": p["name"], "bytes": int(p.get("bytes") or 0),
                       "state": "waiting", "done_bytes": 0, "failed": 0} for p in parts]
        self.state = "installing"
        before = read(self.where) or {}
        self.started = before.get("started") if before.get("size") == size and isinstance(
            before.get("started"), (int, float)) else time.time()
        self._lock = threading.Lock()
        self._item: dict | None = None      # {"part", "bytes", "base", "free0"}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _part(self, pid: str) -> dict | None:
        return next((p for p in self.parts if p["id"] == pid), None)

    # Returns: The file's content now.
    def view(self) -> dict:
        total = sum(p["bytes"] for p in self.parts)
        done = sum(min(p["done_bytes"], p["bytes"]) for p in self.parts)
        percent = 100 if self.state == "done" else (int(done * 100 / total) if total else 0)
        return {"format": 1, "size": self.size, "state": self.state, "started": self.started,
                "updated": time.time(), "parts": [dict(p) for p in self.parts],
                "done_bytes": done, "total_bytes": total, "percent": min(percent, 100)}

    # Writes the file (a temporary file renamed over it). A state folder that cannot be written
    # never stops setup.
    def write(self) -> None:
        with self._lock:
            data = self.view()
        try:
            self.where.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            tmp = self.where.with_name(f".{self.where.name}.{os.getpid()}")
            tmp.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
            os.replace(tmp, self.where)
        except OSError:
            pass

    # Marks part ``pid`` installed (or found installed) with its whole size.
    def done(self, pid: str) -> None:
        with self._lock:
            p = self._part(pid)
            if p is not None:
                p.update(state="done", done_bytes=p["bytes"])
                if self._item and self._item["part"] == pid:
                    self._item = None
        self.write()

    # Counts ``nbytes`` of part ``pid`` as done (its items found installed already).
    def credit(self, pid: str, nbytes: int) -> None:
        with self._lock:
            p = self._part(pid)
            if p is None or nbytes <= 0:
                return
            p["done_bytes"] = min(p["bytes"], p["done_bytes"] + int(nbytes))
            if self._item and self._item["part"] == pid:
                self._item["base"] = p["done_bytes"]
        self.write()

    # Starts part ``pid``; its progress is then the free space taken since now.
    def begin(self, pid: str) -> None:
        self.begin_item(pid, None)

    # Starts an item of part ``pid`` (a catalog entry) of ``nbytes`` (None: the part's whole
    # size, for a part installed as one).
    def begin_item(self, pid: str, nbytes: int | None) -> None:
        with self._lock:
            p = self._part(pid)
            if p is None:
                return
            p["state"] = "active"
            size = p["bytes"] - p["done_bytes"] if nbytes is None else int(nbytes or 0)
            self._item = {"part": pid, "bytes": max(size, 0), "base": p["done_bytes"],
                          "free0": self.free()}
        self._start_meter()
        self.write()

    # Ends the item begun last in part ``pid``: installed (its whole size counts) or not.
    def end_item(self, pid: str, ok: bool) -> None:
        with self._lock:
            p, item = self._part(pid), self._item
            if p is None or item is None or item["part"] != pid:
                return
            p["done_bytes"] = item["base"] + (item["bytes"] if ok else 0)
            p["failed"] += 0 if ok else 1
            self._item = None
        self.write()

    # Ends part ``pid``: done (with how many of its items failed, when any), or failed when
    # nothing of it installed (``ok`` False).
    def finish(self, pid: str, ok: bool = True) -> None:
        with self._lock:
            p = self._part(pid)
            if p is None:
                return
            if ok:
                p.update(state="done", done_bytes=p["bytes"])
            else:
                p["state"] = "failed"
            if self._item and self._item["part"] == pid:
                self._item = None
        self.write()

    # Ends the whole run: "done", "stopped" (interrupted: the next run continues) or "failed".
    def close(self, state: str) -> None:
        self._stop.set()
        with self._lock:
            self.state = state
            self._item = None
            if state != "done":
                for p in self.parts:
                    if p["state"] == "active":
                        p["state"] = "waiting"
        self.write()

    # Reads the free space once: the item being installed counts what it has taken so far.
    def sample_once(self) -> None:
        with self._lock:
            item = self._item
            if item is None or item["free0"] is None:
                return
            now = self.free()
            if now is None:
                return
            p = self._part(item["part"])
            taken = max(0, item["free0"] - now)
            p["done_bytes"] = item["base"] + min(taken, int(item["bytes"] * CEILING))
        self.write()

    def _start_meter(self) -> None:
        if self._thread is not None or self.sample <= 0:
            return

        # Reads the free space every ``sample`` seconds until close().
        def meter():
            while not self._stop.wait(self.sample):
                self.sample_once()

        self._thread = threading.Thread(target=meter, name="setup-progress", daemon=True)
        self._thread.start()


# Returns: A Progress for ``size``'s parts, Haskap's own part (./setup.sh's, finished before
#   Python runs) marked done, written once.
def start(size: str, parts: list[dict], **kw) -> Progress:
    prog = Progress(size, parts, **kw)
    prog.done("haskap")
    return prog

