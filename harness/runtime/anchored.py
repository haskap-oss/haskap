# harness/runtime/anchored.py
# Purpose: Reads, writes and deletes files inside a tree that agent code can change, never through a symlink.
# Used by: harness.checks.efficacy, harness.entries.packs, harness.record.reclaim.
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

from __future__ import annotations

import contextlib
import errno
import os
import stat
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

# Windows has none of the last three (and os.open takes no dir_fd there), so an anchored open
# fails there with the OSError Windows gives for opening a folder, never a weaker open.
_DIR = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0))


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
#   ".." component.
def parts_of(rel: str | PurePosixPath) -> list[str]:
    p = PurePosixPath(rel)
    if p.is_absolute() or any(x in ("", ".", "..") for x in p.parts) or not p.parts:
        raise UnsafePath(errno.EINVAL, f"not a relative path inside the tree: {rel}")
    return list(p.parts)


# Opens root as the anchor directory (O_NOFOLLOW | O_DIRECTORY, close-on-exec).
# Returns: The directory descriptor; the caller closes it.
# Errors: UnsafePath when root's last component is a symlink or not a directory; other
#   OSError (for example FileNotFoundError) through os.open.
def open_anchor(root: Path | str) -> int:
    try:
        return os.open(root, _DIR | getattr(os, "O_BINARY", 0))
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise UnsafePath(exc.errno, f"{root} is not a directory") from None
        raise


# Opens the directory name inside the directory descriptor fd, never through a symlink.
# Inputs: create makes a missing directory (mode 0755 less the umask).
# Returns: A new directory descriptor; the caller closes it.
# Errors: UnsafePath for a symlink or non-directory; FileNotFoundError when name is missing
#   and create is false; other OSError through os.open or os.mkdir.
# Side effects: With create, may make the directory. A directory made concurrently by
#   someone else is accepted only if it is still a real directory when reopened.
def descend(fd: int, name: str, *, create: bool = False) -> int:
    try:
        return os.open(name, _DIR | getattr(os, "O_BINARY", 0), dir_fd=fd)
    except FileNotFoundError:
        if not create:
            raise
        with contextlib.suppress(FileExistsError):
            os.mkdir(name, 0o755, dir_fd=fd)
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


# Reads a file inside root without following a symlink.
# Returns: The file's bytes, or None when the file, a parent or the anchor is missing.
# Errors: UnsafePath for a symlink anywhere on the path (including the file), an entry that
#   is not a regular file, or an invalid rel; other OSError through os.open or read.
# The file is opened with O_NONBLOCK so a planted FIFO does not block the open; it is then
# refused because it is not a regular file.
def read_bytes(root: Path | str, rel: str) -> bytes | None:
    try:
        with parent_of(root, rel) as (d, name):
            try:
                fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
                             | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0), dir_fd=d)
            except FileNotFoundError:
                return None
            try:
                _regular(fd, rel)
                with os.fdopen(fd, "rb", closefd=False) as fh:
                    return fh.read()
            finally:
                os.close(fd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise UnsafePath(exc.errno, f"{rel} is a link") from None
        raise


# Replaces a file's content inside root with data, creating missing parents.
# Inputs: mode applies only to a file created here (less the umask).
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
            os.unlink(name, dir_fd=d)
    except FileNotFoundError:
        return
