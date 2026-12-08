# tests/support/mounts.py
# Purpose: The mount(2) and mount_setattr(2) helpers the suite's mount-namespace launchers use.
# Used by: tests/support/readguard.py, tests/support/planted_host.py and
#   tests/infra/test_read_guard_listing.py (each imports it after unsharing a mount namespace).
# Standard library only: readguard.py and planted_host.py run with -I -S before anything else.

from __future__ import annotations

import ctypes
import os
import struct

_libc = ctypes.CDLL(None, use_errno=True)

_MS_RDONLY, _MS_NOSUID, _MS_NODEV, _MS_NOEXEC = 1, 2, 4, 8
_MS_REMOUNT, _MS_BIND, _MS_REC = 32, 4096, 16384
_MS_NOATIME, _MS_NODIRATIME, _MS_RELATIME = 1024, 2048, 1 << 21
_SYS_MOUNT_SETATTR = 442          # the same number on every architecture (>= 424)
_AT_FDCWD, _AT_RECURSIVE = -100, 0x8000
_MOUNT_ATTR_RDONLY = 0x1


# Returns (does not raise) an OSError for the last libc call's errno, its message prefixed by what.
def _err(what: str) -> OSError:
    e = ctypes.get_errno()
    return OSError(e, f"{what}: {os.strerror(e)}")


# Returns the mount(2) flags for the nosuid, nodev, noexec and atime settings path's mount
# has (from statvfs), so a read-only remount keeps them: the kernel refuses a remount in
# a user namespace that clears a locked flag.
# Errors: OSError through os.statvfs.
def _keep_flags(path: str) -> int:
    f = os.statvfs(path).f_flag
    out = 0
    for st, ms in ((os.ST_NOSUID, _MS_NOSUID), (os.ST_NODEV, _MS_NODEV),
                   (os.ST_NOEXEC, _MS_NOEXEC), (os.ST_NOATIME, _MS_NOATIME),
                   (os.ST_NODIRATIME, _MS_NODIRATIME), (os.ST_RELATIME, _MS_RELATIME)):
        if f & st:
            out |= ms
    return out


# Makes the mount at path read-only with mount_setattr (AT_RECURSIVE when recursive).
# On a kernel without mount_setattr (ENOSYS, before 5.12) it falls back to a read-only
# bind remount that keeps the mount's other flags; that fallback is not recursive, so
# a mount already inside the folder stays writable there.
# Errors: OSError when the change is refused.
def _read_only(path: str, *, recursive: bool) -> None:
    attr = struct.pack("=QQQQ", _MOUNT_ATTR_RDONLY, 0, 0, 0)
    buf = ctypes.create_string_buffer(attr, len(attr))
    r = _libc.syscall(_SYS_MOUNT_SETATTR, _AT_FDCWD, path.encode(),
                      _AT_RECURSIVE if recursive else 0, buf, ctypes.c_size_t(len(attr)))
    if r == 0:
        return
    if ctypes.get_errno() != 38:        # ENOSYS: a kernel before 5.12
        raise _err(f"making {path} read-only")
    flags = _MS_BIND | _MS_REMOUNT | _MS_RDONLY | _keep_flags(path)
    if _libc.mount(None, path.encode(), None, flags, None) != 0:
        raise _err(f"making {path} read-only")
