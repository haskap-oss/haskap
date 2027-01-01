# harness/runtime/anchored.py
# Purpose: Reads, writes and deletes files inside a tree that agent code can change, never through a symlink.
# Used by: harness.checks.efficacy, harness.entries.{broker,brought_home,homes,packs,remote,rendered_skills,run,run_links,vendor_signins},
#   harness.host.{deliverables,extracted,graph,run_key_files}, harness.record.reclaim,
#   harness.runtime.{browser_relay,jail,podman_engine}, harness.subscription.signin_home;
#   the adapters that write in a home kept between runs, or keep or
#   write files once a run has ended; tests/runtime/test_anchored.py.
# File operations inside a directory tree that agent-controlled code can also change: a
# worktree, the export a candidate's suite ran in, the working copy's git directory. A
# plain open or unlink there resolves the path component by component and follows any
# symlink the code planted, so a directory replaced with a link to the run's records would
# send the harness's write or delete into them with the harness's authority.
# Every operation here starts from a descriptor of the anchor directory and descends one
# component at a time with O_NOFOLLOW | O_DIRECTORY relative to the descriptor it holds. A
# symlink at any component is refused with UnsafePath, never followed; a directory renamed
# or swapped after it was opened does not redirect the operation, because the descriptor,
# not the name, is used. The final open also uses O_NOFOLLOW and accepts only a regular
# file; unlink removes the entry itself. Paths are relative names inside the anchor, with
# no ".." component. Only the anchor's last component is checked for a symlink: its parents
# are the caller's choice. But an anchor in a home Haskap keeps for an entry (KEPT_HOMES) is itself
# reached from that home the same way: a run that goes on can swap any folder in it for a link. The home
# itself may be one: no run can change the folder the homes are in, so the person made it (to keep a big home
# on another disk). Not covered: a hard link to a file elsewhere is written through
# (the link count is not checked), and writes other than the put_ ones are not atomic.
# On Windows, which has no dir_fd, O_NOFOLLOW or O_DIRECTORY, the same walk goes through
# harness.platform.windows.windows_anchored: each folder held by a handle Windows opens by one name
# inside the one held before it, a reparse point (a symbolic link, a junction, a mount point)
# at any component refused with the same UnsafePath, and every folder of the way held so it
# cannot be renamed or deleted until the operation is done. The descriptors are C runtime
# ones, so callers close them with os.close there too.
# Beside the walk, what a caller does to the entries of a folder it holds is here too, the same
# on every system (harness.entries.packs' checkout uses them, and has no Windows form of its
# own): an entry looked at as itself (lstat_at: a link, any reparse point on Windows, is
# S_IFLNK), its names and one of its files read (names_at, read_at), a folder made (mkdir_at),
# an entry removed whatever it is, a folder with all it holds and a link as itself (remove_at), a
# new file made only where nothing is (create_at), a file's times set (set_times), and a link made to a folder or file of Haskap's own (link_at: a symbolic
# link elsewhere; on Windows, where an ordinary user may make none, a junction made through the
# held folder for a folder, and for a file a copy of it).
# What Haskap itself puts in a folder a finished run could write (its outputs, its scratch, a
# kept home) goes through folder, put_bytes, put_file, put_tree, move_in and swept: a link the run left
# in the way is replaced, never followed, and a file is put whole or not at all. Opens harness.record.reclaim makes itself with dir_fd have
# no Windows form: it runs only on Linux and macOS.

from __future__ import annotations

import contextlib
import errno
import os
import secrets
import stat
import sys
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath
from typing import BinaryIO

_DIR = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0))

# The folder of Haskap's data that holds each entry's home, one folder each (harness.entries.homes).
KEPT_HOMES = "entry-homes"

if sys.platform == "win32":
    from harness.platform.windows import windows_anchored as _win
else:
    _win = None


# Raised when a path component is a symlink, a component that must be a directory is not
# one, a final entry is not a regular file, or a path is not a relative path inside the
# tree. It is an OSError (errno ELOOP, ENOTDIR, ENXIO or EINVAL), so a handler for OSError
# also catches it.
class UnsafePath(OSError):
    pass


# Splits a relative path into its names.
# Returns: The list of path components. PurePosixPath drops empty and "." components
#   ("a//b" and "a/./b" give ["a", "b"]), so those are normalised, not refused.
# Errors: UnsafePath (EINVAL) for an absolute path, an empty path or ".", or one with a
#   ".." component; on Windows also for a component with a backslash, a colon or a NUL
#   (another separator there, a drive or an alternate data stream).
def parts_of(rel: str | PurePosixPath) -> list[str]:
    p = PurePosixPath(rel)
    if p.is_absolute() or any(x in ("", ".", "..") for x in p.parts) or not p.parts:
        raise UnsafePath(errno.EINVAL, f"not a relative path inside the tree: {rel}")
    if _win is not None and any(c in x for x in p.parts for c in "\\:\0"):
        raise UnsafePath(errno.EINVAL, f"not a relative path inside the tree: {rel}")
    return list(p.parts)


# Opens root as the anchor directory (O_NOFOLLOW | O_DIRECTORY, close-on-exec; on Windows
#   windows_anchored.open_dir: a reparse point refused, held so it cannot be renamed).
# Returns: The directory descriptor; the caller closes it.
# Errors: UnsafePath when root's last component (in an entry's home: any below the home) is a symlink
#   (any reparse point on Windows) or not a directory; other OSError (for example FileNotFoundError)
#   through os.open.
def open_anchor(root: Path | str) -> int:
    home, below = _of_home(root)
    fds = [_open_dir(home)]
    try:
        for name in below:
            fds.append(descend(fds[-1], name))
        return fds.pop()
    finally:
        for fd in fds:
            os.close(fd)


# Returns: (the entry's home that ``root`` is in, where it truly is, the names from there to it); (``root``, [])
#   for one that is in none. (Another folder called KEPT_HOMES, a project's or one it is in, holds no homes.)
def _of_home(root: Path | str) -> tuple[Path | str, list[str]]:
    parts = Path(root).parts
    if KEPT_HOMES not in parts:
        return root, []
    from harness import paths

    kept = paths.data_dir() / KEPT_HOMES
    at = next((len(k.parts) + 1 for k in (kept, Path(os.path.realpath(kept))) if parts[:len(k.parts)] == k.parts), 0)
    if not at or at > len(parts):
        return root, []
    if ".." in parts[at - 1:]:
        raise UnsafePath(errno.EINVAL, f"not a plain path in its home: {root}")
    return Path(os.path.realpath(Path(*parts[:at]))), list(parts[at:])


def _open_dir(root: Path | str) -> int:
    try:
        if _win is not None:
            return _win.open_dir(root)
        return os.open(root, _DIR | getattr(os, "O_BINARY", 0))
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise UnsafePath(exc.errno, f"{root} is not a directory") from None
        raise


# Opens the directory name inside the directory descriptor fd, never through a symlink (on
#   Windows any reparse point: windows_anchored.open_dir).
# Inputs: create makes a missing directory (mode 0755 less the umask).
# Returns: A new directory descriptor; the caller closes it.
# Errors: UnsafePath for a symlink or non-directory; FileNotFoundError when name is missing
#   and create is false; other OSError through os.open or os.mkdir.
# Side effects: With create, may make the directory. A directory made concurrently by
#   someone else is accepted only if it is still a real directory when reopened.
def descend(fd: int, name: str, *, create: bool = False) -> int:
    try:
        if _win is not None:
            return _win.open_dir(name, dir_fd=fd)
        return os.open(name, _DIR | getattr(os, "O_BINARY", 0), dir_fd=fd)
    except FileNotFoundError:
        if not create:
            raise
        with contextlib.suppress(FileExistsError):
            (os.mkdir if _win is None else _win.mkdir)(name, 0o755, dir_fd=fd)
        return descend(fd, name)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise UnsafePath(exc.errno, f"{name} is a link or not a directory") from None
        raise


# Reaches the directory that holds rel from root, one component at a time.
# Inputs: create makes missing parent directories (see descend).
# Returns: A context manager yielding (descriptor of the parent directory, last name).
# Errors: UnsafePath through parts_of, open_anchor or descend; FileNotFoundError for a
#   missing anchor or parent without create.
# Side effects: Every descriptor opened is closed when the block exits.
@contextlib.contextmanager
def parent_of(root: Path | str, rel: str, *, create: bool = False) -> Iterator[tuple[int, str]]:
    names = parts_of(rel)
    fds = [open_anchor(root)]
    try:
        for name in names[:-1]:
            fds.append(descend(fds[-1], name, create=create))
        yield fds[-1], names[-1]
    finally:
        for fd in fds:
            os.close(fd)


# Holds what is at rel inside root ("" for root itself), a file, folder or socket, by a descriptor
#   that only names it (O_PATH), so what is done through it is done to that very one, whatever is put
#   in its place afterwards.
# Returns: The descriptor; the caller closes it.
# Errors: UnsafePath for a link at rel or on the way to it, or an invalid rel; FileNotFoundError when
#   it is missing; other OSError. Linux only.
def hold(root: Path | str, rel: str) -> int:
    home, below = _of_home(root)
    fd = os.open(home, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        for name in (*below, *(parts_of(rel) if rel else ())):
            above, fd = fd, os.open(name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            os.close(above)
        if stat.S_ISLNK(os.fstat(fd).st_mode):
            raise UnsafePath(errno.ELOOP, f"{rel or root} is a link")
    except OSError as exc:
        os.close(fd)
        if exc.errno == errno.ENOTDIR:
            # (A link, or a file, on the way.)
            raise UnsafePath(exc.errno, f"{rel} is reached through a link or a file") from None
        raise
    return fd


# Removes the folder at rel inside root when it is empty, no link on the way to it followed.
# Errors: UnsafePath through parent_of; OSError when it is not empty, not a folder or not there.
def rmdir(root: Path | str, rel: str) -> None:
    with parent_of(root, rel) as (d, name):
        if _win is not None:
            # (Its folders on the way are held, so none is replaced meanwhile.)
            os.rmdir(Path(root, rel))
        else:
            os.rmdir(name, dir_fd=d)


# Raises UnsafePath (EINVAL) unless the open descriptor fd is a regular file.
def _regular(fd: int, rel: str) -> None:
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        raise UnsafePath(errno.EINVAL, f"{rel} is not a regular file")


# Reads a file inside root without following a symlink. ``most``: at most that many bytes of it (-1: all).
# Returns: The file's bytes, or None when the file, a parent or the anchor is missing.
# Errors: As opened's, but for a missing one; other OSError through read.
def read_bytes(root: Path | str, rel: str, most: int = -1) -> bytes | None:
    try:
        with opened(root, rel) as fh:
            return fh.read(most)
    except FileNotFoundError:
        return None


# Returns: A context manager yielding the file at rel inside root, open for reading, no symlink followed.
# Errors: UnsafePath for a symlink anywhere on the path (including the file), an entry that
#   is not a regular file, or an invalid rel; FileNotFoundError when the file, a parent or the anchor is missing; other
#   OSError through os.open.
# The file is opened with O_NONBLOCK so a planted FIFO does not block the open; it is then
# refused because it is not a regular file.
@contextlib.contextmanager
def opened(root: Path | str, rel: str) -> Iterator[BinaryIO]:
    try:
        with parent_of(root, rel) as (d, name):
            if _win is not None:
                fd = _win.open_file(name, dir_fd=d)
            else:
                fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                             | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0), dir_fd=d)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise UnsafePath(exc.errno, f"{rel} is a link") from None
        raise
    try:
        _regular(fd, rel)
        with os.fdopen(fd, "rb", closefd=False) as fh:
            yield fh
    finally:
        os.close(fd)


# Returns: The SHA-256 of the file at rel inside root, in hexadecimal, read piece by piece.
# Errors: UnsafePath for a link anywhere on the path, or an entry that is not a regular file;
#   FileNotFoundError when nothing is there; other OSError.
def digest(root: Path | str, rel: str) -> str:
    import hashlib

    with parent_of(root, rel) as (d, name), os.fdopen(_open_at(d, name), "rb") as fh:
        _regular(fh.fileno(), rel)
        return hashlib.file_digest(fh, "sha256").hexdigest()


# Puts change(its bytes) in place of the file at rel inside root (as put_bytes puts one) when that is
#   something else, and after it what a program that adds to the end of the file, opening it anew each
#   time, wrote there meanwhile: nothing of it is lost.
# Errors: UnsafePath for a link anywhere on the path, or an entry that is not a regular file;
#   FileNotFoundError when nothing is there; other OSError. Linux and macOS.
def rewrite(root: Path | str, rel: str, change, *, mode: int = 0o666) -> None:
    with parent_of(root, rel) as (d, name), os.fdopen(_open_at(d, name), "rb") as old:
        _regular(old.fileno(), rel)
        had = old.read()
        new = change(had)
        if new == had:
            return
        put_bytes(root, rel, new, mode=mode)
        while more := old.read():
            fd = os.open(name, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=d)
            with os.fdopen(fd, "ab") as out:
                out.write(more)


# Adds data to the end of the file at rel inside root, where it ends at that moment.
# Errors: UnsafePath for a link anywhere on the path, or an entry that is not a regular file; FileNotFoundError when
#   nothing is there; other OSError.
def append(root: Path | str, rel: str, data: bytes) -> None:
    with parent_of(root, rel) as (d, name):
        if not stat.S_ISREG(lstat_at(d, name).st_mode):
            raise UnsafePath(errno.EINVAL, f"{rel} is not a regular file")
        if _win is not None:
            fd = _win.open_file(name, dir_fd=d, write=True)
            os.lseek(fd, 0, os.SEEK_END)
        else:
            fd = os.open(name, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=d)
        with os.fdopen(fd, "ab") as out:
            _regular(fd, rel)
            out.write(data)


# Replaces a file's content inside root with data, creating missing parents.
# Inputs: mode applies only to a file created here (less the umask; on Windows only its
#   owner write bit counts: without it the file is made read-only, as os.open makes it there).
# Returns: Nothing.
# Errors: UnsafePath for a symlink anywhere on the path (including the file), a FIFO
#   without a reader (ENXIO), any other non-regular file, or an invalid rel; other
#   OSError through open, ftruncate or write.
# Side effects: Creates parent directories (0755) and the file as needed; truncates and
#   rewrites the file in place.
# The write is not atomic and not fsynced: a reader can see a partial file. A hard link
# to a file elsewhere is written through.
def write_bytes(root: Path | str, rel: str, data: bytes, *, mode: int = 0o644) -> None:
    with parent_of(root, rel, create=True) as (d, name):
        try:
            # Not O_TRUNC at open: a FIFO or device planted here is refused
            # below, before anything is truncated or written.
            if _win is not None:
                fd = _win.open_file(name, dir_fd=d, write=True, mode=mode)
            else:
                fd = os.open(name, os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
                             | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0), mode, dir_fd=d)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENXIO):
                raise UnsafePath(exc.errno, f"{rel} is a link or not a file") from None
            raise
        try:
            _regular(fd, rel)
            os.ftruncate(fd, 0)
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
        finally:
            os.close(fd)


# Removes the entry rel inside root; a symlink is removed itself, never its target.
# Returns: Nothing; a missing anchor, parent or entry is not an error.
# Errors: UnsafePath for a symlink or non-directory among the parents or an invalid rel;
#   other OSError through os.unlink (for example when the entry is a directory).
def unlink(root: Path | str, rel: str) -> None:
    try:
        with parent_of(root, rel) as (d, name), contextlib.suppress(FileNotFoundError):
            (os.unlink if _win is None else _win.unlink)(name, dir_fd=d)
    except FileNotFoundError:
        return


# Removes whatever is at rel inside root, a folder with all it holds; a link is removed itself, never
#   what it leads to. Nothing there is no error.
# Errors: UnsafePath for a link or a file on the way to it, or an invalid rel; other OSError.
def remove(root: Path | str, rel: str) -> None:
    with contextlib.suppress(FileNotFoundError), parent_of(root, rel) as (d, name):
        remove_at(d, name)


# Returns: The os.stat_result of the entry ``name`` in the folder open as ``fd``, never followed:
#   a link (on Windows any reparse point: a junction too) is S_IFLNK.
# Errors: FileNotFoundError when nothing is there; other OSError as os.stat.
def lstat_at(fd: int, name: str) -> os.stat_result:
    if _win is not None:
        return _win.lstat(name, dir_fd=fd)
    return os.stat(name, dir_fd=fd, follow_symlinks=False)


# Returns: The names in the folder open as ``fd``, in no order.
# Errors: OSError when it cannot be listed.
def names_at(fd: int) -> list[str]:
    return os.listdir(fd) if _win is None else _win.listdir(fd)


# Returns: The names in the folder at rel inside root, sorted; none where nothing is there, or a link or a
#   file, or on the way to it.
# Errors: other OSError when it cannot be listed.
def names_in(root: Path | str, rel: str) -> list[str]:
    try:
        with parent_of(root, f"{rel}/x") as (d, _):
            return sorted(names_at(d))
    except (FileNotFoundError, UnsafePath):
        return []


# Returns: A descriptor (the caller closes it) of ``name`` in the folder open as ``fd``, open for
#   reading; whether it is a regular file is the caller's to check (_regular).
# Errors: UnsafePath for a link; FileNotFoundError when nothing is there; other OSError.
def _open_at(fd: int, name: str) -> int:
    try:
        return (_win.open_file(name, dir_fd=fd) if _win is not None else os.open(
            name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=fd))
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENXIO):
            raise UnsafePath(exc.errno, f"{name} is a link or not a file") from None
        raise


# Returns: The first ``most`` bytes of the regular file ``name`` in the folder open as ``fd``.
# Errors: UnsafePath for a link or anything else that is not a regular file (one that would keep
#   the open waiting is not waited for); FileNotFoundError when nothing is there; other OSError.
def read_at(fd: int, name: str, most: int) -> bytes:
    file = _open_at(fd, name)
    try:
        _regular(file, name)
        with os.fdopen(file, "rb", closefd=False) as f:
            return f.read(most)
    finally:
        os.close(file)


# Makes the folder ``name`` in the folder open as ``fd`` (0755 less the umask).
# Errors: FileExistsError when anything is there (a link too, not followed); other OSError.
def mkdir_at(fd: int, name: str) -> None:
    (os.mkdir if _win is None else _win.mkdir)(name, 0o755, dir_fd=fd)


# Removes the entry ``name`` in the folder open as ``fd`` whatever it is, never following a
#   link: a link (a junction too) or a file removed itself, a folder removed with all it holds
#   (file_lock.rmtree_at; on Windows windows_anchored.rmtree, each entry opened as itself
#   and a reparse point removed as an entry, never gone into). Nothing there is no error.
# Errors: OSError when it cannot be removed.
def remove_at(fd: int, name: str) -> None:
    from harness.runtime import file_lock

    try:
        st = lstat_at(fd, name)
    except FileNotFoundError:
        return
    if stat.S_ISDIR(st.st_mode):
        if _win is not None:
            _win.rmtree(name, dir_fd=fd)
        else:
            file_lock.rmtree_at(name, fd)
    elif _win is not None:
        _win.unlink(name, dir_fd=fd)
    else:
        os.unlink(name, dir_fd=fd)


# Returns: A descriptor (the caller closes it) of the new file ``name`` in the folder open as
#   ``fd``, open for writing, made only where nothing is (O_CREAT | O_EXCL | O_NOFOLLOW): a link
#   or anything else there is refused, never written through; ``mode`` its permission bits (on
#   Windows only its owner write bit counts: without it the file is read-only).
# Errors: FileExistsError when anything is there; other OSError.
def create_at(fd: int, name: str, mode: int = 0o600) -> int:
    if _win is not None:
        return _win.create_file(name, dir_fd=fd, mode=mode)
    return os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                   | getattr(os, "O_CLOEXEC", 0), mode, dir_fd=fd)


# Sets the access and modification times of the file open for writing as ``fd`` (os.utime's
#   ns; on Windows through its handle, which os.utime cannot take).
# Errors: OSError.
def set_times(fd: int, atime_ns: int, mtime_ns: int) -> None:
    if _win is not None:
        _win.set_times(fd, atime_ns, mtime_ns)
    else:
        os.utime(fd, ns=(atime_ns, mtime_ns))


# Makes ``name`` in the folder open as ``fd`` stand for ``target`` (an absolute path of a folder
#   or file of Haskap's own, outside the tree: an installed data set's): a symbolic link to it;
#   on Windows, where an ordinary user may make no symbolic link (only with Developer Mode), a
#   junction for a folder (made through the held folder: windows_anchored.junction), and for a
#   file a copy of it (a junction is a folder's alone, and a hard link would share the
#   installed file's access list with the tree, which a jail may change), its times kept.
#   Nothing may be at ``name`` already.
# Errors: FileExistsError when anything is there; FileNotFoundError for a missing target; other
#   OSError.
def link_at(fd: int, name: str, target: Path | str) -> None:
    import shutil

    if _win is None:
        os.symlink(os.fspath(target), name, dir_fd=fd)
        return
    if os.path.isdir(target):
        _win.junction(name, os.fspath(target), dir_fd=fd)
        return
    src = os.stat(target)
    out = create_at(fd, name, 0o644)
    try:
        with open(target, "rb") as fin, os.fdopen(out, "wb", closefd=False) as fout:
            shutil.copyfileobj(fin, fout, 1 << 20)
        set_times(out, src.st_atime_ns, src.st_mtime_ns)
    finally:
        os.close(out)


# Makes ``name`` in the folder open as ``fd`` a symbolic link whose text is ``text``, as a
#   folder copied from a source tree holds one.
# Errors: OSError ENOTSUP on Windows, where an ordinary user may make none and a junction cannot
#   stand for a link's text (a relative one): refused, never made into something else; other
#   OSError as os.symlink.
def symlink_at(fd: int, name: str, text: str) -> None:
    if _win is not None:
        raise OSError(errno.ENOTSUP, "a symbolic link cannot be made here: Windows lets an "
                      "ordinary user make none", name)
    os.symlink(text, name, dir_fd=fd)


# Reaches the folder that is to hold a file Haskap itself puts at rel inside root, making root and
# the folders on the way: a link standing where one of them belongs is removed, as itself, and a
# folder made in its place (what it led to is not touched).
# Returns: A context manager yielding (descriptor of the folder, last name).
#   (In an entry's home the folders from the home to root are on the way too.)
# Errors: UnsafePath through parts_of or open_anchor, and for a file where a folder belongs.
@contextlib.contextmanager
def own_way(root: Path | str, rel: str) -> Iterator[tuple[int, str]]:
    root, below = _of_home(root)
    names = [*below, *parts_of(rel)]
    Path(root).mkdir(parents=True, exist_ok=True)
    fds = [open_anchor(root)]
    try:
        for name in names[:-1]:
            try:
                fd = descend(fds[-1], name, create=True)
            except UnsafePath:
                if not stat.S_ISLNK(lstat_at(fds[-1], name).st_mode):
                    raise
                remove_at(fds[-1], name)
                fd = descend(fds[-1], name, create=True)
            fds.append(fd)
        yield fds[-1], names[-1]
    finally:
        for fd in fds:
            os.close(fd)


# Gives the directory ``name`` in the folder ``root`` mode 0700, also when its mode lets nobody list it,
#   and never the target of a link put in its place. Nothing on Windows.
# Errors: OSError when no directory is there (a link among them), or it is not one's own.
def own_mode(root: Path | str, name: str) -> None:
    if _win is not None:
        return
    if os.chmod in os.supports_follow_symlinks:
        if not stat.S_ISDIR(os.lstat(Path(root, name)).st_mode):
            raise UnsafePath(errno.ENOTDIR, f"{name} is a link or not a directory")
        os.chmod(Path(root, name), 0o700, follow_symlinks=False)
        return
    # (Linux: held without being opened for reading, which its mode may not allow.)
    fd = os.open(Path(root, name), os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.chmod(f"/proc/self/fd/{fd}", 0o700)
    finally:
        os.close(fd)


# Deletes folder ``path`` and all in it, also what a program may have left so that it cannot be deleted: folders
#   that let nobody list or change them, and folders in folders without end; a link in it as itself. ``keep``: the
#   folder itself stays, empty. Errors: OSError.
def delete_tree(path: Path, *, keep: bool = False) -> None:
    from harness.runtime import file_lock

    try:
        for at in path.iterdir() if keep else (path,):
            if keep and (at.is_symlink() or not at.is_dir()):
                at.unlink()
            else:
                file_lock.rmtree(at)
        return
    except (OSError, RecursionError):
        if _win is not None or not stat.S_ISDIR(os.lstat(path).st_mode):
            raise
    own_mode(path.parent, path.name)
    fd = os.open(path, _FOLDER)
    try:
        # (Each folder's own folders are moved up here, so that none is reached through another.)
        moved = f".{secrets.token_hex(8)}-"
        n = 0
        while names := names_at(fd):
            for name in names:
                if not stat.S_ISDIR(lstat_at(fd, name).st_mode):
                    os.unlink(name, dir_fd=fd)
                    continue
                inner = _own_folder(fd, path, name)
                try:
                    for below in names_at(inner):
                        if stat.S_ISDIR(lstat_at(inner, below).st_mode):
                            os.close(_own_folder(inner, path / name, below))
                            n += 1
                            os.rename(below, f"{moved}{n}", src_dir_fd=inner, dst_dir_fd=fd)
                        else:
                            os.unlink(below, dir_fd=inner)
                finally:
                    os.close(inner)
                os.rmdir(name, dir_fd=fd)
    finally:
        os.close(fd)
    if not keep:
        os.rmdir(path)


_FOLDER = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)


# Returns: The folder ``name`` in the folder open as ``fd`` (at ``path``), open too, with own_mode.
def _own_folder(fd: int, path: Path, name: str) -> int:
    own_mode(Path(f"/proc/self/fd/{fd}") if sys.platform == "linux" else path, name)
    return os.open(name, _FOLDER, dir_fd=fd)


# Returns: The folder at rel inside root, made with those on the way to it; a link at it or on the
#   way is replaced by a folder, as own_way does.
# Inputs: mode, given to the folder itself when it is made here or ``always`` (not on Windows).
# Errors: UnsafePath when a file is there or on the way; other OSError.
def folder(root: Path | str, rel: str, *, mode: int | None = None, always: bool = False) -> Path:
    try:
        there = stat.S_ISDIR(os.lstat(Path(root, rel)).st_mode)
    except OSError:
        there = False
    with own_way(root, f"{rel}/x") as (d, _):
        if mode is not None and _win is None and (always or not there):
            os.fchmod(d, mode)
    return Path(root, rel)


# Takes away each entry of the folder at rel inside root (reached and made as ``folder`` does) that
#   ``goes`` says is to go, a function of its name and lstat; each as remove_at does, in the very folder
#   that was opened, whatever is put in its place meanwhile. One that cannot be removed stays.
# Returns: The folder.
# Errors: UnsafePath when a file is there or on the way; other OSError when it cannot be read.
def swept(root: Path | str, rel: str, goes, *, mode: int | None = None) -> Path:
    at = folder(root, rel, mode=mode)
    with own_way(root, f"{rel}/x") as (d, _):
        for name in names_at(d):
            with contextlib.suppress(OSError):
                if goes(name, lstat_at(d, name)):
                    remove_at(d, name)
    return at


# Gives the file ``name`` of the folder open as ``fd`` mode 0600 whatever its mode is, and never the target of a link in its
#   place; one that has another name too is taken away instead. (Nothing on Windows.)
# Errors: FileNotFoundError; OSError when it is not one's own.
def _own_file_mode(fd: int, name: str) -> None:
    if _win is not None:
        return
    found = lstat_at(fd, name)
    if not stat.S_ISREG(found.st_mode) or found.st_nlink != 1:
        remove_at(fd, name)
    elif os.chmod in os.supports_follow_symlinks:
        os.chmod(name, 0o600, dir_fd=fd, follow_symlinks=False)
    else:
        # (Linux: held without being opened for reading, as in own_mode.)
        held = os.open(name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
        try:
            if stat.S_ISREG(os.fstat(held).st_mode):
                os.chmod(f"/proc/self/fd/{held}", 0o600)
        finally:
            os.close(held)


# Opens the lock file at rel inside root, a folder a run could write in, made when missing: a link there
#   or anything else that is no file is taken away first, never followed or waited for; one whose mode lets nobody
#   open it is given mode 0600.
# Returns: A descriptor; the caller locks and closes it.
# Errors: UnsafePath for a file on the way, or when something else keeps taking its place; other OSError.
def lock_file(root: Path | str, rel: str) -> int:
    with own_way(root, rel) as (d, name):
        for _ in range(100):
            with contextlib.suppress(FileExistsError):
                return create_at(d, name)
            try:
                if not stat.S_ISREG(lstat_at(d, name).st_mode):
                    remove_at(d, name)
                    continue
                try:
                    fd = _open_at(d, name)
                except PermissionError:
                    _own_file_mode(d, name)
                    fd = _open_at(d, name)
            except (FileNotFoundError, UnsafePath):
                continue
            if stat.S_ISREG(os.fstat(fd).st_mode):
                return fd
            os.close(fd)
    raise UnsafePath(errno.ELOOP, f"{rel} cannot be opened: something else puts itself in its place")


# Returns: A context manager yielding a new file, open for writing, that takes the place of
#   ``name`` in the folder open as ``fd`` once its block ends well: in one step, what was there (a
#   link as itself) replaced (on Windows removed first). A block that fails leaves what was there.
# Errors: UnsafePath (EISDIR) when a folder is there; other OSError.
@contextlib.contextmanager
def _anew(fd: int, name: str, mode: int) -> Iterator[BinaryIO]:
    def checked() -> bool:
        try:
            if stat.S_ISDIR(lstat_at(fd, name).st_mode):
                raise UnsafePath(errno.EISDIR, f"{name} is a folder")
        except FileNotFoundError:
            return False
        return True

    there = checked()
    if _win is not None:
        if there:
            remove_at(fd, name)
        with os.fdopen(create_at(fd, name, mode), "wb") as out:
            yield out
        return
    new = f".haskap-{secrets.token_hex(8)}"
    try:
        with os.fdopen(create_at(fd, new, mode), "wb") as out:
            yield out
        os.rename(new, name, src_dir_fd=fd, dst_dir_fd=fd)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(new, dir_fd=fd)
        raise


# Puts a new file holding data at rel inside root, in the place of what a program with write
# access to root left there: a link, or a file it shares with another place, is replaced and
# never written through; a link on the way is replaced by a folder (own_way).
# Inputs: mode, the file's permission bits less the umask.
# Errors: UnsafePath when a folder is at rel or a file is on the way to it; other OSError.
def put_bytes(root: Path | str, rel: str, data: bytes, *, mode: int = 0o666) -> None:
    with own_way(root, rel) as (d, name), _anew(d, name, mode) as out:
        out.write(data)


# Copies the open file ``src``, one a program could be writing in, to ``dst``, open and empty: as long as it is now,
#   however it grows meanwhile. A hole in it (room it only says it has) stays one: a file of a few bytes that says it
#   has a terabyte takes a few bytes. ``told``: called with how many bytes were read, each time some were.
def copy_open(src: BinaryIO, dst: BinaryIO, told: Callable[[int], None] = lambda _n: None) -> None:
    size, at, read = os.fstat(src.fileno()).st_size, 0, 0
    while at < size:
        upto = size
        if hasattr(os, "SEEK_DATA"):
            try:
                at = os.lseek(src.fileno(), at, os.SEEK_DATA)
                upto = min(os.lseek(src.fileno(), at, os.SEEK_HOLE), size)
            except OSError as exc:
                if exc.errno == errno.ENXIO:
                    break
                # (Its file system knows no holes.)
        src.seek(at)
        dst.seek(at)
        while at < upto:
            got = src.read(min(1 << 20, upto - at))
            if not got:
                return
            read += len(got)
            told(read)
            dst.write(got)
            at += len(got)
    dst.truncate(size)


# Copies the file at rel inside source, a folder a program could change, to a new file at to
# inside root (put as put_bytes puts one), with its permission bits and its times. A link in
# source is followed only to a file inside source.
# Errors: UnsafePath when rel leads out of source or is no regular file; FileNotFoundError when
#   nothing is there; other OSError.
def put_file(source: Path | str, rel: str, root: Path | str, to: str) -> None:
    top = Path(source).resolve()
    real = top.joinpath(*parts_of(rel)).resolve()
    if top not in real.parents:
        raise UnsafePath(errno.ELOOP, f"{rel} leads out of {source}")
    with parent_of(source, real.relative_to(top).as_posix()) as (d, name):
        fd = _open_at(d, name)
        with os.fdopen(fd, "rb") as fin:
            _regular(fd, rel)
            st = os.fstat(fd)
            with own_way(root, to) as (e, new), \
                    _anew(e, new, stat.S_IMODE(st.st_mode) & 0o777) as fout:
                copy_open(fin, fout)
                fout.flush()
                set_times(fout.fileno(), st.st_atime_ns, st.st_mtime_ns)


# Copies every file under source (``at``: under that folder in it, no link on the way there followed), a
# folder a program could change, into the folder at to inside root, each as put_file does: a link to a
# file or folder inside source gives what it leads to, as shutil.copytree does.
# Returns: The relative paths left out, sorted: a link leading out of source or to nothing, one
#   going round in a circle, and what is neither a file nor a folder; ["."] when source itself
#   is a link.
# Errors: OSError when source is not there or a file cannot be copied.
def put_tree(source: Path | str, root: Path | str, to: str, at: str = "") -> list[str]:
    left: list[str] = []
    top, under = Path(source, at).resolve(), f"{at}/" if at else ""

    # The folder ``place`` (its true place in the copied one, "" for that), shown as ``shown``; ``inside``
    # the true places of the folders it is in.
    def tree(place: str, shown: str, inside: frozenset[str]) -> None:
        folder(root, f"{to}/{shown}" if shown else to)
        with parent_of(source, f"{under}{place}/x" if place else f"{under}x") as (d, _):
            found = sorted((n, lstat_at(d, n).st_mode) for n in names_at(d))
        for name, mode in found:
            rel, out = f"{place}/{name}" if place else name, f"{shown}/{name}" if shown else name
            if stat.S_ISLNK(mode):
                try:
                    real = top.joinpath(rel).resolve(strict=True)
                    rel, mode = real.relative_to(top).as_posix(), real.stat().st_mode
                except (OSError, RuntimeError, ValueError):
                    left.append(out)
                    continue
            if stat.S_ISDIR(mode) and rel != "." and rel not in inside:
                tree(rel, out, inside | {rel})
            elif stat.S_ISREG(mode):
                put_file(source, under + rel, root, f"{to}/{out}")
            else:
                left.append(out)

    if Path(source, at).is_symlink():
        return ["."]
    tree("", "", frozenset())
    return sorted(left)


# Moves file, one no jail can change, to rel inside root (reached as put_bytes reaches it), or
# where something is there already to the first free name beside it: "name (1).ext", and so on.
# Returns: Its path.
# Errors: UnsafePath when a file is on the way to it; other OSError.
def move_in(file: Path, root: Path | str, rel: str) -> Path:
    with own_way(root, rel) as (d, name):
        first, n = PurePosixPath(name), 1
        there = set(names_at(d))
        while name in there:
            name, n = f"{first.stem} ({n}){first.suffix}", n + 1
        at = PurePosixPath(rel).with_name(name).as_posix()
        try:
            if _win is None:
                os.rename(file, name, dst_dir_fd=d)
                return Path(root, at)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
    put_file(file.parent, file.name, root, at)
    file.unlink()
    return Path(root, at)
