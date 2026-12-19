# harness/runtime/netjail_forward.py
# Purpose: Standalone in-jail relay (standard library only, run with the system Python and
#   -I) of a jail made by harness.runtime.netjail, whose network sends its web connections and
#   DNS queries here. It serves, each to the jail's one bound Unix socket (the run's gate,
#   harness.entries.way_out.HostsGate in its public-web mode):
#   * 127.0.0.1:PORT, joined to the socket as it is (the entry's model client and any client
#     that uses the proxy, as in every jail);
#   * 127.0.0.1:TCP_PORT, where the namespace redirects every connection to ports 80 and 443:
#     the address and port it was made to (SO_ORIGINAL_DST) asked of the gate as a CONNECT,
#     with the name the client gave (a TLS ClientHello's server name, or an HTTP Host
#     header, read without consuming it) for the gate's records; the connection is closed
#     when the gate refuses it;
#   * 127.0.0.1:DNS_PORT (UDP and TCP), where every DNS query is redirected: an A query's
#     name asked of the gate (RESOLVE), answered with the public addresses the gate gives, or
#     refused; an MX query's name asked of the gate too (MX: for an entry's mail checks,
#     manifest network.mail), answered with the mail servers it gives, with none when it
#     refuses, or SERVFAIL when it could not look them up; any other query is answered with no
#     records.
#   With ``--intercept DIR`` (manifest ``intercept``: a tool that hard-codes a model
#   provider's address), the hosts DIR's routes.json names are answered by the resolver with
#   an address of its own (INTERCEPT_ADDRESS, so the namespace sends their connections here),
#   and a connection whose TLS server name is one of them is ended here with that host's
#   certificate (signed by the run's own authority, harness.entries.intercept): each request
#   is read, its path given the proxy's own form (the route's prefix left out), every key the
#   tool sent (Authorization, x-api-key, x-goog-api-key, a key= query) replaced by the run's
#   grant token on that host's connection, and sent to the socket as a plain request to
#   Haskap's proxy, whose answer goes back to the tool. One request per connection; a
#   websocket's upgrade (OpenAI's Realtime API) keeps its connection open both ways after it.
#   Then it replaces itself with the command, given the environment read from ``--env-fd``
#   when there is one (harness.runtime.env_exec), never its own.
# Used by: harness.runtime.jail (Forward with ``transparent``), harness.runtime.netjail.
#
#   python3 -I netjail_forward.py [--env-fd FD] PORT TCP_PORT DNS_PORT SOCKET
#       [--intercept DIR] -- COMMAND [ARGS...]

import json
import os
import socket
import ssl
import struct
import sys
import threading
import urllib.parse

SO_ORIGINAL_DST = 80
# The ports whose protocol's server speaks first: SMTP (25, 587), POP3 (110), IMAP (143).
SERVER_FIRST = frozenset({25, 110, 143, 587})
# The address an intercepted host is answered with (TEST-NET-2: never a real host), so its
# connections go to the relay; and the routes and certificates' folder (``--intercept``).
INTERCEPT_ADDRESS = "198.51.100.7"
INTERCEPT = {"dir": "", "routes": {}}
MAX_HEAD = 65536
MAX_BODY = 64 * 1024 * 1024
# The request headers that carry a key or name the connection: dropped, the grant's set.
_DROPPED = {"host", "authorization", "x-api-key", "x-goog-api-key", "connection",
            "content-length", "transfer-encoding", "proxy-authorization", "proxy-connection",
            "keep-alive", "te", "upgrade"}


def _pipe(a, b):
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
    except OSError:
        pass
    finally:
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def _gate(path):
    up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    up.connect(path)
    return up


# Returns: The server name of a TLS ClientHello in ``data``, else "".
def _sni(data):
    try:
        if len(data) < 43 or data[0] != 0x16 or data[5] != 0x01:
            return ""
        i = 43
        i += 1 + data[i]                                    # session id
        i += 2 + struct.unpack("!H", data[i:i + 2])[0]      # cipher suites
        i += 1 + data[i]                                    # compression
        end = i + 2 + struct.unpack("!H", data[i:i + 2])[0]
        i += 2
        while i + 4 <= end:
            kind, size = struct.unpack("!HH", data[i:i + 4])
            if kind == 0:
                n = struct.unpack("!H", data[i + 7:i + 9])[0]
                return data[i + 9:i + 9 + n].decode("ascii", "replace")
            i += 4 + size
    except (IndexError, struct.error):
        pass
    return ""


# Returns: The Host header of a plain HTTP request's start in ``data``, else "".
def _host(data):
    head = data.split(b"\r\n\r\n", 1)[0].decode("latin-1", "replace")
    for line in head.split("\r\n")[1:]:
        name, _, value = line.partition(":")
        if name.strip().lower() == "host":
            return value.strip().rsplit(":", 1)[0] if not value.strip().startswith("[") \
                else value.strip()
    return ""


def _transparent(conn, path):
    try:
        raw = conn.getsockopt(socket.SOL_IP, SO_ORIGINAL_DST, 16)
        port, packed = struct.unpack("!2xH4s8x", raw)
        ip = socket.inet_ntoa(packed)
        # A protocol whose server speaks first (SMTP, POP3, IMAP before STARTTLS) sends no
        # first bytes to peek at.
        first = b""
        if port not in SERVER_FIRST:
            conn.settimeout(5)
            try:
                first = conn.recv(4096, socket.MSG_PEEK)
            except OSError:
                first = b""
            conn.settimeout(None)
        name = _sni(first) or (_host(first) if port == 80 else "")
        if port == 443 and name in INTERCEPT["routes"]:
            return _intercept(conn, name, path)
        _tunnel(conn, path, ip, port, name)
    except OSError:
        try:
            conn.close()
        except OSError:
            pass


# Joins ``conn`` to ``ip``:``port`` through the gate at Unix socket ``path``: a CONNECT naming
#   ``name`` (the name the client gave, for the gate's records; "" for none), the connection
#   closed when the gate refuses it, cannot be reached, or either side breaks. Also Windows' mail
#   relay's (harness.runtime.windows_forward --mail), for a port-25 connection its launch's
#   debugger sent there.
def _tunnel(conn, path, ip, port, name):
    try:
        up = _gate(path)
        head = f"CONNECT {ip}:{port} HTTP/1.1\r\nHost: {ip}:{port}\r\n"
        if name and all(c.isalnum() or c in ".-" for c in name):
            head += f"X-Haskap-Name: {name}\r\n"
        up.sendall((head + "\r\n").encode("ascii"))
        answer = b""
        while b"\r\n\r\n" not in answer:
            chunk = up.recv(4096)
            if not chunk:
                break
            answer += chunk
        if not answer.startswith(b"HTTP/1.1 200"):
            up.close()
            conn.close()
            return
        # What came after the gate's answer is the server's (a server that speaks first, SMTP's
        # greeting, can be read with it).
        early = answer.partition(b"\r\n\r\n")[2]
        if early:
            conn.sendall(early)
        threading.Thread(target=_pipe, args=(conn, up), daemon=True).start()
        _pipe(up, conn)
    except OSError:
        try:
            conn.close()
        except OSError:
            pass


# Returns: The gate's addresses for ``name`` (public IPv4 only), or None when refused.
def _resolve(path, name):
    try:
        up = _gate(path)
        up.sendall(f"RESOLVE {name} HTTP/1.1\r\n\r\n".encode("ascii"))
        got = b""
        while True:
            chunk = up.recv(4096)
            if not chunk:
                break
            got += chunk
        up.close()
        head, _, body = got.partition(b"\r\n\r\n")
        if not head.startswith(b"HTTP/1.1 200"):
            return None
        return [a for a in json.loads(body or b"[]") if isinstance(a, str)]
    except (OSError, ValueError):
        return None


# Returns: The gate's mail servers for domain ``name`` as [(preference, name)]; [] when it
#   refuses (an entry without mail checks); None when it could not look them up.
def _mx(path, name):
    try:
        up = _gate(path)
        up.sendall(f"MX {name} HTTP/1.1\r\n\r\n".encode("ascii"))
        got = b""
        while True:
            chunk = up.recv(4096)
            if not chunk:
                break
            got += chunk
        up.close()
        head, _, body = got.partition(b"\r\n\r\n")
        if head.startswith(b"HTTP/1.1 502"):
            return None
        if not head.startswith(b"HTTP/1.1 200"):
            return []
        return [(int(p), h) for p, h in json.loads(body or b"[]")
                if isinstance(p, int) and 0 <= p <= 65535 and isinstance(h, str)
                and h.isascii() and all(0 < len(lb) <= 63 for lb in h.split("."))]
    except (OSError, ValueError, TypeError):
        return None


# Returns: ``name`` (a host name) in DNS's wire form.
def _wire(name):
    return b"".join(bytes([len(lb)]) + lb.encode("ascii") for lb in name.split(".")) + b"\0"


# Returns: The DNS answer to ``query`` (a DNS message), asking the gate for an A or MX query.
def _answer(path, query):
    if len(query) < 12:
        return b""
    qid, _flags, qd = struct.unpack("!HHH", query[:6])
    i, labels = 12, []
    try:
        while query[i]:
            n = query[i]
            labels.append(query[i + 1:i + 1 + n].decode("ascii"))
            i += 1 + n
        qtype, _qclass = struct.unpack("!HH", query[i + 1:i + 5])
    except (IndexError, UnicodeDecodeError, struct.error):
        return struct.pack("!HHHHHH", qid, 0x8181, 0, 0, 0, 0)     # format error
    question = query[12:i + 5]
    name = ".".join(labels).rstrip(".").lower()
    addresses = []
    rcode = 0
    if qd == 1 and qtype == 15 and name:
        servers = _mx(path, name)
        rrs = [] if servers is None else [
            b"\xc0\x0c" + struct.pack("!HHIHH", 15, 1, 60, 2 + len(_wire(h)), p) + _wire(h)
            for p, h in servers]
        return (struct.pack("!HHHHHH", qid, 0x8180 | (2 if servers is None else 0), 1,
                            len(rrs), 0, 0) + question + b"".join(rrs))
    if qd == 1 and qtype == 1 and name in INTERCEPT["routes"]:
        addresses = [INTERCEPT_ADDRESS]
    elif qd == 1 and qtype == 1 and name:
        got = _resolve(path, name)
        if got is None:
            rcode = 5                                               # refused
        else:
            addresses = got
    answers = b"".join(b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 4)
                       + socket.inet_aton(a) for a in addresses)
    return (struct.pack("!HHHHHH", qid, 0x8180 | rcode, 1, len(addresses), 0, 0)
            + question + answers)


def _dns_udp(port, path):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", port))
    while True:
        query, peer = s.recvfrom(4096)
        threading.Thread(target=lambda q=query, p=peer: s.sendto(_answer(path, q), p),
                         daemon=True).start()


def _dns_tcp_one(conn, path):
    try:
        n = struct.unpack("!H", conn.recv(2))[0]
        query = b""
        while len(query) < n:
            chunk = conn.recv(n - len(query))
            if not chunk:
                break
            query += chunk
        out = _answer(path, query)
        conn.sendall(struct.pack("!H", len(out)) + out)
    except (OSError, struct.error):
        pass
    finally:
        conn.close()


# Returns: (the request's head lines, its body) read from ``f`` (a file over the TLS
#   connection): its body by Content-Length, or decoded from chunks; None for no request.
def _read_request(f):
    head = b""
    while not head.endswith(b"\r\n\r\n"):
        line = f.readline(MAX_HEAD)
        if not line:
            return None
        head += line
        if len(head) > MAX_HEAD:
            return None
    lines = head.decode("latin-1").split("\r\n")[:-2]
    fields = {}
    for ln in lines[1:]:
        k, _, v = ln.partition(":")
        fields[k.strip().lower()] = v.strip()
    body = b""
    if "chunked" in fields.get("transfer-encoding", "").lower():
        while True:
            line = f.readline(1024)
            if not line:
                return None
            size = int(line.split(b";", 1)[0].strip() or b"0", 16)
            # Checked before the chunk is read: a negative size read as -1 would take
            # the rest of the connection, and an oversized one the memory for it.
            if size < 0 or size > MAX_BODY - len(body):
                return None
            if size == 0:
                while True:
                    trailer = f.readline(1024)
                    if trailer in (b"\r\n", b"\n"):
                        break
                    if not trailer:
                        return None
                break
            chunk = b""
            while len(chunk) < size:
                data = f.read(size - len(chunk))
                if not data:
                    return None          # short: not the body its framing promised
                chunk += data
            body += chunk
            if not f.readline(1024):
                return None
    else:
        n = int(fields.get("content-length") or 0)
        if n < 0 or n > MAX_BODY:
            return None
        while len(body) < n:
            data = f.read(n - len(body))
            if not data:
                return None              # short: not the body its framing promised
            body += data
    return lines, body


# Returns: Whether request ``lines`` asks to become a websocket (Upgrade: websocket).
def _upgrade(lines):
    return any(ln.partition(":")[0].strip().lower() == "upgrade"
               and "websocket" in ln.partition(":")[2].lower() for ln in lines[1:])


# Returns: The request ``lines`` and ``body`` as the plain request the proxy takes for route
#   ``route``: its path without the route's prefix (and any key= query), its key headers
#   replaced by the run's grant token, Host the proxy's, and the connection closed after (or,
#   for a websocket's upgrade, kept for it).
def _to_proxy(lines, body, route):
    method, target, _version = (lines[0].split(" ") + ["", "", ""])[:3]
    url = urllib.parse.urlsplit(target)
    path = url.path or "/"
    strip = route.get("strip") or ""
    if strip and (path == strip or path.startswith(strip + "/")):
        path = path[len(strip):] or "/"
    query = urllib.parse.urlencode([(k, v) for k, v in urllib.parse.parse_qsl(
        url.query, keep_blank_values=True) if k != "key"])
    ws = _upgrade(lines)
    out = [f"{method} {path}{'?' + query if query else ''} HTTP/1.1", "Host: 127.0.0.1",
           f"Authorization: Bearer {route['token']}", f"Content-Length: {len(body)}",
           *(("Connection: Upgrade", "Upgrade: websocket") if ws else ("Connection: close",))]
    for ln in lines[1:]:
        k, _, v = ln.partition(":")
        name = k.strip().lower()
        # (A websocket's extensions are not passed: none is agreed through the proxy.)
        if name not in _DROPPED and name != "sec-websocket-extensions":
            out.append(f"{k.strip()}: {v.strip()}")
    return ("\r\n".join(out) + "\r\n\r\n").encode("latin-1") + body


# Ends the tool's TLS connection to intercepted ``name`` with its certificate, and sends its
# request to Haskap's proxy through the socket at ``path`` on the run's grant; the proxy's
# answer goes back to the tool, and the connection is closed.
def _intercept(conn, name, path):
    route = INTERCEPT["routes"][name]
    try:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(os.path.join(INTERCEPT["dir"], f"host-{name}.pem"))
        ctx.set_alpn_protocols(["http/1.1"])
        tls = ctx.wrap_socket(conn, server_side=True)
    except (OSError, ssl.SSLError):
        conn.close()
        return
    try:
        f = tls.makefile("rb")
        got = _read_request(f)
        if got is None:
            tls.close()
            return
        up = _gate(path)
        up.sendall(_to_proxy(got[0], got[1], route))
        if _upgrade(got[0]):
            # A websocket (OpenAI's Realtime API): the tool's frames go on to the proxy as they
            # come, beside the proxy's coming back below.
            def frames():
                try:
                    while True:
                        data = f.read1(65536)
                        if not data:
                            break
                        up.sendall(data)
                except (OSError, ValueError):
                    pass
                finally:
                    try:
                        up.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass

            threading.Thread(target=frames, daemon=True).start()
        while True:
            data = up.recv(65536)
            if not data:
                break
            tls.sendall(data)
        up.close()
    except (OSError, ssl.SSLError, ValueError):
        pass
    finally:
        try:
            tls.close()
        except OSError:
            pass


# Reads the interception's routes from folder ``where`` (``--intercept``).
def load_intercept(where):
    with open(os.path.join(where, "routes.json"), encoding="utf-8") as f:
        routes = json.load(f)
    INTERCEPT["dir"] = where
    INTERCEPT["routes"] = {str(k): v for k, v in routes.items() if isinstance(v, dict)}


def _listen(port):
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(128)
    return srv


def _accepting(srv, handle):
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=handle, args=(conn,), daemon=True).start()


def _plain(conn, path):
    try:
        up = _gate(path)
    except OSError:
        conn.close()
        return
    threading.Thread(target=_pipe, args=(conn, up), daemon=True).start()
    _pipe(up, conn)


def _serve(port, tcp, dns, path, ready):
    plain, trans, dns_tcp = _listen(port), _listen(tcp), _listen(dns)
    threading.Thread(target=_dns_udp, args=(dns, path), daemon=True).start()
    threading.Thread(target=_accepting, args=(trans, lambda c: _transparent(c, path)),
                     daemon=True).start()
    threading.Thread(target=_accepting, args=(dns_tcp, lambda c: _dns_tcp_one(c, path)),
                     daemon=True).start()
    os.write(ready, b"1")
    os.close(ready)
    _accepting(plain, lambda c: _plain(c, path))


def main():
    # No core dump from the forwarder or the command it becomes (it would hold the jail's
    # memory, tokens included); soft and hard, so neither can raise it again.
    import resource

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    argv = sys.argv[1:]
    # The command's environment from a descriptor (harness.runtime.env_exec), read only once
    # the relay is forked (which closes it), so neither holds it in the environment it was
    # started with, nor the relay in its memory.
    env_fd = None
    if argv[:1] == ["--env-fd"]:
        env_fd = int(argv[1])
        argv = argv[2:]
    if len(argv) >= 6 and argv[4] == "--intercept":
        load_intercept(argv[5])
        argv = argv[:4] + argv[6:]
    if len(argv) < 6 or argv[4] != "--":
        raise SystemExit("usage: netjail_forward.py PORT TCP_PORT DNS_PORT SOCKET "
                         "[--intercept DIR] -- COMMAND")
    port, tcp, dns, path = int(argv[0]), int(argv[1]), int(argv[2]), argv[3]
    command = argv[5:]
    r, w = os.pipe()
    if os.fork() == 0:
        os.close(r)
        if env_fd is not None:
            os.close(env_fd)
        os.setsid()
        _serve(port, tcp, dns, path, w)
        os._exit(0)
    os.close(w)
    os.read(r, 1)
    os.close(r)
    if env_fd is None:
        os.execv(command[0], command)
    os.execve(command[0], command, _read_env(env_fd))


# Returns: The environment written as JSON to descriptor ``fd``, read to its end (closed);
#   as harness.runtime.env_exec.read_env (copied: this runs alone, from its bound copy).
def _read_env(fd: int) -> dict:
    chunks = []
    try:
        while True:
            b = os.read(fd, 65536)
            if not b:
                break
            chunks.append(b)
    finally:
        os.close(fd)
    env = json.loads(b"".join(chunks) or b"{}")
    if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                            for k, v in env.items()):
        raise SystemExit("netjail_forward: the environment given is not an object of strings")
    return env


if __name__ == "__main__":
    main()
