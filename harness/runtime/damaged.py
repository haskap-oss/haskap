# harness/runtime/damaged.py
# Purpose: A damaged file of a run (an agent wrote over it, a disk failed) takes only its own part from what is shown of
#   the run, and what is shown says so: whoever shows a run counts here what was left out of it.
# Used by: harness.ui.host_runs (a run's page, its graph and its row in the list), what reads a run's files
#   (harness.host.run_files and live_driving, harness.entries.ask_person, browser_approval and steering), the native
#   library (src/ui/run_graph.rs, run_lists.rs), tests/ui/test_run_damaged.py.

from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import os
import stat
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

_log = logging.getLogger(__name__)
# What was left out since counting() began here, None while nobody counts.
_LEFT: contextvars.ContextVar[list[str] | None] = contextvars.ContextVar("damaged", default=None)


# Notes that a part of a run is left out, for ``why``: a file of the run that is damaged.
def left_out(why: BaseException) -> None:
    _log.debug("a part of a run is left out: a file of the run cannot be used", exc_info=why)
    left = _LEFT.get()
    if left is not None:
        left.append(type(why).__name__)


# Returns: Whether what is left out is counted now.
def is_counted() -> bool:
    return _LEFT.get() is not None


# Returns: The bytes of file ``path`` of a run; None when there is none, or when it cannot be read, which is counted: it is not
#   to be opened, or a named pipe or a device is in its place (never waited for).
def read_file(path: Path) -> bytes | None:
    how = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0)
    try:
        try:
            fd = os.open(path, how)
        except PermissionError:
            if sys.platform != "win32":
                raise
            # (Windows lets nobody open a file that is just being replaced.)
            time.sleep(0.05)
            fd = os.open(path, how)
    except FileNotFoundError:
        return None
    except OSError as why:
        left_out(why)
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("no regular file")
        with open(fd, "rb", closefd=False) as file:
            return file.read()
    except OSError as why:
        left_out(why)
        return None
    finally:
        os.close(fd)


# Returns: The JSON files in folder ``folder`` of a run, by name; none when there is no such folder, or when it may not be looked
#   into, which is counted.
def files_in(folder: Path) -> list[Path]:
    try:
        return sorted(p for p in Path(folder).iterdir() if p.suffix == ".json")
    except FileNotFoundError:
        return []
    except OSError as why:
        left_out(why)
        return []


# Returns: The JSON object that file ``path`` of a run holds; None when there is none (read_file), or when it holds
#   something else, which is counted. ``own``: a link in its place, which something else made, is counted so and not followed.
def read_object(path: Path, *, own: bool = False) -> dict | None:
    if own and Path(path).is_symlink():
        left_out(ValueError("a link"))
        return None
    data = read_file(path)
    if data is None:
        return None
    try:
        doc = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError) as why:
        left_out(why)
        return None
    if isinstance(doc, dict):
        return doc
    left_out(ValueError("no object"))
    return None


# Yields: A list that has something in it once a part of a run was left out in here.
@contextlib.contextmanager
def counting() -> Iterator[list[str]]:
    left: list[str] = []
    token = _LEFT.set(left)
    try:
        yield left
    finally:
        _LEFT.reset(token)


# Returns: What ``read`` gives; ``other`` where a damaged file of the run stops it.
def part(read: Callable, other):
    try:
        return read()
    except Exception as why:  # noqa: BLE001 - one damaged file never takes the whole of a run
        left_out(why)
        return other


__all__ = ("counting", "files_in", "is_counted", "left_out", "part", "read_file", "read_object")
