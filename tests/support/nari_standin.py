# tests/support/nari_standin.py
# Purpose: Nari Labs' address standing in, on this computer's loopback: a server that speaks TLS with a
#   certificate made for the test, as api.narilabs.com, and says back what it is told. jcode accepts Nari's
#   real certificate alone, so it ends its connection here: what is seen is that its own TLS greeting
#   arrives, and that it does check. A program that trusts this certificate (``ca``) talks to it as to
#   any server, through the same way.
# Used by: tests/entries/test_jcode_voice.py.

from __future__ import annotations

import re
import socket
import ssl
import threading
from pathlib import Path

HOST = "api.narilabs.com"
# An address the run's jail sends to its way out (a documentation one, no real host's).
ADDRESS = "203.0.113.9"


# The service: ``greeted`` the first bytes of each connection, ``ended`` why each that failed did, ``ca`` the
# file of its authority's certificate, ``own`` its own.
class Nari:

    def __init__(self, folder: Path) -> None:
        from harness.entries import intercept

        intercept.certificates(folder, (HOST,))
        pem = folder / intercept.host_file(HOST)
        self.ca, self.own = folder / intercept.CA_FILE, ssl.PEM_cert_to_DER_cert(
            re.search(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", pem.read_text(),
                      re.DOTALL).group())
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(pem)
        self.greeted, self.ended = [], []
        self.listener = socket.create_server(("127.0.0.1", 0))
        threading.Thread(target=self._accept, daemon=True).start()

    # Has a run's way out find it at ``ADDRESS``, as the real host's.
    def stand(self, monkeypatch) -> None:
        from harness.entries import way_out
        from harness.runtime import browser_gate

        real, gate = browser_gate.vetted, way_out.HostsGate

        def vetted(host, port, *, local):
            if host != HOST:
                return real(host, port, local=local)
            return ((socket.AF_INET, (ADDRESS, port)),), ""

        monkeypatch.setattr(browser_gate, "vetted", vetted)
        monkeypatch.setattr(way_out, "HostsGate", lambda *a, **k: gate(*a, **{
            **k, "resolve": lambda host, port: self.listener.getsockname()
            if host in (HOST, ADDRESS) else (host, port)}))

    def close(self) -> None:
        self.listener.close()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        conn.settimeout(10)
        try:
            self.greeted.append(conn.recv(4096, socket.MSG_PEEK))
            with self.context.wrap_socket(conn, server_side=True) as tls:
                while data := tls.recv(4096):
                    tls.sendall(data)
        except OSError as exc:
            self.ended.append(str(exc))
