# adapters/_shared/injail/unix_client.py
# Purpose: Connects to one of Haskap's Unix sockets (its risk check, meter, sign-in hold, tools)
#   from inside a jail, on Linux and macOS through socket.AF_UNIX and on Windows, whose Python
#   has no socket.AF_UNIX though Winsock has the family (Windows 10 1803 on), through ws2_32 by
#   ctypes; either way the caller gets an ordinary socket.socket (send, recv, settimeout, close
#   and ``with`` as for any other).
# Used by: the in-jail clients beside it (risk_client.py and the hooks, shells and MCP servers
#   that reach Haskap's sockets). Standard library only; imports nothing from Haskap (it is
#   read in jails where Haskap's own code is not; harness.runtime.winsock_unix connects the same
#   way for Haskap's side).

from __future__ import annotations

import ctypes
import os
import select
import socket
import sys

_AF_UNIX = 1
_SUN_PATH_BYTES = 108
_WSA_FLAG_OVERLAPPED, _WSA_FLAG_NO_HANDLE_INHERIT = 0x01, 0x80
_FIONBIO = 0x8004667E
_WSAEWOULDBLOCK = 10035
_SOL_SOCKET, _SO_ERROR = 0xFFFF, 0x1007

_WS2: list = []


# Returns: a socket connected to the Unix socket at ``path``, with ``timeout`` (seconds, None
#   for none) for the connect and kept as its timeout after.
# Errors: OSError (no such socket, refused, path longer than the 107 bytes a sockaddr_un holds);
#   TimeoutError when the connect does not finish in time.
def connect(path: str, timeout: float | None = None) -> socket.socket:
    if sys.platform != "win32":
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.settimeout(timeout)
            s.connect(path)
        except BaseException:
            s.close()
            raise
        return s
    return _windows_connect(os.fspath(path), timeout)


class _SockaddrUn(ctypes.Structure):
    _fields_ = [("sun_family", ctypes.c_ushort), ("sun_path", ctypes.c_char * _SUN_PATH_BYTES)]


# Returns: ws2_32 with the calls used here typed, WSAStartup done once.
# Errors: OSError when Winsock does not start.
def _ws2():
    if _WS2:
        return _WS2[0]
    lib = ctypes.WinDLL("ws2_32", use_last_error=True)
    sock_t = ctypes.c_size_t
    lib.WSAStartup.argtypes = [ctypes.c_ushort, ctypes.c_void_p]
    lib.WSASocketW.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
                               ctypes.c_uint32, ctypes.c_uint32]
    lib.WSASocketW.restype = sock_t
    lib.connect.argtypes = [sock_t, ctypes.c_void_p, ctypes.c_int]
    lib.closesocket.argtypes = [sock_t]
    lib.ioctlsocket.argtypes = [sock_t, ctypes.c_long, ctypes.POINTER(ctypes.c_ulong)]
    lib.getsockopt.argtypes = [sock_t, ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
                               ctypes.POINTER(ctypes.c_int)]
    code = lib.WSAStartup(0x0202, ctypes.create_string_buffer(512))
    if code:
        raise OSError(code, "Winsock did not start")
    _WS2.append(lib)
    return lib


# Windows: connect, by Winsock. Non-blocking while connecting when there is a timeout, then
# blocking again, handed to Python as a socket.socket of family 1.
def _windows_connect(path: str, timeout: float | None) -> socket.socket:
    raw = path.encode("utf-8")
    if not raw or b"\0" in raw:
        raise ValueError("a Unix socket path must be non-empty and hold no NUL")
    if len(raw) >= _SUN_PATH_BYTES:
        raise OSError(36, f"Unix socket path is {len(raw)} bytes; at most "
                          f"{_SUN_PATH_BYTES - 1} fit: {path}")
    addr = _SockaddrUn()
    addr.sun_family, addr.sun_path = _AF_UNIX, raw
    lib = _ws2()
    handle = lib.WSASocketW(_AF_UNIX, socket.SOCK_STREAM, 0, None, 0,
                            _WSA_FLAG_OVERLAPPED | _WSA_FLAG_NO_HANDLE_INHERIT)
    if handle == ctypes.c_size_t(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        flag = ctypes.c_ulong(1 if timeout is not None else 0)
        lib.ioctlsocket(handle, _FIONBIO, ctypes.byref(flag))
        if lib.connect(handle, ctypes.byref(addr), ctypes.sizeof(addr)) != 0:
            code = ctypes.get_last_error()
            if code != _WSAEWOULDBLOCK:
                raise ctypes.WinError(code)
            _, done, failed = select.select([], [handle], [handle], timeout)
            if not done and not failed:
                raise TimeoutError(f"connecting to {path} timed out after {timeout}s")
            err, size = ctypes.c_int(0), ctypes.c_int(ctypes.sizeof(ctypes.c_int))
            lib.getsockopt(handle, _SOL_SOCKET, _SO_ERROR, ctypes.byref(err), ctypes.byref(size))
            if err.value:
                raise ctypes.WinError(err.value)
        flag = ctypes.c_ulong(0)
        lib.ioctlsocket(handle, _FIONBIO, ctypes.byref(flag))
        s = socket.socket(family=_AF_UNIX, type=socket.SOCK_STREAM, proto=0, fileno=handle)
    except BaseException:
        lib.closesocket(handle)
        raise
    s.settimeout(timeout)
    return s
