# harness/runtime/egress_guard.py
# Purpose: Outbound HTTP for Haskap's own clients, and the in-process socket guard for local-only processes.
# Used by: harness.runtime.proxy, harness.runtime.provider_keys, harness.runtime.isolation, harness.github.client,
#   harness.providers.quota_zai, harness.providers.route_policy, harness.subscription.openai_signin, harness.cli,
#   tests/conftest.py.
# urlopen is the HTTP entry for the model proxy, the GitHub client, provider key checks,
# sign-in and quota requests. In an ordinary process it is urllib's urlopen with a
# redirect policy. In a local-only process (HASKAP_LOCAL_ONLY=1: the demo and the test
# stand-ins) a URL whose host is not 127.0.0.1, localhost or ::1 is refused before
# anything is sent, a redirect to such a host is refused, not followed, and proxy
# settings in the environment are ignored. HASKAP_NETWORK_ALLOW does not apply to urlopen.
# install_socket_guard patches socket.socket.connect and connect_ex in this process
# only. It does not reach child processes or native code that opens its own sockets,
# and a datagram sent with sendto on an unconnected socket is not checked.

from __future__ import annotations

import http.client
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from harness.paths import is_loopback, local_only

REFUSED = "this instance only reaches local stand-ins"


# Raised when a local-only process requests, or is redirected to, a URL whose host is
# not 127.0.0.1, localhost or ::1. Nothing was sent to that host. A URLError subclass,
# so callers that catch URLError also catch it; url keeps the refused URL.
class LocalOnlyRefused(urllib.error.URLError):

    # Builds the message from the refused URL's host; how is "request" or "redirect".
    def __init__(self, url: str, how: str = "request"):
        super().__init__(f"{how} to {urlsplit(url).hostname or url} refused: {REFUSED}")
        self.url = url


# Redirect handler that follows redirects as urllib does, except that in a local-only
# process a redirect to a non-loopback host raises LocalOnlyRefused.
class _Redirects(urllib.request.HTTPRedirectHandler):

    # Returns: The new request from urllib's handler.
    # Errors: Raises LocalOnlyRefused for a non-loopback target in a local-only process.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if local_only() and not is_loopback(newurl):
            raise LocalOnlyRefused(newurl, "redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


# Redirect handler that never follows a redirect: urllib then raises the 3xx response
# as HTTPError. Used for credentialed requests, because urllib copies Authorization
# and x-api-key to the redirect target.
class _NoRedirects(urllib.request.HTTPRedirectHandler):

    # Returns: None, so urllib does not follow the redirect.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# The HTTPS handler of urlopen's own openers: urllib's, whose certificates are read (its default verification)
# when a request needs them, for each one anew, not when the handler is made.
class EachHTTPS(urllib.request.HTTPSHandler):

    # Leaves out the certificates urllib's handler reads here.
    def __init__(self) -> None:
        super().__init__(context=_LATER)

    # Opens req with the certificates this computer trusts now.
    def https_open(self, req):
        return self.do_open(http.client.HTTPSConnection, req,
                            context=urllib.request.HTTPSHandler()._context)


# In place of a context where one is made for each request; never used to connect.
_LATER = object()
# The openers made so far, by the classes of their handlers: (the proxy settings it was made for, the opener).
_OPENERS: dict[tuple, tuple[dict, urllib.request.OpenerDirector]] = {}


# Returns: An opener with ``classes`` in place of urllib's own handlers of the same kind, which goes through
#   ``proxies``: the one made before, while the proxy settings are what they were. (Making one takes longer than all
#   else urllib does for a request. Many threads use it at once: neither it nor a handler keeps anything of a request.)
def _opener(proxies: dict, *classes: type) -> urllib.request.OpenerDirector:
    made = _OPENERS.get(classes)
    if made is None or made[0] != proxies:
        made = (proxies, urllib.request.build_opener(urllib.request.ProxyHandler(proxies), *classes))
        _OPENERS[classes] = made
    return made[1]


# Opens a URL under the local-only rule and the chosen redirect policy.
# Inputs: req is a Request or URL string; handlers are classes that replace urllib's own
#   handlers of the same kind, made once for all requests (the proxy's track each request's
#   connection by what the Request carries); redirects=False returns a redirect as HTTPError
#   with its 3xx status, never followed.
# Returns: The urllib response object.
# Errors: Raises LocalOnlyRefused in a local-only process when the URL host is not
#   loopback (nothing sent); through urllib: URLError, HTTPError, timeouts, and
#   LocalOnlyRefused from _Redirects.
# Side effects: Network request.
def urlopen(req: urllib.request.Request | str, timeout: float, handlers: tuple[type, ...] = (EachHTTPS,),
            redirects: bool = True):
    url = req.full_url if isinstance(req, urllib.request.Request) else req
    # The proxy settings of now. In a local-only process none, so a loopback request is not
    # handed to a proxy elsewhere.
    proxies: dict = {}
    if not local_only():
        proxies = urllib.request.getproxies()
    elif not is_loopback(url):
        raise LocalOnlyRefused(url)
    opener = _opener(proxies, _Redirects if redirects else _NoRedirects, *handlers)
    return opener.open(req, timeout=timeout)


# ------------------------------------------------------------------ sockets

_GUARDED = False


# Returns: Whether install_socket_guard has patched this process's sockets.
def guarded() -> bool:
    return _GUARDED


# Whether a socket address counts as local for the guard.
# Returns: True for any AF_UNIX address, a loopback IP (scope suffix ignored), or the
#   host name "localhost"; False for every other name or address.
def _loopback_address(family, address) -> bool:
    import ipaddress
    import socket

    # Python on Windows names no AF_UNIX, though Winsock has it (1, as harness.runtime.
    # winsock_unix's sockets report it).
    if family == getattr(socket, "AF_UNIX", 1):
        return True
    host = address[0] if isinstance(address, tuple) and address else address
    try:
        return ipaddress.ip_address(str(host).split("%", 1)[0]).is_loopback
    except ValueError:
        return str(host) in ("localhost",)


# Hosts a local-only process may still reach through the socket guard, by name: only
# the npm registry packages are installed from, which is not a model provider and is sent no credential. Set by
# harness.runtime.isolation and tests/conftest.py; empty elsewhere.
ALLOW_ENV = "HASKAP_NETWORK_ALLOW"
_ALLOWED_IPS: dict[str, set[str]] = {}


# Whether address is one of the IPs that the names in HASKAP_NETWORK_ALLOW resolve to.
# Returns: False when the variable is empty. The address's host is compared as a
#   string, so a host name (not an IP) in the address never matches.
# Side effects: Resolves each name once per process (DNS) and caches the result in
#   _ALLOWED_IPS; a name that fails to resolve is cached as allowing nothing.
def _allowed(address) -> bool:
    import os
    import socket

    names = [h.strip() for h in os.environ.get(ALLOW_ENV, "").split(",") if h.strip()]
    if not names:
        return False
    host = str(address[0] if isinstance(address, tuple) and address else address).split("%", 1)[0]
    for name in names:
        if name not in _ALLOWED_IPS:
            try:
                _ALLOWED_IPS[name] = {str(ai[4][0]) for ai in socket.getaddrinfo(name, None)}
            except OSError:
                _ALLOWED_IPS[name] = set()
        if host in _ALLOWED_IPS[name]:
            return True
    return False


# Refuses, in this process, every socket connection whose address is not local
# (_loopback_address) and not an allowed IP (_allowed). Guards the clients that do not
# use urlopen (litellm, httpx, the SDK) in local-only processes: the demo, isolated
# development state and the test suite.
# Returns: True if this call installed the guard; False if it was already installed.
# Side effects: Replaces socket.socket.connect and connect_ex for the whole process
#   and sets _GUARDED. Not reversible. A refused connect raises ConnectionRefusedError;
#   a refused connect_ex returns errno.ECONNREFUSED. The check runs before the real
#   connect, so nothing is sent to a refused address.
def install_socket_guard() -> bool:
    global _GUARDED
    import socket

    if _GUARDED:
        return False
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex

    # Patched socket.socket.connect: checks the address, then calls the real connect.
    # Errors: Raises ConnectionRefusedError for a refused address.
    def connect(self, address):
        if not _loopback_address(self.family, address) and not _allowed(address):
            raise ConnectionRefusedError(f"connection to {address!r} refused: {REFUSED}")
        return real_connect(self, address)

    # Patched socket.socket.connect_ex.
    # Returns: errno.ECONNREFUSED for a refused address; else the real connect_ex result.
    def connect_ex(self, address):
        if not _loopback_address(self.family, address) and not _allowed(address):
            import errno

            return errno.ECONNREFUSED
        return real_connect_ex(self, address)

    socket.socket.connect = connect                 # type: ignore[method-assign]
    socket.socket.connect_ex = connect_ex           # type: ignore[method-assign]
    _GUARDED = True
    return True
