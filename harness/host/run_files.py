# harness/host/run_files.py
# Purpose: The files of a host run's folder: their names, and how they are read and written, without LangGraph, so
#   that looking at a run (its page, the run list) does not load it.
# Used by: harness.host.graph (which has these names too), the other modules of harness.host, harness.custom_entries,
#   harness.haskap_agents, harness.ui, tests/host/test_run_files.py.

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from harness.platform import native
from harness.runtime import damaged, file_lock

# (harness/platform/shared/native/src/host/runs.rs)
_native = native.part("runs")

# The host's folder in the run folder, and the files in it.
HOST_DIR = "host"
CHECKPOINT = "checkpoint.json"
STATUS = "status.json"
BASELINE = "baseline.json"
CHANGES = "changes.json"
WORKFLOW = "workflow.json"
# Written while a process drives the run ({"pid", "since"}), removed when it stops.
LIVE = "live.json"
# Where each person's step's approval-mode decision is kept (once per visit).
APPROVALS = "approvals"
# How the run was started: its model, allowance, goal, repository and settings.
RUN_FILE = "run.json"
# The branch an approved change was put on.
APPLIED = "applied.json"
# The most files a working copy's snapshot lists.
SNAPSHOT_FILES = 50000


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# Writes data as JSON at path: temporary file, fsync, rename. The temporary name is one
# mkstemp makes up and creates itself, so a link planted at a guessed name is never
# written through onto its target. With ``disk`` (a run's disk line: harness.record.audit.AuditLog.disk)
# it is written there, in its turn, once that line was waited for; one that is no ``must`` is then left out
# where it cannot be written. With ``flush`` false it is not flushed: for what a power cut makes worthless.
def write_json(path: Path, data: Any, *, disk=None, must: bool = True, flush: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if disk is not None:
        disk.replace(path, native.part("saved_json").text(data), must=must)
        return
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(native.part("saved_json").text(data))
            f.flush()
            if flush:
                os.fsync(f.fileno())
        file_lock.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# Takes the claim at path: creates it, empty, only if nothing is there (O_EXCL, never through
# a link), so that of every process asking, exactly one gets it.
# Returns: True for the one that made it, False when it was already there.
def claim(path: Path) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | file_lock.NOFOLLOW, 0o600))
    except FileExistsError:
        return False
    return True


# Removes the file at path (a link is removed itself, never its target); a missing file is not
#   an error.
# Used by: harness.ui.run_finish (a scheduled round taken or left), so the UI writes nothing itself.
# Errors: OSError other than a missing file (for example when path is a folder).
def discard(path: Path) -> None:
    Path(path).unlink(missing_ok=True)


# Copies folder src to dest (which must not exist yet); a link inside is left out, never
#   followed.
# Used by: harness.ui.run_finish (a round started again on a run's documents).
# Errors: OSError when src cannot be read or dest written.
def copy_folder(src: Path, dest: Path) -> None:
    from harness.runtime.plain_copy import copy_plain

    copy_plain(src, dest)


# Returns: The JSON at path, or None when it is missing or unreadable (which is said where that is counted:
#   harness.runtime.damaged).
def read_json(path: Path) -> Any:
    got = _native.read_json(path)
    if got is None and damaged.is_counted() and Path(path).exists():
        # (Read again: it may have been written since. And a file may hold null.)
        got = _native.read_json(path)
        held = damaged.read_file(path) if got is None else None
        if held is not None:
            try:
                return json.loads(held.decode("utf-8"))
            except (ValueError, RecursionError) as why:
                damaged.left_out(why)
    return got


# Returns: The time now, as the run's records write it (ISO 8601 with its zone).
def _now() -> str:
    from datetime import datetime

    return datetime.now().astimezone().isoformat(timespec="seconds")


# Returns: path relative to the run folder (as the run's records name places).
def _rel(path: Path, run_dir: Path) -> str:
    try:
        return Path(path).resolve().relative_to(Path(run_dir).resolve()).as_posix()
    except ValueError:
        return str(path)


# Returns: The file at a record's run-relative path, or None when it leads out of the run
#   folder.
def _inside(run_dir: Path, rel: str) -> Path | None:
    root = Path(run_dir).resolve()
    p = (root / rel).resolve()
    return p if root in p.parents else None


# Returns: Every file under root (not following links, leaving out .git) by its relative
#   path: its sha256, or "link:<target>" for a symbolic link ("special" for what is no file,
#   "unreadable" for one that cannot be read), at most SNAPSHOT_FILES of them.
def snapshot(root: Path) -> dict[str, str]:
    return native.part("kept_copies").snapshot(Path(root), SNAPSHOT_FILES)


# Returns: What tells the files under root as they are now from themselves changed (as snapshot sees them). Of a folder
#   gone over before in this program only the files written since are read, by their size and times.
def mark(root: Path) -> str:
    return native.part("kept_copies").mark(Path(root), SNAPSHOT_FILES)
