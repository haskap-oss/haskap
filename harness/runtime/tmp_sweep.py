# harness/runtime/tmp_sweep.py
# Purpose: Removes temporary trees left behind by a killed sandbox or browser session.
# Used by: harness.runtime.sandbox, harness.specialists.browser, harness.specialists.cad_viewer.
# Removes temporary trees a killed process left behind: a sandboxed run's private /tmp
# (haskap-sandbox-*), a browser session's work directory (haskap-app-*) and a model review's
# (haskap-cad-review-*). The process that
# makes one removes it when it ends normally, on an exception or on SIGTERM; SIGKILL, an OOM
# kill or a power cut skips that, and sweep removes what is left when the next sandbox or
# browser session starts.
# Each directory has an owner file beside it (<dir>.owner: the pid and kernel start time of
# its creator), outside the directory so nothing running inside can rewrite it. sweep removes
# a directory only when its owner file belongs to this user, its target (when present) belongs
# to this user, and the recorded pid is not running with the recorded start time (so a reused
# pid does not keep it). A directory without an owner file, or with an unreadable owner file,
# is never touched. Protection mounts inside a dead sandbox died with its mount namespace, so
# nothing there is still mounted.

from __future__ import annotations

import contextlib
import json
import os
import shutil
import tempfile
from pathlib import Path

SUFFIX = ".owner"
PREFIXES = ("haskap-sandbox-", "haskap-app-", "haskap-cad-review-")
SIDE_FILES = (".empty", ".passwd", ".group")


# Returns the kernel start time of pid (field 22 of /proc/<pid>/stat) as text, or ""
# when the process does not exist or the file cannot be read or parsed.
def _start_time(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(") ", 1)[1].split()[19]
    except (OSError, IndexError):
        return ""


# Records this process (pid and start time) as the owner of path in <path>.owner.
# Side effects: Creates or truncates the owner file with mode 0600 (not following a symbolic
# link at the final component). Best effort: an OSError is ignored and no file is written.
def claim(path: Path | str) -> None:
    marker = Path(str(path) + SUFFIX)
    with contextlib.suppress(OSError):
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"pid": os.getpid(), "start": _start_time(os.getpid())}, f)


# Removes path's owner file; an OSError (including a missing file) is ignored.
def release(path: Path | str) -> None:
    with contextlib.suppress(OSError):
        Path(str(path) + SUFFIX).unlink()


# Returns whether the owner recorded in marker still runs (same pid and same start time).
# An unreadable or malformed owner file returns True, so the directory is kept. A recorded
# empty start time never matches, so that owner counts as gone.
def _owner_alive(marker: Path) -> bool:
    try:
        owner = json.loads(marker.read_text())
        pid, start = int(owner["pid"]), str(owner.get("start") or "")
    except (OSError, ValueError, KeyError, TypeError):
        return True          # unreadable: not known to be abandoned
    return bool(_start_time(pid)) and _start_time(pid) == start


# Removes abandoned directories (and symbolic links) under root whose owner is gone.
# Inputs: root defaults to the system temporary directory; only owner files whose names
# start with one of prefixes are considered.
# Returns: The target paths whose owner file was removed: those removed now, and those that
# were already missing. An unreadable root returns [].
# Side effects: For each candidate owned by this user with a dead owner: unlinks a symbolic
# link target, or tries harness.record.reclaim.restore_tree (errors ignored) and then removes
# the directory tree (errors ignored). When the target is then gone, also removes its
# SIDE_FILES owned by this user and the owner file. A target that is still present (a
# regular file, or a tree that could not be fully removed) keeps its owner file and is
# retried on the next sweep.
def sweep(root: Path | str | None = None, prefixes: tuple[str, ...] = PREFIXES) -> list[str]:
    base = Path(root or tempfile.gettempdir())
    gone: list[str] = []
    try:
        markers = [p for p in base.iterdir()
                   if p.name.endswith(SUFFIX) and p.name.startswith(prefixes)]
    except OSError:
        return gone
    for marker in markers:
        target = base / marker.name[: -len(SUFFIX)]
        # Ours only: a shared /tmp holds other users' files, and a marker
        # someone else planted names nothing this process may remove.
        try:
            if (marker.lstat().st_uid != os.getuid() or not marker.is_file()
                    or (os.path.lexists(target) and target.lstat().st_uid != os.getuid())):
                continue
        except OSError:
            continue
        if _owner_alive(marker):
            continue
        if target.is_symlink():
            with contextlib.suppress(OSError):
                target.unlink()
        elif target.is_dir():
            from harness.record.reclaim import restore_tree

            with contextlib.suppress(Exception):
                restore_tree(target, root=base)
            shutil.rmtree(target, ignore_errors=True)
        if not target.exists():
            # The files a sandbox made beside it (harness.runtime.sandbox:
            # its empty file, its passwd and group), ours alone.
            for side in SIDE_FILES:
                f = base / (target.name + side)
                with contextlib.suppress(OSError):
                    if f.lstat().st_uid == os.getuid():
                        f.unlink()
            with contextlib.suppress(OSError):
                marker.unlink()
            gone.append(str(target))
    return gone
