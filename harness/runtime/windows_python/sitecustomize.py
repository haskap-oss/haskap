# harness/runtime/windows_python/sitecustomize.py
# Purpose: Lets Python make a private folder inside Haskap's Windows jail (an AppContainer,
#   harness.runtime.windows_jail). Since 3.12.4, os.mkdir(path, 0o700) on Windows makes the
#   folder with an access list of its own (SYSTEM, Administrators and its owner, inheriting
#   nothing), and a program in an AppContainer cannot make a folder with an access list it gives
#   (ERROR_ACCESS_DENIED); one made so would not name its container, so it could not use it
#   either. tempfile.mkdtemp asks for exactly that, and on Windows it takes the refusal for a
#   name already in use and tries the next, about 2**31 times: TemporaryDirectory, pytest's
#   cache and its tmp_path never return. In a jail such a folder is made with the access list
#   it inherits instead, which the jail's own folders and the places it is given already keep
#   to this user and its container. And appdirs (crewAI's and many other programs' way to
#   their data folders) asks Windows' shell for a known folder through pywin32 when it is
#   installed, which fails in an AppContainer (com_error: the path is not found): in a jail it
#   reads those folders from APPDATA, LOCALAPPDATA and PROGRAMDATA, which the jail names (its
#   own home's, harness.runtime.windows_jail.rewrite_env), a program's own data folder from
#   XDG_DATA_HOME when Haskap names one. And a connection to a port its jail carries for it by
#   name (HASKAP_TUNNEL_PORTS: WHOIS's 43, the ports of the person's own service hosts), which
#   it has no network to make itself (an AppContainer with no network, and no transparent way
#   out on Windows), is made through the jail's way out instead (HASKAP_TUNNEL_WAY_OUT, its
#   forwarder's host:port), as a CONNECT to the host and port it asked for, which Haskap's gate
#   allows or refuses as on Linux: python-whois's own socket, a client that ignores its proxy
#   variables. And for a run that reads the public web (HASKAP_TUNNEL_WEB: ports 80 and 443),
#   each name looked up for one of those ports is asked of the way out (a RESOLVE, as Linux's
#   in-jail resolver asks it: harness.runtime.netjail_forward), answered with the public
#   addresses Haskap's gate gives, and a connection to one is made through it as a CONNECT
#   naming the name looked up, as Linux's jail redirects it: a program that ignores or refuses
#   its proxy variables (claude-seo's scripts, which take a proxy at a loopback address for an
#   unsafe one) reaches the public web as on Linux, each look-up and connection checked by the
#   gate. A connection to this computer's loopback on a port the jail serves on another
#   (HASKAP_LOOPBACK_PORTS) goes to that one. And asyncio names the pipes it starts a program
#   with "\\.\pipe\python-pipe-...", which an AppContainer may not make (ERROR_ACCESS_DENIED:
#   no asyncio subprocess with a pipe, so no MCP server a Python agent starts): in a jail they
#   are named under the container's own "\\.\pipe\LOCAL\", and so are multiprocessing's (its
#   Queue and Pipe, which a spawned worker talks over: AIDE's interpreter, a Pool), for the same
#   reason. And tempfile, refused a file in a folder the jail lets it only read (numba checking
#   that a package's __pycache__ may hold its compiled functions), takes the refusal for a name
#   already in use whenever os.access says the folder may be written, which on Windows reads
#   only its read-only attribute, never its access list: it tries the next name about 2**31
#   times, so pymatting (rembg's) never finishes importing. In a jail that question is answered
#   by making a file there: a folder it may only read is refused at once, as on Linux. And
#   numba's own folder for what it compiles is where it is on Linux, ~/.cache/numba in the
#   run's home (kept across its commands), unless NUMBA_CACHE_DIR names one: on Windows it
#   would be under LOCALAPPDATA, which Windows names after each launch's container, so every
#   command would compile it all again (over a minute for pymatting). And Python on Windows
#   names no socket.AF_UNIX, though Windows makes Unix sockets (Winsock's AF_UNIX, 1, which
#   Haskap's own clients use there: adapters/_shared/injail/unix_client.py): a program that asks
#   for one to see whether its sandbox allows it (the Anthropic Skills' soffice.py, before it
#   starts LibreOffice) would stop at the missing name; in a jail it is named. Then the next
#   sitecustomize on sys.path, if any, runs.
# Used by: every Python program the Windows jail starts without -I or -E
#   (windows_jail.with_helpers puts this folder first on PYTHONPATH), and
#   tests/native_runtime/test_windows_jail.py.

from __future__ import annotations

import os
import sys


# Returns: Whether this process runs in an AppContainer (its token says so).
def _in_container() -> bool:
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                          ctypes.POINTER(wintypes.HANDLE)]
    advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                             wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008,  # TOKEN_QUERY
                                     ctypes.byref(token)):
        return False
    try:
        flag, size = wintypes.DWORD(), wintypes.DWORD()
        ok = advapi32.GetTokenInformation(token, 29,  # TokenIsAppContainer
                                          ctypes.byref(flag), ctypes.sizeof(flag),
                                          ctypes.byref(size))
        return bool(ok) and bool(flag.value)
    finally:
        kernel32.CloseHandle(token)


def _private_folders_inherit() -> None:
    real = os.mkdir

    def mkdir(path, mode=0o777, *, dir_fd=None):
        if mode == 0o700:
            mode = 0o777
        if dir_fd is None:
            return real(path, mode)
        return real(path, mode, dir_fd=dir_fd)

    mkdir.__doc__ = real.__doc__
    os.mkdir = mkdir


# Where appdirs looks for each known folder, by its CSIDL name: the jail's own, from the
# environment.
_FOLDER_VARS = {"CSIDL_APPDATA": "APPDATA", "CSIDL_LOCAL_APPDATA": "LOCALAPPDATA",
                "CSIDL_COMMON_APPDATA": "PROGRAMDATA"}


# Returns: appdirs' known folder ``csidl_name`` from the environment, else as appdirs would
#   have found it (``fallback``). A program's own data folder (its user data, roaming or local)
#   is XDG_DATA_HOME when Haskap names one (an entry's storage kept across its runs, as on
#   Linux): Windows names an AppContainer's LOCALAPPDATA after its container, which is new for
#   each run.
def _folder_from_env(csidl_name: str, fallback):
    data = os.environ.get("XDG_DATA_HOME", "")
    if data and csidl_name in ("CSIDL_APPDATA", "CSIDL_LOCAL_APPDATA"):
        return data
    value = os.environ.get(_FOLDER_VARS.get(csidl_name, ""), "")
    return value if value else fallback(csidl_name)


# Has ``fix`` change module ``name`` once a program imports it, after its own code has run.
def _after_import(name: str, fix) -> None:
    import importlib.abc
    import importlib.util

    class _Finder(importlib.abc.MetaPathFinder):

        def find_spec(self, wanted, path=None, target=None):
            if wanted != name:
                return None
            sys.meta_path.remove(self)
            try:
                spec = importlib.util.find_spec(wanted)
            finally:
                sys.meta_path.insert(0, self)
            if spec is None or spec.loader is None:
                return None
            run = spec.loader.exec_module

            def exec_module(module):
                run(module)
                fix(module)

            spec.loader.exec_module = exec_module
            return spec

    sys.meta_path.insert(0, _Finder())


# The names a connection to this computer's own loopback is made to (never carried out).
_LOOPBACK = ("localhost", "127.0.0.1", "::1", "0.0.0.0", "")


# Returns: Whether a connection to ``host`` on ``port`` goes through the way out (``ports``).
def _carried(host, port, ports) -> bool:
    try:
        port = int(port)
    except (TypeError, ValueError):
        return False
    if not isinstance(host, str) or port not in ports:
        return False
    host = host.strip("[]").lower()
    return host not in _LOOPBACK and not host.startswith("127.")


# Makes ``sock`` (an IPv4 stream socket) a connection to ``host``:``port`` through the way out
#   at ``way_out`` (host, port): a CONNECT (naming ``name``, the name the address was looked
#   up by, when there is one), its answer read up to its blank line and no further, in the
#   socket's own timeout (a non-blocking socket's made blocking meanwhile).
# Errors: ConnectionRefusedError when the way out refuses it (its status line said); OSError.
def _connect_through(sock, connect, way_out, host, port, name: str = "") -> None:
    timeout = sock.gettimeout()
    if timeout == 0.0:
        sock.settimeout(None)
    try:
        connect(sock, way_out)
        target, ask = _connect_head(host, port, name)
        sock.sendall(ask)
        head = b""
        while not head.endswith(b"\r\n\r\n"):
            byte = sock.recv(1)
            _answer_byte(byte, head, target)
            head += byte
        _answered(head, target)
    finally:
        if timeout == 0.0:
            sock.settimeout(0.0)


# The same for an asyncio event loop's ``sock_connect`` (Windows' proactor connects by
#   ConnectEx, never socket.connect): ``real`` (the loop class's own) to the way out, then the
#   CONNECT through the loop's own sends and receives.
# Errors: as _connect_through.
async def _connect_through_async(loop, sock, real, way_out, host, port, name: str = "") -> None:
    await real(loop, sock, way_out)
    target, ask = _connect_head(host, port, name)
    await loop.sock_sendall(sock, ask)
    head = b""
    while not head.endswith(b"\r\n\r\n"):
        byte = await loop.sock_recv(sock, 1)
        _answer_byte(byte, head, target)
        head += byte
    _answered(head, target)


# Returns: (``host``:``port`` as a CONNECT names it, the CONNECT's head, naming ``name`` when
#   it may be sent).
def _connect_head(host: str, port: int, name: str) -> tuple[str, bytes]:
    target = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    named = f"X-Haskap-Name: {name}\r\n" if _plain_name(name) else ""
    return target, f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n{named}\r\n".encode()


# Errors: ConnectionResetError when the way out closed before answering (``byte`` empty) or
#   answered more than a head may be (``head`` so far).
def _answer_byte(byte: bytes, head: bytes, target: str) -> None:
    if not byte or len(head) > 65536:
        raise ConnectionResetError(f"Haskap's way out closed the connection to {target}")


# Errors: ConnectionRefusedError unless the way out's answer ``head`` is a 200.
def _answered(head: bytes, target: str) -> None:
    status = head.split(b"\r\n", 1)[0].decode("latin-1", "replace")
    if status.split(" ")[1:2] != ["200"]:
        raise ConnectionRefusedError(f"Haskap's way out refused {target}: {status}")


# Returns: Whether ``name`` is a host name that may be sent in a header (letters, digits, dots
#   and hyphens).
def _plain_name(name: str) -> bool:
    return bool(name) and name.isascii() and all(c.isalnum() or c in ".-" for c in name)


# Returns: Whether ``host`` is an IP address (not a name to look up).
def _address(host: str) -> bool:
    import ipaddress

    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


# Returns: The public IPv4 addresses Haskap's gate gives for ``name``, asked through the way
#   out at ``way_out`` with ``connect`` (a RESOLVE, as Linux's in-jail resolver asks it).
# Errors: socket.gaierror when the gate refuses it or gives none; OSError.
def _resolved(connect, way_out, name: str) -> list[str]:
    import json
    import socket

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.settimeout(30)
        connect(s, way_out)
        s.sendall(f"RESOLVE {name} HTTP/1.1\r\n\r\n".encode("ascii"))
        got = b""
        while len(got) < 65536:
            chunk = s.recv(4096)
            if not chunk:
                break
            got += chunk
    finally:
        s.close()
    head, _, body = got.partition(b"\r\n\r\n")
    addresses = []
    if head.startswith(b"HTTP/1.1 200"):
        try:
            addresses = [a for a in json.loads(body or b"[]") if isinstance(a, str)
                         and _address(a) and ":" not in a]
        except ValueError:
            addresses = []
    if not addresses:
        raise socket.gaierror(socket.EAI_NONAME,
                              f"Haskap's way out gave no public address for {name}")
    return addresses


# Carries each connection to a port of HASKAP_TUNNEL_PORTS (not to loopback) through the way out
#   HASKAP_TUNNEL_WAY_OUT names: socket.connect (and connect_ex) of an IPv4 stream socket, and
#   socket.getaddrinfo, which answers such a name with itself (the gate looks it up, as it
#   does for a proxy's CONNECT), so a client that resolves first still connects by name. And
#   each to a port of HASKAP_TUNNEL_WEB (80 and 443, a run that reads the public web), with
#   every name looked up (getaddrinfo, gethostbyname) asked of the gate (_resolved), each
#   address it gives remembered with the name: a connection to one is CONNECTed through the
#   way out naming it (X-Haskap-Name), as Linux's jail redirects it and its DNS queries
#   (harness.runtime.netjail_forward).
def _tunnel_ports() -> None:
    import socket

    try:
        ports = {int(p) for p in os.environ.get("HASKAP_TUNNEL_PORTS", "").split(",") if p}
        web = {int(p) for p in os.environ.get("HASKAP_TUNNEL_WEB", "").split(",") if p} - ports
        host, _, port = os.environ.get("HASKAP_TUNNEL_WAY_OUT", "").rpartition(":")
        way_out = (host, int(port))
    except ValueError:
        return
    if not (ports or web) or not host:
        return
    # {address the gate gave: the name it was looked up by}, for the CONNECT that names it.
    looked_up: dict[str, str] = {}
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo

    def ours(sock, address) -> bool:
        return (sock.family == socket.AF_INET and sock.type == socket.SOCK_STREAM
                and isinstance(address, tuple) and len(address) == 2
                and _carried(address[0], address[1], ports | web))

    def through(sock, address) -> None:
        host = str(address[0])
        _connect_through(sock, real_connect, way_out, host, int(address[1]),
                         looked_up.get(host, ""))

    def connect(self, address):
        if not ours(self, address):
            return real_connect(self, address)
        through(self, address)
        return None

    def connect_ex(self, address):
        if not ours(self, address):
            return real_connect_ex(self, address)
        try:
            through(self, address)
        except OSError as exc:
            return exc.errno or 10061        # WSAECONNREFUSED
        return 0

    def getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        if family in (0, socket.AF_INET) and type in (0, socket.SOCK_STREAM) \
                and _carried(host, port, ports):
            return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "",
                     (host, int(port)))]
        if family in (0, socket.AF_INET) and type in (0, socket.SOCK_STREAM) \
                and looked_up_here(host):
            number = 0 if port is None else port
            if isinstance(number, str) and not number.isdigit():
                number = socket.getservbyname(number, "tcp")
            return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "",
                     (a, int(number))) for a in look_up(host)]
        return real_getaddrinfo(host, port, family, type, proto, flags)

    # Whether ``host`` is a name the gate looks up (a run that reads the public web: every
    # name but this computer's own, as Linux's jail sends every DNS query to it).
    def looked_up_here(host) -> bool:
        return bool(web) and isinstance(host, str) and bool(host.strip(".")) \
            and not _address(host) and host.lower().rstrip(".") != "localhost"

    # The gate's addresses for ``host``, each remembered with its name.
    def look_up(host: str) -> list[str]:
        name = host.lower().rstrip(".")
        found = _resolved(real_connect, way_out, name)
        for a in found:
            looked_up[a] = name
        return found

    real_by_name, real_by_name_ex = socket.gethostbyname, socket.gethostbyname_ex

    def gethostbyname(host):
        return look_up(host)[0] if looked_up_here(host) else real_by_name(host)

    def gethostbyname_ex(host):
        if not looked_up_here(host):
            return real_by_name_ex(host)
        return host, [], look_up(host)

    socket.socket.connect, socket.socket.connect_ex = connect, connect_ex
    socket.getaddrinfo = getaddrinfo
    # asyncio's event loops connect without socket.connect (Windows' proactor by ConnectEx):
    # an async client's connection to such a port is carried the same way.
    from asyncio import proactor_events, selector_events

    for cls in (selector_events.BaseSelectorEventLoop, proactor_events.BaseProactorEventLoop):
        def sock_connect(self, sock, address, _real=cls.sock_connect):
            if not ours(sock, address):
                return _real(self, sock, address)
            host = str(address[0])
            return _connect_through_async(self, sock, _real, way_out, host, int(address[1]),
                                          looked_up.get(host, ""))
        cls.sock_connect = sock_connect
    if web:
        socket.gethostbyname, socket.gethostbyname_ex = gethostbyname, gethostbyname_ex


# Sends each connection to a port of this computer's loopback that the jail serves on another
#   (HASKAP_LOOPBACK_PORTS: "PORT=SERVED,...", windows_jail: a server the person runs here
#   holds its own port, and a container shares this computer's ports) to the port it is served
#   on: for an address the jail could not rewrite where it is named (a file the program
#   reads, such as an entry's accounts file).
def _loopback_ports() -> None:
    import socket

    try:
        served = {int(a): int(b) for a, _, b in (
            x.partition("=") for x in os.environ.get("HASKAP_LOOPBACK_PORTS", "").split(",") if x)}
    except ValueError:
        return
    if not served:
        return
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex

    def moved(sock, address):
        if (sock.family == socket.AF_INET and isinstance(address, tuple) and len(address) == 2
                and isinstance(address[0], str)
                and address[0].lower() in ("127.0.0.1", "localhost")
                and isinstance(address[1], int) and address[1] in served):
            return ("127.0.0.1", served[address[1]])
        return address

    def connect(self, address):
        return real_connect(self, moved(self, address))

    def connect_ex(self, address):
        return real_connect_ex(self, moved(self, address))

    socket.socket.connect, socket.socket.connect_ex = connect, connect_ex
    # asyncio's event loops connect without socket.connect (Windows' proactor by ConnectEx),
    # an address it never looked up for a numeric host: an async client (httpx's, through
    # anyio) connects through its loop's sock_connect, given the same address.
    from asyncio import proactor_events, selector_events

    for cls in (selector_events.BaseSelectorEventLoop, proactor_events.BaseProactorEventLoop):
        def sock_connect(self, sock, address, _real=cls.sock_connect):
            return _real(self, sock, moved(sock, address))
        cls.sock_connect = sock_connect


# Makes appdirs, once a program imports it, read its known folders from the environment.
def _appdirs_from_environment() -> None:
    def fix(module):
        found = getattr(module, "_get_win_folder", None)
        if callable(found):
            module._get_win_folder = lambda c: _folder_from_env(c, found)

    _after_import("appdirs", fix)


# Where Windows keeps named pipes, and the part of it an AppContainer may make them in.
_PIPES, _LOCAL_PIPES = "\\\\.\\pipe\\", "\\\\.\\pipe\\LOCAL\\"


# What asyncio's windows_utils is given as its tempfile module: the same, but a pipe's name it
#   makes is one under the AppContainer's own "\\.\pipe\LOCAL\".
class _LocalPipeNames:

    def __init__(self, real) -> None:
        self._real = real

    def mktemp(self, suffix="", prefix="tmp", dir=None):
        if prefix.startswith(_PIPES):
            prefix = _LOCAL_PIPES + prefix[len(_PIPES):]
        return self._real.mktemp(suffix, prefix, dir)

    def __getattr__(self, name):
        return getattr(self._real, name)


# Makes asyncio, once a program imports it, start a program with pipes: its pipes are named
#   under "\\.\pipe\LOCAL\" (windows_utils.pipe names them "\\.\pipe\python-pipe-...",
#   which an AppContainer may not make: ERROR_ACCESS_DENIED, [WinError 5], at every
#   asyncio.create_subprocess_exec with a pipe, and so at every MCP server a Python agent starts).
def _asyncio_pipes_local() -> None:
    def fix(module):
        module.tempfile = _LocalPipeNames(module.tempfile)

    _after_import("asyncio.windows_utils", fix)


# The start of a named pipe's name, and of one a program in an AppContainer may make.
_PIPES = "\\\\.\\pipe\\"
_LOCAL_PIPES = _PIPES + "LOCAL\\"


# Makes multiprocessing, once a program imports it, talk to the workers it spawns: its
#   connection.arbitrary_address("AF_PIPE"), which its Pipe, Queue and Listener name their
#   pipes by ("\\.\pipe\pyc-..."), is named under "\\.\pipe\LOCAL\" (anywhere else an
#   AppContainer may not make a pipe, and every Queue fails with [WinError 5]).
def _multiprocessing_pipes_local() -> None:
    def fix(module):
        real = getattr(module, "arbitrary_address", None)
        if not callable(real):
            return

        def arbitrary_address(family):
            address = real(family)
            if family == "AF_PIPE" and isinstance(address, str) \
                    and address.startswith(_PIPES) and not address.startswith(_LOCAL_PIPES):
                address = _LOCAL_PIPES + address[len(_PIPES):]
            return address

        module.arbitrary_address = arbitrary_address

    _after_import("multiprocessing.connection", fix)


# What tempfile is given as its os module in a jail: the same, but whether a folder may be
#   written (os.access W_OK, which tempfile asks only after Windows refused it a file there) is
#   found by making an empty file in it and removing it again, not from its read-only attribute.
class _WritableTried:

    def __init__(self, real) -> None:
        self._real = real

    def access(self, path, mode, *args, **kwargs):
        real = self._real
        if not mode & real.W_OK or args or kwargs or not real.path.isdir(path):
            return real.access(path, mode, *args, **kwargs)
        import secrets

        probe = real.path.join(real.fsdecode(path), f".haskap-writable-{secrets.token_hex(8)}")
        try:
            fd = real.open(probe, real.O_CREAT | real.O_EXCL | real.O_WRONLY, 0o600)
        except FileExistsError:
            return True
        except OSError:
            return False
        real.close(fd)
        try:
            real.unlink(probe)
        except OSError:
            pass
        return True

    def __getattr__(self, name):
        return getattr(self._real, name)


# Makes tempfile, once a program imports it (or now, if it is already), stop at a folder it may
#   not write (_WritableTried) instead of trying about 2**31 names there.
def _tempfile_sees_refusals() -> None:
    def fix(module):
        real = getattr(module, "_os", None)
        if real is not None and not isinstance(real, _WritableTried):
            module._os = _WritableTried(real)

    if "tempfile" in sys.modules:
        fix(sys.modules["tempfile"])
    else:
        _after_import("tempfile", fix)


# Gives numba, unless NUMBA_CACHE_DIR names one, the folder it caches in on Linux:
#   $XDG_CACHE_HOME/numba, else ~/.cache/numba in the home the jail names (a run's, kept across
#   its commands; HOME, else USERPROFILE).
def _numba_caches_in_home() -> None:
    if os.environ.get("NUMBA_CACHE_DIR"):
        return
    base = os.environ.get("XDG_CACHE_HOME", "")
    home = os.environ.get("HOME") or os.environ.get("USERPROFILE") or ""
    if not base and home:
        base = os.path.join(home, ".cache")
    if base:
        os.environ["NUMBA_CACHE_DIR"] = os.path.join(base, "numba")


# Names socket.AF_UNIX (Winsock's, 1) where Python on Windows does not: now if the program
#   has imported socket already, else once it does.
def _unix_family_named() -> None:
    def fix(module) -> None:
        if not hasattr(module, "AF_UNIX"):
            module.AF_UNIX = 1

    if "socket" in sys.modules:
        fix(sys.modules["socket"])
    else:
        _after_import("socket", fix)


# Runs the sitecustomize this one stands in front of, as site would have.
def _next_sitecustomize() -> None:
    import importlib.machinery
    import importlib.util

    here = os.path.normcase(os.path.dirname(os.path.abspath(__file__)))
    rest = [p for p in sys.path
            if os.path.normcase(os.path.abspath(p or os.curdir)) != here]
    spec = importlib.machinery.PathFinder.find_spec("sitecustomize", rest)
    if spec is None or spec.loader is None:
        return
    module = importlib.util.module_from_spec(spec)
    sys.modules["sitecustomize"] = module
    spec.loader.exec_module(module)


if sys.platform == "win32":
    try:
        inside = _in_container()
    except OSError:
        inside = False
    if inside:
        _private_folders_inherit()
        _appdirs_from_environment()
        _tunnel_ports()
        _loopback_ports()
        _asyncio_pipes_local()
        _multiprocessing_pipes_local()
        _tempfile_sees_refusals()
        _numba_caches_in_home()
        _unix_family_named()
_next_sitecustomize()
