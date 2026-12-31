# harness/runtime/plain_copy.py
# Purpose: Copies a file or folder that confined code could write, or is writing at that very moment, without ever
#   following a link in it: each folder and file is opened from the one it is in, so one swapped for a link after it was
#   seen leads nowhere. Pipes, sockets and devices are left out, and never waited for.
# Used by: harness.host.{given_tools,graph,route_copies,run_files,subcycle}, tests/host/test_plain_copy.py.
# (On Windows a folder is copied by its path, a link told by what it is when its turn comes.)

from __future__ import annotations

import os
import shutil
import stat
import sys
from collections.abc import Iterable
from pathlib import Path

from harness.platform import native

# (harness/platform/shared/native/src/runtime/plain_copy.rs)
_native = native.part("plain_copy")


# Copies folder ``src`` to ``dest``, its links as links, files and folders with their modes and times; nothing called as
#   one of ``leave_out`` is copied. What is gone when its turn comes is left out.
# Errors: OSError when src cannot be read (or is a link itself), or dest is there or cannot be written.
def copy_tree(src: Path, dest: Path, *, leave_out: Iterable[str] = ()) -> None:
    _copy(Path(src), Path(dest), True, list(leave_out), False)


# Copies the plain files and folders of ``src`` into ``dest`` and leaves out every link (dangling or not), so the host
#   never reads through a link the confined code made to some file outside the folder.
# Errors: OSError when src cannot be read or dest written.
def copy_plain(src: Path, dest: Path, *, dirs_exist_ok: bool = False) -> None:
    _copy(Path(src), Path(dest), False, [], dirs_exist_ok)


# Copies file ``rel`` of folder ``root`` to ``to``, the folders on the way there made: its content alone.
# Returns: Whether it was a plain file (of at most ``most`` bytes) with no link on the way to it; nothing is made when not.
# Errors: OSError when it cannot be read or written.
def copy_file(root: Path, rel: str, to: Path, *, most: int | None = None) -> bool:
    return _native.copy_file(Path(root), rel, Path(to), most)


# Moves folder ``rel`` of folder ``root`` to ``to``, where nothing is, the folders on the way there made. (A link to a
#   folder is moved as itself.)
# Returns: Whether it was a folder with no link on the way to it.  Errors: OSError when it cannot be moved.
def move_folder(root: Path, rel: str, to: Path) -> bool:
    return _native.move_folder(Path(root), rel, Path(to))


def _copy(src: Path, dest: Path, links: bool, leave_out: list[str], over: bool) -> None:
    if sys.platform != "win32":
        dest.parent.mkdir(parents=True, exist_ok=True)
        _native.copy_tree(src, dest, links, leave_out, over)
        return

    def skip(folder: str, names: list[str]) -> list[str]:
        out = []
        for name in names:
            try:
                mode = os.lstat(os.path.join(folder, name)).st_mode
            except OSError:
                mode = 0
            if name in leave_out or not (stat.S_ISREG(mode) or stat.S_ISDIR(mode) or links and stat.S_ISLNK(mode)):
                out.append(name)
        return out

    shutil.copytree(src, dest, symlinks=True, ignore=skip, dirs_exist_ok=over)
