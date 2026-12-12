# harness/subscription/mcp_bridge.py
# Purpose: Standalone stdio-to-unix-socket bridge that joins a plan runtime to the run's Haskap tool server.
# Used by: copied into the runtime's home and started as an MCP server with ``python3 -I`` by the runtime
#   that harness.subscription.codex_runtime, claude_runtime and kimi_runtime configure.
# Each plan runtime (Codex, Claude Code, the Kimi Code CLI) starts MCP servers as
# child processes and talks to them on stdio. Haskap's tools are served on a unix
# socket (an entry's plan turn: harness.entries.rehost_tools). This
# program, started by the runtime outside the run's sandbox, copies bytes both
# ways and does nothing else: it reads no file, opens no other connection and
# passes nothing of its environment on. Usage: ``python3 -I mcp_bridge.py SOCKET``.
# Standard library only, so it runs without the harness being importable.

from __future__ import annotations

import os
import socket
import stat
import sys
import threading

# Windows' form of starting the bridge through ``env -i``: its first argument, before SOCKET.
FORGET = "--forget-environment"


# Windows: replaces this process's environment with only what Windows needs (SystemRoot), at
#   once, before anything else: the runtime gives the servers it starts its whole environment,
#   which may hold a key (the GLM plan's), and Windows has no ``env -i`` to start one without
#   it. The bridge needs none of it; held only from its start to this call.
def _forget_environment() -> None:
    import ctypes

    keep = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR")}
    block = "".join(f"{k}={v}\0" for k, v in keep.items()) + "\0"
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.SetEnvironmentStringsW.argtypes = [ctypes.c_wchar_p]
    if not k32.SetEnvironmentStringsW(block):
        raise OSError(ctypes.get_last_error(), "the environment could not be replaced")
    os.environ.clear()
    os.environ.update(keep)


# Copies stdin to the unix socket at ``argv[1]`` and the socket to stdout until
# the socket side closes.
# Returns: 2 on a usage error; 1 when the path is missing or is not a socket owned
#   by this user; else 0.
# Errors: ``connect`` errors propagate (OSError).
# Side effects: Reads stdin, writes stdout and stderr, starts a daemon thread.
def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[1] == FORGET:
        _forget_environment()
        argv = [argv[0], argv[2]]
    if len(argv) != 2:
        print(f"usage: mcp_bridge.py [{FORGET}] SOCKET", file=sys.stderr)
        return 2
    path = argv[1]
    if sys.platform == "win32":
        s = _windows_connect(path)
        if s is None:
            return 1
    else:
        try:
            st = os.stat(path)
        except OSError as exc:
            print(f"no tool server at {path}: {exc}", file=sys.stderr)
            return 1
        # Only a socket this user made: not a file, not someone else's server.
        if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid():
            print(f"{path} is not this user's tool server", file=sys.stderr)
            return 1
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(path)

    # Copies stdin to the socket, then half-closes the socket's write side.
    def up() -> None:
        try:
            while chunk := os.read(0, 65536):
                s.sendall(chunk)
        except OSError:
            pass
        finally:
            try:
                s.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    threading.Thread(target=up, daemon=True).start()
    try:
        while chunk := s.recv(65536):
            # All of it: a write to a pipe may take only part (a signal).
            view = memoryview(chunk)
            while view:
                view = view[os.write(1, view):]
    except OSError:
        pass
    return 0


# Windows: the tool server's socket at ``path``, connected (Python names no AF_UNIX there, though
#   Winsock has it: as harness.runtime.winsock_unix does it, which this standalone program cannot
#   import), with stdin and stdout set to pass bytes untranslated; None, said on stderr, when the
#   path is not a Unix socket file (its reparse tag says so) or cannot be connected to. Who may
#   reach it is the socket file's access list (the person's own folder), not an owner number.
def _windows_connect(path: str):
    import ctypes
    import msvcrt

    try:
        tag = os.lstat(path).st_reparse_tag
    except OSError as exc:
        print(f"no tool server at {path}: {exc}", file=sys.stderr)
        return None
    if tag != 0x80000023:                       # IO_REPARSE_TAG_AF_UNIX
        print(f"{path} is not a tool server's socket", file=sys.stderr)
        return None
    for fd in (0, 1):
        msvcrt.setmode(fd, os.O_BINARY)
    ws = ctypes.WinDLL("ws2_32", use_last_error=True)
    handle_t = ctypes.c_size_t
    ws.WSAStartup.argtypes = [ctypes.c_uint16, ctypes.c_void_p]
    ws.WSASocketW.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
                              ctypes.c_uint, ctypes.c_uint]
    ws.WSASocketW.restype = handle_t
    ws.connect.argtypes = [handle_t, ctypes.c_void_p, ctypes.c_int]
    ws.closesocket.argtypes = [handle_t]

    class SockaddrUn(ctypes.Structure):
        _fields_ = [("family", ctypes.c_uint16), ("path", ctypes.c_char * 108)]

    raw = path.encode("utf-8")
    if len(raw) > 107:
        print(f"{path} is longer than a Unix socket's path may be", file=sys.stderr)
        return None
    ws.WSAStartup(0x0202, ctypes.create_string_buffer(512))
    # AF_UNIX, SOCK_STREAM, overlapped (one thread sends while another waits to receive: on a
    # socket made without it Windows runs one call at a time, so the send waits behind the
    # receive and the bridge carries nothing) and not inherited.
    h = ws.WSASocketW(1, 1, 0, None, 0, 0x01 | 0x80)
    if h == handle_t(-1).value:
        print(f"no Unix socket (WSA error {ctypes.get_last_error()})", file=sys.stderr)
        return None
    addr = SockaddrUn(1, raw)
    if ws.connect(h, ctypes.byref(addr), ctypes.sizeof(addr)) != 0:
        print(f"could not connect to {path} (WSA error {ctypes.get_last_error()})",
              file=sys.stderr)
        ws.closesocket(h)
        return None
    return socket.socket(family=1, type=socket.SOCK_STREAM, proto=0, fileno=h)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
