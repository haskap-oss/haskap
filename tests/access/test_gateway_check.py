# tests/access/test_gateway_check.py
# Purpose: Checks remote_access.check_gateway against a local HTTPS stand-in for the
#   gateway: an answer that is not a JSON object, a certificate the given authority did not
#   sign and an unreadable certificate file are returned as clear results, never raised.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The stand-in listens on 127.0.0.1 with a certificate for gw.example.test; the test makes
# that name resolve to 127.0.0.1 (normalise_origin refuses loopback addresses and localhost).

from __future__ import annotations

import http.server
import socket
import threading

import pytest

from harness.runtime import remote_access
from tests.support.claude_standin import _Authority

HOST = "gw.example.test"


# A gateway stand-in answering GET /healthz with HTTP 200 and the body the test sets.
class _Gateway:
    def __init__(self, ctx):
        self.body = b'{"ok": true}'
        gw = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(gw.body)))
                self.end_headers()
                self.wfile.write(gw.body)

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.socket = ctx.wrap_socket(self.srv.socket, server_side=True)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


# The stand-in, its authority's certificate, and the origin to check; HOST resolves to
# 127.0.0.1 in this process only, and no proxy is used.
@pytest.fixture
def gateway(tmp_path, monkeypatch):
    for name in ("https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    real = socket.getaddrinfo

    def resolve(host, *a, **k):
        return real("127.0.0.1" if host == HOST else host, *a, **k)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    (tmp_path / "ca").mkdir()
    authority = _Authority(tmp_path / "ca")
    gw = _Gateway(authority.context(HOST))
    yield gw, authority.pem, f"https://{HOST}:{gw.port}"
    gw.close()


# Checks that a Haskap answer passes, with the certificate verified against the given
# authority.
def test_a_haskap_answer_behind_a_verified_certificate_passes(gateway):
    _gw, ca, origin = gateway
    got = remote_access.check_gateway(origin, str(ca))
    assert got["ok"] is True and got["verified"] is True
    assert "Haskap is running behind it" in got["detail"]


# Checks that a 200 answer that is not a JSON object (an array, a string, a number, text that
# is not JSON) reads as a gateway that does not answer with Haskap.
@pytest.mark.parametrize("body", [b"[1, 2]", b'"ok"', b"7", b"<html>it works</html>", b"\xff\xfe"])
def test_a_200_answer_that_is_not_a_json_object_is_not_haskap(gateway, body):
    gw, ca, origin = gateway
    gw.body = body
    got = remote_access.check_gateway(origin, str(ca))
    assert got["ok"] is False and got["verified"] is True
    assert got["detail"] == "The gateway answered, but not with Haskap."


# Checks that a certificate the given authority did not sign is reported as a certificate
# failure, not as "Nothing answered".
def test_a_certificate_from_another_authority_is_reported_as_not_accepted(gateway, tmp_path):
    _gw, _ca, origin = gateway
    (tmp_path / "other").mkdir()
    other = _Authority(tmp_path / "other")
    got = remote_access.check_gateway(origin, str(other.pem))
    assert got["ok"] is False
    assert got["detail"].startswith("The gateway's certificate was not accepted ("), got["detail"]
    assert "Nothing answered" not in got["detail"]


# Checks that a missing or unreadable certificate file is a result that names the file.
@pytest.mark.parametrize("content", [None, b"not a certificate\n"])
def test_an_unreadable_certificate_file_is_a_result(gateway, tmp_path, content):
    _gw, _ca, origin = gateway
    ca = tmp_path / "bad.pem"
    if content is not None:
        ca.write_bytes(content)
    got = remote_access.check_gateway(origin, str(ca))
    assert got["ok"] is False and got["verified"] is False
    assert got["detail"].startswith(f"The certificate file {ca} could not be read (")
