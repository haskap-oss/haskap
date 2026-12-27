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
#
# An entry that looks domains up with WHOIS itself (manifest network.whois) has the gate open to
# WHOIS servers too (``whois``): a name its resolver asks for that has a "whois" label
# (whois.iana.org, com.whois-servers.net, a registrar's whois.<name>) is answered with its
# public addresses, which are remembered; a connection to port 43 is let through only to one of
# those addresses. Each look-up and connection is recorded in hosts.jsonl ("whois": true).
#
# An entry that checks mail addresses itself (manifest network.mail: lychee's --include-mail,
# which asks each address's mail server whether it takes the address, as SMTP does before a
# message, and sends none) has the gate open to mail servers too (``mail``): an MX query its
# jail's resolver asks (``MX name``) is answered by the gate's own resolver (``mx_records``),
# the mail servers' names it gives remembered; a look-up of one of those names is answered with
# its public addresses, also remembered; a connection to port 25 is let through only to one of
# those addresses, or to a public address the jail names itself (an address's domain literal,
# user@[203.0.113.7], has no MX look-up). Each look-up and connection is recorded in
# hosts.jsonl ("mail": true).

from __future__ import annotations

import contextlib
import ipaddress
import json
import os
import re
import socket
import threading
from datetime import UTC, datetime
from pathlib import Path

from harness.runtime import file_lock
from harness.subscription import zai_gate
from harness.subscription.zai_gate import CONNECT_TIMEOUT, MAX_HEADER

_FORBIDDEN = b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n"


# Returns: Whether ``host`` is an IP address (or "localhost"), not a name to look up.
def _address(host: str) -> bool:
    import ipaddress

    if host.lower() == "localhost":
        return True
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


# Returns: Whether ``name`` is a WHOIS server's (a "whois" label, or one beginning "whois-",
#   before its top-level domain): whois.iana.org, com.whois-servers.net, whois.markmonitor.com.
def _whois_name(name: str) -> bool:
    labels = name.lower().rstrip(".").split(".")
    return len(labels) >= 2 and all(labels) and any(
        lb == "whois" or lb.startswith("whois-") for lb in labels[:-1])


# Returns: The mail servers of domain ``name`` by its MX records, as [(preference, its
#   server's name)] sorted by preference ([] when it has none, or no such domain); None when
#   it could not be looked up, or ``local`` (this computer's runs reach only its loopback).
def mx_records(name: str, *, local: bool) -> list[tuple[int, str]] | None:
    if local:
        return None
    import dns.exception
    import dns.name
    import dns.resolver

    try:
        answer = dns.resolver.resolve(name, "MX", lifetime=CONNECT_TIMEOUT)
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        return []
    except dns.exception.DNSException:
        return None
    return sorted((int(r.preference), r.exchange.to_text(omit_final_dot=True).lower())
                  for r in answer if r.exchange != dns.name.root)


# Returns: (the addresses of ``name``, a service host one of the person's accounts names, or
#   ""-and-why): its public addresses (browser_gate.vetted), or, when it resolves to
#   addresses on a private network (their own GitHub Enterprise or LHCI server by its office
#   name), those too, as the person named it themselves; never loopback, link-local,
#   multicast or unspecified ones (this computer's own servers are named as loopback addresses
#   and reached in the jail, network.account_ports); only loopback with ``local`` (the tests).
def service_addresses(name: str, *, local: bool) -> tuple[tuple, str]:
    import ipaddress

    from harness.runtime import browser_gate

    found, why = browser_gate.vetted(name, 443, local=local)
    if not why or local:
        return found, why
    try:
        infos = socket.getaddrinfo(name.strip("[]").lower().rstrip("."), 443,
                                   type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return (), why
    out = []
    for fam, _t, _p, _c, addr in infos:
        if fam not in (socket.AF_INET, socket.AF_INET6):
            continue
        try:
            ip = ipaddress.ip_address(str(addr[0]).split("%", 1)[0])
        except ValueError:
            return (), why
        if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified \
                or not (ip.is_private or ip.is_global):
            return (), f"{name} resolves to {ip}, which a service host is not reached at"
        out.append((fam, addr))
    return (tuple(out), "") if out else ((), why)


RECORD = "hosts.jsonl"

# The hosts an account's own service makes as it runs, named only then, by account id
# (harness.entries.accounts.ACCOUNTS): patterns, each "*" a run of letters, digits and "-"
# within one label, the rest exact. A run may be given one only while that account is
# connected for its manifest (harness.entries.run: LaunchPlan.host_patterns, or a pack's
# by_account), for that run alone; a matching host is reached on port 443 only, at its public
# addresses, each look-up and connection recorded with its pattern. Browser Use Cloud: each
# cloud browser's DevTools address, https://<its id>.cdpN.browser-use.com, made when it
# starts (its API's POST /browsers answers it: cdpUrl), and the files each downloaded, copied
# when it stops from the presigned URLs its API's GET /browsers/{id}/downloads?includeUrls=true
# answers (browser_use/browser/browser.py _download): S3 SigV4 presigned URLs (15 minutes) into
# Browser Use's private bucket (its v4 API reference: "downloads/projects/{project_id}/sessions/
# {session_id}/" in "the private bucket"), whose name and region it does not publish, so a
# bucket's virtual-hosted S3 hosts, with or without its region (boto3's presigned forms); the
# key is never sent there (the URL is its own credential). AWS: a bucket's S3 hosts in the region
# S3 redirects a request to (boto3 follows S3's PermanentRedirect, its x-amz-bucket-region,
# to <bucket>.s3.<region>.amazonaws.com; path-style, a bucket whose name has dots, to
# s3.<region>.amazonaws.com), the bucket named in the pattern a run asks (``covers``).
ACCOUNT_PATTERNS: dict[str, tuple[str, ...]] = {
    "browser-use-cloud": ("*.cdp*.browser-use.com", "*.s3.amazonaws.com",
                          "*.s3.*.amazonaws.com"),
    "aws": ("*.s3.*.amazonaws.com", "s3.*.amazonaws.com"),
    # Weights & Biases: its API, at the pinned client's own default address (wandb 0.31.0's
    # sdk/lib/urls.py DEFAULT_BASE_URL), and Google Cloud Storage, where that API has the client
    # send a run's files by presigned URLs.
    "wandb": ("api.forge.coreweave.com", "storage.googleapis.com"),
    # Modal: the public address each sandbox's own port is given (modal's Sandbox.tunnels), where
    # the program that started it reaches it (mini-swe-agent's, by SWE-ReX).
    "modal": ("*.modal.host", "*.w.modal.host", "*.*.w.modal.host"),
    # BambooAI's web app signs the person in to SweatStack and loads their training data from it.
    "sweatstack": ("app.sweatstack.no",),
}
# Its service's own fixed hosts, given beside those patterns to a pack whose MCP server's
# account-only tools need them (pack.mcp by_account): Browser Use Cloud's API.
ACCOUNT_HOSTS: dict[str, tuple[str, ...]] = {
    "browser-use-cloud": ("api.browser-use.com",),
}
# The hosts a service its run's inputs name (LaunchPlan.hosts, network.input_hosts) sends its
# content from, named only as it answers, by that service's host: patterns as above, given to
# a run only beside that host (harness.entries.run: LaunchPlan.host_patterns), for that run
# alone. Google Sheets: a sheet's CSV export (docs.google.com/spreadsheets/d/<id>/export)
# answers with a redirect to doc-<n>-<m>-sheets.googleusercontent.com, where the file is.
INPUT_PATTERNS: dict[str, tuple[str, ...]] = {
    "docs.google.com": ("*-sheets.googleusercontent.com",),
}
# The host patterns a manifest's network.on_request may name: a service whose host only what
# its run reads names, as it runs, given by its pattern for a run whose task asks for it alone
# (harness.entries.run._on_request), each connection recorded with it: an Azure Storage
# account's Blob service, which an az://<account>/<container>/<blob> address names (promptfoo's
# src/util/azureBlob.ts: https://<account>.blob.core.windows.net, by a SAS in the address or as
# an Entra app).
REQUEST_PATTERNS: tuple[str, ...] = ("*.blob.core.windows.net",)


# Returns: A compiled matcher of host pattern ``pattern`` (ACCOUNT_PATTERNS' syntax).
# Errors: ValueError for a pattern that is not one: its last two labels must be exact, each
#   label non-empty, only letters, digits, "-", "." and "*".
def pattern_matcher(pattern: str):
    import re

    p = pattern.strip().lower().rstrip(".")
    labels = p.split(".")
    if (len(labels) < 3 or not all(labels) or "*" in "".join(labels[-2:])
            or not re.fullmatch(r"[a-z0-9.*-]{1,253}", p) or "**" in p):
        raise ValueError(f"{pattern!r} is not a host pattern")
    return re.compile("".join("[a-z0-9-]+" if c == "*" else re.escape(c) for c in p) + r"\Z")


# Returns: Whether pattern ``asked`` names only hosts pattern ``declared`` names: the same
#   labels, each of ``asked``'s either the same as ``declared``'s or, without a "*", one that
#   label of ``declared`` matches ("haskap-packages.s3.*.amazonaws.com" under
#   "*.s3.*.amazonaws.com").
def covers(declared: str, asked: str) -> bool:
    import re

    d, a = declared.strip().lower().split("."), asked.strip().lower().split(".")
    if len(d) != len(a):
        return False
    try:
        pattern_matcher(asked)
    except ValueError:
        return False
    for dl, al in zip(d, a, strict=True):
        if dl == al:
            continue
        if "*" in al or not re.fullmatch(
                "".join("[a-z0-9-]+" if c == "*" else re.escape(c) for c in dl), al):
            return False
    return True


# Returns: The pattern of ``patterns`` that host name ``host`` matches, else "".
def matching(host: str, patterns) -> str:
    h = host.strip("[]").lower().rstrip(".")
    if _address(h):
        return ""
    for p, rx in patterns:
        if rx.match(h):
            return p
    return ""


# The most port-80 connections a run makes to the hosts its inputs name by an http:// URL,
# when it reads no public web (whose own limit counts them otherwise).
HTTP_LIMIT = 200


# The way out: an allow-list CONNECT gate for ``hosts`` (and ``plan_hosts``) on port 443,
# and optionally the person's confirmed target app on its exact port (``target``),
# relaying every other request to the model proxy on loopback ``relay_port`` (refused when
# None). Serves from construction until ``close`` (zai_gate.Gate's socket, record and stop).
class HostsGate(zai_gate.Gate):

    # Inputs: ``hosts`` the entry's own hosts; ``relay_port`` the model proxy's port, or
    #   None for no proxy (a plan reached through its gate); ``plan_hosts`` and ``admit``
    #   the plan's hosts and its switch; ``target`` the person's confirmed target app as
    #   (host, port), or None; ``resolve`` and ``parent`` as zai_gate.Gate's.
    # Errors: OSError from binding the socket.
    def __init__(self, hosts: tuple[str, ...], *, relay_port: int | None = None,
                 plan_hosts: tuple[str, ...] = (), admit=None, resolve=None,
                 parent=None, record: Path | None = None, entry_id: str = "",
                 web: bool = False, web_limit: int = 0, local: bool | None = None,
                 on_limit=None, target: tuple[str, int] | None = None,
                 whois: bool = False, services: dict[str, tuple[int, ...]] | None = None,
                 mail: bool = False, http_hosts: tuple[str, ...] = (),
                 host_patterns: tuple[str, ...] = ()) -> None:
        self.relay_port = relay_port
        # Hosts named only when the run makes them, by its account's patterns
        # (ACCOUNT_PATTERNS, LaunchPlan.host_patterns): [(pattern, its matcher)].
        self.host_patterns = [(p.strip().lower(), pattern_matcher(p)) for p in host_patterns]
        # (A resolver given in place of the system's: a test's stand-in, which a host by a
        # pattern is then reached at.)
        self._resolver_given = resolve is not None
        # Hosts its run's inputs name by an http:// URL (LaunchPlan.http_hosts: GuardDog's
        # archive): reached on port 80 too, plain HTTP, at public addresses only, within the
        # run's web limit (HTTP_LIMIT when it reads no public web), each recorded.
        self.http_hosts = frozenset(h.lower().rstrip(".") for h in http_hosts)
        # The person's own service hosts its accounts name (manifest network.account_ports:
        # a mail server's, an IRC network's), each on the ports named for it: {host: ports};
        # the addresses the gate gave for their names, with those ports, are the only ones a
        # connection on such a port may reach.
        self.services = {h.lower().rstrip("."): tuple(int(p) for p in ports)
                         for h, ports in (services or {}).items()}
        self.service_addresses: dict[str, set[int]] = {}
        # Its WHOIS look-ups: the addresses the gate gave for WHOIS servers' names, the only
        # ones a port-43 connection may reach.
        self.whois = bool(whois)
        self.whois_addresses: set[str] = set()
        # Its mail checks: the mail servers' names its MX look-ups gave, and the addresses the
        # gate gave for those names, the only ones a port-25 connection may reach.
        self.mail = bool(mail)
        self.mail_hosts: set[str] = set()
        self.mail_addresses: set[str] = set()
        if local is None:
            from harness.paths import local_only

            local = local_only()
        self.web, self.web_limit, self.local = bool(web), max(0, int(web_limit)), bool(local)
        if self.http_hosts and not self.web:
            self.web_limit = self.web_limit or HTTP_LIMIT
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
                         parent=parent)

    # Notes a target (zai_gate.Gate's ``seen``) and, for one of the entry's own hosts, adds it
    # to the run's record.
    def _note(self, target: str, allowed: bool, why: str = "", web: bool = False,
              app_target: bool = False, whois: bool = False, mail: bool = False,
              pattern: str = "") -> None:
        super()._note(target, allowed, why)
        if web:
            with self._web_lock:
                self.web_seen.append({"target": target, "allowed": allowed, "why": why})
        host = target.rpartition(":")[0]
        # (One of the person's own service hosts its accounts name, or an address the gate gave
        # for one: each look-up and connection recorded too.)
        with self._web_lock:
            service = (host.lower() in getattr(self, "services", {})
                       or host in getattr(self, "service_addresses", {}))
        if self.record is None or (host not in self.entry_hosts and allowed
                                   and not web and not app_target and not whois
                                   and not mail and not service and not pattern):
            return
        row = {"ts": datetime.now(UTC).isoformat(timespec="seconds"), "entry_id": self.entry_id,
               "target": target, "allowed": allowed, **({"web": True} if web else {}),
               **({"pattern": pattern} if pattern else {}),
               **({"service": True} if service else {}),
               **({"whois": True} if whois else {}),
               **({"mail": True} if mail else {}),
               **({"app_target": True} if app_target else {}),
               **({"why": why} if why else {})}
        with contextlib.suppress(OSError):
            fd = os.open(self.record, os.O_WRONLY | os.O_APPEND | os.O_CREAT | file_lock.NOFOLLOW
                         | file_lock.CLOEXEC, 0o644)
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
            if self.services and len(parts) == 3 and parts[0] == "RESOLVE" \
                    and parts[1].lower().rstrip(".") in self.services:
                # One of the person's service hosts its accounts name (network.account_ports).
                return self._resolve_service(conn, parts[1].lower().rstrip("."))
            if len(parts) == 3 and parts[0] == "MX":
                # A domain's mail servers its jail's resolver asks for (network.mail); refused
                # (so answered with none, as every MX query is without it) otherwise.
                if not self.mail:
                    conn.sendall(_FORBIDDEN)
                    return conn.close()
                return self._resolve_mx(conn, parts[1].lower().rstrip("."))
            if self.mail and len(parts) == 3 and parts[0] == "RESOLVE" \
                    and parts[1].lower().rstrip(".") in self.mail_hosts:
                # A mail server's name its MX look-up gave (network.mail).
                return self._resolve_mail(conn, parts[1].lower().rstrip("."))
            if self.host_patterns and len(parts) == 3 and parts[0] == "RESOLVE" \
                    and (pattern := matching(parts[1], self.host_patterns)):
                # A host its account's service made for this run (LaunchPlan.host_patterns).
                return self._resolve_pattern(conn, parts[1].lower().rstrip("."), pattern)
            if self.whois and len(parts) == 3 and parts[0] == "RESOLVE" \
                    and _whois_name(parts[1]):
                # A WHOIS server's name its client looks up (manifest network.whois).
                return self._resolve_whois(conn, parts[1].lower().rstrip("."))
            if self.web and len(parts) == 3 and parts[0] == "RESOLVE":
                # A name the jail's resolver asks for (harness.platform.linux.netjail_forward).
                return self._resolve(conn, parts[1])
            if len(parts) == 3 and parts[0] == "RESOLVE" \
                    and parts[1].lower().rstrip(".") in self.entry_hosts:
                # A transparent jail on hosts alone (a service stack's egress): its own hosts'
                # names, and nothing else, are looked up for it (each look-up recorded).
                self._note(f"{parts[1].lower().rstrip('.')}:dns", True)
                return self._resolve(conn, parts[1].rstrip("."))
            if len(parts) == 3 and parts[1].lower().startswith("http://") and (
                    self.web or self._http_url(parts[1])):
                # A plain request for a public page (absolute form, as to a proxy); the model
                # client's own requests name only a path. (Without the public web, only to a
                # host its run's inputs name by an http:// URL.)
                return self._plain(conn, head, parts[0], parts[1], rest)
            if len(parts) == 3 and self.http_hosts \
                    and re.match(r"http://(?!127\.0\.0\.1\b|localhost\b)", parts[1], re.IGNORECASE):
                # (Any other host's plain address, asked of the way out as of a proxy.)
                self._note(parts[1][:200], False, "not a host reached over plain HTTP", web=True)
                conn.sendall(_FORBIDDEN)
                return conn.close()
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
        if self.whois and port == "43":
            return self._whois_open(conn, host, rest)
        if self.services and port.isdigit() and self._service_allows(host, int(port)):
            return self._service_open(conn, host, int(port), rest)
        if self.mail and port == "25":
            return self._mail_open(conn, host, rest)
        if self.host_patterns and host not in self.hosts:
            # A host its account's service made for this run (LaunchPlan.host_patterns), by
            # its name, or at an address of it the jail's connection names it at.
            given = name.lower().rpartition(":")[0] if name.count(":") == 1 else name.lower()
            given = given.rstrip(".")
            pattern = matching(host, self.host_patterns) or (
                matching(given, self.host_patterns) if given and _address(host) else "")
            if pattern:
                if port != "443":
                    self._note(shown, False, "only port 443", pattern=pattern)
                    conn.sendall(_FORBIDDEN)
                    return conn.close()
                return self._pattern_open(conn, host, rest, pattern,
                                          given if _address(host) else "")
        if self.web and not (host in self.hosts and port == "443"):
            return self._web_open(conn, host, port, rest, None, name)
        if self.http_hosts and port == "80":
            # A host its run's inputs name by an http:// URL, by its name, or at an address of
            # it the jail's connection names it at (its Host header).
            given = name.lower().rpartition(":")[0] if name.count(":") == 1 else name.lower()
            given = given.rstrip(".")
            if host in self.http_hosts or (given in self.http_hosts
                                           and self._resolves_to(given, host)):
                return self._web_open(conn, host, port, rest, None, name)
            self._note(shown, False, "not a host its run's inputs name by an http:// URL",
                       web=True)
            conn.sendall(_FORBIDDEN)
            return conn.close()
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

    # Whether ``url`` (an absolute http:// URL) names, on port 80, a host its run's inputs name
    # by an http:// URL (``http_hosts``).
    def _http_url(self, url: str) -> bool:
        from urllib.parse import urlsplit

        try:
            u = urlsplit(url)
            return ((u.hostname or "").lower().rstrip(".") in self.http_hosts
                    and (u.port or 80) == 80)
        except ValueError:
            return False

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

    # Answers a RESOLVE of a WHOIS server's ``name``: its public addresses (as _resolve), each
    # remembered as one its port-43 connections may reach; recorded either way.
    def _resolve_whois(self, conn: socket.socket, name: str) -> None:
        from harness.runtime import browser_gate

        addresses, why = browser_gate.vetted(name, 443, local=self.local)
        v4 = sorted({str(a[0]) for fam, a in addresses if fam == socket.AF_INET})
        if why or not v4:
            self._note(f"{name}:dns", False, why or "no address", whois=True)
            conn.sendall(_FORBIDDEN)
            return conn.close()
        with self._web_lock:
            self.whois_addresses.update(v4)
        self._note(f"{name}:dns", True, whois=True)
        body = json.dumps(v4).encode()
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                     + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
        conn.close()

    # Answers an MX query for domain ``name`` from the jail's resolver: its mail servers as a
    #   JSON list of [preference, name] (by ``mx_records``), each name remembered as one whose
    #   addresses may be looked up for port 25; 502 when it could not be looked up (the
    #   resolver answers SERVFAIL); recorded either way.
    def _resolve_mx(self, conn: socket.socket, name: str) -> None:
        labels = name.split(".")
        if not name or len(name) > 253 or not all(
                lb and len(lb) <= 63 and all(c.isalnum() or c in "-_" for c in lb)
                for lb in labels):
            self._note(f"{name[:120]}:mx", False, "not a domain name", mail=True)
            conn.sendall(_FORBIDDEN)
            return conn.close()
        found = mx_records(name, local=self.local)
        if found is None:
            self._note(f"{name}:mx", False, "could not be looked up", mail=True)
            conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            return conn.close()
        with self._web_lock:
            self.mail_hosts.update(host for _pref, host in found)
        self._note(f"{name}:mx", True, mail=True)
        body = json.dumps([[pref, host] for pref, host in found]).encode()
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                     + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
        conn.close()

    # Answers a look-up of a mail server's ``name`` (one an MX look-up gave): its public
    #   addresses (as _resolve), each remembered as one its port-25 connections may reach;
    #   recorded either way.
    def _resolve_mail(self, conn: socket.socket, name: str) -> None:
        from harness.runtime import browser_gate

        addresses, why = browser_gate.vetted(name, 443, local=self.local)
        v4 = sorted({str(a[0]) for fam, a in addresses if fam == socket.AF_INET})
        if why or not v4:
            self._note(f"{name}:dns", False, why or "no address", mail=True)
            conn.sendall(_FORBIDDEN)
            return conn.close()
        with self._web_lock:
            self.mail_addresses.update(v4)
        self._note(f"{name}:dns", True, mail=True)
        body = json.dumps(v4).encode()
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                     + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
        conn.close()

    # Returns: Where a port-25 connection to mail server address ``host`` is made (its SMTP
    #   port; a test's stand-in server is reached in its place).
    def _mail_server(self, host: str) -> tuple[str, int]:
        return (host, 25)

    # Tunnels a port-25 connection to ``host`` when it is an address the gate gave for a mail
    # server's name, or a public address the jail names itself (an address's domain literal,
    # user@[203.0.113.7]: no MX look-up, as RFC 5321 has it and lychee's mailify-lib does);
    # refuses (403) any other; recorded either way.
    def _mail_open(self, conn: socket.socket, host: str, rest: bytes) -> None:
        from harness.runtime import browser_gate

        shown = f"{host}:25"
        with self._web_lock:
            known = host in self.mail_addresses
        why = ""
        if not known:
            try:
                ipaddress.ip_address(host.split("%", 1)[0])
            except ValueError:
                why = "not a mail server's address it looked up"
            else:
                _found, refused = browser_gate.vetted(host, 443, local=self.local)
                why = f"a domain literal's address: {refused}" if refused else ""
        if why:
            self._note(shown, False, why, mail=True)
            conn.sendall(_FORBIDDEN)
            return conn.close()
        try:
            up = socket.create_connection(self._mail_server(host), timeout=CONNECT_TIMEOUT)
        except OSError as exc:
            self._note(shown, False, f"unreachable: {type(exc).__name__}", mail=True)
            conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            return conn.close()
        self._note(shown, True, "" if known else "a domain literal's address", mail=True)
        self._tunnel(conn, up, rest, b"HTTP/1.1 200 Connection established\r\n\r\n")

    # Answers a look-up of one of the person's service hosts (its accounts name it): its
    #   addresses, public or on the person's own network (service_addresses; an IPv4 list, as the jail's resolver reads it), each recorded with
    #   the ports named for it.
    def _resolve_service(self, conn: socket.socket, name: str) -> None:
        addresses, why = service_addresses(name, local=self.local)
        v4 = sorted({str(a[0]) for fam, a in addresses if fam == socket.AF_INET})
        if why or not v4:
            self._note(f"{name}:dns", False, why or "no address")
            conn.sendall(_FORBIDDEN)
            return conn.close()
        with self._web_lock:
            for a in v4:
                self.service_addresses.setdefault(a, set()).update(self.services[name])
        self._note(f"{name}:dns", True)
        body = json.dumps(v4).encode()
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                     + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
        conn.close()

    # Answers a look-up of ``name``, a host matching ``pattern`` (host_patterns): its public
    #   addresses (as _resolve), recorded with its pattern either way.
    def _resolve_pattern(self, conn: socket.socket, name: str, pattern: str) -> None:
        from harness.runtime import browser_gate

        addresses, why = browser_gate.vetted(name, 443, local=self.local)
        v4 = sorted({str(a[0]) for fam, a in addresses if fam == socket.AF_INET})
        if why or not v4:
            self._note(f"{name}:dns", False, why or "no address", pattern=pattern)
            conn.sendall(_FORBIDDEN)
            return conn.close()
        self._note(f"{name}:dns", True, pattern=pattern)
        body = json.dumps(v4).encode()
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                     + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
        conn.close()

    # Tunnels a port-443 connection to ``host``, a host matching ``pattern`` (host_patterns),
    #   by its name (connected at one of its public addresses), or an address of one ``named``
    #   resolves to now; refuses (403) a name at no public address, or an address not
    #   ``named``'s; recorded with its pattern either way.
    def _pattern_open(self, conn: socket.socket, host: str, rest: bytes, pattern: str,
                      named: str = "") -> None:
        from harness.runtime import browser_gate

        shown = f"{named or host}:443"
        if named:
            if not self._resolves_to(named, host):
                self._note(shown, False, f"{host} is not an address of {named}",
                           pattern=pattern)
                conn.sendall(_FORBIDDEN)
                return conn.close()
            where, _why = browser_gate.vetted(host, 443, local=self.local)
        elif self._resolver_given:
            where = [(socket.AF_INET, self.resolve(host, 443))]
        else:
            where, why = browser_gate.vetted(host, 443, local=self.local)
            if why or not where:
                self._note(shown, False, why or "no address", pattern=pattern)
                conn.sendall(_FORBIDDEN)
                return conn.close()
        up, error = None, None
        for family, sockaddr in where:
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
            self._note(shown, False, f"unreachable: {type(error).__name__}", pattern=pattern)
            conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            return conn.close()
        self._note(shown, True, pattern=pattern)
        self._tunnel(conn, up, rest, b"HTTP/1.1 200 Connection established\r\n\r\n")

    # Returns: Whether ``host`` (a service host's name, or an address the gate gave for one)
    #   may be reached on ``port`` (one of the ports named for it).
    def _service_allows(self, host: str, port: int) -> bool:
        if port in self.services.get(host.lower(), ()):
            return True
        with self._web_lock:
            return port in self.service_addresses.get(host, set())

    # Tunnels a connection to one of the person's service hosts on a port named for it;
    #   recorded.
    def _service_open(self, conn: socket.socket, host: str, port: int, rest: bytes) -> None:
        shown = f"{host}:{port}"
        try:
            if host.lower() in self.services and not _address(host):
                addresses, why = service_addresses(host, local=self.local)
                if why or not addresses:
                    raise OSError(why or "no address")
                up = socket.create_connection(addresses[0][1][:2], timeout=CONNECT_TIMEOUT)
            elif host.lower() in self.services:
                # An address the person's account gives itself (their own server on this
                # computer or their network): reached as given.
                up = socket.create_connection(
                    ("127.0.0.1" if host.lower() == "localhost" else host, port),
                    timeout=CONNECT_TIMEOUT)
            else:
                up = socket.create_connection((host, port), timeout=CONNECT_TIMEOUT)
        except OSError as exc:
            self._note(shown, False, f"unreachable: {type(exc).__name__}")
            conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            return conn.close()
        self._note(shown, True)
        self._tunnel(conn, up, rest, b"HTTP/1.1 200 Connection established\r\n\r\n")

    # Tunnels a port-43 connection to ``host`` when it is an address the gate gave for a WHOIS
    # server's name; refuses (403) any other; recorded either way.
    def _whois_open(self, conn: socket.socket, host: str, rest: bytes) -> None:
        shown = f"{host}:43"
        at = host
        if not _address(host) and _whois_name(host):
            # A WHOIS server by its name (a jail with no resolver of its own: Windows', whose
            # look-ups its way out carries by name): connected at one of its public addresses,
            # looked up here as its resolver's RESOLVE would be.
            from harness.runtime import browser_gate

            addresses, why = browser_gate.vetted(host, 43, local=self.local)
            v4 = sorted({str(a[0]) for fam, a in addresses if fam == socket.AF_INET})
            if why or not v4:
                self._note(shown, False, why or "no address", whois=True)
                conn.sendall(_FORBIDDEN)
                return conn.close()
            with self._web_lock:
                self.whois_addresses.update(v4)
            at = v4[0]
        with self._web_lock:
            known = at in self.whois_addresses
        if not known:
            self._note(shown, False, "not a WHOIS server's address it looked up", whois=True)
            conn.sendall(_FORBIDDEN)
            return conn.close()
        try:
            up = socket.create_connection((at, 43), timeout=CONNECT_TIMEOUT)
        except OSError as exc:
            self._note(shown, False, f"unreachable: {type(exc).__name__}", whois=True)
            conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            return conn.close()
        self._note(shown, True, whois=True)
        self._tunnel(conn, up, rest, b"HTTP/1.1 200 Connection established\r\n\r\n")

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
#   harness.platform.linux.netjail_forward), else "".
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
