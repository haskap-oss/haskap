# harness/runtime/sock_compat.py
# Purpose: Listen on an owner-only Unix socket path the same way on Linux/macOS (bound in a
#   private folder beside it, made owner-only there, then renamed into place: bind_private) and
#   Windows (winsock_unix, where the file's ACL is the user's own). The process's umask is never
#   changed: it is the whole process's, so a folder another thread made meanwhile would have
#   lost its owner's execute bit.
# Used by: harness.entries.risk_service, meter_service, ask_person, harness.runtime.proxy_socket.

from __future__ import annotations

import os
import socket
import sys


# Returns: a listening socket at path, bound with mode 0600 (POSIX) or via winsock_unix (Windows).
# Errors: OSError as bind / listen.
def listen_private(path: str, backlog: int) -> socket.socket:
    if sys.platform == "win32":
        from harness.runtime import winsock_unix
        return winsock_unix.unix_listen(path, backlog)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    bind_private(srv, path)
    srv.listen(backlog)
    return srv


# Binds Unix socket ``srv`` at ``path`` with mode 0600, never reachable by anyone else on the
#   way: bound inside a fresh folder of its own beside ``path`` (mode 0700), made 0600 there,
#   then renamed to ``path`` (the same file system, so the bound socket keeps working).
# Errors: OSError as bind, chmod or rename.
def bind_private(srv: socket.socket, path: str) -> None:
    import errno
    import tempfile

    # (As a bind at ``path`` itself would, one where something already is fails.)
    if os.path.lexists(path):
        raise OSError(errno.EADDRINUSE, os.strerror(errno.EADDRINUSE), path)
    where = tempfile.mkdtemp(prefix=".hxsock-", dir=os.path.dirname(os.path.abspath(path)))
    fd = None
    try:
        inner = os.path.join(where, "s")
        if len(os.fsencode(inner)) > 100 and os.path.isdir("/proc/self/fd"):
            # A path near the socket's length limit (107 bytes on Linux): bound through the
            # folder's own descriptor, a short path to the same place.
            fd = os.open(where, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_BINARY", 0))
            inner = f"/proc/self/fd/{fd}/s"
        srv.bind(inner)
        os.chmod(inner, 0o600)
        os.rename(inner, path)
    finally:
        if fd is not None:
            os.close(fd)
        try:
            os.rmdir(where)
        except OSError:
            pass
