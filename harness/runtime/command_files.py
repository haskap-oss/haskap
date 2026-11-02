# harness/runtime/command_files.py
# Purpose: Finds and hashes files a terminal command leaves in its writable places.
# Used by: harness.agents.confined_terminal and recorded command-download provenance.

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path

# A pathological tree must not turn one terminal call into an unbounded provenance walk.
MAX_COMMAND_FILES = 20_000
CHUNK = 1024 * 1024


def snapshot(roots: list[Path]) -> dict[str, tuple[int, int, int, int]]:
    out = {}
    for root in roots:
        root = Path(root)
        if not root.is_dir() or root.is_symlink():
            continue
        for directory, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames
                                 if not (Path(directory) / d).is_symlink())
            for name in sorted(filenames):
                path = Path(directory) / name
                try:
                    info = os.lstat(path)
                    if not stat.S_ISREG(info.st_mode):
                        continue
                    key = str(path)
                    out[key] = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
                    if len(out) > MAX_COMMAND_FILES:
                        raise ValueError("too many files to record command-download provenance")
                except OSError:
                    continue
    return out


def changed(before: dict[str, tuple[int, int, int, int]],
            after: dict[str, tuple[int, int, int, int]]) -> list[str]:
    return sorted(path for path, signature in after.items()
                  if path not in before or before[path] != signature)


def sha256(path: str) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as source:
        while chunk := source.read(CHUNK):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size
