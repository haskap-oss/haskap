# harness/runtime/winsock_unix.py
# Purpose: AF_UNIX stream sockets on Windows, where CPython has no socket.AF_UNIX. The sockets
#   are made, bound, connected and put to listen through ws2_32 by ctypes (Windows 10 1803+ has
#   the kernel side), then handed to Python as ordinary ``socket.socket`` objects, so send,
#   recv, makefile, settimeout, close and accept work as on any other socket. On Linux and
#   macOS ``unix_listen`` / ``unix_connect`` use the normal socket.AF_UNIX.
# Used by: harness.platform.windows.windows_jail / windows_launch (the way out of the jail is a Unix
#   socket file), harness.platform.windows.windows_sandbox (readiness probe),
#   tests/platform/windows/test_winsock_unix.py.
#
# The paths are UTF-8 in struct sockaddr_un (sun_path is 108 bytes, so at most 107 bytes of
# path and a closing NUL). A longer one is bound or connected through a short name for its
# folder made for that call alone (a junction in a fresh folder of the temporary folder, removed
# once the call returns: the socket file is in the folder itself), as Linux reaches one through
# /proc/self/fd; where even that is too long, or no junction can be made, it is refused with a
# message naming the limit, never cut.
# ``accept()`` on the listener returns a usable Python socket: CPython wraps the accepted
# handle with the listener's family and type and hands back the raw address bytes.
#
# Standard library only, importing nothing of Haskap: the jail's forwarder (windows_forward)
# and the Kimi relay run it inside their sandbox, where Haskap's other code is not readable.
# adapters/_shared/injail/unix_client.py connects the same way, for the in-jail clients.
from __future__ import annotations

import contextlib
import ctypes
import os
import select
import socket
import stat
import sys

AF_UNIX = 1
MAX_PATH_BYTES = 107
_SUN_PATH_BYTES = 108
_WSA_FLAG_OVERLAPPED = 0x01
_WSA_FLAG_NO_HANDLE_INHERIT = 0x80
_FIONBIO = 0x8004667E
_WSAEWOULDBLOCK = 10035
_SOL_SOCKET = 0xFFFF
# WSAIoctl's code asking an AF_UNIX socket for its peer's pid (afunix.h).
_SIO_AF_UNIX_GETPEERPID = 0x58000100
_SO_ERROR = 0x1007
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_IS_WINDOWS = sys.platform == "win32"


class SockaddrUn(ctypes.Structure):
    _fields_ = [("sun_family", ctypes.c_ushort), ("sun_path", ctypes.c_char * _SUN_PATH_BYTES)]


_state: dict[str, object] = {}


# Returns: the ws2_32 library with argtypes set, WSAStartup done once.
# Errors: OSError from WSAStartup or the library not loading.
def _ws2():
    lib = _state.get("lib")
    if lib is not None:
        return lib
    from ctypes import wintypes

    lib = ctypes.WinDLL("ws2_32", use_last_error=True)
    sock_t = ctypes.c_size_t
    lib.WSAStartup.argtypes = [wintypes.WORD, ctypes.c_void_p]
    lib.WSAStartup.restype = ctypes.c_int
    lib.WSASocketW.argtypes = [
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    lib.WSASocketW.restype = sock_t
    lib.bind.argtypes = [sock_t, ctypes.c_void_p, ctypes.c_int]
    lib.bind.restype = ctypes.c_int
    lib.connect.argtypes = [sock_t, ctypes.c_void_p, ctypes.c_int]
    lib.connect.restype = ctypes.c_int
    lib.listen.argtypes = [sock_t, ctypes.c_int]
    lib.listen.restype = ctypes.c_int
    lib.accept.argtypes = [sock_t, ctypes.c_void_p, ctypes.c_void_p]
    lib.accept.restype = sock_t
    lib.closesocket.argtypes = [sock_t]
    lib.closesocket.restype = ctypes.c_int
    lib.ioctlsocket.argtypes = [sock_t, ctypes.c_long, ctypes.POINTER(ctypes.c_ulong)]
    lib.ioctlsocket.restype = ctypes.c_int
    lib.getsockopt.argtypes = [sock_t, ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
                               ctypes.POINTER(ctypes.c_int)]
    lib.getsockopt.restype = ctypes.c_int
    lib.WSAIoctl.argtypes = [sock_t, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                             ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                             ctypes.c_void_p, ctypes.c_void_p]
    lib.WSAIoctl.restype = ctypes.c_int
    data = ctypes.create_string_buffer(512)
    code = lib.WSAStartup(0x0202, data)
    if code != 0:
        raise OSError(code, "WSAStartup failed")
    _state["lib"] = lib
    return lib


# Returns: True when this process can make AF_UNIX stream sockets (always on Linux/macOS; on
#   Windows when ws2_32 loads and the system accepts an AF_UNIX socket, i.e. 10 1803+).
# Errors: none (False on any failure).
def available() -> bool:
    if not _IS_WINDOWS:
        return hasattr(socket, "AF_UNIX")
    try:
        lib = _ws2()
        handle = _new_handle(lib)
    except OSError:
        return False
    lib.closesocket(handle)
    return True


# Returns: the path as sockaddr_un bytes' struct.
# Errors: OSError (ENAMETOOLONG) naming the 107-byte limit; ValueError for an empty path or NUL.
def _sockaddr(path: str) -> SockaddrUn:
    raw = os.fspath(path).encode("utf-8")
    if not raw or b"\0" in raw:
        raise ValueError("a Unix socket path must be non-empty and hold no NUL")
    if len(raw) > MAX_PATH_BYTES:
        raise OSError(
            36,
            f"Unix socket path is {len(raw)} bytes; Windows allows at most {MAX_PATH_BYTES} "
            f"bytes (sockaddr_un.sun_path is {_SUN_PATH_BYTES}): {path}",
        )
    addr = SockaddrUn()
    addr.sun_family = AF_UNIX
    addr.sun_path = raw
    return addr


# Yields: ``path`` itself when it fits in a sockaddr_un, else the same socket file named through
#   a junction to its folder, in a fresh folder (a random name, made with the folder's inherited
#   access) of the temporary folder; both are removed when the block ends (removing a junction
#   leaves its target and what is in it). The original path when no shorter name can be made, so
#   the call refuses it with the limit named.
@contextlib.contextmanager
def _short(path: str):
    path = os.fspath(path)
    if len(path.encode("utf-8")) <= MAX_PATH_BYTES:
        yield path
        return
    import secrets
    import tempfile

    folder, name = os.path.split(os.path.abspath(path))
    alias = os.path.join(tempfile.gettempdir(), "hx" + secrets.token_hex(6))
    link = os.path.join(alias, "d")
    short = os.path.join(link, name)
    if len(short.encode("utf-8")) > MAX_PATH_BYTES:
        yield path
        return
    try:
        import _winapi

        os.mkdir(alias)
    except OSError:
        yield path
        return
    try:
        try:
            _winapi.CreateJunction(folder, link)
        except OSError:
            yield path
            return
        yield short
    finally:
        for p in (link, alias):
            try:
                os.rmdir(p)
            except OSError:
                pass


# Returns: a new overlapped, non-inheritable AF_UNIX stream SOCKET handle (an int).
# Errors: OSError from WSASocketW (e.g. this Windows has no AF_UNIX).
def _new_handle(lib) -> int:
    handle = lib.WSASocketW(
        AF_UNIX,
        socket.SOCK_STREAM,
        0,
        None,
        0,
        _WSA_FLAG_OVERLAPPED | _WSA_FLAG_NO_HANDLE_INHERIT,
    )
    if handle == ctypes.c_size_t(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return handle


# Returns: True when the path is a socket file we could have made (a socket on POSIX, a
#   reparse point on Windows, which is how an AF_UNIX socket file shows up); never a regular
#   file, a directory or a symlink.
# Errors: none.
def _is_socket_file(path: str) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISSOCK(info.st_mode):
        return True
    if not _IS_WINDOWS or stat.S_ISDIR(info.st_mode):
        return False
    attrs = getattr(info, "st_file_attributes", 0)
    return bool(attrs & _FILE_ATTRIBUTE_REPARSE_POINT) and not stat.S_ISLNK(info.st_mode)


# A Winsock AF_UNIX socket as a Python socket whose accept works: CPython's own accept asks the
# size of the peer's address by family, and it knows no family 1 on Windows ("getsockaddrlen:
# bad family"), so accept is ws2_32's here. Everything else is socket.socket's.
class UnixSocket(socket.socket):
    # Returns: (the accepted connection, "") as socket.socket.accept returns, waiting as this
    #   listener's timeout says (TimeoutError when it passes; blocking without one).
    # Errors: OSError from Winsock (the listener closed meanwhile, among others).
    def accept(self):
        timeout = self.gettimeout()
        if timeout is not None:
            ready, _, _ = select.select([self], [], [], timeout)
            if not ready:
                raise TimeoutError("timed out")
        lib = _ws2()
        handle = lib.accept(self.fileno(), None, None)
        if handle == ctypes.c_size_t(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        conn = UnixSocket(family=AF_UNIX, type=socket.SOCK_STREAM, proto=0, fileno=handle)
        conn.set_inheritable(False)
        conn.settimeout(socket.getdefaulttimeout())
        return conn, ""


# Returns: a listening Python socket.socket (family 1, SOCK_STREAM) bound to the path (bound
#   only, with ``backlog`` None). A stale socket file at the path (and only one) is removed first.
# Errors: OSError (path too long, path held by a non-socket file, bind/listen refused);
#   NotImplementedError off Windows.
def listen(path: str, backlog: int | None = 64) -> socket.socket:
    if not _IS_WINDOWS:
        raise NotImplementedError("winsock_unix.listen is for Windows; use unix_listen")
    lib = _ws2()
    if os.path.lexists(path):
        if not _is_socket_file(path):
            raise OSError(17, f"{path} exists and is not a socket file; not replacing it")
        os.unlink(path)
    handle = _new_handle(lib)
    try:
        with _short(path) as named:
            addr = _sockaddr(named)
            if lib.bind(handle, ctypes.byref(addr), ctypes.sizeof(addr)) != 0:
                raise ctypes.WinError(ctypes.get_last_error())
        if backlog is not None and lib.listen(handle, backlog) != 0:
            raise ctypes.WinError(ctypes.get_last_error())
        return UnixSocket(family=AF_UNIX, type=socket.SOCK_STREAM, proto=0, fileno=handle)
    except BaseException:
        lib.closesocket(handle)
        raise


# Returns: a connected, blocking-with-timeout Python socket.socket (family 1) to the path;
#   timeout is applied to the connect and then kept as the socket's timeout.
# Errors: OSError (path too long, refused, no such file, timed out); NotImplementedError off
#   Windows.
def connect(path: str, timeout: float | None = None) -> socket.socket:
    if not _IS_WINDOWS:
        raise NotImplementedError("winsock_unix.connect is for Windows; use unix_connect")
    lib = _ws2()
    handle = _new_handle(lib)
    try:
        flag = ctypes.c_ulong(1 if timeout is not None else 0)
        lib.ioctlsocket(handle, _FIONBIO, ctypes.byref(flag))
        # (The short name kept until the connect has completed.)
        with _short(path) as named:
            addr = _sockaddr(named)
            if lib.connect(handle, ctypes.byref(addr), ctypes.sizeof(addr)) != 0:
                code = ctypes.get_last_error()
                if code != _WSAEWOULDBLOCK:
                    raise ctypes.WinError(code)
                _, writable, failed = select.select([], [handle], [handle], timeout)
                if not writable and not failed:
                    raise TimeoutError(f"connecting to {path} timed out after {timeout}s")
                err = ctypes.c_int(0)
                size = ctypes.c_int(ctypes.sizeof(err))
                lib.getsockopt(handle, _SOL_SOCKET, _SO_ERROR, ctypes.byref(err),
                               ctypes.byref(size))
                if err.value != 0:
                    raise OSError(err.value, f"could not connect to {path}")
        flag = ctypes.c_ulong(0)
        lib.ioctlsocket(handle, _FIONBIO, ctypes.byref(flag))
        sock = socket.socket(family=AF_UNIX, type=socket.SOCK_STREAM, proto=0, fileno=handle)
    except BaseException:
        lib.closesocket(handle)
        raise
    sock.settimeout(timeout)
    return sock


# Returns: The pid of the process at the other end of the AF_UNIX socket ``sock`` as Windows
#   recorded it when the connection was made (SIO_AF_UNIX_GETPEERPID), or 0 when it does not say.
def peer_pid(sock: socket.socket) -> int:
    if not _IS_WINDOWS:
        raise NotImplementedError("winsock_unix.peer_pid is for Windows")
    from ctypes import wintypes

    pid, got = wintypes.DWORD(0), wintypes.DWORD(0)
    if _ws2().WSAIoctl(sock.fileno(), _SIO_AF_UNIX_GETPEERPID, None, 0, ctypes.byref(pid),
                       ctypes.sizeof(pid), ctypes.byref(got), None, None) != 0:
        return 0
    return int(pid.value)


# Returns: a socket ``ssl`` can wrap that carries ``sock``'s bytes both ways: ``sock`` itself,
#   except for a Winsock AF_UNIX socket on Windows, which CPython cannot give a peer address
#   for (ssl asks for one: "getsockaddrlen: bad family"); then one end of a socket pair
#   (socket.socketpair, which checks its other end is its own) joined to ``sock`` by two
#   threads, with ``sock``'s timeout. ``sock`` is closed once both directions have ended.
def tls_ready(sock: socket.socket) -> socket.socket:
    if not _IS_WINDOWS or sock.family != AF_UNIX:
        return sock
    import threading

    near, far = socket.socketpair()
    near.settimeout(sock.gettimeout())
    sock.settimeout(None)
    done = []
    lock = threading.Lock()

    def pump(a: socket.socket, b: socket.socket) -> None:
        try:
            while chunk := a.recv(65536):
                b.sendall(chunk)
        except OSError:
            pass
        try:
            b.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        with lock:
            done.append(a)
            last = len(done) == 2
        if last:
            for s in (sock, far):
                try:
                    s.close()
                except OSError:
                    pass

    threading.Thread(target=pump, args=(sock, far), daemon=True).start()
    threading.Thread(target=pump, args=(far, sock), daemon=True).start()
    return near


# Returns: a listening AF_UNIX socket at the path on any platform (a stale socket file is
#   removed first; anything else at the path is an error).
# Errors: OSError as listen / bind.
def unix_listen(path: str, backlog: int = 64) -> socket.socket:
    if _IS_WINDOWS:
        return listen(path, backlog)
    if os.path.lexists(path):
        if not _is_socket_file(path):
            raise OSError(17, f"{path} exists and is not a socket file; not replacing it")
        os.unlink(path)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.bind(path)
        _no_files(sock)
        sock.listen(backlog)
    except BaseException:
        sock.close()
        raise
    return sock


# As harness.runtime.sock_compat.no_files, which says why (this file imports nothing of Haskap).
def _no_files(sock: socket.socket) -> None:
    if sys.platform == "linux":
        with contextlib.suppress(OSError):
            sock.setsockopt(socket.SOL_SOCKET, 83, 0)    # SO_PASSRIGHTS


# Returns: an AF_UNIX socket bound to the path on any platform and not listening, so a connect
#   to it is refused (a stale socket file is removed first; anything else there is an error).
# Errors: OSError as bind.
def unix_bind(path: str) -> socket.socket:
    if _IS_WINDOWS:
        return listen(path, None)
    if os.path.lexists(path):
        if not _is_socket_file(path):
            raise OSError(17, f"{path} exists and is not a socket file; not replacing it")
        os.unlink(path)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.bind(path)
    except BaseException:
        sock.close()
        raise
    return sock


# Returns: a connected AF_UNIX socket to the path on any platform.
# Errors: OSError as connect.
def unix_connect(path: str, timeout: float | None = None) -> socket.socket:
    if _IS_WINDOWS:
        return connect(path, timeout)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        _no_files(sock)
        sock.settimeout(timeout)
        sock.connect(path)
    except BaseException:
        sock.close()
        raise
    return sock
