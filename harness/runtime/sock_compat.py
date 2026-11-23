# harness/runtime/sock_compat.py
# Purpose: Listen on an owner-only Unix socket path the same way on Linux/macOS (umask 0o177
#   around bind) and Windows (winsock_unix, where the file's ACL is the user's own).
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
    old = os.umask(0o177)
    try:
        srv.bind(path)
    finally:
        os.umask(old)
    srv.listen(backlog)
    return srv
