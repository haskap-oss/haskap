# harness/runtime/windows_anchored.py
# Purpose: The Windows form of harness.runtime.anchored's opens relative to a held folder: a folder
#   opened, a file opened for reading or writing, a folder made and an entry removed, each by its
#   name inside a folder the caller holds open, never through a link, with the errors os.open,
#   os.mkdir and os.unlink give on Linux for the same refusal.
# Used by: harness.runtime.anchored (on Windows only); tests/runtime/test_anchored.py.
#
# Windows has no dir_fd and no O_NOFOLLOW or O_DIRECTORY. Its own kernel call has their match:
# NtCreateFile with a handle of the folder (RootDirectory) and one name in it opens that entry of
# that folder, whatever the folder's path now is, and FILE_OPEN_REPARSE_POINT opens a reparse
# point (a symbolic link, a junction, a mount point, anything a filter redirects) as itself instead
# of following it. Every entry opened is looked at through its own handle (FileAttributeTagInfo):
# a reparse point is refused with ELOOP, as O_NOFOLLOW refuses a symlink, and one that must be a
# folder and is not with ENOTDIR, as O_DIRECTORY does. A folder reached is also checked to be
# where it was asked for: the folder Windows names its handle (GetFinalPathNameByHandleW, the
# volume's own path, no drive letter, short name or case of the caller's) is the child of the
# one held. Each handle is shared for reading and writing but not for deleting, so while it is
# held nobody can rename, delete or swap that folder or file; the caller holds every folder of
# the way until its operation on the last entry is done. The handles are wrapped in C runtime
# descriptors (msvcrt.open_osfhandle, binary), so os.close, os.fstat, os.write, os.ftruncate and
# os.fdopen work on them as on Linux.
#
# Names are single components (harness.runtime.anchored.parts_of): one with a backslash, a
# colon (an alternate data stream) or a NUL is refused with EINVAL. A name is matched
# case-insensitively, as everywhere on Windows; it cannot reach out of the folder held either way.
#
# Beside those, what a tree a jail can change needs kept up (harness.entries.packs' checkout,
# through harness.runtime.anchored): an entry looked at as itself (lstat: a reparse point is a
# link, S_IFLNK, whatever it points to), a held folder's names listed through its own handle
# (listdir), a folder removed with all it holds (rmtree: each entry opened as itself by its
# name in the folder held, a reparse point removed as an entry, never gone into), a new file
# made only where nothing is (create_file), a file's times set through its handle (set_times),
# and a junction made by its name in a held folder (junction: a folder made there, then its
# reparse point set through its own handle), Windows' folder link an ordinary user may make.

from __future__ import annotations

import contextlib
import ctypes
import errno
import os
import sys
import threading
from ctypes import wintypes

# (So the module imports anywhere; it is called only on Windows.)
if sys.platform == "win32":
    import msvcrt

_DELETE, _SYNCHRONIZE = 0x00010000, 0x00100000
_FILE_LIST_DIRECTORY, _FILE_TRAVERSE, _FILE_READ_ATTRIBUTES = 0x0001, 0x0020, 0x0080
_FILE_GENERIC_READ, _FILE_GENERIC_WRITE = 0x00120089, 0x00120116
# What a folder of the way is opened with: enough to open names in it and to look at it.
_FOLDER_ACCESS = _FILE_LIST_DIRECTORY | _FILE_TRAVERSE | _FILE_READ_ATTRIBUTES | _SYNCHRONIZE
# Readers and writers may share what is held; nobody may delete or rename it meanwhile.
_SHARE_READ_WRITE, _SHARE_ALL = 0x1 | 0x2, 0x1 | 0x2 | 0x4
_FILE_OPEN, _FILE_CREATE, _FILE_OPEN_IF = 1, 2, 3
_FILE_DIRECTORY_FILE, _FILE_SYNCHRONOUS_IO_NONALERT = 0x00000001, 0x00000020
_FILE_WRITE_ATTRIBUTES = 0x0100
_FILE_OPEN_REPARSE_POINT = 0x00200000
_OBJ_CASE_INSENSITIVE = 0x40
_FILE_ATTRIBUTE_READONLY, _FILE_ATTRIBUTE_DIRECTORY = 0x0001, 0x0010
_FILE_ATTRIBUTE_NORMAL, _FILE_ATTRIBUTE_REPARSE_POINT = 0x0080, 0x0400
_OPEN_EXISTING = 3
_FILE_FLAG_BACKUP_SEMANTICS, _FILE_FLAG_OPEN_REPARSE_POINT = 0x02000000, 0x00200000
_INVALID_HANDLE = wintypes.HANDLE(-1).value
_VOLUME_NAME_NT = 0x2
# FILE_INFO_BY_HANDLE_CLASS values.
_FileAttributeTagInfo, _FileDispositionInfo, _FileDispositionInfoEx = 9, 4, 21
_FileBasicInfo, _FileFullDirectoryInfo, _FileFullDirectoryRestartInfo = 0, 14, 15
# What GetFileInformationByHandleEx answers once a folder's listing is done.
_ERROR_NO_MORE_FILES = 18
# A junction's reparse point (IO_REPARSE_TAG_MOUNT_POINT), and the control code that sets one.
_IO_REPARSE_TAG_MOUNT_POINT, _FSCTL_SET_REPARSE_POINT = 0xA0000003, 0x000900A4
# Windows' times count 100 ns from 1601; Python's, nanoseconds from 1970.
_EPOCH_AS_FILETIME = 116444736000000000
# FILE_DISPOSITION_FLAG_DELETE | POSIX_SEMANTICS | IGNORE_READONLY_ATTRIBUTE: the name goes at
# once, as unlink's does, and a read-only file goes too, as on Linux.
_DISPOSE = 0x1 | 0x2 | 0x10
# What a file system without POSIX deletion (FAT, exFAT) answers FileDispositionInfoEx with.
_ERROR_INVALID_PARAMETER, _ERROR_NOT_SUPPORTED = 87, 50


class _UnicodeString(ctypes.Structure):
    _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT),
                ("Buffer", wintypes.LPWSTR)]


class _ObjectAttributes(ctypes.Structure):
    _fields_ = [("Length", wintypes.ULONG), ("RootDirectory", wintypes.HANDLE),
                ("ObjectName", ctypes.POINTER(_UnicodeString)), ("Attributes", wintypes.ULONG),
                ("SecurityDescriptor", wintypes.LPVOID),
                ("SecurityQualityOfService", wintypes.LPVOID)]


class _IoStatusBlock(ctypes.Structure):
    _fields_ = [("Status", wintypes.LPVOID), ("Information", ctypes.c_size_t)]


class _AttributeTagInfo(ctypes.Structure):
    _fields_ = [("FileAttributes", wintypes.DWORD), ("ReparseTag", wintypes.DWORD)]


# FILE_BASIC_INFO: a time of 0 is left as it is.
class _BasicInfo(ctypes.Structure):
    _fields_ = [("CreationTime", ctypes.c_longlong), ("LastAccessTime", ctypes.c_longlong),
                ("LastWriteTime", ctypes.c_longlong), ("ChangeTime", ctypes.c_longlong),
                ("FileAttributes", wintypes.DWORD)]


# BY_HANDLE_FILE_INFORMATION (its FILETIMEs on 4-byte boundaries: packed so).
class _HandleInfo(ctypes.Structure):
    _pack_ = 4
    _fields_ = [("dwFileAttributes", wintypes.DWORD), ("ftCreationTime", ctypes.c_ulonglong),
                ("ftLastAccessTime", ctypes.c_ulonglong), ("ftLastWriteTime", ctypes.c_ulonglong),
                ("dwVolumeSerialNumber", wintypes.DWORD), ("nFileSizeHigh", wintypes.DWORD),
                ("nFileSizeLow", wintypes.DWORD), ("nNumberOfLinks", wintypes.DWORD),
                ("nFileIndexHigh", wintypes.DWORD), ("nFileIndexLow", wintypes.DWORD)]


_API = None
_API_LOCK = threading.Lock()


# Returns: kernel32's and ntdll's functions used here, typed for 64-bit Windows (made once).
def _api():
    global _API
    with _API_LOCK:
        if _API is None:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            nt = ctypes.WinDLL("ntdll")
            k32.CreateFileW.restype = wintypes.HANDLE
            k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                        wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                        wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.GetFileInformationByHandleEx.restype = wintypes.BOOL
            k32.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                         wintypes.LPVOID, wintypes.DWORD]
            k32.SetFileInformationByHandle.restype = wintypes.BOOL
            k32.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                       wintypes.LPVOID, wintypes.DWORD]
            k32.GetFinalPathNameByHandleW.restype = wintypes.DWORD
            k32.GetFinalPathNameByHandleW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR,
                                                      wintypes.DWORD, wintypes.DWORD]
            nt.NtCreateFile.restype = ctypes.c_long
            nt.NtCreateFile.argtypes = [
                ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD,
                ctypes.POINTER(_ObjectAttributes), ctypes.POINTER(_IoStatusBlock),
                wintypes.LPVOID, wintypes.ULONG, wintypes.ULONG, wintypes.ULONG,
                wintypes.ULONG, wintypes.LPVOID, wintypes.ULONG]
            k32.GetFileInformationByHandle.restype = wintypes.BOOL
            k32.GetFileInformationByHandle.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
            k32.DeviceIoControl.restype = wintypes.BOOL
            k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID,
                                            wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                            ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
            nt.RtlNtStatusToDosError.restype = wintypes.ULONG
            nt.RtlNtStatusToDosError.argtypes = [wintypes.ULONG]
            _API = (k32, nt)
    return _API


# Returns: The OSError Python gives for the Windows error ``code`` (FileNotFoundError for a
#   missing name, FileExistsError, PermissionError and so on), naming ``name``.
def _error(code: int, name) -> OSError:
    return OSError(0, ctypes.FormatError(code), os.fspath(name), code)


# Raises EINVAL unless ``name`` is one plain name: no backslash (a way into a subfolder that would
#   follow links on it), no colon (a file's alternate data stream) and no NUL.
def _one_name(name: str) -> None:
    if not name or any(c in name for c in "\\:\0"):
        raise OSError(errno.EINVAL, "not a single name in a folder", name)


# Opens ``name`` in the folder held by the descriptor ``dir_fd`` with NtCreateFile, never
#   following a reparse point there (FILE_OPEN_REPARSE_POINT).
# Inputs: access, share, disposition and options as NtCreateFile takes them (options gain
#   FILE_OPEN_REPARSE_POINT and FILE_SYNCHRONOUS_IO_NONALERT); attributes for an entry made.
# Returns: The new handle; the caller closes it.
# Errors: OSError (EINVAL for a name that is not one name; else as Windows refuses, for example
#   FileNotFoundError or FileExistsError).
def _open_in(dir_fd: int, name: str, access: int, share: int, disposition: int,
             options: int = 0, attributes: int = _FILE_ATTRIBUTE_NORMAL) -> int:
    return _open_at(msvcrt.get_osfhandle(dir_fd), name, access, share, disposition, options,
                    attributes)


# Opens ``name`` in the folder held by the handle ``root`` as _open_in does (rmtree's folders,
#   held by handles of their own, not descriptors).
# Returns: The new handle; the caller closes it.
# Errors: OSError as _open_in.
def _open_at(root: int, name: str, access: int, share: int, disposition: int,
             options: int = 0, attributes: int = _FILE_ATTRIBUTE_NORMAL) -> int:
    _one_name(name)
    _k32, nt = _api()
    buf = ctypes.create_unicode_buffer(name)
    n = 2 * len(name)
    text = _UnicodeString(n, n + 2, ctypes.cast(buf, wintypes.LPWSTR))
    oa = _ObjectAttributes(ctypes.sizeof(_ObjectAttributes), root,
                           ctypes.pointer(text), _OBJ_CASE_INSENSITIVE, None, None)
    out, iosb = wintypes.HANDLE(), _IoStatusBlock()
    status = nt.NtCreateFile(ctypes.byref(out), access, ctypes.byref(oa), ctypes.byref(iosb),
                             None, attributes, share, disposition,
                             options | _FILE_OPEN_REPARSE_POINT | _FILE_SYNCHRONOUS_IO_NONALERT,
                             None, 0)
    if status < 0:
        raise _error(nt.RtlNtStatusToDosError(status & 0xFFFFFFFF), name)
    return int(out.value)


# Returns: The attributes of what ``handle`` is open on (FILE_ATTRIBUTE_*).
# Errors: OSError when Windows refuses.
def _attributes(handle: int, name) -> int:
    info = _AttributeTagInfo()
    if not _api()[0].GetFileInformationByHandleEx(handle, _FileAttributeTagInfo,
                                                    ctypes.byref(info), ctypes.sizeof(info)):
        raise _error(ctypes.get_last_error(), name)
    return info.FileAttributes


# Returns: The path Windows gives what ``handle`` is open on: the volume's own device path
#   (\Device\HarddiskVolume3\...), its names as they are written on the disk, no trailing
#   backslash.
# Errors: OSError when Windows refuses.
def _final(handle: int, name) -> str:
    buf = ctypes.create_unicode_buffer(32768)
    n = _api()[0].GetFinalPathNameByHandleW(handle, buf, len(buf), _VOLUME_NAME_NT)
    if not n or n >= len(buf):
        raise _error(ctypes.get_last_error(), name)
    return buf.value.rstrip("\\")


# Closes ``handle`` (a handle not yet given to a descriptor).
def _close(handle: int) -> None:
    _api()[0].CloseHandle(handle)


# Returns: A C runtime descriptor that owns ``handle`` (binary: no newline is changed); the
#   handle is closed when that cannot be made.
# Errors: OSError from msvcrt.open_osfhandle.
def _descriptor(handle: int, flags: int) -> int:
    try:
        return msvcrt.open_osfhandle(handle, flags)
    except BaseException:
        _close(handle)
        raise


# Opens a folder: ``path`` itself (CreateFileW, its last component not followed) without
#   dir_fd, else the folder ``path`` inside the folder held by ``dir_fd``.
# Returns: A descriptor of the folder, held so it cannot be renamed or deleted; the caller
#   closes it.
# Errors: OSError ELOOP when it is a reparse point, or (with dir_fd) when Windows places it
#   anywhere but in the held folder; ENOTDIR when it is not a folder; EINVAL for a name that is
#   not one name; else as Windows refuses (FileNotFoundError for a missing one).
def open_dir(path, *, dir_fd: int | None = None) -> int:
    k32, _nt = _api()
    if dir_fd is None:
        handle = k32.CreateFileW(os.fspath(path), _FOLDER_ACCESS, _SHARE_READ_WRITE, None,
                                 _OPEN_EXISTING,
                                 _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT,
                                 None)
        if handle in (None, _INVALID_HANDLE):
            raise _error(ctypes.get_last_error(), path)
    else:
        handle = _open_in(dir_fd, path, _FOLDER_ACCESS, _SHARE_READ_WRITE, _FILE_OPEN)
    try:
        attrs = _attributes(handle, path)
        if attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
            raise OSError(errno.ELOOP, "a link or other reparse point", os.fspath(path))
        if not attrs & _FILE_ATTRIBUTE_DIRECTORY:
            raise OSError(errno.ENOTDIR, "not a folder", os.fspath(path))
        if dir_fd is not None:
            parent = msvcrt.get_osfhandle(dir_fd)
            if _final(handle, path).rpartition("\\")[0] != _final(parent, path):
                raise OSError(errno.ELOOP, "not where it was asked for", path)
    except BaseException:
        _close(handle)
        raise
    return _descriptor(handle, os.O_RDONLY)


# Makes the folder ``name`` inside the folder held by ``dir_fd`` (``mode`` is unused: a new
#   folder takes its access list from the one it is in).
# Errors: FileExistsError when anything is there already (a link included, which is not
#   followed); EINVAL for a name that is not one name; else as Windows refuses.
def mkdir(name: str, mode: int = 0o777, *, dir_fd: int) -> None:
    del mode
    _close(_open_in(dir_fd, name, _FOLDER_ACCESS, _SHARE_READ_WRITE, _FILE_CREATE,
                    _FILE_DIRECTORY_FILE))


# Opens the file ``name`` inside the folder held by ``dir_fd``, never following a reparse point:
#   for reading, or with ``write`` for writing (made when missing, read-only when ``mode`` has
#   no owner write bit, as os.open makes it on Windows; never truncated here).
# Returns: A descriptor of it, held so it cannot be renamed or deleted; the caller closes it
#   and checks it is a regular file (a folder opened for reading is returned, as O_RDONLY
#   opens one on Linux).
# Errors: OSError ELOOP when it is a reparse point; IsADirectoryError (EISDIR) for a folder
#   opened for writing; EINVAL for a name that is not one name; else as Windows refuses.
def open_file(name: str, *, dir_fd: int, write: bool = False, mode: int = 0o644) -> int:
    if write:
        attributes = _FILE_ATTRIBUTE_NORMAL if mode & 0o200 else _FILE_ATTRIBUTE_READONLY
        handle = _open_in(dir_fd, name, _FILE_GENERIC_WRITE | _FILE_READ_ATTRIBUTES,
                          _SHARE_READ_WRITE, _FILE_OPEN_IF, attributes=attributes)
    else:
        handle = _open_in(dir_fd, name, _FILE_GENERIC_READ, _SHARE_READ_WRITE, _FILE_OPEN)
    try:
        attrs = _attributes(handle, name)
        if attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
            raise OSError(errno.ELOOP, "a link or other reparse point", name)
        if write and attrs & _FILE_ATTRIBUTE_DIRECTORY:
            raise IsADirectoryError(errno.EISDIR, "a folder", name)
    except BaseException:
        _close(handle)
        raise
    return _descriptor(handle, os.O_WRONLY if write else os.O_RDONLY)


# Removes the entry ``name`` inside the folder held by ``dir_fd``: a file, or a link or other
#   reparse point itself (a junction too), never what it points to.
# Errors: FileNotFoundError when nothing is there; IsADirectoryError (EISDIR) for a folder, as
#   unlink refuses one on Linux; EINVAL for a name that is not one name; else as Windows refuses
#   (PermissionError while another program has it open without letting it be deleted).
def unlink(name: str, *, dir_fd: int) -> None:
    _unlink_at(msvcrt.get_osfhandle(dir_fd), name)


# Removes the entry ``name`` in the folder held by the handle ``root`` as unlink does.
# Errors: OSError as unlink.
def _unlink_at(root: int, name: str) -> None:
    handle = _open_at(root, name, _DELETE | _FILE_READ_ATTRIBUTES | _SYNCHRONIZE, _SHARE_ALL,
                      _FILE_OPEN)
    try:
        attrs = _attributes(handle, name)
        if attrs & _FILE_ATTRIBUTE_DIRECTORY and not attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
            raise IsADirectoryError(errno.EISDIR, "a folder", name)
        _dispose(handle, name)
    finally:
        _close(handle)


# Deletes what ``handle`` (opened with DELETE) is open on: its name goes at once (POSIX
#   semantics, a read-only one too), or when the handle closes on a file system without them.
# Errors: OSError when Windows refuses (a folder not empty: OSError ENOTEMPTY's Windows error).
def _dispose(handle: int, name) -> None:
    k32, _nt = _api()
    flags = wintypes.DWORD(_DISPOSE)
    if k32.SetFileInformationByHandle(handle, _FileDispositionInfoEx, ctypes.byref(flags),
                                      ctypes.sizeof(flags)):
        return
    err = ctypes.get_last_error()
    if err not in (_ERROR_INVALID_PARAMETER, _ERROR_NOT_SUPPORTED):
        raise _error(err, name)
    # A file system without POSIX deletion: the name goes when this handle closes.
    delete = ctypes.c_ubyte(1)
    if not k32.SetFileInformationByHandle(handle, _FileDispositionInfo, ctypes.byref(delete),
                                          ctypes.sizeof(delete)):
        raise _error(ctypes.get_last_error(), name)


# Returns: Python's nanoseconds from 1970 for Windows' ``filetime`` (100 ns from 1601).
def _ns(filetime: int) -> int:
    return (int(filetime) - _EPOCH_AS_FILETIME) * 100


# Returns: The os.stat_result of the entry ``name`` inside the folder held by ``dir_fd``, looked
#   at through a handle of its own, never followed: a reparse point (a symbolic link, a
#   junction, a mount point) is S_IFLNK, a folder S_IFDIR, anything else S_IFREG (its write bits
#   off when it is read-only); its size, links, times and file index as Windows gives them.
# Errors: FileNotFoundError when nothing is there; EINVAL for a name that is not one name; else
#   as Windows refuses.
def lstat(name: str, *, dir_fd: int) -> os.stat_result:
    import stat as st

    handle = _open_in(dir_fd, name, _FILE_READ_ATTRIBUTES | _SYNCHRONIZE, _SHARE_ALL, _FILE_OPEN)
    try:
        info = _HandleInfo()
        if not _api()[0].GetFileInformationByHandle(handle, ctypes.byref(info)):
            raise _error(ctypes.get_last_error(), name)
    finally:
        _close(handle)
    attrs = info.dwFileAttributes
    if attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
        mode = st.S_IFLNK | 0o777
    elif attrs & _FILE_ATTRIBUTE_DIRECTORY:
        mode = st.S_IFDIR | 0o777
    else:
        mode = st.S_IFREG | (0o444 if attrs & _FILE_ATTRIBUTE_READONLY else 0o666)
    times = [_ns(t) for t in (info.ftLastAccessTime, info.ftLastWriteTime, info.ftCreationTime)]
    return os.stat_result((mode, (info.nFileIndexHigh << 32) | info.nFileIndexLow,
                           info.dwVolumeSerialNumber, info.nNumberOfLinks, 0, 0,
                           (info.nFileSizeHigh << 32) | info.nFileSizeLow,
                           *(t // 10**9 for t in times), *(t / 1e9 for t in times), *times))


# Returns: [(name, its FILE_ATTRIBUTE_* as listed)] of every entry of the folder held by the
#   handle ``folder`` (not "." or ".."), read through that handle (FileFullDirectoryInfo), not
#   by any path.
# Errors: OSError when Windows refuses.
def _list(folder: int, name) -> list[tuple[str, int]]:
    k32, _nt = _api()
    out: list[tuple[str, int]] = []
    buf = ctypes.create_string_buffer(64 * 1024)
    kind = _FileFullDirectoryRestartInfo
    while True:
        if not k32.GetFileInformationByHandleEx(folder, kind, buf, len(buf)):
            err = ctypes.get_last_error()
            if err == _ERROR_NO_MORE_FILES:
                return out
            raise _error(err, name)
        kind = _FileFullDirectoryInfo
        at = 0
        while True:
            # (FILE_FULL_DIR_INFO: NextEntryOffset at 0, FileAttributes at 56,
            # FileNameLength at 60, FileName at 68.)
            nxt = int.from_bytes(buf.raw[at:at + 4], "little")
            attrs = int.from_bytes(buf.raw[at + 56:at + 60], "little")
            size = int.from_bytes(buf.raw[at + 60:at + 64], "little")
            entry = buf.raw[at + 68:at + 68 + size].decode("utf-16-le")
            if entry not in (".", ".."):
                out.append((entry, attrs))
            if not nxt:
                break
            at += nxt


# Returns: The names in the folder held by ``dir_fd``, read through its handle (os.listdir).
# Errors: OSError when Windows refuses.
def listdir(dir_fd: int) -> list[str]:
    return [n for n, _a in _list(msvcrt.get_osfhandle(dir_fd), dir_fd)]


# Removes the folder ``name`` inside the folder held by ``dir_fd`` with all it holds, as
#   shutil.rmtree with dir_fd does on Linux: each folder held (by a handle that may delete it,
#   shared with no other deleter) while its entries, each opened by its name inside it as itself,
#   are removed: a file, or a reparse point (a link, a junction) as an entry, never gone into;
#   a folder the same way, then the folder itself.
# Errors: OSError ELOOP when ``name`` itself is a reparse point (shutil.rmtree refuses a link),
#   ENOTDIR when it is not a folder; FileNotFoundError when nothing is there; else as Windows
#   refuses (a file another program holds without letting it be deleted).
def rmtree(name: str, *, dir_fd: int) -> None:
    _rmtree_at(msvcrt.get_osfhandle(dir_fd), name, top=True)


# Removes ``name`` in the folder held by the handle ``root``, as rmtree does (``top``: refused
#   when a reparse point or not a folder; below it, such an entry is removed as an entry).
# Errors: OSError as rmtree.
def _rmtree_at(root: int, name: str, top: bool = False) -> None:
    handle = _open_at(root, name, _FOLDER_ACCESS | _DELETE, _SHARE_READ_WRITE, _FILE_OPEN)
    try:
        attrs = _attributes(handle, name)
        if attrs & _FILE_ATTRIBUTE_REPARSE_POINT or not attrs & _FILE_ATTRIBUTE_DIRECTORY:
            if top:
                raise OSError(errno.ELOOP if attrs & _FILE_ATTRIBUTE_REPARSE_POINT
                              else errno.ENOTDIR, "not a folder of its own", name)
            _dispose(handle, name)
            return
        for child, _listed in _list(handle, name):
            # (What it is now is decided by its own handle, whatever the listing said.)
            child_handle = _open_at(handle, child, _FILE_READ_ATTRIBUTES | _SYNCHRONIZE,
                                    _SHARE_ALL, _FILE_OPEN)
            try:
                kind = _attributes(child_handle, child)
            finally:
                _close(child_handle)
            if kind & _FILE_ATTRIBUTE_DIRECTORY and not kind & _FILE_ATTRIBUTE_REPARSE_POINT:
                _rmtree_at(handle, child)
            else:
                _unlink_at(handle, child)
        _dispose(handle, name)
    finally:
        _close(handle)


# Makes the new file ``name`` inside the folder held by ``dir_fd`` for writing, only where
#   nothing is (O_CREAT | O_EXCL: a link or anything else there refused, never written
#   through); read-only when ``mode`` has no owner write bit.
# Returns: A descriptor of it; the caller closes it.
# Errors: FileExistsError when anything is there; EINVAL for a name that is not one name; else
#   as Windows refuses.
def create_file(name: str, *, dir_fd: int, mode: int = 0o600) -> int:
    attributes = _FILE_ATTRIBUTE_NORMAL if mode & 0o200 else _FILE_ATTRIBUTE_READONLY
    # (FILE_CREATE alone: whatever is there, a junction or a folder too, is a name collision,
    # FileExistsError; FILE_NON_DIRECTORY_FILE would answer a folder there with access denied.)
    handle = _open_in(dir_fd, name, _FILE_GENERIC_WRITE | _FILE_READ_ATTRIBUTES,
                      _SHARE_READ_WRITE, _FILE_CREATE, attributes=attributes)
    return _descriptor(handle, os.O_WRONLY)


# Sets the access and modification times of the file open as ``fd`` (opened for writing:
#   create_file, open_file with write) to ``atime_ns`` and ``mtime_ns`` (os.utime's ns),
#   through its handle (FileBasicInfo; its other times and attributes left as they are).
# Errors: OSError when Windows refuses.
def set_times(fd: int, atime_ns: int, mtime_ns: int) -> None:
    info = _BasicInfo(0, atime_ns // 100 + _EPOCH_AS_FILETIME,
                      mtime_ns // 100 + _EPOCH_AS_FILETIME, 0, 0)
    if not _api()[0].SetFileInformationByHandle(msvcrt.get_osfhandle(fd), _FileBasicInfo,
                                                ctypes.byref(info), ctypes.sizeof(info)):
        raise _error(ctypes.get_last_error(), fd)


# Makes ``name`` inside the folder held by ``dir_fd`` a junction to the folder ``target`` (an
#   absolute path): a new folder made there (nothing else may be there), then its reparse point
#   set through its own handle (FSCTL_SET_REPARSE_POINT, IO_REPARSE_TAG_MOUNT_POINT), as an
#   ordinary user may, needing no right to make links. The folder made is removed again when its
#   reparse point cannot be set.
# Errors: FileExistsError when anything is there; ValueError for a target that is not an
#   absolute path of a drive; else as Windows refuses.
def junction(name: str, target: str, *, dir_fd: int) -> None:
    import struct

    full = os.path.abspath(target)
    full = full.removeprefix("\\\\?\\")
    if not (len(full) >= 3 and full[1:3] == ":\\"):
        raise ValueError(f"a junction's target is a folder's absolute path on a drive: {target}")
    sub = ("\\??\\" + full).encode("utf-16-le")
    shown = full.encode("utf-16-le")
    names = sub + b"\0\0" + shown + b"\0\0"
    data = struct.pack("<HHHH", 0, len(sub), len(sub) + 2, len(shown)) + names
    buf = struct.pack("<IHH", _IO_REPARSE_TAG_MOUNT_POINT, len(data), 0) + data
    handle = _open_in(dir_fd, name, _FILE_GENERIC_WRITE | _DELETE | _FILE_READ_ATTRIBUTES,
                      _SHARE_READ_WRITE, _FILE_CREATE, _FILE_DIRECTORY_FILE)
    try:
        got = wintypes.DWORD(0)
        if not _api()[0].DeviceIoControl(handle, _FSCTL_SET_REPARSE_POINT, buf, len(buf), None,
                                         0, ctypes.byref(got), None):
            err = ctypes.get_last_error()
            with contextlib.suppress(OSError):
                _dispose(handle, name)
            raise _error(err, name)
    finally:
        _close(handle)
