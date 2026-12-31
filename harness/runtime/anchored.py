# harness/runtime/anchored.py
# Purpose: Reads, writes and deletes files inside a tree that agent code can change, never through a symlink.
# Used by: harness.checks.efficacy, harness.entries.packs, harness.entries.rendered_skills,
#   harness.host.deliverables, harness.record.reclaim;
#   tests/runtime/test_anchored.py.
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
# are the caller's choice. Not covered: a hard link to a file elsewhere is written through
# (the link count is not checked), and writes are not atomic.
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
# held folder for a folder, and for a file a copy of it). Opens harness.record.reclaim makes
# itself with dir_fd have no Windows form: it runs only on Linux and macOS.

from __future__ import annotations

import contextlib
import errno
import os
import stat
import sys
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

_DIR = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0))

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
# Errors: UnsafePath when root's last component is a symlink (any reparse point on Windows) or
#   not a directory; other OSError (for example FileNotFoundError) through os.open.
def open_anchor(root: Path | str) -> int:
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


# Raises UnsafePath (EINVAL) unless the open descriptor fd is a regular file.
def _regular(fd: int, rel: str) -> None:
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        raise UnsafePath(errno.EINVAL, f"{rel} is not a regular file")


# Reads a file inside root without following a symlink. ``most``: at most that many bytes of it (-1: all).
# Returns: The file's bytes, or None when the file, a parent or the anchor is missing.
# Errors: UnsafePath for a symlink anywhere on the path (including the file), an entry that
#   is not a regular file, or an invalid rel; other OSError through os.open or read.
# The file is opened with O_NONBLOCK so a planted FIFO does not block the open; it is then
# refused because it is not a regular file.
def read_bytes(root: Path | str, rel: str, most: int = -1) -> bytes | None:
    try:
        with parent_of(root, rel) as (d, name):
            try:
                if _win is not None:
                    fd = _win.open_file(name, dir_fd=d)
                else:
                    fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
                                 | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0), dir_fd=d)
            except FileNotFoundError:
                return None
            try:
                _regular(fd, rel)
                with os.fdopen(fd, "rb", closefd=False) as fh:
                    return fh.read(most)
            finally:
                os.close(fd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise UnsafePath(exc.errno, f"{rel} is a link") from None
        raise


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


# Returns: The first ``most`` bytes of the regular file ``name`` in the folder open as ``fd``.
# Errors: UnsafePath for a link or anything else that is not a regular file (one that would keep
#   the open waiting is not waited for); FileNotFoundError when nothing is there; other OSError.
def read_at(fd: int, name: str, most: int) -> bytes:
    try:
        file = (_win.open_file(name, dir_fd=fd) if _win is not None else os.open(
            name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=fd))
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENXIO):
            raise UnsafePath(exc.errno, f"{name} is a link or not a file") from None
        raise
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
#   (shutil.rmtree with dir_fd; on Windows windows_anchored.rmtree, each entry opened as itself
#   and a reparse point removed as an entry, never gone into). Nothing there is no error.
# Errors: OSError when it cannot be removed.
def remove_at(fd: int, name: str) -> None:
    import shutil

    try:
        st = lstat_at(fd, name)
    except FileNotFoundError:
        return
    if stat.S_ISDIR(st.st_mode):
        if _win is not None:
            _win.rmtree(name, dir_fd=fd)
        else:
            shutil.rmtree(name, dir_fd=fd)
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
