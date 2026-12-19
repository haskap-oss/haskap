# harness/access/files.py
# Purpose: Paths and private (0600) file writes for the sign-in settings, credentials, owner, sessions and device certificates.
# Used by: harness.access.config, harness.access.device_certs, harness.access.mailer,
#   harness.access.owner, harness.access.sessions, harness.access.setup, harness.install.
#
# The files live in Haskap's settings folder beside the GitHub token
# (harness.paths.config_dir(); <checkout>/haskap-data/config by default), which
# harness.runtime.sandbox hides from every agent, so no run, tool or model can
# read the owner record, a session hash or the mail password.
#
# Every write is atomic (a temporary file renamed over the old one), mode 0600,
# in a 0700 directory. The UI server and the `harness access` commands are
# separate processes that change the same files, so a read-edit-write holds
# the cross-process lock locked() takes.

from __future__ import annotations

import contextlib
import json
import math
import os
import tempfile
from collections.abc import Iterator
from pathlib import Path

from harness.paths import guard_write, token_path
from harness.runtime import file_lock

# How far ahead of the clock a stored time may be and still count (a clock set back a little).
CLOCK_SLACK = 600


# Returns: v as a float when it is a finite JSON number (not a bool) above 0 and at most
#   now + ahead + CLOCK_SLACK; else None. A damaged time in a sign-in record (a string, null,
#   NaN, an infinity, a value far in the future) so never keeps that record valid.
def stamp(v: object, now: float, ahead: float = 0.0) -> float | None:
    if isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v) \
            and 0 < v <= now + ahead + CLOCK_SLACK:
        return float(v)
    return None


# Returns: Haskap's settings folder (the GitHub token's parent directory).
def config_dir() -> Path:
    return token_path().parent


# Creates path's parent directory if needed and sets it to 0700.
def _private_dir(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)


# Writes data to path atomically: a 0600 temporary file in the same 0700
# directory, fsynced, then renamed over path.
# Errors: harness.paths.RealDataRefused under a test, before anything is
#   written, for a path outside the test's own root (guard_write); re-raises any
#   failure (OSError) after removing the temporary file.
def write_bytes(path: Path, data: bytes) -> None:
    guard_write(path)
    _private_dir(path)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        file_lock.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        file_lock.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# Writes data as indented, key-sorted JSON through write_bytes().
def write_json(path: Path, data: dict) -> None:
    write_bytes(path, json.dumps(data, indent=1, sort_keys=True).encode())


# Writes text (UTF-8) through write_bytes().
def write_text(path: Path, text: str) -> None:
    write_bytes(path, text.encode())


# Returns: The file's JSON object, or {} when it is missing, unreadable, not
#   JSON or not an object.
def read_json(path: Path) -> dict:
    try:
        data = json.loads(file_lock.read_text(path, encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# Deletes path.
# Returns: True when it existed, False when it did not.
# Errors: harness.paths.RealDataRefused as write_bytes; other OSError
#   (permission) propagates.
def remove(path: Path) -> bool:
    guard_write(path)
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False


# Holds an exclusive flock on path's hidden sibling .<name>.lock (created 0600,
# opened with O_NOFOLLOW) for the duration of the with block, across processes.
# Side effects: Creates the lock file and makes the parent directory 0700.
# Errors: harness.paths.RealDataRefused as write_bytes.
@contextlib.contextmanager
def locked(path: Path) -> Iterator[None]:
    guard_write(path)
    _private_dir(path)
    lock = path.with_name(f".{path.name}.lock")
    fd = os.open(lock, os.O_RDWR | os.O_CREAT | file_lock.NOFOLLOW, 0o600)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX)
        yield
    finally:
        file_lock.flock(fd, file_lock.LOCK_UN)
        os.close(fd)
