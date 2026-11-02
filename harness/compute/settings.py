# harness/compute/settings.py
# Purpose: Stores default per-run compute limits and explicit local-limit raises for one run.
# Used by: UI compute integrations and measurement execution.

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import tempfile
from pathlib import Path

from harness.paths import config_dir

from .models import Limits

FILE = Path("compute") / "limits.json"


def _path() -> Path:
    return config_dir() / FILE


@contextlib.contextmanager
def _locked(run_dir: Path | None = None):
    path = _path() if run_dir is None else Path(run_dir) / FILE.with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _read(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8")
        raw = json.loads(text) if text.strip() else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ValueError(f"compute limits cannot be read: {exc}") from None
    if not isinstance(raw, dict):
        raise TypeError("compute limits must be an object")
    return raw


def _write(path: Path, values: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".limits-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(values, fh, indent=1, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def defaults() -> Limits:
    with _locked():
        return Limits.from_envelope(_read(_path()))


def save_defaults(values: dict) -> Limits:
    limits = Limits.from_envelope(values)
    with _locked():
        _write(_path(), limits.record())
    return limits


def for_run(run_dir: Path) -> Limits:
    run_dir = Path(run_dir)
    with _locked(run_dir):
        return Limits.from_envelope(_read(run_dir / FILE) or _read(_path()))


def save_for_run(run_dir: Path, values: dict) -> Limits:
    run_dir = Path(run_dir)
    limits = Limits.from_envelope(values)
    with _locked(run_dir):
        _write(run_dir / FILE, limits.record())
    return limits


def raise_for_run(run_dir: Path, values: dict) -> Limits:
    run_dir = Path(run_dir)
    with _locked(run_dir):
        current = Limits.from_envelope(_read(run_dir / FILE) or _read(_path())).record()
        raised = {key: max(current[key], int(values.get(key, current[key])))
                  for key in current}
        limits = Limits.from_envelope(raised)
        _write(run_dir / FILE, limits.record())
    return limits
