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
#   ``links``, not at all, files and folders with their modes and times. Several names of one file are that again, but where
#   a copy without links is held to ``most`` bytes: there each is a file of its own, and counts. Nothing called as one of
#   ``leave_out`` is copied, nor what is called as the second of a pair of ``beside`` in a folder that has something called as the first.
#   What is gone when its turn comes is left out. ``over``: dest may be there, its files of the same names replaced.
# Returns: Whether its files hold no more than ``most`` bytes in all; dest is there in part when they hold more.
# Errors: OSError when it cannot be read (or is a link itself), or dest is there (not with ``over``) or cannot be written; ValueError (on
#   Windows an OSError) for a rel that is no path inside src.
def copy_tree(src: Path, dest: Path, *, rel: str = "", links: bool = True, leave_out: Iterable[str] = (),
              beside: Iterable[tuple[str, str]] = (), most: int | None = None, over: bool = False) -> bool:
    return _copy(Path(src), Path(dest), links, list(leave_out), over, rel, list(beside), most)


# Has git trust the index in each of ``copies`` [(a working copy, its copy, time.time() before it was made)], new copies
#   that nothing has run in yet: else it would read every file there again at each status. Waits up to a second for all of
#   them together where one has many files; does nothing but on Linux, on its own disks (native git_index.settle).
def settle_indexes(copies: Iterable[tuple[Path, Path, float]]) -> None:
    if sys.platform == "linux":
        native.part("git_index").settle([(Path(a), Path(b), began) for a, b, began in copies])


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


# Returns: Whether what ``path`` leads to in folder ``src`` can be copied as a folder of ``folder``, which is in ``src`` too: it
#   is in ``src``, and none of the folders gone through from ``src`` to ``folder`` is in it (the copy would never end).
def _in(src: Path, folder: str, path: str) -> bool:
    def real(p) -> str:
        return os.path.join(os.path.normcase(os.path.realpath(p)), "")

    to, way = real(path), [folder]
    while way[-1] != str(src) and os.path.dirname(way[-1]) != way[-1]:
        way.append(os.path.dirname(way[-1]))
    return to != real(src) and to.startswith(real(src)) and not any(real(p).startswith(to) for p in way)


class _TooMuch(Exception):
    pass


def _copy(src: Path, dest: Path, links: bool, leave_out: list[str], over: bool, rel: str = "",
          beside: Sequence[tuple[str, str]] = (), most: int | None = None) -> bool:
    if sys.platform != "win32":
        dest.parent.mkdir(parents=True, exist_ok=True)
        return _native.copy_tree(src, rel, dest, links, leave_out, beside, most, over)
    held, made = 0, {}

    # Copies one file; where another name of it was copied already, as one more name of that copy.
    def one(at: str, to: str, *, follow_symlinks: bool = True) -> str:
        about = os.stat(at, follow_symlinks=False)
        if over:
            # (What is there goes first: written into, it would change under all its other names too.)
            with contextlib.suppress(OSError):
                Path(to).unlink(missing_ok=True)
        if stat.S_ISREG(about.st_mode) and about.st_nlink > 1 and about.st_ino and (links or most is None):
            first = made.setdefault((about.st_dev, about.st_ino), to)
            if first != to:
                with contextlib.suppress(OSError):
                    os.link(first, to)
                    return to
        return shutil.copy2(at, to, follow_symlinks=follow_symlinks)

    def skip(folder: str, names: list[str]) -> list[str]:
        nonlocal held
        out = [left for with_, left in beside if with_ in names]
        for name in names:
            size = 0
            try:
                about = os.lstat(os.path.join(folder, name))
                mode, size = about.st_mode, about.st_size
                # (A junction, which is no link to Windows, is copied as the folder it leads to: one of src alone.)
                if getattr(about, "st_reparse_tag", 0) == _JUNCTION and not _in(src, folder, os.path.join(folder, name)):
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
            shutil.copytree(src / rel, dest, symlinks=True, ignore=skip, copy_function=one, dirs_exist_ok=over)
        except _TooMuch:
            return False
    return True
