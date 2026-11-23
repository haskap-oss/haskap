# harness/entries/way_out.py
# Purpose: The single way out of the jail of a catalog entry that must reach hosts of its
#   own (manifest network.hosts: a vulnerability database, a package registry) or a target
#   app (manifest network.target: app — a security scanner's confirmed target) besides its
#   model: one Unix socket, bound into the jail behind the same in-jail forwarder as every
#   entry's, that carries both. A plain HTTP request (the entry's model client, at the
#   proxy's address inside the jail) is relayed to Haskap's model proxy, which admits and
#   charges it on the run's grant as always; a CONNECT is an allow-list proxy: only to one
#   of exactly the manifest's hosts, only on port 443, the TLS session the entry's own (its
#   certificates checked against the real ones); a CONNECT or plain request to the target
#   app's exact address is allowed on any port (private/local addresses included, since the
#   person confirmed the target). Everything else is refused with 403 and recorded (``seen``),
#   and harness.entries.run turns every refused target into an adapter_control "gate_refused"
#   event.
# Used by: harness.entries.run (the way out of an entry with network.hosts), tests/entries.
#
# On macOS the same gate listens on a loopback TCP port (``loopback``), the one endpoint the
# entry's Seatbelt policy allows (net "registries"): the entry reaches its hosts through its
# proxy variables, as every Linux jail without network.web does. The public-web mode and
# interception need Linux's transparent network namespace and are refused on a Mac
# (harness.entries.needs.network_problem).
#
# Every connection to one of the entry's own hosts, allowed or refused, is also recorded in
# the run's hosts.jsonl (``record``: when, the host and port, whether it was let through and
# why not), so each run's use of its declared hosts is counted and shown (hosts_reached). A
# CONNECT carries one TLS session, so a connection is what can be counted, not the requests
# inside it.
#
# On a plan whose own client reaches it through a gate (Claude Code on the Claude plan),
# the plan's hosts are on the same allow-list, admitted only while the plan's connection is
# on (``plan_hosts``, ``admit``); the entry's own hosts do not depend on that switch.
#
# An entry that reads public web pages itself (manifest network.web: public) has the same
# gate open to the public web too (``web``), by the browser relay's gate's rules
# (harness.runtime.browser_gate.vetted, Haskap's fetch's address rules): any public address,
# ports 80 and 443 only, every address its name resolves to checked and the connection made
# to a checked address; a CONNECT tunnelled, a plain http:// request sent on with its request
# line made relative. Each connection (so each redirect, which is a connection of its own) is
# checked, counted against the run's web limit (``web_limit``: the one past it is refused,
# and ``stopped_why`` set and ``on_limit`` called, so the run stops) and recorded in
# hosts.jsonl ("web": true).

from __future__ import annotations

import contextlib
import json
import os
import socket
import threading
from datetime import UTC, datetime
from pathlib import Path

from harness.subscription import zai_gate
from harness.subscription.zai_gate import CONNECT_TIMEOUT, MAX_HEADER

_FORBIDDEN = b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n"
RECORD = "hosts.jsonl"


# The way out: an allow-list CONNECT gate for ``hosts`` (and ``plan_hosts``) on port 443,
# and optionally the person's confirmed target app on its exact port (``target``),
# relaying every other request to the model proxy on loopback ``relay_port`` (refused when
# None). Serves from construction until ``close`` (zai_gate.Gate's socket, record and stop).
class HostsGate(zai_gate.Gate):

    # Inputs: ``loopback`` listens on 127.0.0.1 (``url``) instead of a Unix socket: macOS,
    #   where the entry's Seatbelt policy allows its jail exactly this one loopback endpoint
    #   and the entry reaches it through its proxy variables (no network namespace there, so
    #   no transparent way out: needs.network_problem); ``hosts`` the entry's own hosts; ``relay_port`` the model proxy's port, or
    #   None for no proxy (a plan reached through its gate); ``plan_hosts`` and ``admit``
    #   the plan's hosts and its switch; ``target`` the person's confirmed target app as
    #   (host, port), or None; ``resolve`` and ``parent`` as zai_gate.Gate's.
    # Errors: OSError from binding the socket.
    def __init__(self, hosts: tuple[str, ...], *, relay_port: int | None = None,
                 plan_hosts: tuple[str, ...] = (), admit=None, resolve=None,
                 parent=None, record: Path | None = None, entry_id: str = "",
                 web: bool = False, web_limit: int = 0, local: bool | None = None,
                 on_limit=None, target: tuple[str, int] | None = None,
                 loopback: bool = False) -> None:
        self.relay_port = relay_port
        if local is None:
            from harness.paths import local_only

            local = local_only()
        self.web, self.web_limit, self.local = bool(web), max(0, int(web_limit)), bool(local)
        self.web_used, self.stopped_why, self.on_limit = 0, "", on_limit
        # Its public-web connections, allowed or refused (the run's page shows them).
        self.web_seen: list[dict] = []
        self._web_lock = threading.Lock()
        self.record, self.entry_id = (Path(record) if record else None), entry_id
        self.entry_hosts = frozenset(h.lower() for h in hosts)
        self.plan_hosts = frozenset(h.lower() for h in plan_hosts) - self.entry_hosts
        self.plan_admit = admit
        # The person's confirmed target app: (host, port) the entry may connect to on any
        # port, private/local addresses allowed.
        self.target_app = ((target[0].lower(), int(target[1])) if target else None)
        super().__init__(tuple(self.entry_hosts | self.plan_hosts), resolve=resolve,
                         parent=parent, loopback=loopback)

    # Notes a target (zai_gate.Gate's ``seen``) and, for one of the entry's own hosts, adds it
    # to the run's record.
    def _note(self, target: str, allowed: bool, why: str = "", web: bool = False,
              app_target: bool = False) -> None:
        super()._note(target, allowed, why)
        if web:
            with self._web_lock:
                self.web_seen.append({"target": target, "allowed": allowed, "why": why})
        host = target.rpartition(":")[0]
        if self.record is None or (host not in self.entry_hosts and allowed
                                   and not web and not app_target):
            return
        row = {"ts": datetime.now(UTC).isoformat(timespec="seconds"), "entry_id": self.entry_id,
               "target": target, "allowed": allowed, **({"web": True} if web else {}),
               **({"app_target": True} if app_target else {}),
               **({"why": why} if why else {})}
        with contextlib.suppress(OSError):
            fd = os.open(self.record, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW
                         | os.O_CLOEXEC, 0o644)
            try:
                os.write(fd, (json.dumps(row) + "\n").encode("utf-8"))
            finally:
                os.close(fd)

    # Serves one client: reads its request head, then tunnels an allowed CONNECT, relays
    # any other request to the model proxy (the whole connection from then on), or refuses
    # with 403. Socket errors close the client and are not raised.
    def _one(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(CONNECT_TIMEOUT)
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk or len(buf) > MAX_HEADER:
                    return conn.close()
                buf += chunk
            head, _, rest = buf.partition(b"\r\n\r\n")
            self._wait_while_held()
            line = head.split(b"\r\n", 1)[0].decode("latin-1")
            parts = line.split(" ")
            if len(parts) >= 2 and parts[0].upper() == "CONNECT":
                return self._connect(conn, parts[1], rest, _named(head))
            if (self.target_app and len(parts) == 3
                    and parts[1].lower().startswith("http://")
                    and self._is_target_url(parts[1])):
                return self._target_plain(conn, head, parts[0], parts[1], rest)
            if self.web and len(parts) == 3 and parts[0] == "RESOLVE":
                # A name the jail's resolver asks for (harness.runtime.netjail_forward).
                return self._resolve(conn, parts[1])
            if len(parts) == 3 and parts[0] == "RESOLVE" \
                    and parts[1].lower().rstrip(".") in self.entry_hosts:
                # A transparent jail on hosts alone (a service stack's egress): its own hosts'
                # names, and nothing else, are looked up for it (each look-up recorded).
                self._note(f"{parts[1].lower().rstrip('.')}:dns", True)
                return self._resolve(conn, parts[1].rstrip("."))
            if self.web and len(parts) == 3 and parts[1].lower().startswith("http://"):
                # A plain request for a public page (absolute form, as to a proxy); the model
                # client's own requests name only a path.
                return self._plain(conn, head, parts[0], parts[1], rest)
            if self.relay_port is None:
                self._note(line[:120], False, "not a CONNECT")
                conn.sendall(_FORBIDDEN)
                return conn.close()
            try:
                up = socket.create_connection(("127.0.0.1", self.relay_port),
                                              timeout=CONNECT_TIMEOUT)
            except OSError:
                return conn.close()
            self._tunnel(conn, up, buf, b"")
        except OSError:
            with contextlib.suppress(OSError):
                conn.close()

    # Connects an allowed CONNECT ``target`` (host:port) and pipes it; refuses (403, noted)
    # one that is not on the allow-list, not port 443, or a plan host while the plan is off.
    def _connect(self, conn: socket.socket, target: str, rest: bytes,
                 name: str = "") -> None:
        host, _, port = target.rpartition(":")
        host = host.strip("[]").lower()
        shown = f"{host}:{port}"
        if self.target_app and host == self.target_app[0] and port == str(self.target_app[1]):
            return self._target_open(conn, host, int(port), rest)
        if self.web and not (host in self.hosts and port == "443"):
            return self._web_open(conn, host, port, rest, None, name)
        named = name.lower().rpartition(":")[0] if name.count(":") == 1 else name.lower()
        named = named.rstrip(".")
        if host not in self.hosts and named in self.entry_hosts and port == "443" \
                and self._resolves_to(named, host):
            # A transparent jail's connection to an address of one of its own hosts, named
            # by the client (its TLS server name): allowed as that host, to that address.
            shown = f"{named}:{port}"
            try:
                up = socket.create_connection(self.resolve(host, 443), timeout=CONNECT_TIMEOUT)
            except OSError as exc:
                self._note(shown, False, f"unreachable: {type(exc).__name__}")
                conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                return conn.close()
            self._note(shown, True)
            return self._tunnel(conn, up, rest, b"HTTP/1.1 200 Connection established\r\n\r\n")
        if host not in self.hosts or port != "443":
            self._note(shown, False, "not on the allow-list")
            conn.sendall(_FORBIDDEN)
            return conn.close()
        if host in self.plan_hosts and self.plan_admit is not None and not self.plan_admit():
            self._note(shown, False, "the connection is turned off")
            conn.sendall(_FORBIDDEN)
            return conn.close()
        try:
            up = socket.create_connection(self.resolve(host, 443), timeout=CONNECT_TIMEOUT)
        except OSError as exc:
            self._note(shown, False, f"unreachable: {type(exc).__name__}")
            conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            return conn.close()
        self._note(shown, True)
        self._tunnel(conn, up, rest, b"HTTP/1.1 200 Connection established\r\n\r\n")

    # Sends on a plain http:// request for a public page (``target`` its absolute URL), its
    # request line made relative and its proxy headers taken out, one request per
    # connection; refuses (403) a target it cannot read.
    def _plain(self, conn: socket.socket, head: bytes, method: str, target: str,
               rest: bytes) -> None:
        from urllib.parse import urlsplit

        from harness.runtime import browser_gate

        try:
            u = urlsplit(target)
            port = str(u.port or 80)
        except ValueError:
            u, port = None, ""
        if u is None or not u.hostname:
            self._note(target[:200], False, "not a page's address", web=True)
            conn.sendall(_FORBIDDEN)
            return conn.close()
        path = (u.path or "/") + (f"?{u.query}" if u.query else "")
        first = browser_gate._relative(head, method, path) + b"\r\n\r\n" + rest
        return self._web_open(conn, u.hostname, port, b"", first)

    # Connects a public page's ``host``:``port`` when the rules and the run's web limit allow
    # it, then tunnels (``first`` None: a CONNECT, answered 200, ``rest`` sent on) or sends
    # ``first`` (a plain request); refuses with 403 (nothing sent) or 502 (unreachable),
    # noted and recorded either way.
    def _web_open(self, conn: socket.socket, host: str, port: str, rest: bytes,
                  first: bytes | None, name: str = "") -> None:
        from harness.runtime import browser_gate

        host = host.strip("[]").lower()
        # An address reached by a redirected connection is recorded with the name its client
        # gave (its TLS server name or Host header), when it gave one.
        shown = f"{name} ({host}):{port}" if name and name != host else f"{host}:{port}"
        try:
            n = int(port)
        except ValueError:
            n = -1
        addresses, why = (browser_gate.vetted(host, n, local=self.local) if n > 0
                          else ((), "no port"))
        if not why:
            with self._web_lock:
                if self.web_used >= self.web_limit:
                    why = (f"the run's web limit is reached ({self.web_limit} connections); "
                           "this one was not made and the run is stopped")
                    first_stop = not self.stopped_why
                    self.stopped_why = self.stopped_why or why
                else:
                    first_stop = False
                    self.web_used += 1
            if why and first_stop and self.on_limit is not None:
                self.on_limit(why)
        if why:
            self._note(shown, False, why, web=True)
            conn.sendall(_FORBIDDEN)
            return conn.close()
        up, error = None, None
        for family, sockaddr in addresses:
            try:
                up = socket.socket(family, socket.SOCK_STREAM)
                up.settimeout(CONNECT_TIMEOUT)
                up.connect(sockaddr)
                break
            except OSError as exc:
                error = exc
                with contextlib.suppress(OSError):
                    up.close()
                up = None
        if up is None:
            self._note(shown, False, f"unreachable: {type(error).__name__}", web=True)
            conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            return conn.close()
        self._note(shown, True, web=True)
        if first is None:
            self._tunnel(conn, up, rest, b"HTTP/1.1 200 Connection established\r\n\r\n")
        else:
            self._tunnel(conn, up, first, b"")

    # Whether ``url`` (an absolute http:// URL) names the confirmed target app.
    def _is_target_url(self, url: str) -> bool:
        from urllib.parse import urlsplit

        try:
            u = urlsplit(url)
            host = (u.hostname or "").lower()
            port = u.port or 80
        except ValueError:
            return False
        return self.target_app is not None and host == self.target_app[0] and port == self.target_app[1]

    # Connects to the confirmed target app: exactly its host:port, whatever the address
    # (private, local, loopback all allowed — the person confirmed it). Every connection is
    # recorded as an app-target connection in the run's hosts record.
    def _target_open(self, conn: socket.socket, host: str, port: int,
                     rest: bytes) -> None:
        shown = f"{host}:{port}"
        try:
            up = socket.create_connection((host, port), timeout=CONNECT_TIMEOUT)
        except OSError as exc:
            self._note(shown, False, f"target unreachable: {type(exc).__name__}",
                       app_target=True)
            conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            return conn.close()
        self._note(shown, True, app_target=True)
        self._tunnel(conn, up, rest, b"HTTP/1.1 200 Connection established\r\n\r\n")

    # Sends a plain HTTP request to the confirmed target app (absolute form made relative),
    # one request per connection; recorded as an app-target connection.
    def _target_plain(self, conn: socket.socket, head: bytes, method: str, url: str,
                      rest: bytes) -> None:
        from urllib.parse import urlsplit

        from harness.runtime import browser_gate

        try:
            u = urlsplit(url)
            host = (u.hostname or "").lower()
            port = u.port or 80
        except ValueError:
            self._note(url[:200], False, "not a valid URL", app_target=True)
            conn.sendall(_FORBIDDEN)
            return conn.close()
        shown = f"{host}:{port}"
        path = (u.path or "/") + (f"?{u.query}" if u.query else "")
        first = browser_gate._relative(head, method, path) + b"\r\n\r\n" + rest
        try:
            up = socket.create_connection((host, port), timeout=CONNECT_TIMEOUT)
        except OSError as exc:
            self._note(shown, False, f"target unreachable: {type(exc).__name__}",
                       app_target=True)
            conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            return conn.close()
        self._note(shown, True, app_target=True)
        self._tunnel(conn, up, first, b"")

    # Returns: Whether ``address`` is one of the public addresses ``name`` resolves to now (the
    #   rules a RESOLVE answer follows), so a connection to it is one to that host.
    def _resolves_to(self, name: str, address: str) -> bool:
        from harness.runtime import browser_gate

        addresses, why = browser_gate.vetted(name, 443, local=self.local)
        return not why and any(str(a[0]) == address for _fam, a in addresses)

    # Answers a RESOLVE of ``name`` from the jail's resolver: its addresses (IPv4) as a JSON
    # list when every address it has is public (browser_gate.vetted, as a connection to it
    # would be checked), else 403, noted and recorded.
    def _resolve(self, conn: socket.socket, name: str) -> None:
        from harness.runtime import browser_gate

        addresses, why = browser_gate.vetted(name, 443, local=self.local)
        if why:
            self._note(f"{name.lower()}:dns", False, why, web=True)
            conn.sendall(_FORBIDDEN)
            return conn.close()
        v4 = sorted({str(a[0]) for fam, a in addresses if fam == socket.AF_INET})
        body = json.dumps(v4).encode()
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                     + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
        conn.close()

    # Answers ``hello`` (if any) to the client, sends ``first`` upstream, then pipes both
    # ways until either side closes; ``up`` is closed here if that fails before the pipe.
    def _tunnel(self, conn: socket.socket, up: socket.socket, first: bytes,
                hello: bytes) -> None:
        handed = False
        try:
            conn.settimeout(None)
            up.settimeout(None)
            if hello:
                conn.sendall(hello)
            if first:
                up.sendall(first)
            threading.Thread(target=zai_gate._pipe, args=(conn, up), daemon=True).start()
            handed = True
            zai_gate._pipe(up, conn)
        finally:
            if not handed:
                with contextlib.suppress(OSError):
                    up.close()


# Returns: The name a redirected connection's client gave (its X-Haskap-Name header, set by
#   harness.runtime.netjail_forward), else "".
def _named(head: bytes) -> str:
    for line in head.split(b"\r\n")[1:]:
        key, _, value = line.partition(b":")
        if key.strip().lower() == b"x-haskap-name":
            name = value.strip().decode("ascii", "replace").lower()
            return name if all(c.isalnum() or c in ".-" for c in name) else ""
    return ""


# Returns: The rows of a run's hosts record (oldest first).
def rows(run_dir: Path) -> list[dict]:
    out = []
    with contextlib.suppress(OSError):
        for ln in (Path(run_dir) / RECORD).read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError):
                out.append(json.loads(ln))
    return out
