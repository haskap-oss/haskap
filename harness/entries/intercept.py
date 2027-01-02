# harness/entries/intercept.py
# Purpose: What an entry's interception needs (manifest ``intercept``: a tool that hard-codes
#   a model provider's address): a certificate authority made for this run alone, each
#   intercepted host's certificate signed by it, and the routes the in-jail forwarder follows
#   (harness.platform.linux.netjail_forward ``--intercept``): for each host, its connection, the part
#   of the path before the proxy's own, and the run's grant token on that connection, which
#   replaces whatever key the tool sent. The authority's private key exists only in this
#   process, while the hosts' certificates are signed, and is never written: nothing can be
#   signed with it after the run starts, and it is gone when the run ends. The authority's
#   certificate is trusted only inside the run's jail (the variables CA_VARIABLES name, set
#   to a bundle of the computer's own authorities and this one), never on the computer.
# Used by: harness.entries.run (prepare, before the jail starts), harness.entries.broker
#   (the folder's binding and the variables), adapters/jcode_adapter/runner.py (certificates: its
#   own stand-in for the person's Google account), tests/entries/test_tool_routes.py.

from __future__ import annotations

import contextlib
import datetime as dt
import functools
import ipaddress
import json
import os
import re
import socket
import sys
from dataclasses import dataclass, field
from pathlib import Path, PurePath

from adapters._shared.injail import unix_client
from harness.entries import adapter_accounts, key_forms
from harness.runtime import file_lock, sock_compat, winsock_unix

ROUTES = "routes.json"
CA_FILE = "ca.pem"
BUNDLE = "bundle.pem"
# The variables the jail's TLS clients read their trusted authorities from: a bundle (the
# computer's own and the run's), and Node's extra file (the run's alone, beside its own).
CA_VARIABLES = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
                "GRPC_DEFAULT_SSL_ROOTS_FILE_PATH", "HTTPLIB2_CA_CERTS", "GIT_SSL_CAINFO")
NODE_VARIABLE = "NODE_EXTRA_CA_CERTS"
# The computer's own authorities, wherever its system keeps them.
SYSTEM_BUNDLES = ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt",
                  "/etc/ssl/cert.pem")


# Returns: The file name of ``host``'s certificate and key in the folder.
def host_file(host: str) -> str:
    return f"host-{host}.pem"


# Makes the run's interception in folder ``where``: an authority of its own (its key kept only
# in memory here and dropped), each host's certificate and key signed by it, the authority's
# certificate (CA_FILE) and a bundle with the computer's own (BUNDLE), and the routes
# (ROUTES): {host: {"provider", "strip", "token"}}. ``tokens`` gives the run's grant token on
# each host's connection.
# Returns: ``where``.
# Errors: ValueError for a host Haskap cannot stand in for, or a connection with no token.
#   On macOS always ValueError: interception needs the Linux network namespace that sends the
#   tools' connections to the in-jail forwarder (harness.entries.needs.MAC_NETWORK).
def prepare(where: Path, hosts, tokens: dict[str, str]) -> Path:
    import sys

    if sys.platform == "darwin":
        from harness.entries.needs import MAC_NETWORK

        raise ValueError("this entry " + MAC_NETWORK["intercept"])
    from harness.entries.manifest import INTERCEPT_HOSTS

    where = Path(where)
    routes = {}
    for host in hosts:
        if host not in INTERCEPT_HOSTS:
            raise ValueError(f"Haskap cannot stand in for {host}")
        provider, strip = INTERCEPT_HOSTS[host]
        if not tokens.get(provider):
            raise ValueError(f"no grant of the run on {provider} for {host}")
        routes[host] = {"provider": provider, "strip": strip, "token": tokens[provider]}
    certificates(where, routes)
    _write(where / ROUTES, json.dumps(routes).encode())
    return where


# Makes the certificates of a run that stands in for ``hosts``, in folder ``where``: an authority
# of its own (its key kept only in memory here and dropped), each host's certificate and key signed
# by it (host_file), the authority's certificate (CA_FILE) and a bundle with the computer's own
# (BUNDLE).
def certificates(where: Path, hosts) -> None:
    from cryptography.hazmat.primitives import serialization

    where = Path(where)
    where.mkdir(parents=True, exist_ok=True)
    os.chmod(where, 0o700)
    ca_key, ca_name, ca = _authority()
    for host in hosts:
        _write(where / host_file(host), _leaf(ca_key, ca_name, host))
    del ca_key            # never written; nothing more is signed with it
    ca_pem = ca.public_bytes(serialization.Encoding.PEM)
    _write(where / CA_FILE, ca_pem)
    system = _system_bundle()
    _write(where / BUNDLE, system + (b"\n" if system and not system.endswith(b"\n") else b"")
           + ca_pem)


# Returns: (its private key, its name, its certificate) of a certificate authority made now for
#   one run alone, valid for two days; the key is the caller's to drop.
def _authority():
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    now = dt.datetime.now(dt.UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,
                                            "Haskap run interception (this run only)")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name)
          .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(now - dt.timedelta(minutes=5))
          .not_valid_after(now + dt.timedelta(days=2))
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          # Key identifiers, which strict verification (Python 3.13's default) asks for.
          .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
                         critical=False)
          .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True,
                                       crl_sign=True, content_commitment=False,
                                       key_encipherment=False, data_encipherment=False,
                                       key_agreement=False, encipher_only=False,
                                       decipher_only=False), critical=True)
          .sign(ca_key, hashes.SHA256()))
    return ca_key, ca_name, ca


# Returns: (the certificate of an authority made now for one run, a certificate of its for ``names``
#   with its private key), as PEM: for a stand-in inside that run's own jail, which alone trusts it.
def stand_in(names) -> tuple[bytes, bytes]:
    from cryptography.hazmat.primitives import serialization

    ca_key, ca_name, ca = _authority()
    return ca.public_bytes(serialization.Encoding.PEM), _leaf(ca_key, ca_name, *names)


# Returns: The certificate of ``host`` (and of ``more`` names), signed by the authority (``ca_key``,
#   ``ca_name``), and its private key, as PEM.
def _leaf(ca_key, ca_name, host: str, *more: str) -> bytes:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    now = dt.datetime.now(dt.UTC)
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)]))
            .issuer_name(ca_name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=2))
            .add_extension(x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address(n)) if _is_address(n) else x509.DNSName(n)
                 for n in (host, *more)]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
                           critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(
                ca_key.public_key()), critical=False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
                           critical=False)
            .sign(ca_key, hashes.SHA256()))
    return (cert.public_bytes(serialization.Encoding.PEM)
            + key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()))


def _write(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | file_lock.BINARY, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)


# Returns: The variables that make the jail's TLS clients trust the run's authority (beside the
#   computer's own) for the folder ``where`` as the jail sees it.
#   (A PurePosixPath keeps a Linux jail's name of it on any computer: a Windows jail shows that
#   name at the folder's own place, harness.platform.windows.windows_jail.)
def ca_env(where: Path) -> dict[str, str]:
    where = where if isinstance(where, PurePath) else Path(where)
    bundle = str(where / BUNDLE)
    return {**{v: bundle for v in CA_VARIABLES}, NODE_VARIABLE: str(where / CA_FILE)}


# Returns: The computer's own trusted authorities as PEM: its system's bundle file, or on
#   Windows its certificate stores' root and intermediate authorities.
def _system_bundle() -> bytes:
    found = next((Path(p).read_bytes() for p in SYSTEM_BUNDLES if Path(p).is_file()), b"")
    if found or sys.platform != "win32":
        return found
    import ssl

    pems = []
    for store in ("ROOT", "CA"):
        for der, encoding, trust in ssl.enum_certificates(store):
            if encoding == "x509_asn" and (trust is True or "1.3.6.1.5.5.7.3.1" in trust):
                pems.append(ssl.DER_cert_to_PEM_cert(der))
    return "".join(dict.fromkeys(pems)).encode("ascii")


# Returns: The hosts the routes in folder ``where`` name (none when it has none).
def hosts_in(where: Path) -> list[str]:
    try:
        return sorted(json.loads((Path(where) / ROUTES).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return []


# ---------------------------------------------------------------------------------------
# Account keys on a machine
#
# A run on a machine (harness.entries.remote) is never sent an account's key: its jail there
# is given a placeholder for each (``placeholder``: a random value of the key's own shape,
# for this run alone), and its requests to that account's service go through the run's way out
# home (the tunnel the machine's traffic already takes) to a gate here (KeyGate) between the
# tunnel and the run's way out. For a connection to one of the account's declared hosts (on
# port 443), the gate stands in for the host with a certificate signed by an authority made
# for the run (trusted only in that jail, by CA_VARIABLES naming the bundle at KEYS_CA_INSIDE
# there), reads each request, puts the real key where the placeholder is (in a header that
# carries a credential; in a query parameter, a body field or a path only where the service's
# documented authentication puts it, Service), sends it on through the run's way out (which
# admits and records the connection as always) over TLS to the real host, its certificate
# checked against this computer's authorities, and records the request. Any other connection
# passes through the gate unchanged. Only that account's placeholder is replaced, and only on
# its own hosts; the authority's key and the hosts' keys never leave this process.


# Where the run's authority (its certificate and the bundle with the computer's own, never a
# key) is bound read-only in the jail on a machine; and its Java trust store there (the same
# certificates as a PKCS#12 trust store, its password a public constant: it guards nothing).
KEYS_CA_INSIDE = "/run/haskap-keys-ca"
JAVA_STORE = "java-trust.p12"
JAVA_STORE_PASSWORD = "haskap-public"


# Returns: The certificates of PEM ``bundle`` as a Java PKCS#12 trust store.
def _java_store(bundle: bytes) -> bytes:
    import warnings

    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import (
        BestAvailableEncryption,
        pkcs12,
    )

    with warnings.catch_warnings():
        # (A system authority with a serial number RFC 5280 disallows is still one it trusts.)
        warnings.simplefilter("ignore")
        loaded = x509.load_pem_x509_certificates(bundle)
    certs = [pkcs12.PKCS12Certificate(cert, f"ca-{i}".encode()) for i, cert in enumerate(loaded)]
    return pkcs12.serialize_java_truststore(certs, BestAvailableEncryption(
        JAVA_STORE_PASSWORD.encode()))


# Returns: The variables that point a jail's TLS clients at the run's authority in folder
#   ``where`` (as the jail sees it) for account keys on a machine: ca_env's, libpq's root
#   certificate (PGSSLROOTCERT), and Java's trust store added to JAVA_TOOL_OPTIONS (``env``'s,
#   kept).
def keys_env(where: Path, env: dict) -> dict[str, str]:
    store = Path(where) / JAVA_STORE
    java = (f"-Djavax.net.ssl.trustStore={store} -Djavax.net.ssl.trustStoreType=PKCS12 "
            f"-Djavax.net.ssl.trustStorePassword={JAVA_STORE_PASSWORD}")
    before = str(env.get("JAVA_TOOL_OPTIONS") or "").strip()
    return {**ca_env(where), "PGSSLROOTCERT": str(Path(where) / BUNDLE),
            "JAVA_TOOL_OPTIONS": f"{before} {java}".strip()}


# Where an account's service takes its key: its hosts (exact names, or "*.example.com" for any
# name under one), and beyond the headers that carry a credential (AUTH_HEADER), the query
# parameters, the fields of a request body (``body``) and the path prefixes ("/bot{}/", "{}" for the key) its documented
# authentication uses. ``url_fields``
# name the account's own setting that holds its server's address (a self-hosted server's), whose
# https host is one of its hosts too. ``sign``: the client signs each request with the key itself
# ("sigv4", "tc3", "jwt": an HS256 token made with it), so each is signed again here
# (harness.entries.key_sign). ``wire``: a service reached by a protocol of its own, as
# (the setting naming its host, the protocol, its default ports, the setting naming its port)
# (harness.entries.key_wire). ``h2``: its client speaks HTTP/2 (gRPC), which the gate then speaks
# to it and to the service (harness.entries.key_h2).
# ``body``: each "<address> <field>": the path of its sign-in ("*" for one part of it, "**/" for any number of them), or "wss"
# or "wss<path>" for a websocket's sign-in message, which "<name>=<value>|<value>" tells from others (else its first one);
# and the field there, in full ("d.token", "*.token" for one of each in a list). Nowhere else: in a message, a file or a record
# the service would keep the key and show it to others.
@dataclass(frozen=True)
class Service:
    hosts: tuple[str, ...] = ()
    query: tuple[str, ...] = ()
    body: tuple[str, ...] = ()
    path: tuple[str, ...] = ()
    url_fields: tuple[str, ...] = ()
    sign: str = ""
    wire: tuple[tuple[str, str, tuple[int, ...], str], ...] = ()
    h2: bool = False
    # The account's settings that hold a connection string whose service endpoints'
    # (BlobEndpoint=https://...: an Azure Storage account's own domain) https hosts are its
    # hosts too (connection_endpoints).
    conn_fields: tuple[str, ...] = ()
    # (host, port) of those of its hosts reached on a port other than 443 (a connection
    # string's endpoint on its own port; a url_fields <PREFIX>_HOST's <PREFIX>_PORT), stood in
    # for there too.
    ports: tuple[tuple[str, int], ...] = ()
    # The account's file field holding its server's own certificate authority (PEM: a GitHub
    # Enterprise Server on a private CA), trusted here for that account's hosts alone when
    # the gate speaks to them; never stood in for (a certificate is public), its file sent as
    # it is.
    ca_field: str = ""
    # Whether its key stays out of the jail on this computer too (not on a machine alone): the
    # jail holds a placeholder and the run's KeyGate puts the key in each request to its hosts,
    # as on a machine. For an account whose key a command in the jail must not be able to read.
    kept_out: bool = False
    # The only HTTP methods its key is put in for ("GET": what its entry only reads; a request
    # that would change something there goes on with the placeholder, which the service refuses);
    # () for any.
    methods: tuple[str, ...] = ()
    # (host, port) of those of its hosts its account's address names with http:// (a registry on
    # the person's own network with no certificate): spoken to without TLS there, as the
    # person's own client would.
    plain: tuple[tuple[str, int], ...] = ()
    # Whether it is a container registry: its account names it as image names do (a host, with its port where it has
    # one of its own); one on a private address is spoken to without TLS where the client does (they all try that
    # there); and the host its answer 401 names for its tokens is given the login too, as its clients do.
    registry: bool = False


# The services whose keys a run on a machine is given placeholders for, by account id, each beside
# its account in an adapter's accounts.yaml (harness.entries.adapter_accounts), from the service's own
# API documentation. An account with none (or whose service signs each request with the key itself,
# or speaks a protocol of its own the gate does not) is not given on a machine; the run says so
# (``plan``). The service of a custom entry's own account is found by
# that account's id too (harness.custom_entries.accounts).
class _Services(dict):
    def __missing__(self, key):
        svc = self._own(key)
        if svc is None:
            raise KeyError(key)
        return svc

    def __contains__(self, key) -> bool:
        return dict.__contains__(self, key) or self._own(key) is not None

    def get(self, key, default=None):
        svc = dict.get(self, key)
        svc = self._own(key) if svc is None else svc
        return default if svc is None else svc

    # Returns: The service of the custom entry's own account ``key``, or None.
    @staticmethod
    def _own(key):
        if not isinstance(key, str) or not key.startswith("custom-"):
            return None
        from harness.custom_entries import accounts as own

        return own.service(key)


# Returns: SERVICES: {account id: Service}, read when it is first asked for.
def __getattr__(name: str):
    if name != "SERVICES":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return globals().setdefault("SERVICES", _Services(adapter_accounts.read()[1]))


# The request headers whose value may carry a credential (Authorization, x-api-key, xi-api-key,
# X-Subscription-Token, Ocp-Apim-Subscription-Key, DeepL-Auth-Key, PRIVATE-TOKEN...): only in
# these (and in a header a remote MCP server names) is a placeholder replaced, so a header a
# service shows back to its caller (a search query's, a user agent's) never carries the key.
AUTH_HEADER = re.compile(r"auth|key|token|secret|session|passw|signature|credential|licen",
                         re.IGNORECASE)
# A header a storage service keeps as the object's own data and hands back on a read (Azure's
# x-ms-meta-*, Google's x-goog-meta-*, S3's x-amz-meta-*, Swift's x-object-meta-*...): never a
# credential, whatever its name says (x-ms-meta-key), so never given the key.
META_HEADER = re.compile(r"^x-(?:[a-z0-9]+-)?meta-|^x-(?:object|container|account)-meta-",
                         re.IGNORECASE)
# The shortest key whose forms are taken out of an answer (_scrub_pairs): a shorter one would
# match too much of what a service says.
SCRUB_MIN = 6
# The most of a request body (or one websocket message) read to put a key in it.
MAX_BODY = 64 * 1024 * 1024
MAX_HEAD = 65536


# Returns: Address ``value`` without the word package managers write before one to say how it is read
#   ("sparse+https://...", "git+https://...").
def bare_address(value) -> str:
    return re.sub(r"^[a-z]+\+(?=https?://)", "", str(value or "").strip())


# Returns: The https (or wss: a websocket over TLS) host (lower case) ``value`` names (a URL, or a
#   bare host name), on port 443 only; "" for anything else.
def _https_host(value: str) -> str:
    from urllib.parse import urlsplit

    v = bare_address(value)
    if not v:
        return ""
    if "://" not in v:
        v = "https://" + v
    try:
        u = urlsplit(v)
        host, port = (u.hostname or "").lower().rstrip("."), u.port
    except ValueError:
        return ""
    if u.scheme not in ("https", "wss") or port not in (None, 443) or not re.fullmatch(
            r"(?=.{1,253}$)[a-z0-9-]+(\.[a-z0-9-]+)+", host):
        return ""
    return host


# Returns: (scheme, host, port) of the web address ``value`` (http:// or https://, its port its own
#   or its scheme's), or None for anything else.
def _web_address(value: str) -> tuple[str, str, int] | None:
    from urllib.parse import urlsplit

    try:
        u = urlsplit(bare_address(value))
        host, port = (u.hostname or "").lower().rstrip("."), u.port
    except ValueError:
        return None
    if u.scheme not in ("https", "http") or not re.fullmatch(
            r"(?=.{1,253}$)[a-z0-9-]+(\.[a-z0-9-]+)*", host):
        return None
    port = port or (443 if u.scheme == "https" else 80)
    return None if port == 53 else (u.scheme, "127.0.0.1" if host == "localhost" else host, port)


# Returns: Whether ``host`` is an address of the person's own network, or a name of it alone.
def _private(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return host.endswith((".local", ".localhost")) or "." not in host


# Returns: Whether the client on ``conn`` begins with TLS (a handshake record), once it has sent something.
def _says_tls(conn) -> bool:
    try:
        return conn.recv(1, socket.MSG_PEEK) in (b"\x16", b"")
    except (OSError, TypeError, AttributeError):
        return True


# Returns: [(scheme, host, port)] of the service endpoints connection string ``conn`` names
#   (Azure Storage's BlobEndpoint, QueueEndpoint, TableEndpoint, FileEndpoint=<URL>: each
#   ...Endpoint= field's http or https URL), its port its own or its scheme's, in order.
def connection_endpoints(conn: str) -> list[tuple[str, str, int]]:
    from urllib.parse import urlsplit

    out: list[tuple[str, str, int]] = []
    for seg in str(conn or "").split(";"):
        name, eq, value = seg.partition("=")
        if not eq or not name.strip().lower().endswith("endpoint"):
            continue
        try:
            u = urlsplit(value.strip())
            host, port = (u.hostname or "").lower().rstrip("."), u.port
        except ValueError:
            continue
        if u.scheme not in ("https", "http") or not re.fullmatch(
                r"(?=.{1,253}$)[a-z0-9-]+(\.[a-z0-9-]+)*", host):
            continue
        port = port or (443 if u.scheme == "https" else 80)
        if port != 53 and (u.scheme, host, port) not in out:
            out.append((u.scheme, host, port))
    return out


# Returns: Whether ``host`` is one of ``hosts`` (an exact name, or a name under "*.suffix").
# Hosts under an account's service hosts whose requests make credentials of their own (a
# service account's keys, tokens for another account, a federated token; AWS STS and IAM,
# Tencent Cloud STS and CAM): never stood in for, so a key put in or signed again here never
# makes the jail keys no placeholder stands for (key_sign._MINTING refuses their signatures on
# any host too).
MINTING_HOSTS = ("iam.googleapis.com", "iamcredentials.googleapis.com", "sts.googleapis.com",
                 "sts.amazonaws.com", "iam.amazonaws.com", "sts.tencentcloudapi.com",
                 "cam.tencentcloudapi.com")


def host_matches(host: str, hosts) -> bool:
    host = host.lower().rstrip(".")
    for h in hosts:
        if h.startswith("*."):
            if host.endswith(h[1:]) and len(host) > len(h) - 1:
                return True
        elif host == h:
            return True
    return False


# Returns: A placeholder for key ``value``, for one run: the key's shape kept (its public
#   prefix, "sk-proj-", "ghp_", "xoxb-", a scheme word and space, "Basic "; its length; each
#   other character a random one of the same kind: digit, lower or upper case letter; its
#   punctuation), so a tool that checks a key's form takes it; never the key, and never
#   containing it. A key too short to make one with enough randomness gets a random one of
#   the same alphabet of at least 24 characters.
def placeholder(value: str) -> str:
    import secrets
    import string

    m = re.match(r"(?:[A-Za-z]+ |(?:[a-z]{1,10}[0-9]{0,2}[-_]){1,3})", value)
    prefix = m.group(0) if m and len(m.group(0)) <= 16 else ""
    rest = value[len(prefix):]
    kinds = (string.digits, string.ascii_lowercase, string.ascii_uppercase)
    while True:
        out = []
        free = 0
        for c in rest:
            pool = next((k for k in kinds if c in k), None)
            if pool is None:
                out.append(c)
            else:
                out.append(secrets.choice(pool))
                free += 1
        if free < 20:
            # Too little of it to randomise: a value of its own.
            alphabet = string.ascii_letters + string.digits
            got = prefix + "".join(secrets.choice(alphabet) for _ in range(max(24, len(rest))))
        else:
            got = prefix + "".join(out)
        if got != value and value not in got:
            return got


# One key a run on a machine is given a placeholder for: the account's, its variables, the
# service that takes it, and the headers a remote MCP server named for it. ``kind`` "pem" for a
# key that is a private key (its placeholder a private key made for the run, which signs what
# the jail signs: harness.entries.key_sign); ``wires`` the (host, port, protocol) of a service
# reached by a protocol of its own (IMAP, SMTP, IRC, PostgreSQL, MySQL:
# harness.entries.key_wire), from the account's settings.
@dataclass
class Swap:
    placeholder: str
    value: str
    account: str
    variables: tuple[str, ...]
    service: Service
    headers: tuple[str, ...] = ()
    kind: str = "text"
    wires: tuple[tuple[str, int, str], ...] = ()
    # The account's plain settings (a database's TLS mode), for its protocol's stand-in.
    settings: dict = field(default_factory=dict)
    # Its server's own certificate authority (PEM, Service.ca_field), trusted for its hosts
    # alone; "" for none.
    ca: str = ""
    # The database server certificate the person trusted for this account by its fingerprint
    # (host:port, its SHA-256 as 64 hex digits: harness.entries.accounts.tls_pin), taken in
    # place of a check for its name there alone; () for none.
    pin: tuple = ()
    # Its key is the token of a sign-in, which ends (harness.entries.mcp_oauth): the variable of the
    # account that holds it, and the tokens it had before (KeyGate._renew).
    signed_in: str = ""
    was: list = field(default_factory=list)


# What a launch on a machine is given of the accounts of ``manifests`` (an entry's own, its
# skill pack's) that the person connected: ``given`` {manifest id: {variable: what its jail is
# given}} (a placeholder for each key whose service Haskap stands in for, the plain settings as
# they are), ``swaps`` the keys stood in for, ``shaped`` {value: its stand-in} of each value that
# holds keys inside it (a JSON value, a key file: the same shape with each key a placeholder),
# ``withheld`` {value: ""} of each key that is not given, ``said`` what the run records of each
# account, and ``gate`` the run's KeyGate (set by the broker when its jail has a way out), or
# None.
@dataclass
class KeyPlan:
    given: dict[str, dict[str, str]] = field(default_factory=dict)
    swaps: list[Swap] = field(default_factory=list)
    shaped: dict[str, str] = field(default_factory=dict)
    withheld: dict[str, str] = field(default_factory=dict)
    said: list[dict] = field(default_factory=list)
    gate: object = None
    # The folder here of the gate's authority, bound into the jail (and its containers) there.
    ca_dir: object = None
    # The records of the presigned URLs signed again in what the run wrote (resign_outputs).
    resigned: list = field(default_factory=list)
    # {key: the name of its account}.
    whose: dict[str, str] = field(default_factory=dict)
    _forms: tuple | None = field(default=None, repr=False, compare=False)

    # Returns: {real value: what replaces it} for every key of the plan (its placeholder, its
    #   stand-in of the same shape, or "" for one not given), longest first.
    def replacing(self) -> dict[str, str]:
        out = dict(self.shaped)
        out.update({v: s.placeholder for s in self.swaps for v in (s.value, *s.was) if v not in out})
        out.update({v: r for v, r in self.withheld.items() if v not in out})
        return dict(sorted(out.items(), key=lambda kv: -len(kv[0])))

    # Returns: ``text`` with every key of the plan replaced (``replacing``), in every form (key_forms).
    def scrub(self, text: str) -> str:
        for v, r in self.replacing().items():
            if v and v in text:
                # (A short one is part of other words too.)
                text = key_forms.replaced(text, v, r) if len(v.encode()) < key_forms.SHORT else text.replace(v, r)
        return self.forms().without(text.encode("utf-8", "surrogateescape")).decode("utf-8", "surrogateescape")

    # Returns: The plan's keys in their other forms.
    def forms(self) -> key_forms.Forms:
        now = self.replacing()
        if self._forms is None or self._forms[0] != now:
            self._forms = (now, key_forms.Forms(now))
        return self._forms[1]

    # Returns: The account whose key ``data`` still holds in another form, and why it cannot be taken out, in words that
    #   follow "your"; "" when it holds none.
    def left(self, data: bytes) -> str:
        key = self.forms().left(data)
        if not key:
            return ""
        return f"{self.whose.get(key, 'account')} key " + (
            f"(it has fewer than {key_forms.SHORT} characters, too few for Haskap to keep it here surely)"
            if len(key.encode()) < key_forms.SHORT else "in a form Haskap cannot take out")


# A member of a JSON value that holds a key (DNAnexus's auth_token, a service account's
# private_key).
_SECRET_MEMBER = re.compile(r"token|key|secret|passw|credential", re.IGNORECASE)
# ...but not one that names or locates a key (a service account's private_key_id, token_uri).
_NOT_SECRET_MEMBER = re.compile(r"(_id|_uri|_url|_type|_email|Id|Uri|Url|Type)$")


# A PEM private key block, in a file that may hold certificates too.
_PEM_KEY = re.compile(r"-----BEGIN ((?:[A-Z]+ )?)PRIVATE KEY-----.+?-----END \1PRIVATE KEY-----",
                      re.DOTALL)
# An Azure Storage connection string's key or shared access signature.
_CONNECTION_KEY = re.compile(r"(?:^|;)\s*(?:AccountKey|SharedAccessSignature)=", re.IGNORECASE)


# Returns: (an Azure Storage connection string ``value`` of the same shape, its AccountKey a
#   placeholder of its shape (base64 of the same length) and its SharedAccessSignature's sig
#   one of the decoded signature's shape, encoded again; [(real, placeholder, "text")] for
#   each), or None when it holds neither.
def _connection_stand_in(value: str):
    from urllib.parse import quote, unquote

    parts, out = [], []
    for item in value.split(";"):
        name, eq, v = item.partition("=")
        low = name.strip().lower()
        if eq and low == "accountkey" and v.strip():
            if len(v.strip()) < key_forms.SHORT:
                return None
            ph = placeholder(v.strip())
            parts.append((v.strip(), ph, "text"))
            item = name + "=" + v.replace(v.strip(), ph)
        elif eq and low == "sharedaccesssignature":
            pairs = v.split("&")
            for i, pair in enumerate(pairs):
                k, eq2, sig = pair.partition("=")
                real = unquote(sig)
                if eq2 and k.strip().lstrip("?") == "sig" and real:
                    if len(real) < key_forms.SHORT:
                        return None
                    ph = placeholder(real)
                    parts.append((real, ph, "text"))
                    pairs[i] = k + "=" + quote(ph, safe="")
            item = name + "=" + "&".join(pairs)
        out.append(item)
    return (";".join(out), parts) if parts else None


# Returns: Whether ``value`` is a PEM private key.
def _is_pem(value: str) -> bool:
    return "-----BEGIN" in value and "PRIVATE KEY-----" in value


# Returns: (what stands in for ``value`` there, [(the real key, its placeholder, its kind)])
#   for a key of a service Haskap stands in for: a placeholder of its shape; a private key made
#   for the run for a PEM private key; for a JSON object, the same object with each member that
#   holds a key stood in for likewise (other members as they are). None when it cannot be (not
#   a JSON object, too short).
def _stand_in(value: str):
    if _is_pem(value) and not value.lstrip().startswith("{"):
        from harness.entries.key_sign import placeholder_pem

        # A file that holds more than its private key (an Entra app's certificate beside it):
        # that key alone made for the run, the rest as it is.
        block = _PEM_KEY.search(value)
        key = block.group(0) if block else value
        try:
            ph = placeholder_pem(key)
        except (ValueError, TypeError):
            return None
        if block is None or value.strip() == key:
            return ph, [(value, ph, "pem")]
        ph = ph.strip()
        return value.replace(key, ph), [(key, ph, "pem")]
    if _CONNECTION_KEY.search(value) and not value.lstrip().startswith("{"):
        return _connection_stand_in(value)
    if value.lstrip().startswith("{"):
        try:
            doc = json.loads(value)
        except ValueError:
            doc = None
        if isinstance(doc, dict):
            inner = []
            for k, v in list(doc.items()):
                if isinstance(v, str) and _SECRET_MEMBER.search(k) and v \
                        and not _NOT_SECRET_MEMBER.search(k) and "://" not in v[:12]:
                    got = _stand_in(v)
                    if got is None:
                        return None
                    doc[k] = got[0]
                    inner += got[1]
            return (json.dumps(doc, indent=2) + "\n", inner) if inner else None
    if len(value.encode()) < key_forms.SHORT:
        return None
    ph = placeholder(value)
    return ph, [(value, ph, "text")]


# Returns: The (host, port, protocol) a service reached by a protocol of its own is at, from the
#   account's settings ``mine`` (Service.wire: the setting naming its host, its protocol, its
#   default ports, the setting naming its port).
def _wires(svc, mine: dict) -> tuple[tuple[str, int, str], ...]:
    out = []
    for host_field, protocol, ports, port_field in (svc.wire if svc else ()):
        host = str(mine.get(host_field) or "").strip().lower().rstrip(".")
        if not re.fullmatch(r"[a-z0-9.-]{1,253}", host or "-"):
            continue
        given = str(mine.get(port_field) or "").strip() if port_field else ""
        for p in ((int(given),) if given.isdigit() else ports):
            out.append((host, int(p), protocol))
    return tuple(out)


# Returns: The KeyPlan of a launch on a machine of ``manifests`` (None ones skipped): for each
#   account each declares that the person connected, its plain settings given as they are; each
#   key (a secret field, and its other variables: Field.also; a key file's content) stood in
#   for (_stand_in) where its service is one Haskap stands in for (SERVICES, its own server's
#   address from its settings, the hosts of the pack's remote MCP servers on it with the header
#   each names, a protocol of its own at the host its settings name), else withheld.
#   ``here``: for a jail on this computer, the accounts whose key stays out of it alone
#   (Service.kept_out), or with ``every`` all of them (LaunchPlan.keys_outside); none of the others
#   is in the plan. ``signed_in``: for such a jail, instead, the other accounts the person signed in
#   to, as far as Haskap stands in for their service (signed_in). ``apart``: accounts its jail is
#   given nothing of, not even a stand-in (pack.accounts_apart).
def plan(*manifests, here: bool = False, signed_in: bool = False, every: bool = False,
         apart: tuple[str, ...] = ()) -> KeyPlan:
    from harness.entries import accounts

    out = KeyPlan()
    by_value: dict[str, Swap] = {}
    for m in manifests:
        if m is None or not getattr(m, "accounts", ()):
            continue
        saved = accounts.env_for(m)
        files = accounts.files_for(m)
        remote_mcp = dict(getattr(getattr(m, "pack", None), "remote_mcp", None) or {})
        for account_id in m.accounts:
            a = accounts.ACCOUNTS.get(account_id)
            if a is None or account_id in apart:
                continue
            mine = {f.env: saved[f.env] for f in a.fields if saved.get(f.env)}
            if not mine and not any(files.get(f.env) for f in a.fields):
                continue
            svc = sys.modules[__name__].SERVICES.get(account_id)
            if signed_in and (a.oauth is None or (svc and svc.kept_out)
                              or not accounts.connected(account_id)):
                continue
            if here and not (every or signed_in or (svc and svc.kept_out)):
                continue
            hosts = list(svc.hosts) if svc else []
            ports: list[tuple[str, int]] = []
            plain: list[tuple[str, int]] = []
            for name in (svc.url_fields if svc else ()):
                h = _https_host(mine.get(name, ""))
                if h:
                    hosts.append(h)
                    # (Its own port beside a <PREFIX>_HOST: GitHub Enterprise's GH_PORT.)
                    own = str(mine.get(name.rsplit("_", 1)[0] + "_PORT") or "").strip()
                    if name.endswith("_HOST") and own.isdigit() \
                            and 1 <= int(own) <= 65535 and int(own) not in (53, 443):
                        ports.append((h, int(own)))
                elif name.endswith("_URL") and (at := _web_address(mine.get(name, ""))):
                    # An address of the person's own on a port of its own, or with no TLS.
                    hosts.append(at[1])
                    ports.append(at[1:])
                    if at[0] == "http":
                        plain.append(at[1:])
                elif svc.registry and (at := _web_address(re.sub(
                        r"^(?!https?://)", "https://", str(mine.get(name) or "").strip(), flags=re.IGNORECASE))):
                    hosts.append(at[1])
                    ports.append(at[1:])
                    if at[0] == "http":
                        plain.append(at[1:])
            # The https endpoints its connection string names (a custom BlobEndpoint).
            for name in (svc.conn_fields if svc else ()):
                for scheme, h, p in connection_endpoints(mine.get(name, "")):
                    if scheme == "https" and "." in h:
                        hosts.append(h)
                        if p != 443:
                            ports.append((h, p))
            headers: list[str] = []
            mcp_values: dict[str, str] = {}
            for r in remote_mcp.values():
                if r.account != account_id:
                    continue
                h = _https_host(r.url or mine.get(r.url_env, ""))
                if h:
                    hosts.append(h)
                    headers.append(r.header.lower())
                    if r.basic_user_env:
                        from harness.entries.manifest import basic_auth_env

                        both = saved.get(basic_auth_env(r.token_env))
                        if both:
                            mcp_values[basic_auth_env(r.token_env)] = both
            wires = _wires(svc, mine)
            service = Service(hosts=tuple(dict.fromkeys(hosts)),
                              query=svc.query if svc else (), body=svc.body if svc else (),
                              path=svc.path if svc else (), sign=svc.sign if svc else "",
                              h2=bool(svc and svc.h2), ports=tuple(dict.fromkeys(ports)),
                              methods=svc.methods if svc else (),
                              plain=tuple(dict.fromkeys(plain)), registry=bool(svc and svc.registry))
            kept, withheld, short = [], [], []
            keys = [(f.env, (f.env, *f.also), mine[f.env], False) for f in a.fields
                    if f.secret and not f.file and f.env in mine]
            keys += [(k, (k,), v, False) for k, v in mcp_values.items()]
            ca_field = svc.ca_field if svc else ""
            keys += [(f.env, (), files[f.env], True) for f in a.fields
                     if f.file and files.get(f.env) and f.env != ca_field]
            for f in a.fields:
                if not f.secret and not f.file and f.env in mine:
                    for name in (f.env, *f.also):
                        out.given.setdefault(m.id, {})[name] = mine[f.env]
            for env, names, value, is_file in keys:
                out.whose[value] = a.name
                if service.sign == "nostr":
                    # A Nostr private key: one made for the run, in its encoding.
                    from harness.entries import key_nostr

                    ph = key_nostr.placeholder(value) if service.hosts else None
                    got = (ph, [(value, ph, "nostr")]) if ph else None
                else:
                    got = _stand_in(value) if (service.hosts or wires) else None
                if got is None:
                    if signed_in:
                        continue        # (Given to the run as it is, as every account is here.)
                    out.withheld[value] = ""
                    withheld.append(env)
                    if len(value.encode()) < key_forms.SHORT and (service.hosts or wires):
                        short.append(env)
                    continue
                shown, parts = got
                for real, ph, kind in parts:
                    s = by_value.get(real)
                    if s is None:
                        s = Swap(placeholder=ph, value=real, account=account_id,
                                 variables=names, service=service, headers=tuple(headers),
                                 kind=kind, wires=wires,
                                 settings={f.env: mine[f.env] for f in a.fields
                                           if not f.secret and f.env in mine},
                                 ca=files.get(ca_field, "") if ca_field else "",
                                 pin=accounts.tls_pin(account_id) if wires else (),
                                 signed_in=(env if a.oauth is not None
                                            and env == a.oauth.token_env else ""))
                        by_value[real] = s
                        out.swaps.append(s)
                    if real == value:
                        shown = s.placeholder
                if shown != value and not (len(parts) == 1 and parts[0][0] == value):
                    out.shaped[value] = shown
                for name in names:
                    out.given.setdefault(m.id, {})[name] = shown
                kept.append(env)
            if kept or withheld:
                where = [*service.hosts, *(f"{h}:{p}" for h, p, _ in wires)]
                out.said.append({
                    "event": "adapter_control", "control": "account_keys",
                    "account": account_id, "given": kept, "withheld": withheld,
                    "hosts": where if kept else [],
                    "reason": ((f"{a.name}'s key stays "
                                + ("out of the run's sandbox: it " if here else
                                   "on this computer: its jail on the machine ")
                                + "holds a placeholder, which Haskap replaces with the key in "
                                "each request to " + ", ".join(where) + " on the way out")
                               + (f". Its {' and '.join(short)} is not given to the run: it has fewer than {key_forms.SHORT} "
                                  "characters, too few for a placeholder" if short else "")
                               if kept else
                               f"{a.name} is not given to this run: its key has fewer than {key_forms.SHORT} characters, too few for "
                               "a placeholder, and never goes " + ("into this run's sandbox" if here else "to a machine")
                               if short else
                               (f"{a.name} is not given to this run: Haskap does not stand in "
                                "for its service, and its key never goes into this run's sandbox"
                                if here else
                                f"{a.name} is not given on a machine: Haskap does not stand in "
                                "for its service, and its key never goes to a machine"))})
    return out


# Returns: The KeyPlan of a launch on this computer of ``manifests`` (None ones skipped), all on one gate:
#   the accounts whose key stays out of its jail (Service.kept_out) and, with ``renewed``, those the
#   person signed in to whose service Haskap stands in for, so that the run's gate puts the sign-in's
#   token of the moment in each request: one lasts an hour or so, a run longer; with ``every``, all
#   their accounts (LaunchPlan.keys_outside). ``apart`` as in plan. None when there is none.
def here(*manifests, renewed: bool, every: bool = False,
         apart: tuple[str, ...] = ()) -> KeyPlan | None:
    out = plan(*manifests, here=True, every=every, apart=apart)
    if renewed and not every:
        more = plan(*manifests, here=True, signed_in=True, apart=apart)
        if more.swaps:
            for owner, values in more.given.items():
                out.given.setdefault(owner, {}).update(values)
            out.swaps += more.swaps
            out.shaped.update(more.shaped)
            out.said += more.said
    return out if out.given or out.withheld else None


# The gate a run on a machine reaches its way out through when its jail holds placeholders for
# account keys (see the section's head): a Unix socket here (in a 0700 folder under ``parent``),
# between the tunnel from the machine and the run's way out ``upstream``. ``records`` collects
# an adapter_control "account_key" event for each request it put a key in (never a key or a
# query string); ``ca_pem`` is its authority's certificate, for the jail there.
class KeyGate:
    # (Tests set it to their stand-in service's authority.)
    UPSTREAM_CAFILE: str | None = None

    # ``holder``: what holds only the placeholders, as its records say it. ``reading``: a key is put
    #   only in a request that reads (LaunchPlan.keys_outside "read").
    def __init__(self, upstream: Path, swaps: list[Swap], *, parent=None,
                 holder: str = "the machine", reading: bool = False) -> None:
        import socket
        import tempfile
        import threading

        from cryptography.hazmat.primitives import serialization

        self.upstream = str(upstream)
        self.swaps = list(swaps)
        self.holder, self.reading = holder, reading
        self.records: list[dict] = []
        # The (host, account) that a container registry named for its tokens (_realm).
        self._realms: set[tuple[str, str]] = set()
        self._lock = threading.Lock()
        self._ca_key, self._ca_name, ca = _authority()
        self.ca_pem = ca.public_bytes(serialization.Encoding.PEM)
        self._contexts: dict[tuple, object] = {}
        # The addresses the way out gave for a wire service's name: {address: name}.
        self._named: dict[str, str] = {}
        if parent is None and sys.platform == "win32":
            # A short folder of this user's own (a Unix socket's path has 107 bytes at most).
            from harness.runtime import socket_path

            parent = socket_path.SHORT_DIR
        self._dir = Path(tempfile.mkdtemp(prefix="hxk-", dir=parent))
        os.chmod(self._dir, 0o700)
        self.path = self._dir / "k.sock"
        if sys.platform == "win32":
            # Python names no AF_UNIX there; Winsock has it. The folder is this user's alone.
            from harness.platform.windows import windows_sandbox

            windows_sandbox.make_owner_only(str(self._dir))
            self._srv = winsock_unix.unix_listen(str(self.path), 64)
        else:
            self._srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self._srv.bind(str(self.path))
            os.chmod(self.path, 0o600)
            sock_compat.no_files(self._srv)
            self._srv.listen(64)
        threading.Thread(target=self._accept, daemon=True, name="key-gate").start()

    # Writes the authority's certificate (CA_FILE) and a bundle of this computer's authorities
    # with it (BUNDLE) into folder ``where``, for the jail there; ``also`` (PEM) another authority
    # that jail trusts for its run (the run's interception's: a jail reads one bundle).
    def write_ca(self, where: Path, also: bytes = b"") -> Path:
        where = Path(where)
        where.mkdir(parents=True, exist_ok=True)
        os.chmod(where, 0o755)
        system = _system_bundle()
        mine = self.ca_pem + also
        bundle = system + (b"\n" if system and not system.endswith(b"\n") else b"") + mine
        for name, data in ((CA_FILE, mine), (BUNDLE, bundle),
                           (JAVA_STORE, _java_store(bundle))):
            fd = os.open(where / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | file_lock.BINARY, 0o644)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
        return where

    def close(self) -> None:

        from harness.runtime import served

        served.close(self._srv)
        self._ca_key = None
        file_lock.rmtree(self._dir, ignore_errors=True)

    def _accept(self) -> None:
        import threading

        while True:
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    # Relays the way out's answer on ``up`` to a look-up of ``name`` back to ``conn``, each address
    # it gives remembered as ``name``.
    def _resolved(self, conn, up, name: str) -> None:
        got = b""
        try:
            while True:
                chunk = up.recv(65536)
                if not chunk:
                    break
                got += chunk
            with self._lock:
                self._named.update(dict.fromkeys(_looked_up(got), name))
            conn.sendall(got)
        finally:
            for s in (conn, up):
                with contextlib.suppress(OSError):
                    s.close()

    # Returns: The swaps whose service is on ``host`` (none on a host that makes credentials of
    #   its own: MINTING_HOSTS).
    def _on(self, host: str) -> list[Swap]:
        if host_matches(host, MINTING_HOSTS):
            return []
        return [s for s in self.swaps if host_matches(host, s.service.hosts) or (host, s.account) in self._realms]

    # Has each of ``swaps`` that is a sign-in's token be the one good now, refreshed when it is near its
    # end. (One that cannot be is left as it is: its service says so to the run.)
    def _renew(self, swaps: list[Swap]) -> None:
        from harness.entries import accounts, mcp_oauth

        for s in swaps:
            if not s.signed_in:
                continue
            mcp_oauth.fresh(s.account)
            now = accounts._read().get(s.account, {}).get(s.signed_in, "")
            if now and now != s.value:
                s.was, s.value = [*s.was, s.value], now

    # Returns: A TLS server context with ``host``'s certificate, signed by the run's authority
    #   (made once; its key file removed once loaded), offering HTTP/2 when ``h2`` (else
    #   HTTP/1.1; ``alpn`` False for a protocol of its own: no ALPN).
    def _server(self, host: str, h2: bool = False, alpn: bool = True):
        import ssl
        import tempfile

        with self._lock:
            ctx = self._contexts.get((host, h2, alpn))
            if ctx is not None:
                return ctx
            if self._ca_key is None:
                raise OSError("the gate is closed")
            pem = _leaf(self._ca_key, self._ca_name, host)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            if alpn:
                ctx.set_alpn_protocols(["h2", "http/1.1"] if h2 else ["http/1.1"])
            fd, name = tempfile.mkstemp(dir=self._dir)
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(pem)
                ctx.load_cert_chain(name)
            finally:
                os.unlink(name)
            self._contexts[(host, h2, alpn)] = ctx
            return ctx

    # Returns: The protocol of the service ``host``:``port`` an account's key is given to by a
    #   protocol of its own (Swap.wires), and its swaps; ("", []) for none.
    def _wire(self, host: str, port: int) -> tuple[str, list[Swap]]:
        on = [(s, w[2]) for s in self.swaps for w in s.wires if (w[0], w[1]) == (host, port)]
        return (on[0][1], [s for s, _ in on]) if on else ("", [])

    def _one(self, conn) -> None:

        up = None
        try:
            conn.settimeout(30)
            head = _take_head(conn)
            if head is None:
                return conn.close()
            conn.settimeout(None)
            lines = head.decode("latin-1").split("\r\n")
            parts = lines[0].split(" ")
            if len(parts) >= 2 and parts[0].upper() == "CONNECT":
                host, _, port = parts[1].rpartition(":")
                host = host.strip("[]").lower()
                named = next((ln.partition(":")[2].strip().lower() for ln in lines[1:]
                              if ln.partition(":")[0].strip().lower() == "x-haskap-name"), "")
                named = named.rpartition(":")[0] if named.count(":") == 1 else named
                # A transparent jail's connection names its address and, beside it, the name
                # its client gave (its TLS server name); a protocol that names none (a
                # database's) is known by the address its name was looked up as here.
                name = named if named and _is_address(host) else host
                if _is_address(name):
                    name = self._named.get(name, name)
                # Where its server's certificate does not say who it is, or is never checked against that
                # name, an address is taken as its only when it was looked up here (RESOLVE): the jail's own
                # naming of one is not.
                wired = self._named.get(host, host) if _is_address(host) else host
                if self._on(name) and (port == "443" or any(
                        (name, int(port)) in s.service.ports for s in self._on(name)
                        if port.isdigit())):
                    is_its = name == wired or self._leads_to(name, host)
                    return self._stand_in(conn, head, name, plain=is_its and port.isdigit() and any(
                        (name, int(port)) in s.service.plain for s in self._on(name)), is_its=is_its)
                protocol, swaps = self._wire(wired, int(port)) if port.isdigit() else ("", [])
                if protocol:
                    from harness.entries import key_wire

                    return key_wire.serve(self, conn, head, wired, int(port), protocol, swaps)
            elif at := self._plain_request(parts):
                # A client that asks its proxy for an http:// address by its whole URL.
                return self._stand_in(*_origin_form(conn, lines, *at), at[0], plain=True)
            up = unix_client.connect(self.upstream)
            up.sendall(head)
            if len(parts) == 3 and parts[0] == "RESOLVE" and self._needs_look_up(parts[1].lower().rstrip(".")):
                # The addresses the way out gives are remembered as that name.
                return self._resolved(conn, up, parts[1].lower().rstrip("."))
            _splice(conn, up)
        except OSError:
            for s in (conn, up):
                if s is not None:
                    with contextlib.suppress(OSError):
                        s.close()

    # Returns: Whether ``name`` is that of a service reached by a protocol of its own, or that may be spoken to without TLS:
    #   which addresses are its is known from its look-up alone.
    def _needs_look_up(self, name: str) -> bool:
        return any(w[0] == name for s in self.swaps for w in s.wires) or any(
            s.service.registry or any(h == name for h, _ in s.service.plain) for s in self._on(name))

    # Returns: Whether the way out looks ``name`` up as ``address`` now, for a program that did not ask for it here. (Asked only
    #   where it counts: _needs_look_up.)
    def _leads_to(self, name: str, address: str) -> bool:
        if not self._needs_look_up(name):
            return False
        try:
            with contextlib.closing(unix_client.connect(self.upstream)) as up:
                up.settimeout(30)
                up.sendall(f"RESOLVE {name} HTTP/1.1\r\n\r\n".encode("ascii"))
                got = b""
                while len(got) < 1 << 16 and (more := up.recv(65536)):
                    got += more
        except (OSError, ValueError):
            return False
        return address in _looked_up(got)

    # Returns: The (host, port) of the request line ``parts`` when it asks for an http:// address of
    #   an account spoken to without TLS (Service.plain) by its whole URL, else None.
    def _plain_request(self, parts: list[str]) -> tuple[str, int] | None:
        at = _web_address(parts[1]) if len(parts) == 3 else None
        if at is None or at[0] != "http":
            return None
        return at[1:] if any(at[1:] in s.service.plain for s in self._on(at[1])) else None

    # Asks the run's way out for the CONNECT in ``head``; on its 200, answers the jail's client
    # as ``host`` and sends its requests on to the real host, over TLS checked against this
    # computer's authorities, with the keys put in; ``plain``: over no TLS on either side (its
    # account's address is an http:// one). ``is_its``: the address asked for is ``host``'s for certain, also
    # without a certificate.
    def _stand_in(self, conn, head: bytes, host: str, plain: bool = False, is_its: bool = True) -> None:
        import ssl

        up = unix_client.connect(self.upstream)
        up.sendall(head)
        answer = _take_head(up)
        if answer is None or not answer.startswith(b"HTTP/1.1 200"):
            with contextlib.suppress(OSError):
                conn.sendall(answer or b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            up.close()
            return conn.close()
        if plain:
            if not isinstance(conn, _Replayed):
                conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            try:
                return self._exchange(conn, up, host)
            except (OSError, ValueError):
                return None
            finally:
                for s in (conn, up):
                    with contextlib.suppress(OSError):
                        s.close()
        conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
        # (A registry's own host alone: the one it names for its tokens, it names with https.)
        if is_its and any(s.service.registry and host_matches(host, s.service.hosts) for s in self._on(host)) \
                and _private(host) and not _says_tls(conn):
            try:
                return self._exchange(conn, up, host)
            except (OSError, ValueError):
                return None
            finally:
                for s in (conn, up):
                    with contextlib.suppress(OSError):
                        s.close()
        h2 = any(s.service.h2 for s in self._on(host)) and not self.reading
        try:
            # (tls_ready: a Winsock Unix socket on Windows, which ssl cannot wrap as it is.)
            cli = self._server(host, h2).wrap_socket(winsock_unix.tls_ready(conn), server_side=True)
        except (OSError, ssl.SSLError):
            up.close()
            return conn.close()
        spoken = cli.selected_alpn_protocol() or "http/1.1"
        client = ssl.create_default_context(cafile=self.UPSTREAM_CAFILE)
        for ca in dict.fromkeys(s.ca for s in self._on(host) if s.ca):
            # Its server's own authority (a GitHub Enterprise Server on a private CA): trusted
            # for this host alone, beside this computer's.
            try:
                client.load_verify_locations(cadata=ca)
            except (ssl.SSLError, ValueError):
                pass
        # The service is spoken to as the jail's client chose (HTTP/2 only when it can be).
        client.set_alpn_protocols([spoken])
        try:
            srv = client.wrap_socket(winsock_unix.tls_ready(up), server_hostname=host)
        except (OSError, ssl.SSLError) as exc:
            if isinstance(exc, ssl.SSLCertVerificationError):
                self._untrusted(host)
            up.close()
            return cli.close()
        if spoken == "h2" and srv.selected_alpn_protocol() != "h2":
            for s in (cli, srv):
                with contextlib.suppress(OSError):
                    s.close()
            return None
        try:
            if spoken == "h2":
                from harness.entries import key_h2

                swaps = self._on(host)
                self._renew(swaps)
                return key_h2.relay(cli, srv, swaps, _target, _header,
                                    lambda m, path, used: self._record(host, m, path, used),
                                    body=_h2_body, answer=_scrub_fn(swaps))
            self._exchange(cli, srv, host)
        except (OSError, ssl.SSLError, ValueError):
            pass
        finally:
            for s in (cli, srv):
                with contextlib.suppress(OSError):
                    s.close()

    # Relays the jail's requests on ``cli`` to ``srv`` one at a time, each with the keys of
    # ``host``'s accounts put in, and each answer back, until either side ends the connection;
    # a websocket's upgrade keeps it open both ways (its messages given keys too, where the
    # service takes one in them).
    def _exchange(self, cli, srv, host: str) -> None:
        every = self._on(host)
        cf, sf = cli.makefile("rb"), srv.makefile("rb")
        while True:
            raw = _read_head(cf)
            if raw is None:
                return
            lines = raw.decode("latin-1").split("\r\n")[:-2]
            method, target, version = (lines[0].split(" ", 2) + ["", "", ""])[:3]
            headers, chunked, length = _framed(lines)
            low = {k.lower(): v for k, v in headers}
            swaps = [s for s in every if not s.service.methods
                     or method.upper() in s.service.methods]
            used: list[tuple[str, str]] = []
            if self.reading and not _reads(method, target):
                swaps = []
            self._renew(swaps)
            # (Recorded as the jail sent it: its placeholder, never the key.)
            shown, target = target, _target(target, swaps, used)
            original = headers
            headers = [(k, _header(k, v, swaps, used)) for k, v in headers]
            if low.get("expect", "").lower() == "100-continue":
                # Its body is read here first: the client is told to send it now.
                cli.sendall(b"HTTP/1.1 100 Continue\r\n\r\n")
            # (Nothing that makes a service, or a proxy before it, leave the body or drop its length.)
            headers = [(k, _connection(v) if k.lower() == "connection" else v) for k, v in headers if k.lower() != "expect"]
            # A service may leave a body unread, as of a request it refuses, and take it for the next one: then none comes after.
            last = 1000 if not chunked and length == 0 else 400 if (
                method in ("POST", "PUT", "PATCH") and low.get("transfer-encoding", "chunked").lower() == "chunked") else 0
            if not last:
                headers = [(k, v) for k, v in headers if k.lower() != "connection"] + [("Connection", "close")]
            ws = "websocket" in low.get("upgrade", "").lower()
            # (A Nostr key's events are signed again in its websocket messages too.)
            taking = _taking(swaps, shown, ws)
            nostr = [s for s in swaps if s.kind == "nostr"]
            in_body = bool(taking or nostr)
            # A key its client signs requests with: each request read whole, signed again here.
            from harness.entries import key_sign

            signer = key_sign.signs(swaps)
            if not signer and not ws:
                # Its answer asked for uncompressed, so the keys can be taken out of it
                # (_relay_answer). (Not for a request signed again: its signature may cover it.)
                headers = [(k, v) for k, v in headers if k.lower() != "accept-encoding"]
                headers.append(("Accept-Encoding", "identity"))
            if ws and in_body:
                # Its messages are read here to put a key in them: none compressed.
                headers = [(k, v) for k, v in headers if k.lower() != "sec-websocket-extensions"]
            if signer and not ws and (length > MAX_BODY or (chunked and (
                    _by_hash(low) or low.get("x-amz-content-sha256", "").startswith(
                        key_sign._STREAMING)))):
                # A body too large to read whole, or one in HTTP chunks whose signature covers
                # only its hash, or an aws-chunked one in HTTP chunks (however long): signed
                # again as it is sent on (_signed_large).
                try:
                    went = _signed_large(cf, srv, cli, method, shown, target, version, original,
                                         headers, chunked, length, swaps, used, self._dir, host)
                except BaseException:
                    # (Cut off as it was sent on, its key already in it.)
                    self._record(host, method, shown, used)
                    raise
                if not went:
                    return
                rec = self._record(host, method, shown, used)
            elif (in_body or signer) and (chunked or length > 0 or signer):
                sent = _read_body(cf, chunked, length) if (chunked or length > 0) else b""
                body = _body(sent, low.get("content-type", ""), [] if ws else taking, used)
                if signer:
                    headers, body = key_sign.resign(swaps, method, shown, target, original,
                                                    headers, sent, body, used, host=host)
                    # (A SigV4 presigned URL's signature, in its query.)
                    target = key_sign.presigned(swaps, method, shown, target, original,
                                                headers, sent, used, host=host)
                if chunked or length > 0 or body:
                    headers = [(k, v) for k, v in headers
                               if k.lower() not in ("content-length", "transfer-encoding")]
                    headers.append(("Content-Length", str(len(body))))
                rec = self._record(host, method, shown, used)
                srv.sendall(_head(method, target, version, headers) + body)
            else:
                rec = self._record(host, method, shown, used)
                srv.sendall(_head(method, target, version, headers))
                _relay_body(cf, srv, chunked, length)
            status, keep = _relay_answer(sf, cli, method, every, lambda said: self._realm(every, said),
                                         last=last)
            if rec is not None:
                rec["status"] = status
            if status == 101:
                before = len(used)
                try:
                    _websocket(cf, sf, cli, srv, taking, nostr, used, host)
                finally:
                    # What its messages were given (a key in a field, an event signed again).
                    self._record(host, "WEBSOCKET", shown, used[before:], status)
                return
            if not keep or low.get("connection", "").lower() == "close":
                return

    # Records that the login of a container registry on ``host`` was not given to it, its certificate being none
    #   that this computer trusts.
    def _untrusted(self, host: str) -> None:
        names = sorted({s.account for s in self._on(host) if s.service.registry})
        problem = (f"your login was not given to the registry {host}: its certificate is not one this computer trusts. "
                   "Add its authority to this computer's own, or run this here")
        with self._lock:
            if names and not any(r.get("problem") == problem for r in self.records):
                self.records.append({"event": "adapter_control", "control": "wire_withheld", "host": host, "method": "TLS",
                                     "path": "", "status": 0, "accounts": names, "reason": problem, "problem": problem})

    # Remembers the host that a container registry among ``swaps`` names for its tokens in ``said``, the
    #   WWW-Authenticate of its answer 401 (Bearer realm="https://<host>/..."): its login is asked for there.
    def _realm(self, swaps: list[Swap], said: str) -> None:
        got = re.search(r'(?i)\bbearer\b.*?\brealm="(https://[^"]+)"', said)
        host = _https_host(got.group(1)) if got else ""
        if host:
            self._realms.update((host, s.account) for s in swaps if s.service.registry and host_matches(
                host, s.service.hosts) is False)

    # Records on the gate that the keys ``used`` were put in a request to ``host``, as it is sent
    # on: before its answer, so a client that hangs up without it leaves the record all the same.
    # Returns: The record, whose "status" (0: no answer yet) is set once it is answered; None when
    #   no key was used.
    def _record(self, host: str, method: str, target: str, used: list[tuple[str, str]],
                status: int = 0) -> dict | None:
        if not used:
            return None
        path = target.split("?", 1)[0]
        for s in self.swaps:
            if s.placeholder in path:
                path = path.replace(s.placeholder, "<key>")
        accounts_used = sorted({a for a, _ in used})
        record = {
            "event": "adapter_control", "control": "account_key", "host": host,
            "method": method, "path": path[:300], "status": status,
            "accounts": accounts_used, "where": sorted({w for _, w in used}),
            "reason": (f"{', '.join(accounts_used)}'s key put in a request to {host} on "
                       "this computer"
                       + (", the sign-in's token of that moment" if any(
                           s.signed_in and s.account in accounts_used for s in self.swaps) else "")
                       + f"; {self.holder} holds only a placeholder")}
        with self._lock:
            self.records.append(record)
        return record


# Returns: Whether a ``method`` request for ``target`` only reads: a GET or HEAD but not the start of
#   a git push (info/refs?service=git-receive-pack), or git's fetch (POST .../git-upload-pack).
def _reads(method: str, target: str) -> bool:
    from urllib.parse import unquote

    path = target.partition("?")[0]
    if "git-receive-pack" in unquote(target):
        return False
    return method in ("GET", "HEAD") or (method == "POST" and path.endswith("/git-upload-pack"))


# A connection whose first request was read already: ``first`` is read again before what follows.
class _Replayed:
    def __init__(self, conn, first: bytes) -> None:
        self._conn, self._first = conn, first

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def makefile(self, _mode="rb"):
        import io

        rest = self._conn.makefile("rb", buffering=0)

        # What was read already, then the connection's own bytes.
        class Both(io.RawIOBase):
            first = self._first

            def readable(self) -> bool:
                return True

            def readinto(self, into) -> int:
                if self.first:
                    n = min(len(into), len(self.first))
                    into[:n], self.first = self.first[:n], self.first[n:]
                    return n
                return rest.readinto(into) or 0

        return io.BufferedReader(Both())


# Returns: (``conn`` with its proxy request ``lines`` for http://``host``:``port`` read again as that
#   server's own request, the last on its connection; the CONNECT that asks the way out for it).
def _origin_form(conn, lines: list[str], host: str, port: int) -> tuple[_Replayed, bytes]:
    from urllib.parse import urlsplit

    method, target, version = lines[0].split(" ")
    u = urlsplit(target)
    path = (u.path or "/") + (f"?{u.query}" if u.query else "")
    kept = [ln for ln in lines[1:] if ln and ln.partition(":")[0].strip().lower()
            not in ("connection", "proxy-connection", "keep-alive")]
    first = "\r\n".join([f"{method} {path} {version}", *kept, "Connection: close", "", ""])
    return (_Replayed(conn, first.encode("latin-1")),
            f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n".encode("latin-1"))


# Signs again each SigV4 presigned URL the jail of a run on a machine made with a placeholder of
# ``keys`` (a KeyPlan) and wrote into a file under ``folder`` (what it wrote, brought back here
# before it is put in its places: harness.entries.remote): the URL it hands to the person (a
# download link in its answer or a report) is good, as it is without Haskap, while the machine
# never held the key. Only a URL whose placeholder signature checks out, on its account's own
# hosts, not yet expired, and for exactly the request and time the jail signed it for
# (key_sign.resign_urls); each file changed in place, byte for byte the same elsewhere (a
# signature is the same length). Files over MAX_BODY, and links, are left as they are.
# Returns: An adapter_control "account_key" record of each URL signed again (its host, method,
#   path, file and how long it is good for; never a key, a signature or its query), and an
#   adapter_control "presigned_left" record of each URL of an account's own key id left as the
#   jail signed it because it is signed over headers whose values what the run wrote does not
#   give (its host, those headers' names and its file: never its path or query), its
#   "problem" said in the run's outcome (remote: the exited record's "problems").
def resign_outputs(folder: Path, keys, now: float | None = None) -> list[dict]:
    import stat
    import time
    from datetime import UTC, datetime

    from harness.entries import key_sign

    swaps = [s for s in getattr(keys, "swaps", ()) or () if s.service.sign == "sigv4"]
    if not swaps:
        return []
    now = time.time() if now is None else now
    records: list[dict] = []
    folder = Path(folder)
    # (A place that is one file: that file.)
    walked = ([(str(folder.parent), [], [folder.name])] if folder.is_file()
              and not folder.is_symlink() else os.walk(folder))
    base = folder.parent if folder.is_file() else folder
    for root, _dirs, files in walked:
        for name in files:
            p = Path(root) / name
            try:
                st = os.lstat(p)
                if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_BODY:
                    continue
                data = p.read_bytes()
                if b"X-Amz-Signature=" not in data:
                    continue
                left: list = []
                out, done = key_sign.resign_urls(
                    data, swaps, now, lambda host, s: host_matches(host, s.service.hosts),
                    left)
                if done and out != data:
                    fd = os.open(p, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0))
                    with os.fdopen(fd, "wb") as f:
                        f.write(out)
                else:
                    done = []
            except OSError:
                continue
            rel = str(p.relative_to(base))
            for account, host, missing, until in left:
                when = datetime.fromtimestamp(until, UTC).isoformat(timespec="seconds")
                names = ", ".join(missing)
                problem = (f"A presigned URL for {host} in {rel[-120:]}, with {account}'s "
                           f"key id, is signed over the header{'s' if len(missing) != 1 else ''}"
                           f" {names}, whose value{'s' if len(missing) != 1 else ''} nothing "
                           "the run wrote gives, so it could not be signed again with the key "
                           "here: it is left as it was written. Signed on the machine (which "
                           f"holds only a placeholder of the key), {host} will refuse it. Run "
                           "this on this computer for a link that works, or have the run "
                           "write those header values beside the link (a JSON object, a "
                           "curl -H line).")
                records.append({
                    "event": "adapter_control", "control": "presigned_left", "host": host,
                    "accounts": [account], "headers": missing, "file": rel[-300:],
                    "until": when, "reason": problem, "problem": problem})
            for account, host, method, path, until in done:
                when = datetime.fromtimestamp(until, UTC).isoformat(timespec="seconds")
                records.append({
                    "event": "adapter_control", "control": "account_key", "host": host,
                    "method": method, "path": path[:300], "status": 0, "accounts": [account],
                    "where": ["presigned URL"], "file": rel[-300:], "until": when,
                    "reason": (f"a presigned URL {account}'s placeholder signed on the machine, "
                               f"for {method} {host}{path[:120]}, signed again with the key on "
                               f"this computer in what the run wrote ({rel[-120:]}): good "
                               f"until {when}, as the jail made it")})
    return records


# Returns: Whether ``host`` is an IP address.
def _is_address(host: str) -> bool:
    import ipaddress

    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


# Returns: The addresses in ``answer``, the way out's to a look-up (RESOLVE).
def _looked_up(answer: bytes) -> list[str]:
    head, _, body = answer.partition(b"\r\n\r\n")
    try:
        found = json.loads(body or b"[]") if head.startswith(b"HTTP/1.1 200") else []
    except ValueError:
        return []
    return [a for a in found if isinstance(a, str) and _is_address(a)] if isinstance(found, list) else []


# Returns: A request head's bytes read from socket ``s`` up to and with its blank line (no byte
#   more taken from it), or None.
def _take_head(s) -> bytes | None:
    import socket

    got = b""
    while True:
        peek = s.recv(MAX_HEAD, socket.MSG_PEEK)
        if not peek:
            return None
        end = (got + peek).find(b"\r\n\r\n")
        if end >= 0:
            need = end + 4 - len(got)
            got += _recv_exactly(s, need)
            return got
        if len(got) + len(peek) > MAX_HEAD:
            return None
        got += _recv_exactly(s, len(peek))


def _recv_exactly(s, n: int) -> bytes:
    out = b""
    while len(out) < n:
        chunk = s.recv(n - len(out))
        if not chunk:
            raise OSError("closed")
        out += chunk
    return out


# Pipes sockets ``a`` and ``b`` both ways until both ends are done.
def _splice(a, b) -> None:
    import threading

    def one(x, y):
        try:
            while True:
                data = x.recv(65536)
                if not data:
                    break
                y.sendall(data)
        except OSError:
            pass
        finally:
            with contextlib.suppress(OSError):
                y.shutdown(1)

    t = threading.Thread(target=one, args=(b, a), daemon=True)
    t.start()
    one(a, b)
    t.join()
    for s in (a, b):
        with contextlib.suppress(OSError):
            s.close()


# Returns: A head (start line and fields) read from buffered ``f``, with its blank line; None
#   at its end.
def _read_head(f) -> bytes | None:
    head = b""
    while not head.endswith(b"\r\n\r\n"):
        line = f.readline(MAX_HEAD)
        if not line:
            return None
        if line in (b"\r\n", b"\n") and not head:
            continue
        head += line if line.endswith(b"\r\n") else line.rstrip(b"\n") + b"\r\n"
        if len(head) > MAX_HEAD:
            raise ValueError("head too long")
    return head


# A field of a head or a trailer as every service reads it (a line that is none ends the head for some).
_FIELD = re.compile(r"([!#$%&'*+.^_`|~0-9A-Za-z-]+)[ \t]*:([^\0\r\n]*)")


# Returns: (the fields of a request's head ``lines``, whether its body comes in HTTP chunks, else its length).
# Errors: ValueError for a head that its service could read as another than the one read here. Where the two end a request at
#   different places, the next one, with its key put in, would be a part of this one's body to the service, which may keep it.
def _framed(lines: list[str]) -> tuple[list[tuple[str, str]], bool, int]:
    fields = [_FIELD.fullmatch(ln) for ln in lines[1:]]
    if not re.fullmatch(r"[^ \t\0\r\n]+ [^ \t\0\r\n]+ HTTP/1\.[01]", lines[0]) or None in fields:
        raise ValueError("no HTTP head")
    headers = [(m[1], m[2].strip()) for m in fields]
    sizes = {v for k, v in headers if k.lower() == "content-length"}
    coded = [v.lower() for k, v in headers if k.lower() == "transfer-encoding"]
    if coded:
        if len(coded) > 1 or not re.fullmatch(r"(?:(?:gzip|deflate|compress)\s*,\s*)?chunked", coded[0]) or lines[0][-1] == "0":
            raise ValueError("unknown transfer-encoding")
        # (Its length says nothing then, and a service might go by it.)
        return [(k, v) for k, v in headers if k.lower() != "content-length"], True, -1
    if len(sizes) > 1 or not all(re.fullmatch(r"[0-9]+", v) for v in sizes):
        raise ValueError("no content-length")
    return headers, False, int(sizes.pop()) if sizes else 0


# Returns: The ``value`` of a Connection field without the names of fields that a proxy before the service would take out.
def _connection(value: str) -> str:
    return ", ".join(w for v in value.split(",") if (w := v.strip()).lower() in ("close", "keep-alive", "upgrade"))


# Returns: The size that ``line``, the first of an HTTP chunk, gives it.
# Errors: OSError when the connection ended before it; ValueError for a line that another could read as another size.
def _chunk_size(line: bytes) -> int:
    if not line:
        raise OSError("closed")
    m = re.fullmatch(rb"([0-9A-Fa-f]{1,16})[ \t]*(?:;[^\r\n]*)?\r?\n", line)
    if m is None:
        raise ValueError("no HTTP chunk")
    return int(m[1], 16)


# Returns: The trailer fields after a body's last chunk on ``f``, written anew, with the empty line that ends them.
# Errors: OSError when the connection ends before that line; ValueError for a line that is no field, or too many.
def _trailer(f) -> bytes:
    out = b""
    while (line := f.readline(MAX_HEAD)) not in (b"\r\n", b"\n"):
        if not line:
            raise OSError("closed")
        line = line.removesuffix(b"\n").removesuffix(b"\r")
        out += line + b"\r\n"
        if len(out) > MAX_HEAD or not _FIELD.fullmatch(line.decode("latin-1")):
            raise ValueError("no HTTP trailer")
    return out + b"\r\n"


def _head(method: str, target: str, version: str, headers) -> bytes:
    return ("\r\n".join([f"{method} {target} {version}", *(f"{k}: {v}" for k, v in headers)])
            + "\r\n\r\n").encode("latin-1")


# Returns: The request target with the keys of ``swaps`` put in: in a path prefix and a query
#   parameter their service names (Service.path, Service.query), only where the placeholder is
#   the whole of that part; noted in ``used``.
def _target(target: str, swaps, used) -> str:
    from urllib.parse import quote, unquote_plus

    path, q, query = target.partition("?")
    for s in swaps:
        for shape in s.service.path:
            before = shape.replace("{}", s.placeholder)
            if path.startswith(before):
                path = shape.replace("{}", quote(s.value, safe=":")) + path[len(before):]
                used.append((s.account, "path"))
        if query and s.service.query:
            pairs = query.split("&")
            for i, pair in enumerate(pairs):
                k, eq, v = pair.partition("=")
                if eq and unquote_plus(k) in s.service.query and unquote_plus(v) == s.placeholder:
                    pairs[i] = f"{k}={quote(s.value, safe='')}"
                    used.append((s.account, "query"))
            query = "&".join(pairs)
    return path + q + query


# Returns: Header ``name``'s value with the keys of ``swaps`` put in where it carries a
#   credential (AUTH_HEADER, not a stored metadata header: META_HEADER; or a header a remote
#   MCP server names for the key), its Basic
#   credentials decoded and encoded again around them; noted in ``used``.
def _header(name: str, value: str, swaps, used) -> str:
    import base64
    import binascii

    low = name.lower()
    for s in swaps:
        if not (low in s.headers or (AUTH_HEADER.search(name) and not META_HEADER.search(name))):
            continue
        if s.placeholder in value:
            value = value.replace(s.placeholder, s.value)
            used.append((s.account, "header"))
        if low == "authorization" and value[:6].lower() == "basic ":
            try:
                pair = base64.b64decode(value[6:].strip(), validate=True).decode("utf-8")
            except (binascii.Error, UnicodeDecodeError):
                continue
            if s.placeholder in pair:
                pair = pair.replace(s.placeholder, s.value)
                value = value[:6] + base64.b64encode(pair.encode("utf-8")).decode("ascii")
                used.append((s.account, "header"))
    return value


# Where a service takes a key in a body, one of an account's ``body`` (Service.body).
@dataclass(frozen=True)
class _Place:
    field: tuple[str, ...]
    path: re.Pattern | None = None       # None: at any address of its hosts
    ws: bool = False
    when: tuple[str, frozenset[str]] | None = None


# Returns: The places ``rows`` (Service.body) name.
# Errors: ValueError naming the one that cannot be read.
@functools.lru_cache(maxsize=512)
def places(rows: tuple[str, ...]) -> tuple[_Place, ...]:
    out = []
    for row in rows:
        m = re.fullmatch(r"(?:(wss)?(/\S*)? )?(?:([\w-]+)=(\S+) )?([^\s/=]+)", row)
        if m is None or row == "wss" or (m[3] and not m[1]) or not all(field := tuple(m[5].split("."))):
            raise ValueError(f"body: {row!r} is no address with a field")
        # (One spelling of the address and no other: another could be of something that the service keeps.)
        path = None if m[2] is None else re.compile("".join(
            {"**/": r"(?:(?!\.\.?/)[\w.~-]+/)*", "*": r"(?!\.\.?(?:/|$))[\w.~-]+"}.get(part, re.escape(part))
            for part in re.split(r"(\*\*/|\*)", m[2])), re.ASCII)
        out.append(_Place(field, path, bool(m[1]), (m[3], frozenset(m[4].split("|"))) if m[3] else None))
    return tuple(out)


# Returns: [(swap, place)] of ``swaps`` whose service takes its key in the body of a request for ``target``, or with ``ws``
#   in a message of the websocket opened there. (A field with no address, of a custom entry's own account, is in any.)
def _taking(swaps, target: str, ws: bool = False) -> list[tuple[Swap, _Place]]:
    path = target.partition("?")[0]
    return [(s, p) for s in swaps for p in places(s.service.body)
            if (p.ws == ws or (p.path is None and not p.ws)) and (p.path is None or p.path.fullmatch(path))]


# Returns: ``body`` with the keys of ``taking`` (_taking) put in, each only where the whole value of the very field its place
#   names is the placeholder: of a JSON body, or of a form. Any other (an upload in parts) stays as it is, as does a field
#   of that name elsewhere in it: a service may keep those and show them to others. Noted in ``used``.
def _body(body: bytes, ctype: str, taking, used) -> bytes:
    from urllib.parse import quote_plus, unquote_plus

    taking = [(s, p) for s, p in taking if s.placeholder.encode() in body]
    low = ctype.lower()
    if not taking or "multipart/" in low:
        return body
    if "x-www-form-urlencoded" in low:
        pairs = body.split(b"&")
        for s, place in taking:
            for i, pair in enumerate(pairs):
                k, eq, v = pair.partition(b"=")
                if eq and (unquote_plus(k.decode("latin-1")),) == place.field and unquote_plus(v.decode("latin-1")) == s.placeholder:
                    pairs[i] = k + b"=" + quote_plus(s.value).encode("ascii")
                    used.append((s.account, "body"))
        return b"&".join(pairs)
    try:
        text = body.decode("utf-8")
        doc = json.loads(text)
        for s, place in taking:
            if place.when and not (isinstance(doc, dict) and str(doc.get(place.when[0])) in place.when[1]):
                continue
            # (As it was written but for the key: what else is in it is none of Haskap's.)
            for begin, end in reversed(_strings(text, place.field, s.placeholder)):
                text = text[:begin] + json.dumps(s.value) + text[end:]
                used.append((s.account, "body"))
    except (ValueError, RecursionError):
        return body
    return text.encode("utf-8")


_SPACE = re.compile(r"[ \t\n\r]*")


# Returns: [(begin, end)] of the strings in JSON ``text`` that are ``value`` and stand at ``field`` (the names that lead to
#   it, "*" for each of a list).
# Errors: ValueError, RecursionError for text that is no JSON.
def _strings(text: str, field: tuple[str, ...], value: str) -> list[tuple[int, int]]:
    read, found = json.JSONDecoder(), []

    def at(i: int) -> int:
        return _SPACE.match(text, i).end()

    def look(i: int, names: tuple[str, ...]) -> None:
        i = at(i)
        if not names:
            if text[i:i + 1] == '"':
                said, end = read.raw_decode(text, i)
                if said == value:
                    found.append((i, end))
            return
        if text[i:i + 1] != ("[" if names[0] == "*" else "{"):
            return
        i = at(i + 1)
        while text[i:i + 1] not in ("]", "}", ""):
            name = "*"
            if names[0] != "*":
                name, i = read.raw_decode(text, i)
                i = at(at(i) + 1)
            if name == names[0]:
                look(i, names[1:])
            i = at(read.raw_decode(text, i)[1])
            i = at(i + 1) if text[i:i + 1] == "," else i

    look(0, field)
    return found


# Returns: An HTTP/2 request's body for ``target`` with its keys put in (harness.entries.key_h2): its JSON or
#   form fields (_body), and a Nostr event in it signed again.
def _h2_body(body: bytes, ctype: str, swaps, used, target: str) -> bytes:
    body = _body(body, ctype, _taking(swaps, target), used)
    if any(s.kind == "nostr" for s in swaps):
        from harness.entries import key_nostr

        body = key_nostr.body(body, swaps, used)
    return body


# Returns: Exactly ``n`` bytes read from ``f``.
# Errors: OSError when ``f`` ends first: a short body is not a complete one, and what
#   followed it would be taken for the next request or answer.
def _exact(f, n: int) -> bytes:
    out = []
    while n > 0:
        data = f.read(n)
        if not data:
            raise OSError("closed")
        out.append(data)
        n -= len(data)
    return b"".join(out)


# Returns: A request body read from ``f``: ``length`` bytes, or its chunks decoded.
# Errors: ValueError for a negative size or one larger than MAX_BODY (checked before the
#   bytes are read, so an oversized chunk is never taken into memory); OSError when ``f``
#   ends before the body its framing promised.
def _read_body(f, chunked: bool, length: int) -> bytes:
    if not chunked:
        if length < 0 or length > MAX_BODY:
            raise ValueError("body too large" if length > MAX_BODY else "negative length")
        return _exact(f, length)
    body = b""
    while True:
        size = _chunk_size(f.readline(1024))
        if size > MAX_BODY - len(body):
            raise ValueError("body too large")
        if size == 0:
            _trailer(f)
            return body
        body += _exact(f, size)
        if not f.readline(1024):
            raise OSError("closed")


# The largest request body spooled to disk here to be signed again (S3's limit on one PUT): one
# larger, whose signature covers its whole hash, is refused.
SPOOL_MAX = 5 * 1024 ** 3


# Returns: Whether request fields ``low`` (lower-case names) are signed with SigV4 or TC3 over
#   the body's hash, or a payload hash they declare (x-amz-content-sha256: UNSIGNED-PAYLOAD, a
#   hash, an unsigned trailer's), not over chunks signed in a chain
#   (STREAMING-AWS4-HMAC-SHA256-PAYLOAD): signed again from the fields and that hash alone, so
#   a body sent in HTTP chunks need not be read whole (_signed_large).
def _by_hash(low: dict) -> bool:
    from harness.entries import key_sign

    return not low.get("x-amz-content-sha256", "").startswith(key_sign._STREAMING) \
        and low.get("authorization", "").startswith(("AWS4-HMAC-SHA256", "TC3-HMAC-SHA256",
                                                     "SharedKey "))


# Returns: (the SHA-256, hex, of a request body read from buffered ``f`` (its chunks decoded),
#   an unnamed file in folder ``spool`` holding it, at its start, its size).
# Errors: ValueError for one larger than SPOOL_MAX; OSError when ``f`` ends first.
def _spool_chunked(f, spool) -> tuple[str, object, int]:
    import hashlib
    import tempfile

    h, n = hashlib.sha256(), 0
    out = tempfile.TemporaryFile(dir=spool)  # noqa: SIM115 - returned, closed once sent
    try:
        while True:
            size = _chunk_size(f.readline(1024))
            if size > SPOOL_MAX - n:
                raise ValueError("body too large")
            if size == 0:
                _trailer(f)
                out.seek(0)
                return h.hexdigest(), out, n
            n += size
            left = size
            while left:
                data = f.read1(min(left, 1 << 20))
                if not data:
                    raise OSError("closed")
                h.update(data)
                out.write(data)
                left -= len(data)
            if not f.readline(1024):
                raise OSError("closed")
    except BaseException:
        out.close()
        raise


# Sends on to ``srv`` a request the jail signed whose body (``length`` bytes on ``cf``, or its
# chunks) is too large to read whole, or comes in HTTP chunks signed over its hash (_by_hash),
# signed again with the real keys of ``swaps`` (as key_sign.resign and presigned
# sign one read whole; noted in ``used``) without holding the body in memory:
#   * a payload hash its fields declare (UNSIGNED-PAYLOAD, a hash the service checks the body
#     against, an unsigned trailer's): the fields signed again, the body sent on as it comes;
#   * an aws-chunked body (STREAMING-AWS4-HMAC-SHA256-PAYLOAD, -TRAILER): the fields signed
#     again, each chunk and the trailer as they pass (key_sign.stream_aws_chunked);
#   * a presigned URL's S3 UNSIGNED-PAYLOAD: its query signed again, the body sent on;
#   * a signature over the body's own hash (none declared): the body spooled to an unnamed file
#     in folder ``spool`` while it is hashed (at most SPOOL_MAX), then signed and sent.
# (Each only over ``host``, the host the connection is to: key_sign.resign.)
# Returns: False when it was refused (one larger than SPOOL_MAX: the jail's client told so with
#   413), else True.
def _signed_large(cf, srv, cli, method: str, shown: str, target: str, version: str, original,
                  headers, chunked: bool, length: int, swaps, used, spool, host: str) -> bool:
    from harness.entries import key_sign

    low = {k.lower(): v for k, v in headers}
    payload = low.get("x-amz-content-sha256", "")
    auth = low.get("authorization", "")
    # (Azure's SharedKey signs its fields alone, never its body.)
    shared = auth.startswith("SharedKey ")
    if payload or shared or (not auth and "X-Amz-Signature=" in shown):
        before = len(used)
        out, _ = key_sign.resign(swaps, method, shown, target, original, headers, b"", b"",
                                 used, host=host)
        at = key_sign.presigned(swaps, method, shown, target, original, out, b"", used,
                                host=host)
        if payload or shared or at != target:
            srv.sendall(_head(method, at, version, out))
            signed = next((s for s in swaps if s.service.sign == "sigv4"
                           and (s.account, "signature") in used[before:]), None)
            m = key_sign._SIGV4.search(next((v for k, v in out
                                             if k.lower() == "authorization"), ""))
            if payload.startswith(key_sign._STREAMING) and signed is not None \
                    and m is not None:
                # (In HTTP chunks: read unframed, sent on in HTTP chunks of its own.)
                src, to = (_Unchunked(cf), _Chunker(srv)) if chunked else (cf, srv)
                key_sign.stream_aws_chunked(src, to, -1 if chunked else length, signed.value,
                                            m.group(1).split("/"), low.get("x-amz-date", ""),
                                            m.group(3), spool)
                if chunked:
                    to.end(src.trailer)
            else:
                _relay_body(cf, srv, chunked, length)
            return True
    why = (b"Haskap signs a request body of at most 5 GiB again on this computer when its "
           b"signature covers the whole body (S3's limit on one PUT); send it in parts.")
    too_large = (b"HTTP/1.1 413 Payload Too Large\r\nContent-Type: text/plain\r\n"
                 + f"Content-Length: {len(why)}\r\nConnection: close\r\n\r\n".encode()
                 + why)
    if not chunked and length > SPOOL_MAX:
        cli.sendall(too_large)
        return False
    try:
        digest, body, n = (_spool_chunked(cf, spool) if chunked
                           else (*key_sign.take(cf, length, spool), length))
    except ValueError:
        cli.sendall(too_large)
        return False
    out, _ = key_sign.resign(swaps, method, shown, target, original, headers, b"", b"", used,
                             digest=digest, host=host)
    at = key_sign.presigned(swaps, method, shown, target, original, out, b"", used,
                            digest=digest, host=host)
    out = [(k, v) for k, v in out if k.lower() not in ("content-length", "transfer-encoding")]
    out.append(("Content-Length", str(n)))
    srv.sendall(_head(method, at, version, out))
    key_sign.give(body, srv)
    return True


# A request body in HTTP chunks read from buffered ``f`` unframed, as a buffered file reads
# (readline, read, read1), ending at its last chunk; its trailer fields (as they came, with the
# closing empty line) kept in ``trailer``.
class _Unchunked:

    def __init__(self, f) -> None:
        self.f = f
        self.left = 0
        self.done = False
        self.started = False
        self.trailer = b"\r\n"

    # Returns: Whether a chunk's data is there to read (False once its last chunk is read).
    def _more(self) -> bool:
        if self.done:
            return False
        if self.left == 0:
            if self.started and self.f.readline(1024) not in (b"\r\n", b"\n"):
                raise OSError("not HTTP chunks")
            self.left = _chunk_size(self.f.readline(1024))
            self.started = True
            if self.left == 0:
                self.trailer = _trailer(self.f)
                self.done = True
                return False
        return True

    def read1(self, n: int = 1 << 20) -> bytes:
        if n <= 0 or not self._more():
            return b""
        data = self.f.read1(min(n, self.left))
        if not data:
            raise OSError("closed")
        self.left -= len(data)
        return data

    def read(self, n: int) -> bytes:
        out = []
        while n > 0:
            data = self.read1(n)
            if not data:
                break
            out.append(data)
            n -= len(data)
        return b"".join(out)

    def readline(self, limit: int = 1024) -> bytes:
        out = b""
        while len(out) < limit and self._more():
            data = self.f.readline(min(limit - len(out), self.left))
            if not data:
                raise OSError("closed")
            self.left -= len(data)
            out += data
            if out.endswith(b"\n"):
                break
        return out


# Sends what it is given to socket ``to`` in HTTP chunks, one per piece; ``end`` sends the last
# chunk and the trailer fields.
class _Chunker:

    def __init__(self, to) -> None:
        self.to = to

    def sendall(self, data: bytes) -> None:
        if data:
            self.to.sendall(f"{len(data):x}\r\n".encode() + data + b"\r\n")

    def end(self, trailer: bytes = b"\r\n") -> None:
        self.to.sendall(b"0\r\n" + (trailer or b"\r\n"))


# Sends a body on from ``f`` to socket ``to`` as it comes: ``length`` bytes, or its chunks, their
# sizes and the trailer written anew.
def _relay_body(f, to, chunked: bool, length: int) -> None:
    if not chunked:
        if length < 0:
            # Sent on as no body, its bytes would be taken for the next request or answer.
            raise ValueError("negative length")
        left = length
        while left:
            data = f.read1(min(left, 65536))
            if not data:
                raise OSError("closed")
            to.sendall(data)
            left -= len(data)
        return
    while True:
        size = _chunk_size(f.readline(1024))
        to.sendall(b"%x\r\n" % size)
        if size == 0:
            return to.sendall(_trailer(f))
        _relay_body(f, to, False, size)
        if (end := _exact(f, 2)) != b"\r\n":
            raise ValueError("no HTTP chunk")
        to.sendall(end)


# Returns: (a form of a key of ``swaps``, the same form of its placeholder) for each form the key
#   may come back in from its service, longest first: as it is, JSON-escaped, URL-encoded
#   (quote and quote_plus) and base64 (standard and URL-safe, without padding); none for a key
#   shorter than SCRUB_MIN.
def _scrub_pairs(swaps) -> list[tuple[bytes, bytes]]:
    import base64
    from urllib.parse import quote, quote_plus

    pairs: dict[bytes, bytes] = {}
    for s in swaps:
        if len(s.value or "") < SCRUB_MIN:
            continue
        real, ph = s.value.encode("utf-8"), s.placeholder.encode("utf-8")
        for v in s.was:
            pairs.setdefault(v.encode("utf-8"), ph)
        forms = [(real, ph),
                 (json.dumps(s.value)[1:-1].encode(), json.dumps(s.placeholder)[1:-1].encode()),
                 (quote(s.value, safe="").encode(), quote(s.placeholder, safe="").encode()),
                 (quote_plus(s.value).encode(), quote_plus(s.placeholder).encode())]
        for enc in (base64.b64encode, base64.urlsafe_b64encode):
            forms.append((enc(real).rstrip(b"="), enc(ph).rstrip(b"=")))
        for r, p in forms:
            if r and r != p:
                pairs.setdefault(r, p)
    return sorted(pairs.items(), key=lambda kv: -len(kv[0]))


# Returns: ``data`` with each key form of ``pairs`` (_scrub_pairs) made its placeholder's.
def _scrubbed(data: bytes, pairs) -> bytes:
    for r, p in pairs:
        if r in data:
            data = data.replace(r, p)
    return data


# Returns: A function giving an HTTP/2 answer's (or trailers') headers, as (name, value) bytes,
#   with the keys of ``swaps`` taken out (harness.entries.key_h2); None when there are none.
def _scrub_fn(swaps):
    pairs = _scrub_pairs(swaps)
    if not pairs:
        return None
    return lambda headers: [(k, _scrubbed(bytes(v), pairs)) for k, v in headers]


# Takes the key forms of ``pairs`` out of a body as it comes, a piece at a time: what could be
# the start of one at a piece's end held back until the next piece (feed), or the end (end).
class _Scrub:

    def __init__(self, pairs) -> None:
        self.pairs = pairs
        self.held = b""

    def feed(self, data: bytes) -> bytes:
        buf = _scrubbed(self.held + data, self.pairs)
        keep = 0
        for r, _p in self.pairs:
            for k in range(min(len(r) - 1, len(buf)), keep, -1):
                if buf.endswith(r[:k]):
                    keep = k
                    break
        cut = len(buf) - keep
        self.held = buf[cut:]
        return buf[:cut]

    def end(self) -> bytes:
        out, self.held = self.held, b""
        return out


# Relays one answer from ``sf`` to socket ``cli`` (any 1xx before it first), its body framed by
# its own fields, streamed as it comes. Every form of a key of ``swaps`` (_scrub_pairs) in its
# head and its body is given back as its placeholder's, so a service that keeps what it was
# sent (a message, an object's metadata) and shows it again never hands the jail the key: a
# body whose length that would change (a placeholder of another length) is read whole (at most
# MAX_BODY) and its Content-Length made again; one in chunks is sent in chunks of its own. A
# body the service sends compressed anyway (asked for uncompressed: _exchange) is sent on as
# it is. With a status of ``last`` or more, the client is told that the connection closes.
# Returns: (its status, whether the connection stays open for another request).
# Errors: ValueError for a body to be read whole that is larger than MAX_BODY.
def _relay_answer(sf, cli, method: str, swaps=(), refused=lambda _said: None, last: int = 1000) -> tuple[int, bool]:
    pairs = _scrub_pairs(swaps)
    while True:
        raw = _read_head(sf)
        if raw is None:
            raise OSError("closed")
        first = raw.split(b"\r\n", 1)[0].decode("latin-1")
        status = int((first.split(" ") + ["0", "0"])[1])
        raw = _scrubbed(raw, pairs)
        if 100 <= status < 200 and status != 101:
            cli.sendall(raw)
            continue
        break
    if status == 101:
        cli.sendall(raw)
        return status, True
    fields = {k.strip().lower(): v.strip() for k, _, v in
              (ln.partition(":") for ln in raw.decode("latin-1").split("\r\n")[1:] if ln)}
    if status == 401:
        refused(fields.get("www-authenticate", ""))
    keep = first.startswith("HTTP/1.1") and "close" not in fields.get("connection", "").lower()
    if status >= last:
        keep = False
        raw = b"\r\n".join([ln for ln in raw.split(b"\r\n")[:-2] if not ln.lower().startswith(b"connection:")]
                           + [b"Connection: close", b"", b""])
    if "content-length" in fields and int(fields["content-length"] or 0) < 0:
        raise ValueError("negative content-length")
    if method.upper() == "HEAD" or status in (204, 304):
        cli.sendall(raw)
        return status, keep
    chunked = "chunked" in fields.get("transfer-encoding", "").lower()
    if fields.get("content-encoding", "identity").lower() not in ("", "identity"):
        pairs = []
    if not pairs:
        cli.sendall(raw)
        if chunked:
            _relay_body(sf, cli, True, 0)
        elif "content-length" in fields:
            _relay_body(sf, cli, False, int(fields["content-length"] or 0))
        else:
            while True:
                data = sf.read1(65536)
                if not data:
                    break
                cli.sendall(data)
            return status, False
        return status, keep
    sc = _Scrub(pairs)
    if chunked:
        cli.sendall(raw)
        _relay_chunks_scrubbed(sf, cli, sc)
    elif "content-length" in fields:
        length = int(fields["content-length"] or 0)
        if all(len(r) == len(p) for r, p in pairs):
            cli.sendall(raw)
            left = length
            while left:
                data = sf.read1(min(left, 65536))
                if not data:
                    raise OSError("closed")
                left -= len(data)
                cli.sendall(sc.feed(data))
            cli.sendall(sc.end())
        else:
            if length > MAX_BODY:
                raise ValueError("answer too large")
            body = _scrubbed(_read_body(sf, False, length), pairs)
            head = [ln for ln in raw.split(b"\r\n")[:-2]
                    if not ln.lower().startswith(b"content-length:")]
            cli.sendall(b"\r\n".join(head) + f"\r\nContent-Length: {len(body)}\r\n\r\n".encode()
                        + body)
    else:
        cli.sendall(raw)
        while True:
            data = sf.read1(65536)
            if not data:
                break
            cli.sendall(sc.feed(data))
        cli.sendall(sc.end())
        return status, False
    return status, keep


# Sends an answer's body in chunks from ``f`` on to socket ``to``, its data through ``sc``
# (_Scrub) in chunks of its own, its trailer's lines scrubbed too.
def _relay_chunks_scrubbed(f, to, sc: _Scrub) -> None:
    def chunk(data: bytes) -> None:
        if data:
            to.sendall(f"{len(data):x}\r\n".encode() + data + b"\r\n")

    while True:
        line = f.readline(1024)
        if not line:
            raise OSError("closed")
        size = int(line.split(b";", 1)[0].strip() or b"0", 16)
        if size < 0:
            raise ValueError("negative chunk size")
        if size == 0:
            chunk(sc.end())
            to.sendall(b"0\r\n")
            while True:
                t = f.readline(MAX_HEAD)
                to.sendall(_scrubbed(t, sc.pairs))
                if t in (b"\r\n", b"\n", b""):
                    return
        left = size
        while left:
            data = f.read1(min(left, 65536))
            if not data:
                raise OSError("closed")
            left -= len(data)
            chunk(sc.feed(data))
        f.readline(1024)


# Carries a websocket both ways after its upgrade: the server's frames as they come; the jail's
# client's frames read one at a time, the keys of ``taking`` (_taking) put in its sign-in message (Discord's
# IDENTIFY), masked again for the server. A Nostr key's
# (harness.entries.key_nostr): each event the jail signed signed again, and the server's frames
# read one at a time too, its ["OK", id] answers told the id the jail made.
def _websocket(cf, sf, cli, srv, taking, nostr, used, host: str = "") -> None:
    import secrets
    import struct
    import threading

    from harness.entries import key_nostr

    ids: dict[str, str] = {}

    def down():
        try:
            while True:
                if not nostr:
                    data = sf.read1(65536)
                    if not data:
                        break
                    cli.sendall(data)
                    continue
                h = sf.read(2)
                if len(h) < 2:
                    break
                b0, b1 = h[0], h[1]
                n, ext = b1 & 0x7F, b""
                if n == 126:
                    ext = sf.read(2)
                    n = struct.unpack("!H", ext)[0]
                elif n == 127:
                    ext = sf.read(8)
                    n = struct.unpack("!Q", ext)[0]
                if n > MAX_BODY:
                    break
                mask = sf.read(4) if b1 & 0x80 else b""
                payload = sf.read(n)
                if b0 & 0x0F == 1 and not mask and ids:
                    got = key_nostr.server_message(payload, ids)
                    if got != payload:
                        size = len(got)
                        cli.sendall(bytes([b0]) + (
                            bytes([size]) if size < 126 else bytes([126]) + struct.pack(
                                "!H", size) if size < 65536 else bytes([127]) + struct.pack(
                                "!Q", size)) + got)
                        continue
                cli.sendall(h + ext + mask + payload)
        except (OSError, ValueError, struct.error):
            pass
        finally:
            with contextlib.suppress(OSError):
                cli.shutdown(1)

    t = threading.Thread(target=down, daemon=True)
    t.start()
    try:
        while True:
            if not (taking or nostr):
                data = cf.read1(65536)
                if not data:
                    break
                srv.sendall(data)
                continue
            h = cf.read(2)
            if len(h) < 2:
                break
            b0, b1 = h[0], h[1]
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack("!H", cf.read(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", cf.read(8))[0]
            if n > MAX_BODY:
                break
            mask = cf.read(4) if b1 & 0x80 else b""
            payload = cf.read(n)
            if mask:
                payload = bytes(c ^ mask[i % 4] for i, c in enumerate(payload))
            if b0 & 0x0F in (0, 1, 2):
                if b0 & 0x80 and b0 & 0x0F:
                    payload = _body(payload, "application/json", taking, used)
                # (Those whose message does not say that it is the sign-in: the first one alone.)
                taking = [(s, p) for s, p in taking if p.when]
                if nostr:
                    payload = key_nostr.client_message(payload, nostr, used, ids, host)
            key = secrets.token_bytes(4)
            size = len(payload)
            frame = bytes([b0]) + (bytes([0x80 | size]) if size < 126 else
                                   bytes([0x80 | 126]) + struct.pack("!H", size)
                                   if size < 65536 else
                                   bytes([0x80 | 127]) + struct.pack("!Q", size))
            srv.sendall(frame + key + bytes(c ^ key[i % 4] for i, c in enumerate(payload)))
    except (OSError, ValueError, struct.error):
        pass
    finally:
        with contextlib.suppress(OSError):
            srv.shutdown(1)
    t.join(timeout=30)
