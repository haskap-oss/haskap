# harness/entries/intercept.py
# Purpose: What an entry's interception needs (manifest ``intercept``: a tool that hard-codes
#   a model provider's address): a certificate authority made for this run alone, each
#   intercepted host's certificate signed by it, and the routes the in-jail forwarder follows
#   (harness.runtime.netjail_forward ``--intercept``): for each host, its connection, the part
#   of the path before the proxy's own, and the run's grant token on that connection, which
#   replaces whatever key the tool sent. The authority's private key exists only in this
#   process, while the hosts' certificates are signed, and is never written: nothing can be
#   signed with it after the run starts, and it is gone when the run ends. The authority's
#   certificate is trusted only inside the run's jail (the variables CA_VARIABLES name, set
#   to a bundle of the computer's own authorities and this one), never on the computer.
# Used by: harness.entries.run (prepare, before the jail starts), harness.entries.broker
#   (the folder's binding and the variables), tests/entries/test_tool_routes.py.

from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path

ROUTES = "routes.json"
CA_FILE = "ca.pem"
BUNDLE = "bundle.pem"
# The variables the jail's TLS clients read their trusted authorities from: a bundle (the
# computer's own and the run's), and Node's extra file (the run's alone, beside its own).
CA_VARIABLES = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
                "GRPC_DEFAULT_SSL_ROOTS_FILE_PATH", "HTTPLIB2_CA_CERTS")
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
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    from harness.entries.manifest import INTERCEPT_HOSTS

    where = Path(where)
    where.mkdir(parents=True, exist_ok=True)
    os.chmod(where, 0o700)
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
    routes = {}
    for host in hosts:
        if host not in INTERCEPT_HOSTS:
            raise ValueError(f"Haskap cannot stand in for {host}")
        provider, strip = INTERCEPT_HOSTS[host]
        if not tokens.get(provider):
            raise ValueError(f"no grant of the run on {provider} for {host}")
        key = ec.generate_private_key(ec.SECP256R1())
        cert = (x509.CertificateBuilder()
                .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)]))
                .issuer_name(ca_name).public_key(key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - dt.timedelta(minutes=5))
                .not_valid_after(now + dt.timedelta(days=2))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]),
                               critical=False)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
                               critical=False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(
                    ca_key.public_key()), critical=False)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
                               critical=False)
                .sign(ca_key, hashes.SHA256()))
        pem = (cert.public_bytes(serialization.Encoding.PEM)
               + key.private_bytes(serialization.Encoding.PEM,
                                   serialization.PrivateFormat.PKCS8,
                                   serialization.NoEncryption()))
        _write(where / host_file(host), pem)
        routes[host] = {"provider": provider, "strip": strip, "token": tokens[provider]}
    del ca_key            # never written; nothing more is signed with it
    ca_pem = ca.public_bytes(serialization.Encoding.PEM)
    _write(where / CA_FILE, ca_pem)
    system = next((Path(p).read_bytes() for p in SYSTEM_BUNDLES if Path(p).is_file()), b"")
    _write(where / BUNDLE, system + (b"\n" if system and not system.endswith(b"\n") else b"")
           + ca_pem)
    _write(where / ROUTES, json.dumps(routes).encode())
    return where


def _write(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)


# Returns: The variables that make the jail's TLS clients trust the run's authority (beside the
#   computer's own) for the folder ``where`` as the jail sees it.
def ca_env(where: Path) -> dict[str, str]:
    bundle = str(Path(where) / BUNDLE)
    return {**{v: bundle for v in CA_VARIABLES}, NODE_VARIABLE: str(Path(where) / CA_FILE)}


# Returns: The hosts the routes in folder ``where`` name (none when it has none).
def hosts_in(where: Path) -> list[str]:
    try:
        return sorted(json.loads((Path(where) / ROUTES).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return []
