# harness/subscription/own_folder.py
# Purpose: How Haskap makes what it gives a plan's own command-line program in the folder that program keeps (its settings,
#   its session's agent file, the tools' bridge). The program writes in that folder from its sandbox, and Haskap, outside
#   any, does so before each start: a link the program left at a name of Haskap's, or on the way to one, is replaced by
#   what belongs there and never followed, so nothing of the person's elsewhere is written, emptied or deleted.
# Used by: harness.subscription.copilot_cli, .copilot_runtime, .antigravity_cli, .antigravity_runtime, .kimi_server,
#   .kimi_runtime and .codex_runtime; tests/subscriptions/test_own_folder.py.

from __future__ import annotations

import os
import sys
import time
from collections.abc import Iterable
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from harness.runtime import anchored, file_lock


# Makes ``root`` and the folders ``rels`` in it, each the person's alone (0700); a file that the program left in the place
#   of one goes, as it would keep every later start from beginning.
# Errors: OSError.
def made(root: Path, rels: Iterable[str] = ()) -> None:
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    for rel in rels:
        try:
            anchored.folder(root, rel, mode=0o700, always=True)
        except anchored.UnsafePath:
            for at in (*reversed(PurePosixPath(rel).parents[:-1]), rel):
                if os.path.lexists(root / at) and not (root / at).is_dir():
                    anchored.remove(root, str(at))
            anchored.folder(root, rel, mode=0o700, always=True)


# Puts file ``rel`` with ``text`` in ``root``, unless just that is there; a program that reads it meanwhile reads the old
#   one or the new one. ``mode``: its permission bits. Returns: The file.
# Errors: OSError.
def put(root: Path, rel: str, text: str, *, mode: int = 0o644) -> Path:
    data = text.encode("utf-8")
    try:
        same = anchored.read_bytes(root, rel, len(data) + 1) == data
    except OSError:
        same = False
    deadline = time.monotonic() + file_lock.RETRY_SECONDS
    while not same:
        try:
            anchored.put_bytes(root, rel, data, mode=mode)
            break
        except PermissionError:
            # (On Windows while the program has it open for a moment: as file_lock.replace.)
            if sys.platform != "win32" or time.monotonic() >= deadline:
                raise
            time.sleep(file_lock.RETRY_EVERY)
    return root / rel


# Returns: File ``rel`` of ``root`` as text, "" when it is not there or is no plain file there.
def text(root: Path, rel: str) -> str:
    try:
        return (anchored.read_bytes(root, rel) or b"").decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


# Opens ``name``, a file right in ``root``, to add to its end, made when it is not there (the person's alone).
def log(root: Path, name: str) -> BinaryIO:
    for _ in range(2):
        try:
            fh = os.fdopen(os.open(root / name, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NONBLOCK | file_lock.NOFOLLOW
                                   | file_lock.BINARY, 0o600), "ab")
        except OSError:
            # (A link, or what is no file.)
            anchored.remove(root, name)
            continue
        if os.fstat(fh.fileno()).st_nlink == 1:
            return fh
        # (Another name of a file that may be the person's.)
        fh.close()
        anchored.remove(root, name)
    raise OSError(f"{root / name} cannot be written")


# Takes each of ``rels`` out of ``root``, a folder with all in it, and a link on the way to one.
# Errors: OSError when one cannot be taken out: the program would read it.
def without(root: Path, rels: Iterable[str]) -> None:
    for rel in rels:
        for up in reversed(PurePosixPath(rel).parents[:-1]):
            if (root / up).is_symlink():
                anchored.remove(root, up.as_posix())
            if not (root / up).is_dir():
                break
        else:
            anchored.remove(root, rel)
