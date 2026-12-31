# tests/providers/test_outgoing_openers.py
# Purpose: Haskap's one way out (harness/runtime/egress_guard.py urlopen) makes what sends a request once for
#   many requests, and each still goes the way a newly made one would send it: through the proxy the
#   environment names now, trusting the certificates it names now, whichever thread asks.
# Used by: pytest.

from __future__ import annotations

import ast
import http.server
import os
import random
import shutil
import ssl
import threading
import urllib.error
import urllib.request

import pytest

from harness.runtime import egress_guard
from harness.runtime import proxy as proxy_mod
from tests.support import https_stand_in

PROXY_NAMES = ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "no_proxy", "NO_PROXY", "all_proxy",
               "REQUEST_METHOD")


# Answers any GET with who it is, what was asked and with which headers, as a server or as a proxy; /away with
# a redirect.
class _Says(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = repr((self.server.name, self.path, sorted(self.headers.items()))).encode()
        away = self.path.endswith("/away")
        self.send_response(302 if away else 200)
        if away:
            self.send_header("Location", "/there")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


# Yields: A function that starts a server of that name and returns its port.
@pytest.fixture
def server():
    started = []

    def start(name: str, context: ssl.SSLContext | None = None) -> int:
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Says)
        srv.name = name
        if context is not None:
            srv.socket = context.wrap_socket(srv.socket, server_side=True)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        started.append(srv)
        return srv.server_address[1]

    yield start
    for srv in started:
        srv.shutdown()
        srv.server_close()


# An ordinary process, which follows proxy settings, with none set.
@pytest.fixture(autouse=True)
def ordinary(monkeypatch):
    monkeypatch.setattr(egress_guard, "local_only", lambda: False)
    monkeypatch.setattr(egress_guard, "_OPENERS", {})
    for name in PROXY_NAMES:
        monkeypatch.delenv(name, raising=False)


# Returns: What ``send(*args)`` got back: the answer's status and body, or the kind of its error and its words.
def _got(send, *args, **named) -> tuple:
    try:
        with send(*args, **named) as answer:
            return answer.status, answer.read()
    except urllib.error.HTTPError as e:
        with e:
            return e.code, e.read()
    except (OSError, ValueError) as e:
        return type(e).__name__, str(e)


# On random proxy settings, each request is sent as one through an opener made for it alone.
def test_each_request_goes_as_through_an_opener_made_for_it(server, monkeypatch):
    ports = {name: server(name) for name in ("home", "first", "second")}
    made = []
    build = urllib.request.build_opener
    monkeypatch.setattr(urllib.request, "build_opener", lambda *a: made.append(a) or build(*a))
    rng = random.Random(11)
    values = [f"http://127.0.0.1:{ports['first']}", f"http://me:pa%20ss@127.0.0.1:{ports['second']}",
              f"127.0.0.1:{ports['second']}", ""]
    seen = set()
    for _ in range(300):
        if rng.random() < .4:
            name = rng.choice(PROXY_NAMES)
            value = rng.choice(["127.0.0.1", "*", "other", ""] if name.lower().startswith("no") else values)
            if rng.random() < .5:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, value)
        url = f"http://127.0.0.1:{ports['home']}/{rng.choice(['a', 'b?c=1', 'away'])}"
        redirects = rng.random() < .5
        rule = egress_guard._Redirects if redirects else egress_guard._NoRedirects
        ask = {"X-One": str(rng.random())}
        want = _got(build(rule).open, urllib.request.Request(url, headers=ask), timeout=10)
        got = _got(egress_guard.urlopen, urllib.request.Request(url, headers=ask), 10, redirects=redirects)
        assert got == want, {n: os.environ.get(n) for n in PROXY_NAMES}
        seen.add(ast.literal_eval(got[1].decode())[0] if isinstance(got[0], int) else got[0])
    assert {"home", "first", "second"} <= seen
    assert len(made) < 150                          # not one for each


# Requests of many threads through one opener keep apart: each gets its own answer.
def test_many_threads_share_one(server):
    port, wrong = server("home"), []

    def ask(who: int) -> None:
        for n in range(20):
            req = urllib.request.Request(f"http://127.0.0.1:{port}/{who}/{n}", headers={"X-Who": f"{who}-{n}"})
            status, body = _got(egress_guard.urlopen, req, 10)
            _, path, headers = ast.literal_eval(body.decode())
            if (status, path, dict(headers)["X-Who"]) != (200, f"/{who}/{n}", f"{who}-{n}"):
                wrong.append((who, n, body))

    threads = [threading.Thread(target=ask, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not wrong and len(egress_guard._OPENERS) == 1


# Returns: A function that asks the server at ``port`` over HTTPS with ``handlers``.
def _asks(port: int, handlers: tuple):
    def ask():
        req = urllib.request.Request(f"https://localhost:{port}/x")
        state = type("State", (), {"opened": staticmethod(lambda _: None)})
        req._haskap_state, req._haskap_lease = state, None
        return egress_guard.urlopen(req, 10, handlers)
    return ask


# The certificates a request trusts are the ones the environment names when it is sent; without the proxy's
# handlers, whose certificates are kept for a while (proxy.tls_context), also what the file holds then.
@pytest.mark.skipif(not https_stand_in.AVAILABLE, reason="needs the openssl program")
@pytest.mark.parametrize("kept", [False, True])
def test_the_certificates_trusted_are_those_of_now(server, monkeypatch, tmp_path, kept):
    https_stand_in._certificates(tmp_path, ("localhost",))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "cert.pem", tmp_path / "key.pem")
    monkeypatch.setattr(proxy_mod, "_TLS", [])
    ask = _asks(server("home", context),
                (proxy_mod._TrackedHTTP, proxy_mod._TrackedHTTPS) if kept else (egress_guard.EachHTTPS,))
    bundle, none = tmp_path / "bundle.pem", tmp_path / "none.pem"
    none.write_text("")
    monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path / "no"))
    monkeypatch.setenv("SSL_CERT_FILE", str(none))
    assert "CERTIFICATE_VERIFY_FAILED" in _got(ask)[1]
    shutil.copy(tmp_path / "ca.pem", bundle)
    monkeypatch.setenv("SSL_CERT_FILE", str(bundle))
    assert _got(ask)[0] == 200
    if kept:
        monkeypatch.setenv("SSL_CERT_FILE", str(none))
    else:
        bundle.write_text("")
    assert "CERTIFICATE_VERIFY_FAILED" in _got(ask)[1]


# No certificate is read for a request that needs none.
def test_a_plain_request_reads_no_certificates(server, monkeypatch):
    monkeypatch.setattr(ssl.SSLContext, "load_default_certs", lambda *_: pytest.fail("certificates were read"))
    port = server("home")
    assert _got(egress_guard.urlopen, f"http://127.0.0.1:{port}/x", 10)[0] == 200


# A local-only process sends nothing through a proxy the environment names, nor anything elsewhere.
def test_a_local_only_process_uses_no_proxy(server, monkeypatch):
    port, other = server("home"), server("other")
    monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{other}")
    assert b"'other'" in _got(egress_guard.urlopen, f"http://127.0.0.1:{port}/x", 10)[1]
    monkeypatch.setattr(egress_guard, "local_only", lambda: True)
    assert b"'home'" in _got(egress_guard.urlopen, f"http://127.0.0.1:{port}/x", 10)[1]
    with pytest.raises(egress_guard.LocalOnlyRefused):
        egress_guard.urlopen("http://example.com/", 10)
