# harness/runtime/private_json.py
# Purpose: Writes Haskap's settings files privately (0600) and atomically, one writer at a time, and reads their values safely.
# Used by: harness.catalog.agent_trash, harness.catalog.custom, harness.context.project_knowledge,
#   harness.crews.chat, harness.crews.rules, harness.crews.runs and 42 other modules.
# Shared helpers for the settings files Haskap writes in its settings folder. The lock
# and the atomic write are separate: a caller that needs one writer at a time holds
# locked() around its read, change and write_json(). Nothing here reads a credential
# or chooses a model.

from __future__ import annotations

import contextlib
import json
import math
import os
import tempfile
from pathlib import Path

from harness import paths as _paths
from harness.runtime import file_lock


# Returns Haskap's settings folder (harness.paths.config_dir); does not create it.
def config_dir() -> Path:
    return _paths.config_dir()


# Returns: v as a float (a saved time stamp, a version), or 0.0 when v is missing, not a
#   number, or not finite. A settings file edited by hand cannot make a reader raise.
def number(v: object) -> float:
    # A JSON boolean is not a number (True would otherwise become 1.0).
    if isinstance(v, bool):
        return 0.0
    try:
        f = float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return f if math.isfinite(f) else 0.0


# Returns: v as an int when it is a JSON whole number (not a bool) from lo to hi; else None.
#   A float, a string, null, NaN, an infinity or a value out of range is None.
def whole(v: object, lo: int, hi: int) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else None


# Returns the line a settings page shows about saved values it could not use: "" when problems
#   is empty, else "Saved values in <name> could not be used: <problems joined>. Save the
#   setting again to replace it." Each problem names the field and the value used instead.
def problems_note(name: str, problems) -> str:
    if not problems:
        return ""
    return (f"Saved values in {name} could not be used: {'; '.join(problems)}. "
            "Save the setting again to replace it.")


# Returns the line a settings page shows when env is set in this process's environment: the
#   values it holds are in force instead of the saved ones, a save still writes the file, and
#   removing the variable puts the saved values back; "" when env is unset or empty.
def env_note(env: str) -> str:
    if not os.environ.get(env):
        return ""
    return (f"{env} is set in this process's environment: its values are in force instead of "
            "the saved ones. A save is written to the settings file and applies once the "
            "variable is removed.")


# Holds an exclusive flock on <config dir>/<name> for the duration of the with block.
# Inputs: name is the lock file's name inside the settings folder.
# Returns: A context manager that yields None.
# Errors: harness.paths.RealDataRefused under a test, before anything is made, for a lock
#   file outside the test's own root; OSError through mkdir, open, chmod or flock.
# Side effects: Creates the settings folder (default mode) and the lock file if missing,
#   sets the lock file to 0600, and blocks until the lock is free.
# The lock is advisory: it serialises writers across threads and processes that also
# take it (the page sends several requests at once, and two servers may share one
# configuration); it does not stop a writer that does not take it. The lock file is
# opened O_NOFOLLOW (as harness.access.files.locked opens its own): a link planted at
# its name is refused, never followed and chmodded onto its target.
@contextlib.contextmanager
def locked(name: str):
    lock = config_dir() / name
    _paths.guard_write(lock)
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT | file_lock.NOFOLLOW, 0o600)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        file_lock.flock(fd, file_lock.LOCK_EX)
        try:
            yield
        finally:
            file_lock.flock(fd, file_lock.LOCK_UN)
    finally:
        os.close(fd)


# Returns: json.dumps(doc, indent=1, sort_keys=True) as bytes, written in Rust (runtime/json_text.rs): Python writes
#   an indented text with Python code, which a long conversation saved at each step makes felt.
# Errors: json.dumps's own.
def text(doc) -> bytes:
    from harness.platform import native

    got = native.part("json_text").text(doc)
    return got if got is not None else json.dumps(doc, indent=1, sort_keys=True).encode("ascii")


# Writes doc (an object, or a list such as the composer's starred models) as sorted JSON
#   (indent 1, trailing newline) to path, atomically and 0600.
# Returns: Nothing.
# Errors: OSError through mkdir, mkstemp, fsync or os.replace; TypeError or ValueError
#   through json.dumps when doc is not serialisable. On any error (BaseException) the
#   temporary file is removed and the error re-raised; path is then unchanged.
# Side effects: Creates the parent directory (default mode) if missing; writes a
#   temporary ".tmp-*" file in the same directory, fsyncs it and renames it over path.
# A reader sees either the old file or the complete new one, never a partial one. The
# file content is fsynced but the directory is not, so the rename may not survive a
# crash. os.replace replaces a symlink at path; it does not write through it. Takes no
# lock: use locked() for that. Under a test, a path outside the test's own root is
# refused (harness.paths.RealDataRefused) before anything is written.
def write_json(path: Path, doc: dict | list) -> None:
    _paths.guard_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        file_lock.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(text(doc) + b"\n")
            fh.flush()
            os.fsync(fh.fileno())
        file_lock.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
