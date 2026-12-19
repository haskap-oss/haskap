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
# size; the one being installed counts the bytes of the folders it has made in the install
# root since it started (its own staging and install folders, so other programs' disk writes
# never count), or, when it has made none there yet, how much free disk space it has taken.
# Either way never more than 95% of its size until it finishes; a part whose last item is at
# that ceiling and still writing is marked "finishing", so the app says so instead of showing
# a still number.
# Nothing advances on a timer of its own.

from __future__ import annotations

import json
import os
import stat
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from harness.runtime import file_lock

PROGRESS = "setup-progress.json"
# How often the free space is read while something installs.
SAMPLE_SECONDS = 2.0
# The share of an item's size its partial progress may reach before it finishes; an item that
# writes more than that (more than estimated) stretches: its size, and its part's, grow with what
# it writes, so the bar keeps moving rather than stopping there.
CEILING = 0.95
# How long a text note may stay the same while an install still runs before a "still working"
# note says so (and every this often after).
QUIET_SECONDS = 30.0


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
# Returns: The install root whose new folders an item's progress counts
#   (harness.runtime.toolchains.install_root()), or None when it cannot be named.
def _root() -> Path | None:
    try:
        from harness.runtime import toolchains

        return Path(toolchains.install_root())
    except Exception:  # noqa: BLE001 - progress never stops setup
        return None


# Returns: The folders an item may make in ``root``: its top folders and those under entries/
#   (an entry's own folder), as a set of paths; empty when it cannot be read.
def _tops(root: Path | None) -> set[Path]:
    out: set[Path] = set()
    if root is None:
        return out
    try:
        for top in os.scandir(root):
            out.add(Path(top.path))
            if top.name == "entries" and top.is_dir(follow_symlinks=False):
                out.update(Path(e.path) for e in os.scandir(top.path))
    except OSError:
        pass
    return out


# Returns: The bytes of the regular files under ``where`` (links never followed, a file
#   counted once however many names it has).
def _tree_bytes(where: Path) -> int:
    total, seen = 0, set()
    for base, dirs, files in os.walk(where, followlinks=False):
        for name in files:
            try:
                st = os.lstat(os.path.join(base, name))
            except OSError:
                continue
            if (st.st_ino, st.st_dev) in seen or not stat.S_ISREG(st.st_mode):
                continue
            seen.add((st.st_ino, st.st_dev))
            total += st.st_size
    return total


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
                 free=_free, sample: float = SAMPLE_SECONDS, root=_root):
        self.where = Path(where or path())
        self.root = root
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
            file_lock.mkdir_private(self.where.parent, parents=True, exist_ok=True)
            tmp = self.where.with_name(f".{self.where.name}.{os.getpid()}")
            tmp.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
            file_lock.replace(tmp, self.where)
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
            here = self.root() if callable(self.root) else self.root
            self._item = {"part": pid, "bytes": max(size, 0), "base": p["done_bytes"],
                          "free0": self.free(), "root": here, "before": _tops(here),
                          "last": None}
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
            p.pop("finishing", None)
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
            p.pop("finishing", None)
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
        if item is None:
            return
        made = _tops(item.get("root")) - item.get("before", set())
        taken = sum(_tree_bytes(d) for d in made) if made else None
        # (Only what it wrote in its own folders stretches it: free space moves with every
        # program's writes.)
        own = taken is not None
        if taken is None:
            now = self.free() if item["free0"] is not None else None
            if now is None:
                return
            taken = max(0, item["free0"] - now)
        with self._lock:
            if self._item is not item:
                return
            p = self._part(item["part"])
            cap = int(item["bytes"] * CEILING)
            if own and taken > cap and item["bytes"] > 0:
                # (More than estimated: the item, and its part, stretch to what it writes.)
                grown = int(taken / CEILING) + 1 - item["bytes"]
                item["bytes"] += grown
                p["bytes"] += grown
                cap = int(item["bytes"] * CEILING)
            # At the ceiling and still writing: finishing, not stuck; only for the part's last
            # item (a catalog entry with others still to come keeps the part's bytes moving).
            last = item["base"] + item["bytes"] >= p["bytes"] * CEILING
            p["finishing"] = (last and taken >= cap and item["last"] is not None
                              and taken != item["last"])
            item["last"] = taken
            p["done_bytes"] = item["base"] + min(taken, cap)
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


# Returns: The next one-line progress note for an entry installing into ``here`` (named
#   ``name``, expected ``total`` bytes, 0 when not known), measured as the bytes that have
#   landed in the install root since ``before`` (its folders then) — so pip's and npm's own
#   downloads, which this process cannot count, show as the files they leave. ``phase``: a
#   callable giving the phase word the installation reports, or None. ``shown`` remembers what
#   was last said, so the same note is not repeated; a note is given every 5% of a known size,
#   or every 25 MB when the size is not known, and whenever the phase word changes. None when
#   there is nothing new to say.
def _progress_line(name: str, here: Path | None, before: set[Path], total: int,
                   phase, shown: dict) -> str | None:
    from harness.entries import sizes

    made = _tops(here) - before
    # entries/ and entries/<id>/ can both be new (the first entry makes entries/ itself); keep
    # only the top-most so _tree_bytes, which recurses, counts each file once.
    made = {p for p in made if not any(q in p.parents for q in made)}
    taken = sum(_tree_bytes(d) for d in made) if made else 0
    if taken <= 0:
        return None
    word = ""
    if phase is not None:
        try:
            word = phase() or ""
        except Exception:  # noqa: BLE001 - progress is shown, never needed
            word = ""
    now = time.monotonic()
    shown.setdefault("start", now)
    if total > 0:
        # (More than estimated: the size it says grows with what it writes.)
        total = shown["total"] = max(total, shown.get("total", 0), int(taken / CEILING) + 1)
        key = (min(taken * 20 // total, 19), word)      # every 5% of the expected size
        label = f"{sizes.amount(taken)} of {sizes.amount(total)} ({min(int(taken * 100 / total), 99)}%)"
    else:
        key = (taken // 25_000_000, word)               # every 25 MB when the size is unknown
        label = f"{sizes.amount(taken)} so far"
    lead = f"    {name}:" + (f" {word} —" if word else "")
    if key == shown.get("key"):
        # (Nothing new for a while, but still running: said, so it never looks stuck.)
        if now - shown.get("said", now) < QUIET_SECONDS:
            return None
        shown["said"] = now
        minutes, seconds = divmod(int(now - shown["start"]), 60)
        took = f"{minutes} min {seconds:02d} s" if minutes else f"{seconds} s"
        return f"{lead} still working, {sizes.amount(taken)} written ({took} so far)"
    shown["key"], shown["said"] = key, now
    return f"{lead} {label}"


# A context manager that, while a catalog entry installs, calls ``say`` with a throttled
# progress note (``_progress_line``) every ``sample`` seconds: how many bytes the entry has
# written so far and, when known, its share of the entry's expected size. It samples disk, so
# every install method is covered — pip-venv and npm-ci included, whose own downloads run in a
# subprocess this process cannot meter. It never raises and says nothing it cannot measure; the
# caller still prints the entry's start line and its "completed"/failure line. ``phase``: a
# callable giving the phase word the installation reports (harness.entries.install.reporting), or
# None. With ``sample`` <= 0 nothing is sampled (tests, or when progress is off).
@contextmanager
def text_meter(say, name: str, total: int = 0, *, phase=None, sample: float = SAMPLE_SECONDS,
               root=_root):
    here = root() if callable(root) else root
    before = _tops(here)
    shown: dict = {}
    stop = threading.Event()

    def meter() -> None:
        while not stop.wait(sample):
            try:
                text = _progress_line(name, here, before, int(total or 0), phase, shown)
            except Exception:  # noqa: BLE001 - progress never stops an install
                text = None
            if text:
                try:
                    say(text)
                except Exception:  # noqa: BLE001, S110 - progress is shown, never needed
                    pass

    thread = threading.Thread(target=meter, name="setup-text-progress", daemon=True)
    if sample > 0:
        thread.start()
    try:
        yield
    finally:
        stop.set()
        if sample > 0:
            thread.join(timeout=sample + 1)

