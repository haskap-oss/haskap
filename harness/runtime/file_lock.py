# harness/runtime/file_lock.py
# Purpose: Opening and locking files the same way on Linux, macOS and Windows: the os.open flag
#   that refuses to follow a final symbolic link (NOFOLLOW; Windows has no O_NOFOLLOW), and an
#   advisory whole-file lock, ``flock(fd, op)`` with flock's operations (LOCK_SH, LOCK_EX,
#   LOCK_NB, LOCK_UN). On Linux and macOS the lock is fcntl.flock itself. On Windows, where
#   fcntl does not exist, it is LockFileEx on one byte far beyond any file's end: a Windows lock
#   is mandatory for the bytes it covers, so locking a byte no file reaches keeps reads and
#   writes through other handles working, as an advisory flock does (SQLite locks bytes past
#   the data for the same reason).
# Used by: harness.entries.run, harness.entries.broker, harness.entries.ask_person (NOFOLLOW);
#   every module that serialises a shared file across processes and threads (flock:
#   harness.runtime.private_json, harness.subscription.request_ledger, harness.providers.*,
#   harness.record.conversations, scripts/run_tests.py, and the rest that imported fcntl for it).
#
# As with flock, a lock belongs to the open file (Windows: the handle), is released by LOCK_UN
# or when the file is closed, and a second lock on the same file converts the first (on
# Windows by unlocking first, as flock's conversion is not atomic either). LOCK_NB that cannot
# lock raises BlockingIOError, as fcntl.flock does.

from __future__ import annotations

import contextlib
import errno
import functools
import os
import shutil
import stat
import sys

# open() flags that Windows lacks are 0 there. O_BINARY (0 on POSIX) is in every one: without
# it os.open on Windows opens the C runtime's text mode, where os.write turns "\n" into "\r\n"
# and os.read stops at a Ctrl-Z byte.
BINARY = getattr(os, "O_BINARY", 0)
NOFOLLOW = getattr(os, "O_NOFOLLOW", 0) | BINARY
# Windows needs none: every descriptor Python opens there is already not inherited (PEP 446).
CLOEXEC = getattr(os, "O_CLOEXEC", 0) | BINARY


# How long a refused rename is tried again on Windows (replace), and how often; a folder for
# longer (a source tree just written, thousands of files OneDrive or the scanner reads first).
RETRY_SECONDS, DIR_RETRY_SECONDS, RETRY_EVERY = 5.0, 60.0, 0.05


# Renames ``src`` to ``dst``, replacing a file there (os.replace). On Windows a file or folder
#   another process has open (a reader of a JSON file: Python opens files without letting them be
#   renamed over; or OneDrive or the virus scanner looking at what was just written) refuses
#   the rename with access denied for a moment: it is tried again for up to RETRY_SECONDS (a
#   folder DIR_RETRY_SECONDS) before that error is raised. Elsewhere it is os.replace itself.
# Errors: OSError as os.replace.
def replace(src, dst) -> None:
    if sys.platform != "win32":
        os.replace(src, dst)
        return
    import time

    deadline = time.monotonic() + (DIR_RETRY_SECONDS if os.path.isdir(src) else RETRY_SECONDS)
    while True:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(RETRY_EVERY)


# Returns: What ``opened`` (a function opening ``path`` for reading) reads. On Windows a file
#   being replaced (replace, os.replace) cannot be opened for that instant (the rename holds it
#   open to delete it, and Python opens files without sharing that): it is tried again for up
#   to RETRY_SECONDS before that error is raised. Elsewhere it is read once.
def _read(path, opened):
    if sys.platform != "win32":
        with opened() as f:
            return f.read()
    import time

    deadline = time.monotonic() + RETRY_SECONDS
    while True:
        try:
            with opened() as f:
                return f.read()
        except PermissionError:
            if time.monotonic() >= deadline or os.path.isdir(path):
                raise
            time.sleep(RETRY_EVERY)


# Returns: The bytes of the file ``path`` (Path.read_bytes; on Windows tried again while it is
#   being replaced, _read).
# Errors: OSError as Path.read_bytes.
def read_bytes(path) -> bytes:
    return _read(path, lambda: open(path, "rb"))


# Returns: The text of the file ``path`` (Path.read_text; on Windows tried again while it is
#   being replaced, _read).
# Errors: OSError and UnicodeDecodeError as Path.read_text.
def read_text(path, encoding: str = "utf-8", errors: str | None = None) -> str:
    return _read(path, lambda: open(path, encoding=encoding, errors=errors))


# Errors: ``e``, said of ``names`` in folder ``top``: by their whole path, where the system opens one so long.
def _said(e: OSError, top: str, names: list[str]) -> OSError:
    path = os.path.join(top, *names)
    e.filename = path if len(os.fsencode(path)) < 4096 else names[-1]
    return e


# Opens the folder ``name`` in the folder open as ``dir_fd`` (POSIX), never through a link. With ``unlock`` one that a
#   program left so that nobody can list or empty it is its owner's again (mode u+rwx; on a Mac without flags).
# Errors: OSError.
def _open_folder(name: str, dir_fd: int | None, unlock: bool) -> int:
    flags = os.O_RDONLY | os.O_DIRECTORY | NOFOLLOW | os.O_CLOEXEC
    try:
        fd = os.open(name, flags, dir_fd=dir_fd)
    except PermissionError:
        if not unlock:
            raise
        if sys.platform == "linux":
            # (Held without being opened for reading, which its mode does not allow.)
            held = os.open(name, os.O_PATH | os.O_DIRECTORY | NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
            try:
                os.chmod(f"/proc/self/fd/{held}", 0o700)
            finally:
                os.close(held)
        elif stat.S_ISDIR(os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode):
            os.chmod(name, 0o700, dir_fd=dir_fd, follow_symlinks=False)
        fd = os.open(name, flags, dir_fd=dir_fd)
    if unlock:
        with contextlib.suppress(OSError):
            st = os.fstat(fd)
            if getattr(st, "st_flags", 0):
                _clear_flags(fd)
            if st.st_mode & 0o700 != 0o700:
                os.fchmod(fd, stat.S_IMODE(st.st_mode) | 0o700)
    return fd


# A Mac's flags (chflags: locked, never to be changed) taken from ``name`` in the folder open as ``at``, or from that folder.
# Errors: OSError.
def _clear_flags(at: int, name: str = "") -> None:
    if sys.platform == "darwin":
        import fcntl

        path = os.fsdecode(fcntl.fcntl(at, fcntl.F_GETPATH, bytes(1024)).rstrip(b"\0"))
        os.lchflags(os.path.join(path, name) if name else path, 0)


# Removes the file ``name`` from the folder open as ``at``; ``unlock``: one a Mac's flags keep there too. Errors: OSError.
def _unlink(name: str, at: int, unlock: bool) -> None:
    try:
        os.unlink(name, dir_fd=at)
    except PermissionError:
        if not unlock or sys.platform != "darwin":
            raise
        _clear_flags(at, name)
        os.unlink(name, dir_fd=at)


# Removes all that is in the folder open as ``fd`` (POSIX; ``top``: its path, for what is said of it), never following a link.
#   What is gone meanwhile is no error. An agent may have put folders in one another for ever: of those on the way only the
#   names are kept and two are open at a time, the one it is at and the one above (shutil.rmtree keeps the whole path of
#   each, which took gigabytes). One further up is opened again from the one below it, and known by its own number, so that
#   a folder moved meanwhile leads to nothing else. ``unlock``: folders in it that nobody may list or empty go too
#   (_open_folder).
# Errors: OSError for the first thing that cannot be removed; with ``ignore_errors`` none, and the rest is removed.
def empty_folder(fd: int, top: str = "", ignore_errors: bool = False, unlock: bool = False) -> None:
    def number(at: int) -> tuple[int, int]:
        st = os.fstat(at)
        return st.st_dev, st.st_ino

    # Removes the files of the folder open as ``at``. Returns: The names of the folders in it.
    def folders_of(at: int) -> list[str]:
        inside = []
        try:
            with os.scandir(at) as all_:
                entries = list(all_)
        except OSError as e:
            if ignore_errors:
                return []
            raise _said(e, top, [name for name, _, _ in way] or ["."]) from None
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    inside.append(entry.name)
                else:
                    _unlink(entry.name, at, unlock)
            except FileNotFoundError:
                pass
            except OSError as e:
                if not ignore_errors:
                    raise _said(e, top, [*(name for name, _, _ in way), entry.name]) from None
        return inside

    # (Each folder on the way: its name, the number of the one it is in, the folders still to be removed beside it.)
    way: list[tuple[str, tuple[int, int], list[str]]] = []
    at, held = os.dup(fd), None
    try:
        left = folders_of(at)
        while left or way:
            if left:
                name = left.pop()
                try:
                    below = _open_folder(name, at, unlock)
                except OSError as e:
                    if isinstance(e, FileNotFoundError) or ignore_errors:
                        continue
                    raise _said(e, top, [*(n for n, _, _ in way), name]) from None
                if held is not None:
                    os.close(held)
                at, held = below, at
                way.append((name, number(held), left))
                left = folders_of(at)
                continue
            name, above, left = way.pop()
            # (One that lets nobody go into it has no way up either: the one above is still held then.)
            up = held if held is not None else os.open("..", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC, dir_fd=at)
            os.close(at)
            at, held = up, None
            if number(at) != above:
                raise OSError(errno.ESTALE, "a folder was moved while it was removed", name)
            try:
                os.rmdir(name, dir_fd=at)
            except FileNotFoundError:
                pass
            except OSError as e:
                if not ignore_errors:
                    raise _said(e, top, [*(n for n, _, _ in way), name]) from None
    except OSError:
        if not ignore_errors:
            raise
    finally:
        os.close(at)
        if held is not None:
            os.close(held)


# Removes the folder ``name`` in the folder open as ``dir_fd`` with all it holds (POSIX; empty_folder); ``top``: its path, for
#   what is said of it; ``unlock``: empty_folder's, for the folder itself too.
# Errors: empty_folder's; NotADirectoryError, or ELOOP, for what is no folder.
def _rmtree_at(name: str, dir_fd: int | None, top: str, ignore_errors: bool, unlock: bool = False) -> None:
    try:
        fd = _open_folder(name, dir_fd, unlock)
        try:
            empty_folder(fd, top, ignore_errors, unlock)
        finally:
            os.close(fd)
        os.rmdir(name, dir_fd=dir_fd)
    except OSError as e:
        if not ignore_errors:
            e.filename = e.filename or top
            raise


# Removes the folder ``name`` in the folder open as ``dir_fd`` (POSIX). Errors: _rmtree_at's.
def rmtree_at(name: str, dir_fd: int) -> None:
    _rmtree_at(name, dir_fd, name, False)


# Removes the folder ``path`` and everything in it (as shutil.rmtree), ``ignore_errors`` as there.
#   On Windows a read-only file (git keeps its objects read-only) cannot be deleted, which
#   rmtree there reports as access denied: such a file or folder is made writable and
#   removed again; anything else refused stays an error (or is skipped with ignore_errors).
#   ``unlock`` (not on Windows): also folders a program left so that nobody may list or empty them.
def rmtree(path, ignore_errors: bool = False, *, unlock: bool = False) -> None:
    if sys.platform != "win32":
        path = os.fsdecode(path)
        # (As shutil.rmtree says it, for the guard that keeps tests out of the person's own folders: harness.paths.)
        sys.audit("shutil.rmtree", path, None)
        _rmtree_at(path, None, path, ignore_errors, unlock)
        return

    def again(func, p, exc):
        if isinstance(exc, PermissionError) and func in (os.unlink, os.remove, os.rmdir):
            try:
                os.chmod(p, stat.S_IWRITE)
                func(p)
                return
            except OSError:
                pass
        if not ignore_errors:
            raise exc

    shutil.rmtree(path, onexc=again)


# Returns: The kind of folder temporary_folder makes (made when it is first asked for: most who import this make none).
@functools.cache
def _temporary_kind():
    import tempfile

    class Folder(tempfile.TemporaryDirectory):
        # (What TemporaryDirectory calls to remove itself: as it ends, when it is dropped, and when Haskap ends.)
        @classmethod
        def _rmtree(cls, name, ignore_errors=False, repeated=False):
            if sys.platform == "win32":
                super()._rmtree(name, ignore_errors, repeated)
                return
            with contextlib.suppress(FileNotFoundError):
                rmtree(name, ignore_errors, unlock=True)

    return Folder


# Returns: A tempfile.TemporaryDirectory for what a program that is not trusted may write in: it is removed by rmtree, in
#   little memory however deep folders were put in one another there, and with those nobody may open. The arguments are its.
def temporary_folder(prefix: str | None = None, dir=None, ignore_cleanup_errors: bool = False):
    return _temporary_kind()(prefix=prefix, dir=dir, ignore_cleanup_errors=ignore_cleanup_errors)


# Makes folder ``path`` private to this user (os.mkdir's mode 0o700), as Path.mkdir's
# ``parents`` and ``exist_ok`` say. On Windows, Python 3.12.4 and later turn mode 0o700 into an
# access list of the owner, SYSTEM and the Administrators alone that inherits nothing: a
# folder a Windows sandbox is given (its home, harness.platform.windows.windows_jail) would then lose
# the grant it inherits, and a program there could not write in what Haskap makes for it (a
# search hook's questions). So there the folder is made without a mode and inherits its
# folder's list, Haskap's own home's (harness.platform.windows.windows_sandbox.make_owner_only) or the
# person's profile's, both private to them already.
# Errors: OSError, as Path.mkdir.
def mkdir_private(path, *, parents: bool = False, exist_ok: bool = False) -> None:
    from pathlib import Path

    if sys.platform == "win32":
        Path(path).mkdir(parents=parents, exist_ok=exist_ok)
    else:
        Path(path).mkdir(parents=parents, exist_ok=exist_ok, mode=0o700)


# Sets open file ``fd``'s permission bits to ``mode`` (os.fchmod). On Windows there are no
# permission bits to set (Python 3.12 has no os.fchmod there, and 3.13's only toggles the
# read-only flag): a file is as private as the access list it inherits from its folder, the
# person's own (as for harness.runtime.winsock_unix's socket files), so nothing is done.
def fchmod(fd: int, mode: int) -> None:
    if sys.platform != "win32":
        os.fchmod(fd, mode)



# Returns: Up to ``n`` bytes of open file ``fd`` from ``offset``, its position left as it was
#   (os.pread). Windows has no os.pread: ReadFile with the offset in an OVERLAPPED (which moves
#   the position of a handle not opened for overlapped reads), the position then put back. Not
#   atomic there for another thread using the same descriptor's position (an O_APPEND writer
#   does not: its writes go to the end).
# Errors: OSError.
def pread(fd: int, n: int, offset: int) -> bytes:
    if sys.platform != "win32":
        return os.pread(fd, n, offset)
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class _Overlapped(ctypes.Structure):
        _fields_ = [("Internal", ctypes.c_size_t), ("InternalHigh", ctypes.c_size_t),
                    ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD),
                    ("hEvent", wintypes.HANDLE)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                             ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(_Overlapped)]
    buf = ctypes.create_string_buffer(max(n, 0))
    got = wintypes.DWORD(0)
    ov = _Overlapped(0, 0, offset & 0xFFFFFFFF, offset >> 32, None)
    where = os.lseek(fd, 0, os.SEEK_CUR)
    try:
        if n and not k32.ReadFile(msvcrt.get_osfhandle(fd), buf, n, ctypes.byref(got),
                                  ctypes.byref(ov)):
            err = ctypes.get_last_error()
            if err != 38:                # ERROR_HANDLE_EOF: at or past the end, nothing to read
                raise ctypes.WinError(err)
    finally:
        os.lseek(fd, where, os.SEEK_SET)
    return buf.raw[:got.value]


# Writes ``data`` at ``offset`` in the file ``fd`` and leaves its position where it was
#   (os.pwrite); on Windows, which has no pwrite, by seeking there, writing, and seeking back.
# Returns: The number of bytes written.
# Errors: OSError as os.pwrite.
def pwrite(fd: int, data: bytes, offset: int) -> int:
    if sys.platform != "win32":
        return os.pwrite(fd, data, offset)
    where = os.lseek(fd, 0, os.SEEK_CUR)
    try:
        os.lseek(fd, offset, os.SEEK_SET)
        return os.write(fd, data)
    finally:
        os.lseek(fd, where, os.SEEK_SET)


# Returns: The disk space the file ``st`` (an os.stat_result) takes: its allocated blocks; on
#   Windows, which reports none in a stat, its size.
def disk_bytes(st) -> int:
    blocks = getattr(st, "st_blocks", None)
    return int(st.st_size) if blocks is None else int(blocks) * 512


# Fsyncs folder ``path`` so a rename in it is durable. Nothing on Windows: a folder cannot be
# opened or fsynced there, and NTFS journals the rename itself.
# Errors: OSError through os.open or os.fsync.
def fsync_dir(path) -> None:
    if sys.platform == "win32":
        return
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


LOCK_SH, LOCK_EX, LOCK_NB, LOCK_UN = 1, 2, 4, 8

if sys.platform != "win32":
    import fcntl

    # Locks or unlocks ``fd`` (a descriptor, or an object with fileno()) as ``op`` says.
    # Errors: BlockingIOError when LOCK_NB could not lock; OSError otherwise.
    def flock(fd, op: int) -> None:
        fcntl.flock(fd, op)

else:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    # The byte locked: past the end of any real file (NTFS's largest is just under 2**64 bytes
    # in principle, 16 TiB to 256 TiB in practice), so no read or write ever reaches it.
    _OFFSET = 0x7FFF_FFFF_FFFF_FFF0
    _LOCKFILE_FAIL_IMMEDIATELY, _LOCKFILE_EXCLUSIVE_LOCK = 0x1, 0x2
    _ERROR_LOCK_VIOLATION, _ERROR_IO_PENDING, _ERROR_NOT_LOCKED = 33, 997, 158

    class _OVERLAPPED(ctypes.Structure):
        _fields_ = [("Internal", ctypes.c_size_t), ("InternalHigh", ctypes.c_size_t),
                    ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD),
                    ("hEvent", wintypes.HANDLE)]

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.LockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                                wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_OVERLAPPED)]
    _k32.LockFileEx.restype = wintypes.BOOL
    _k32.UnlockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                                  wintypes.DWORD, ctypes.POINTER(_OVERLAPPED)]
    _k32.UnlockFileEx.restype = wintypes.BOOL

    def _overlapped() -> _OVERLAPPED:
        return _OVERLAPPED(0, 0, _OFFSET & 0xFFFF_FFFF, _OFFSET >> 32, None)

    def _handle(fd) -> int:
        return msvcrt.get_osfhandle(fd if isinstance(fd, int) else fd.fileno())

    def _unlock(handle: int) -> bool:
        if _k32.UnlockFileEx(handle, 0, 1, 0, ctypes.byref(_overlapped())):
            return True
        err = ctypes.get_last_error()
        if err != _ERROR_NOT_LOCKED:
            raise ctypes.WinError(err)
        return False

    # Locks or unlocks ``fd`` (a descriptor, or an object with fileno()) as ``op`` says.
    # Errors: BlockingIOError when LOCK_NB could not lock; OSError otherwise; ValueError for
    #   an operation that names neither LOCK_SH, LOCK_EX nor LOCK_UN.
    def flock(fd, op: int) -> None:
        handle = _handle(fd)
        if op & LOCK_UN:
            _unlock(handle)
            return
        if not op & (LOCK_SH | LOCK_EX):
            raise ValueError(f"flock needs LOCK_SH, LOCK_EX or LOCK_UN, not {op!r}")
        _unlock(handle)                     # a lock this file already holds is converted
        flags = _LOCKFILE_EXCLUSIVE_LOCK if op & LOCK_EX else 0
        if op & LOCK_NB:
            flags |= _LOCKFILE_FAIL_IMMEDIATELY
        if _k32.LockFileEx(handle, flags, 0, 1, 0, ctypes.byref(_overlapped())):
            return
        err = ctypes.get_last_error()
        if op & LOCK_NB and err in (_ERROR_LOCK_VIOLATION, _ERROR_IO_PENDING):
            raise BlockingIOError(errno.EWOULDBLOCK, "the file is locked by another holder")
        raise ctypes.WinError(err)
