# tests/support/https_stand_in.py
# Purpose: Stands in for hosts on the internet an entry's run reaches through its one way out
#   (harness.entries.way_out.HostsGate), so a test runs the entry's own client against them in
#   its real jail with nothing leaving this computer: an HTTPS server on loopback under those
#   hosts' names, by a certificate authority made for the test; the run's way out, which still
#   decides by its own rules which hosts are reached, connecting to it in their place; and the
#   entry's launch trusting that authority.
# Used by: tests/entries/test_shinka_evolve_adapter.py, tests/entries/test_bambooai_adapter.py,
#   tests/entries/test_slidev_pack.py, tests/entries/test_strudel_pack.py.

from __future__ import annotations

import contextlib
import dataclasses
import shutil
import socket
import ssl
import subprocess
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

# Whether the certificates can be made here (the openssl program).
AVAILABLE = shutil.which("openssl") is not None


# Effect: Writes a certificate authority (ca.pem) and a certificate it signed for ``hosts``
#   (cert.pem, key.pem) into ``folder``.
def _certificates(folder: Path, hosts: tuple[str, ...]) -> None:
    def openssl(*args: str) -> None:
        subprocess.run(["openssl", *args], cwd=folder, check=True, capture_output=True, timeout=60)

    names = ",".join(f"DNS:{h}" for h in hosts)
    (folder / "ext").write_text(f"subjectAltName={names}\nextendedKeyUsage=serverAuth\n")
    openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-keyout", "ca.key",
            "-out", "ca.pem", "-subj", "/CN=Haskap test authority",
            # (Python 3.13 and later ask an authority for its key usage.)
            "-addext", "keyUsage=critical,keyCertSign,cRLSign")
    openssl("req", "-newkey", "rsa:2048", "-nodes", "-keyout", "key.pem", "-out", "req.pem",
            "-subj", f"/CN={hosts[0]}")
    openssl("x509", "-req", "-in", "req.pem", "-CA", "ca.pem", "-CAkey", "ca.key",
            "-CAcreateserial", "-days", "2", "-extfile", "ext", "-out", "cert.pem")


# Yields: The path of the authority's certificate while ``handler`` (a BaseHTTPRequestHandler)
#   answers for ``hosts`` over HTTPS: every host a run's way out lets through is connected to
#   it, and every entry's launch trusts it (SSL_CERT_FILE, REQUESTS_CA_BUNDLE).
# (With ``tls`` false it answers over plain HTTP, for a program that takes no authority from its
# environment, as Chrome does; for an entry that may read the public web.)
@contextlib.contextmanager
def serving(monkeypatch, folder: Path, hosts: tuple[str, ...], handler, *, tls: bool = True):
    from harness.entries import intercept, way_out
    from harness.entries import run as entry_run
    from harness.runtime import browser_gate

    folder.mkdir(parents=True, exist_ok=True)
    _certificates(folder, hosts)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    if tls:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(folder / "cert.pem", folder / "key.pem")
        srv.socket = context.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ca, port = folder / "ca.pem", srv.server_address[1]

    class StandInGate(way_out.HostsGate):
        def __init__(self, *args, **kw):
            super().__init__(*args, **{**kw, "resolve": lambda _host, _port: ("127.0.0.1", port)})

    # A confirmed target app is connected to by its own name (HostsGate._target_open).
    dial = socket.create_connection

    def here(address, *args, **kw):
        return dial(("127.0.0.1", port) if address[0] in hosts else address, *args, **kw)

    load = entry_run.load_runner

    def trusting(entry):
        runner = load(entry)

        class Trusting:
            def __getattr__(self, name):
                return getattr(runner, name)

            def prepare(self, ctx):
                plan = runner.prepare(ctx)
                return dataclasses.replace(
                    plan, ro=(*plan.ro, ca),
                    env={**plan.env, "SSL_CERT_FILE": str(ca), "REQUESTS_CA_BUNDLE": str(ca)})

        return Trusting()

    monkeypatch.setattr(way_out, "HostsGate", StandInGate)
    monkeypatch.setattr(socket, "create_connection", here)
    vetted = browser_gate.vetted

    # A public-web entry's connections (network.web), vetted by their own function.
    def standing_in(host, *args, **kw):
        if host in hosts:
            return ((socket.AF_INET, ("127.0.0.1", port)),), ""
        return vetted(host, *args, **kw)

    monkeypatch.setattr(browser_gate, "vetted", standing_in)
    # (An entry with model hosts stood in for trusts a bundle Haskap makes of the computer's own
    # authorities and the run's.)
    monkeypatch.setattr(intercept, "SYSTEM_BUNDLES", (str(ca),))
    monkeypatch.setattr(entry_run, "load_runner", trusting)
    try:
        yield ca
    finally:
        srv.shutdown()
        srv.server_close()
