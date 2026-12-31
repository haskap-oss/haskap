# harness/runtime/plain_copy.py
# Purpose: Copies a file or folder that confined code could write, or is writing at that very moment, without ever
#   following a link in it: each folder and file is opened from the one it is in, so one swapped for a link after it was
#   seen leads nowhere. Pipes, sockets and devices are left out, and never waited for.
# Used by: harness.host.{given_tools,graph,route_copies,run_files,subcycle}; adapters that copy a project or what is in
#   it (adapters/_shared/project_copy.py, opengrep, osv_scanner, copilot_cli); tests/host/test_plain_copy.py.
# (On Windows a folder is copied by its path, a link told by what it is when its turn comes.)

from __future__ import annotations

import contextlib
import os
import shutil
import stat
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path

from harness.platform import native
from harness.runtime import anchored

# (harness/platform/shared/native/src/runtime/plain_copy.rs)
_native = native.part("plain_copy")


# Copies folder ``src`` (or folder ``rel`` in it, with no link on the way to it) to ``dest``, its links as links or, without
#   ``links``, not at all (then each file is one of its own, also where several are names of one), files and folders with
#   their modes and times. Nothing called as one of ``leave_out`` is
#   copied, nor what is called as the second of a pair of ``beside`` in a folder that has something called as the first.
#   What is gone when its turn comes is left out. ``over``: dest may be there, its files of the same names replaced.
# Returns: Whether its files hold no more than ``most`` bytes in all; dest is there in part when they hold more.
# Errors: OSError when it cannot be read (or is a link itself), or dest is there (not with ``over``) or cannot be written; ValueError (on
#   Windows an OSError) for a rel that is no path inside src.
def copy_tree(src: Path, dest: Path, *, rel: str = "", links: bool = True, leave_out: Iterable[str] = (),
              beside: Iterable[tuple[str, str]] = (), most: int | None = None, over: bool = False) -> bool:
    return _copy(Path(src), Path(dest), links, list(leave_out), over, rel, list(beside), most)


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


_JUNCTION = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)


# Returns: Whether ``path`` leads to something in folder ``src``.
def _in(src: Path, path: str) -> bool:
    top, real = (os.path.normcase(os.path.realpath(p)) for p in (src, path))
    return real.startswith(os.path.join(top, ""))


class _TooMuch(Exception):
    pass


def _copy(src: Path, dest: Path, links: bool, leave_out: list[str], over: bool, rel: str = "",
          beside: Sequence[tuple[str, str]] = (), most: int | None = None) -> bool:
    if sys.platform != "win32":
        dest.parent.mkdir(parents=True, exist_ok=True)
        return _native.copy_tree(src, rel, dest, links, leave_out, beside, most, over)
    held = 0

    def skip(folder: str, names: list[str]) -> list[str]:
        nonlocal held
        out = [left for with_, left in beside if with_ in names]
        for name in names:
            size = 0
            try:
                about = os.lstat(os.path.join(folder, name))
                mode, size = about.st_mode, about.st_size
                # (A junction, which is no link to Windows, is copied as the folder it leads to: one of src alone.)
                if getattr(about, "st_reparse_tag", 0) == _JUNCTION and not _in(src, os.path.join(folder, name)):
                    mode = 0
            except OSError:
                mode = 0
            if name in leave_out or not (stat.S_ISREG(mode) or stat.S_ISDIR(mode) or links and stat.S_ISLNK(mode)):
                out.append(name)
            elif stat.S_ISREG(mode) and name not in out:
                held += size
        if most is not None and held > most:
            raise _TooMuch
        return out

    # (The folders on the way to it are held meanwhile: none is a link, or becomes one.)
    with anchored.parent_of(src, f"{rel}/x") if rel else contextlib.nullcontext():
        try:
            shutil.copytree(src / rel, dest, symlinks=True, ignore=skip, dirs_exist_ok=over)
        except _TooMuch:
            return False
    return True
