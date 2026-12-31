# tests/support/claude_standin.py
# Purpose: A stand-in for Anthropic for the real, pinned Claude Code: its sign-in, account and model requests, all recorded.
# Used by: tests/support/claude_fixture.py,
#   tests/support/journey_world.py, tests/support/zai_coding_world.py and 72 other test modules.
# For tests and the demo; none of it reaches Anthropic. Claude Code calls fixed Anthropic hosts
# (claude.com, platform.claude.com, api.anthropic.com). It honours the proxy and certificate
# variables it documents for corporate networks (HTTPS_PROXY, NODE_EXTRA_CA_CERTS), so this is such
# a proxy: a certificate authority of its own, made at start, and a proxy on a Unix socket that
# answers CONNECT itself with a certificate for the host asked for, then answers the requests
# inside as those hosts would. Haskap binds the socket into Claude Code's sandbox, whose network
# namespace has no other way out (harness.subscription.claude_code).
# What it answers is shaped after what the pinned version asks for and reads, observed by recording
# it; the endpoints other than the Messages API are Anthropic's own, undocumented, and Haskap never
# calls them. Haskap reads only what Claude Code prints. The anthropic-ratelimit-unified-* headers
# are answered only so Claude Code reports its documented rate_limit_event.
# * Sign-in. The page server is Anthropic's sign-in page for a browser: /oauth/authorize with
#   Claude Code's own query (its code_challenge and state) shows an Authorize link, and approving
#   shows the code to paste, `<code>#<state>`, as Anthropic's callback page does. The token endpoint
#   gives tokens for that code only to the holder of the PKCE verifier whose challenge was approved,
#   so a test can tell that Claude Code, not Haskap, made the exchange. Refresh and revocation are
#   served; `refresh_refused` ends a sign-in as an expiry would.
# * Messages. Each `POST /v1/messages` must carry a live access token (else 401) and is answered by
#   a step queued with `queue`, else by `answer(body, n)` (`reply`), else with a short text. A step
#   is {"text"} (streamed in one text delta, or one per piece of its "pieces"), {"tool", "input"} (a tool_use block), {"structured"} (the StructuredOutput call
#   `--json-schema` asks for), {"blocks"} (content blocks as given), or {"status", "body",
#   "headers"}; `sleep` delays it and `hang` holds it until the world closes. `fault` (_faulty)
#   sends the answer broken: cut off, garbled, without usage, as bad JSON, or stalled.
# * Plan usage. `GET /api/oauth/usage` (Claude Code's own /usage read) needs a live access token
#   (else 401) and answers usage_body(), or an error with `usage_status` (429, 500, ...).
# It can also run standalone: `python tests/support/claude_standin.py DIR` serves until killed and
# writes DIR/standin.json with the variables to set (no script in the repository starts it so).

from __future__ import annotations

import base64
import contextlib
import datetime
import hashlib
import html
import json
import os
import secrets
import shutil
import socket
import ssl
import sys
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from harness.runtime import winsock_unix

CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
TOOL_PREFIX = "mcp__haskap__"
ALLOWED = {"anthropic-ratelimit-unified-status": "allowed",
           "anthropic-ratelimit-unified-5h-utilization": "0.12",
           "anthropic-ratelimit-unified-7d-utilization": "0.05",
           "anthropic-ratelimit-unified-overage-status": "rejected",
           "anthropic-ratelimit-unified-overage-disabled-reason": "overage_not_provisioned"}


# The cryptography names the certificate code uses, imported on first use.
def _cert_tools():
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    return x509, hashes, serialization, ec, NameOID, ExtendedKeyUsageOID


# A certificate authority made for this stand-in, and a TLS server context per host it is asked
# for (cached; guarded by a lock).
class _Authority:
    # Makes the authority's key and self-signed certificate and writes it to <root>/ca.pem.
    def __init__(self, root: Path):
        x509, hashes, serialization, ec, NameOID, _ = _cert_tools()
        self.root = root
        self.key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Haskap Claude stand-in CA")])
        now = datetime.datetime.now(datetime.UTC)
        self.cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                     .public_key(self.key.public_key()).serial_number(x509.random_serial_number())
                     .not_valid_before(now - datetime.timedelta(days=1))
                     .not_valid_after(now + datetime.timedelta(days=30))
                     .add_extension(x509.SubjectKeyIdentifier.from_public_key(self.key.public_key()),
                                    critical=False)
                     .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                     .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True,
                                                  crl_sign=True, content_commitment=False,
                                                  key_encipherment=False, data_encipherment=False,
                                                  key_agreement=False, encipher_only=False,
                                                  decipher_only=False), critical=True)
                     .sign(self.key, hashes.SHA256()))
        self.pem = root / "ca.pem"
        self.pem.write_bytes(self.cert.public_bytes(serialization.Encoding.PEM))
        self._ctx: dict[str, ssl.SSLContext] = {}
        self._lock = threading.Lock()

    # The server context for `host`, with a leaf certificate signed by the authority (written under
    # root) and ALPN http/1.1.
    def context(self, host: str) -> ssl.SSLContext:
        with self._lock:
            if host in self._ctx:
                return self._ctx[host]
            x509, hashes, serialization, ec, NameOID, EKU = _cert_tools()
            key = ec.generate_private_key(ec.SECP256R1())
            now = datetime.datetime.now(datetime.UTC)
            cert = (x509.CertificateBuilder()
                    .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)]))
                    .issuer_name(self.cert.subject).public_key(key.public_key())
                    .serial_number(x509.random_serial_number())
                    .not_valid_before(now - datetime.timedelta(days=1))
                    .not_valid_after(now + datetime.timedelta(days=7))
                    .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(
                        self.key.public_key()), critical=False)
                    .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
                    .add_extension(x509.ExtendedKeyUsage([EKU.SERVER_AUTH]), critical=False)
                    .sign(self.key, hashes.SHA256()))
            leaf = self.root / f"leaf-{host}.pem"
            leaf.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption()))
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(leaf)
            ctx.set_alpn_protocols(["http/1.1"])
            self._ctx[host] = ctx
            return ctx


# Reads one HTTP/1.1 request from file `f` (Content-Length or chunked body).
# Returns: (method, target, lower-cased headers, body), or None at end of stream.
def _read_request(f):
    line = f.readline()
    if not line:
        return None
    method, target, _ = line.decode("latin-1").split(" ", 2)
    headers: dict[str, str] = {}
    while True:
        h = f.readline().decode("latin-1")
        if h in ("\r\n", "\n", ""):
            break
        k, v = h.split(":", 1)
        headers[k.strip().lower()] = v.strip()
    body = b""
    if "content-length" in headers:
        body = f.read(int(headers["content-length"]))
    elif headers.get("transfer-encoding", "").lower() == "chunked":
        while True:
            n = int(f.readline().strip() or b"0", 16)
            if n == 0:
                f.readline()
                break
            body += f.read(n)
            f.readline()
    return method, target, headers, body


# Encodes Messages stream events as server-sent events.
def _sse(events: list[dict]) -> bytes:
    return b"".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in events)


# The Messages stream events for one answer of `blocks` (text with citations, server tool use,
# web search results or tool use) with `stop` and usage.
def _message(model: str, blocks: list[dict], stop: str, usage: dict | None = None) -> list[dict]:
    u = {"input_tokens": 900, "output_tokens": 1, "cache_read_input_tokens": 0,
         "cache_creation_input_tokens": 0, **(usage or {})}
    out = [{"type": "message_start", "message": {
        "id": "msg_" + uuid.uuid4().hex[:24], "type": "message", "role": "assistant",
        "model": model, "content": [], "stop_reason": None, "stop_sequence": None, "usage": u}}]
    for i, b in enumerate(blocks):
        if b["type"] == "text":
            # A text block that cites web search results (the Messages API's
            # web search tool): each citation arrives as a `citations_delta`.
            out += [{"type": "content_block_start", "index": i,
                     "content_block": {"type": "text", "text": "",
                                       **({"citations": []} if b.get("citations") else {})}}]
            out += [{"type": "content_block_delta", "index": i,
                     "delta": {"type": "citations_delta", "citation": c}}
                    for c in b.get("citations") or []]
            # Its text in one delta, or in the step's `pieces`, one delta each.
            out += [{"type": "content_block_delta", "index": i,
                     "delta": {"type": "text_delta", "text": t}}
                    for t in b.get("pieces") or [b["text"]]]
        elif b["type"] == "server_tool_use":
            out += [{"type": "content_block_start", "index": i, "content_block": {
                        "type": "server_tool_use", "id": b["id"], "name": b.get("name", "web_search"),
                        "input": {}}},
                    {"type": "content_block_delta", "index": i, "delta": {
                        "type": "input_json_delta", "partial_json": json.dumps(b["input"])}}]
        elif b["type"] == "web_search_tool_result":
            out += [{"type": "content_block_start", "index": i, "content_block": dict(b)}]
        else:
            out += [{"type": "content_block_start", "index": i, "content_block": {
                        "type": "tool_use", "id": "toolu_" + uuid.uuid4().hex[:20],
                        "name": b["name"], "input": {}}},
                    {"type": "content_block_delta", "index": i, "delta": {
                        "type": "input_json_delta", "partial_json": json.dumps(b["input"])}}]
        out.append({"type": "content_block_stop", "index": i})
    final = {"output_tokens": int(u.get("final_output_tokens") or 40)}
    if u.get("server_tool_use"):
        final["server_tool_use"] = u["server_tool_use"]
    out += [{"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
             "usage": final},
            {"type": "message_stop"}]
    return out


_CUT = "x-standin-cut-at"       # internal: how many bytes of the body are sent
_STALL = "x-standin-stall-at"   # internal: bytes sent before the stream goes silent


# Applies a step's `fault` to a streamed answer: `cut` drops the connection half way through the
# answer's events; `cut_last` drops it after the answer's content, before message_delta; `garbage`
# puts a data line that is not JSON in place of an event half way; `no_usage` sends the whole
# answer without usage in message_start or message_delta; `bad_json` sends a JSON body cut off in
# the middle, in place of the stream (or of the whole answer, when the request did not ask for a
# stream); `stall` sends half the answer's events, then nothing more, the connection held open until
# the client drops it (a provider gone silent mid-stream; ClaudeWorld.stalls); `stall_last` does
# the same after the answer's content, before message_delta.
# Returns: (status, headers, body); cut and stall points travel in internal headers.
# Errors: ValueError for an unknown fault.
def _faulty(events: list[dict], fault: str, headers: dict) -> tuple[int, dict, bytes]:
    if fault == "bad_json":
        whole = json.dumps({"id": events[0]["message"]["id"], "type": "message",
                            "role": "assistant", "content": [{"type": "text", "text": "x"}]})
        return 200, {**{k: v for k, v in headers.items() if k != "content-type"},
                     "content-type": "application/json"}, whole[:len(whole) // 2].encode()
    if fault == "no_usage":
        events = [dict(e) for e in events]
        events[0] = {**events[0], "message": {k: v for k, v in events[0]["message"].items()
                                              if k != "usage"}}
        events = [{k: v for k, v in e.items() if k != "usage"} for e in events]
        return 200, headers, _sse(events)
    data = _sse(events)
    if fault == "garbage":
        mid = len(events) // 2
        return 200, headers, (_sse(events[:mid]) + b"data: {\"type\": \"content_block_delta\",,}\n\n"
                              + _sse(events[mid + 1:]))
    if fault == "cut":
        return 200, {**headers, _CUT: str(len(_sse(events[:len(events) // 2])))}, data
    if fault == "stall":
        return 200, {**headers, _STALL: str(len(_sse(events[:len(events) // 2])))}, data
    if fault == "stall_last":
        end = next(i for i, e in enumerate(events) if e["type"] == "message_delta")
        return 200, {**headers, _STALL: str(len(_sse(events[:end])))}, data
    if fault == "cut_last":
        end = next(i for i, e in enumerate(events) if e["type"] == "message_delta")
        return 200, {**headers, _CUT: str(len(_sse(events[:end])))}, data
    raise ValueError(f"unknown fault {fault!r}")


# The stand-in Anthropic of one test (or demo), with what it saw: every request, every Messages
# request, the token exchanges and the stalls. Holds the proxy socket, the page server and the
# account's tokens; serves from construction until close().
class ClaudeWorld:
    # Makes the authority, binds the proxy socket (in a short private directory when the path would be
    # too long for a Unix socket) and starts the proxy and the sign-in page server.
    # Inputs: email and subscription ("max" or "pro"; "team", "enterprise" or any other word as
    #   the organization's type, claude_<word>) shape the account; rate_limit_tier is the
    #   organization's rate-limit tier (default_claude_<subscription>_5x when not given:
    #   "default_claude_max_20x" is Max 20x, now Ultra); answer is the reply function.
    def __init__(self, root: Path, *, email: str = "owner@example.org",
                 subscription: str = "max", answer=None, rate_limit_tier: str | None = None):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.authority = _Authority(self.root)
        self.email, self.subscription = email, subscription
        self.rate_limit_tier = rate_limit_tier or f"default_claude_{subscription}_5x"
        self.reply = answer
        self.requests: list[dict] = []
        self.messages: list[dict] = []
        self.hanging = 0                         # requests answered with a hang so far
        # Each stalled stream (fault `stall`): how long it was held before
        # the client dropped it, in seconds.
        self.stalls: list[float] = []
        self.steps: list[dict] = []
        self.unscripted: list = []
        self.approved: dict[str, dict] = {}      # code -> {challenge, state}
        self.challenges: dict[str, str] = {}     # state -> code_challenge
        self.access: dict[str, dict] = {}        # token -> account
        self.refresh: dict[str, dict] = {}
        self.revoked: set[str] = set()
        self.exchanges: list[dict] = []
        self.refresh_refused = False
        # The lifetimes (seconds) the next tokens issued are given, one each, else 28800.
        self.lifetimes: list[int] = []
        # How long (seconds) the answer to each renewal is held back, the old sign-in spent already.
        self.renewal_held = 0.0
        self.expired: set[str] = set()
        self.usage_status = 200                  # what GET /api/oauth/usage answers (usage_body)
        self.account = {"uuid": str(uuid.uuid4()), "org": str(uuid.uuid4())}
        self._lock = threading.Lock()
        self._stop = False
        self._socket_dir: Path | None = None     # a private one, when the root is too deep
        self.socket_path = self.root / "proxy.sock"
        if len(str(self.socket_path)) > 100:
            # A Unix socket's path has a length limit; a deep directory
            # (a demo session's) gets a short private one instead.
            import tempfile

            # Under $TMPDIR (the test root's, removed with it) when the
            # socket's path fits there, else /tmp.
            base = tempfile.gettempdir()
            self._socket_dir = Path(tempfile.mkdtemp(
                prefix="haskap-claude-", dir=base if len(base) <= 70 else "/tmp"))
            self.socket_path = self._socket_dir / "proxy.sock"
        self.socket_path.unlink(missing_ok=True)
        self._srv = winsock_unix.unix_listen(str(self.socket_path), 64)
        threading.Thread(target=self._accept, daemon=True).start()
        world = self

        # The sign-in page server's handler.
        class Page(BaseHTTPRequestHandler):
            # Silences the default request log.
            def log_message(self, *a):
                return

            # Serves the page through ClaudeWorld._page.
            def do_GET(self):
                world._page(self)

        self._page_srv = ThreadingHTTPServer(("127.0.0.1", 0), Page)
        self._page_srv.daemon_threads = True
        threading.Thread(target=self._page_srv.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()
        self.page = f"http://127.0.0.1:{self._page_srv.server_address[1]}"

    # What a process needs to use it

    # The variables that point Haskap's Claude Code at this stand-in (socket, CA and page).
    def env(self) -> dict[str, str]:
        return {"HASKAP_CLAUDE_STANDIN": str(self.socket_path),
                "HASKAP_CLAUDE_STANDIN_CA": str(self.authority.pem),
                "HASKAP_CLAUDE_STANDIN_PAGE": self.page}

    # Queues steps answered before the reply function, one per Messages request.
    def queue(self, *steps: dict) -> None:
        with self._lock:
            self.steps.extend(steps)

    # Stops the proxy and the page server and removes the socket (and its private directory).
    def close(self) -> None:
        self._stop = True
        with contextlib.suppress(OSError):
            self._srv.close()
        self.socket_path.unlink(missing_ok=True)
        if self._socket_dir is not None:
            shutil.rmtree(self._socket_dir, ignore_errors=True)
        self._page_srv.shutdown()
        self._page_srv.server_close()

    # The sign-in page, for a browser (or a test)

    # Does what a person does on the sign-in page for `authorize_url`: approves its challenge.
    # Returns: the code to paste, `<code>#<state>`.
    def approve(self, authorize_url: str) -> str:
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(authorize_url).query)
        state, challenge = q["state"][0], q["code_challenge"][0]
        code = "standin-" + secrets.token_urlsafe(18)
        with self._lock:
            self.approved[code] = {"challenge": challenge, "state": state,
                                   "redirect": q.get("redirect_uri", [""])[0]}
        return f"{code}#{state}"

    # Serves the sign-in page, the approval page with the code, and the declined page; 404 otherwise.
    def _page(self, h: BaseHTTPRequestHandler) -> None:
        u = urllib.parse.urlsplit(h.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path.endswith("/oauth/authorize"):
            approve = "/approve?" + u.query
            body = ("<!doctype html><title>Stand-in Claude sign-in</title><main>"
                    "<h1>Stand-in Claude sign-in</h1><p>This page stands in for Anthropic's. "
                    f"No real account is used. Signing in as {html.escape(self.email)}.</p>"
                    f"<p><a id='approve' href='{html.escape(approve)}'>Authorize</a> "
                    "<a id='deny' href='/denied'>Decline</a></p></main>")
        elif u.path == "/approve":
            full = "https://claude.com/cai/oauth/authorize?" + u.query
            code = self.approve(full)
            body = ("<!doctype html><title>Authentication code</title><main><h1>Paste this "
                    f"code into Claude Code</h1><pre id='claude-code'>{html.escape(code)}</pre>"
                    "</main>")
        elif u.path == "/denied":
            body = "<!doctype html><main><h1 id='denied'>Sign-in declined</h1></main>"
        else:
            h.send_response(404)
            h.end_headers()
            return
        data = body.encode()
        h.send_response(200)
        h.send_header("Content-Type", "text/html; charset=utf-8")
        h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        h.wfile.write(data)
        del q

    # The proxy

    # Accepts proxy connections until closed.
    def _accept(self) -> None:
        while not self._stop:
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._client, args=(conn,), daemon=True).start()

    # Serves one proxy connection: a plain request is answered directly; CONNECT is accepted, the
    # connection wrapped in TLS for the host, and each request inside answered as that host.
    def _client(self, conn: socket.socket) -> None:
        try:
            f = conn.makefile("rwb")
            first = _read_request(f)
            if first is None:
                return
            method, target, headers, body = first
            if method != "CONNECT":
                u = urllib.parse.urlsplit(target)
                self._respond(f, *self._answer(u.hostname or "", method,
                                               u.path + ("?" + u.query if u.query else ""),
                                               headers, body))
                return
            host = target.split(":")[0]
            f.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            f.flush()
            tls = self.authority.context(host).wrap_socket(winsock_unix.tls_ready(conn),
                                                           server_side=True)
            tf = tls.makefile("rwb")
            while True:
                req = _read_request(tf)
                if req is None:
                    break
                try:
                    status, out_headers, data = self._answer(host, *req)
                    if _STALL in out_headers:
                        self._stall(tf, status, out_headers, data)
                    self._respond(tf, status, out_headers, data)
                except ConnectionAbortedError:
                    # A step that cuts its answer off: the connection ends here.
                    with contextlib.suppress(OSError, ValueError):
                        tls.shutdown(socket.SHUT_RDWR)
                    raise
        except (OSError, ssl.SSLError, ValueError):
            pass
        finally:
            with contextlib.suppress(OSError):
                conn.close()

    # Sends part of the stream, then nothing until the client closes the connection.
    # Errors: ConnectionAbortedError once the client has gone (the time held is added to `stalls`).
    def _stall(self, f, status: int, headers: dict, data: bytes) -> None:
        headers = dict(headers)
        stall = int(headers.pop(_STALL))
        f.write(f"HTTP/1.1 {status} OK\r\n".encode())
        for k, v in headers.items():
            f.write(f"{k}: {v}\r\n".encode())
        f.write(f"content-length: {len(data)}\r\nconnection: keep-alive\r\n\r\n".encode())
        f.write(data[:stall])
        f.flush()
        start = time.monotonic()
        with contextlib.suppress(OSError, ValueError, ssl.SSLError):
            while f.read(1):
                pass
        self.stalls.append(round(time.monotonic() - start, 1))
        raise ConnectionAbortedError("stand-in: the client dropped a silent stream")

    # Writes one HTTP response; status 0 sends nothing (a held request), and a cut point sends only
    # part of the body.
    # Errors: ConnectionAbortedError after a cut answer, so the connection ends.
    @staticmethod
    def _respond(f, status: int, headers: dict, data: bytes) -> None:
        if status == 0:
            return              # held: the connection is dropped
        headers = dict(headers)
        cut = headers.pop(_CUT, None)
        f.write(f"HTTP/1.1 {status} {'OK' if status < 400 else 'Error'}\r\n".encode())
        for k, v in headers.items():
            f.write(f"{k}: {v}\r\n".encode())
        f.write(f"content-length: {len(data)}\r\nconnection: keep-alive\r\n\r\n".encode())
        f.write(data if cut is None else data[:int(cut)])
        f.flush()
        if cut is not None:
            # The connection drops before the body announced is all sent.
            raise ConnectionAbortedError("stand-in: the answer was cut off")

    # Anthropic, as the pinned version uses it

    # A JSON response tuple.
    @staticmethod
    def _json(status: int, obj, headers: dict | None = None) -> tuple[int, dict, bytes]:
        return status, {"content-type": "application/json", **(headers or {})}, json.dumps(obj).encode()

    # The bearer token of a request, or "".
    def _token(self, headers: dict) -> str:
        a = headers.get("authorization", "")
        return a[7:] if a.lower().startswith("bearer ") else ""

    # The account of a live access token (issued, not revoked, not expired), or None.
    def _live(self, token: str) -> dict | None:
        acc = self.access.get(token)
        if acc is None or token in self.revoked or token in self.expired:
            return None
        return acc

    # Makes every access token issued so far stop working, as at its expiry; with `refusable`,
    # renewing is refused too (the sign-in ended).
    def expire(self, *, refusable: bool = False) -> None:
        with self._lock:
            self.expired.update(self.access)
            self.refresh_refused = refusable

    # Records the request and answers it as Anthropic's hosts: the token and revocation endpoints,
    # the profile, roles, plan usage and Messages on api.anthropic.com; 404 for anything else.
    def _answer(self, host: str, method: str, path: str, headers: dict, body: bytes):
        try:
            j = json.loads(body) if body else None
        except ValueError:
            j = None
        bare = path.split("?", 1)[0]
        rec = {"at": time.time(), "mono": time.monotonic(), "host": host, "method": method, "path": path,
               "auth": ("bearer" if headers.get("authorization") else
                        "x-api-key" if headers.get("x-api-key") else ""),
               "user_agent": headers.get("user-agent", ""),
               "beta": headers.get("anthropic-beta", "")}
        with self._lock:
            self.requests.append(rec)
        if bare == "/v1/oauth/token" and method == "POST":
            return self._oauth(j or {})
        if bare == "/v1/oauth/token/revoke":
            with self._lock:
                tok = str((j or {}).get("token") or "")
                self.revoked.add(tok)
                acc = self.refresh.get(tok)
                if acc is not None:
                    self.revoked.update(t for t, a in self.access.items() if a is acc)
            return self._json(200, {})
        if host == "api.anthropic.com" and bare.startswith("/api/oauth/profile"):
            acc = self._live(self._token(headers))
            if acc is None:
                return self._json(401, {"type": "error", "error": {
                    "type": "authentication_error", "message": "stand-in: invalid token"}})
            return self._json(200, self.profile())
        if host == "api.anthropic.com" and bare == "/api/oauth/claude_cli/roles":
            return self._json(200, {"organization_role": "admin", "workspace_role": None,
                                    "organization_name": "Stand-in"})
        if host == "api.anthropic.com" and bare == "/api/oauth/usage" and method == "GET":
            # Claude Code 2.1.285's /usage read (fetchUtilization: GET /api/oauth/usage
            # with `anthropic-beta: oauth-2025-04-20`, binary @202206418, @202207331),
            # made only with its own sign-in: a live bearer, else 401.
            if self._live(self._token(headers)) is None:
                return self._json(401, {"type": "error", "error": {
                    "type": "authentication_error", "message": "stand-in: invalid token"}})
            if self.usage_status != 200:
                return self._json(self.usage_status, {"type": "error", "error": {
                    "type": "rate_limit_error" if self.usage_status == 429 else "api_error",
                    "message": "stand-in"}})
            return self._json(200, self.usage_body())
        if host == "api.anthropic.com" and bare == "/v1/messages" and method == "POST":
            return self._messages(headers, j or {})
        return self._json(404, {"type": "error", "error": {"type": "not_found_error",
                                                           "message": "stand-in: not served"}})

    # The account's plan usage, as GET /api/oauth/usage answers it for Claude Code 2.1.285 (override,
    # or replace on an instance, to answer otherwise). Keys as its reader lists them (binary near
    # @202204xxx): five_hour, seven_day, seven_day_oauth_apps, seven_day_opus, seven_day_sonnet,
    # cinder_cove, extra_usage, limits. Each window {utilization, resets_at}, utilization a percent
    # ("Percentage of the window used, 0-100", its get_usage schema @197736419; the Agent SDK's
    # SDKUsageReport: "Share of the window used, 0-100", code.claude.com/docs/en/agent-sdk/typescript),
    # either may be null. extra_usage {is_enabled, monthly_limit|null, used_credits|null,
    # utilization|null, currency?, disabled_reason?}, "Amounts are in minor units of currency, cents
    # for USD" (same SDK page). limits[] {kind, group, percent, resets_at, severity, is_active, scope}.
    def usage_body(self) -> dict:
        now = datetime.datetime.now(datetime.UTC)

        # The ISO time `hours` from now, to the second.
        def at(hours: float) -> str:
            return (now + datetime.timedelta(hours=hours)).replace(microsecond=0).isoformat()

        return {
            "five_hour": {"utilization": 37.0, "resets_at": at(3)},
            "seven_day": {"utilization": 12.5, "resets_at": at(100)},
            "seven_day_oauth_apps": None,
            "seven_day_opus": {"utilization": 4.0, "resets_at": at(100)},
            "seven_day_sonnet": {"utilization": 8.0, "resets_at": at(100)},
            "cinder_cove": None,
            "extra_usage": {"is_enabled": True, "monthly_limit": 5000, "used_credits": 1234,
                            "utilization": 24.68, "currency": "USD"},
            "limits": [
                {"kind": "session", "group": "session", "percent": 37.0, "resets_at": at(3),
                 "scope": None, "severity": "normal", "is_active": True},
                {"kind": "weekly_all", "group": "weekly", "percent": 12.5, "resets_at": at(100),
                 "scope": None, "severity": "normal", "is_active": False},
                {"kind": "weekly_scoped", "group": "weekly", "percent": 8.0, "resets_at": at(100),
                 "scope": {"model": {"display_name": "Sonnet"}}, "severity": "normal",
                 "is_active": False},
            ],
        }

    # The account's profile as the OAuth profile endpoint answers it.
    def profile(self) -> dict:
        return {"account": {"uuid": self.account["uuid"], "email": self.email,
                            "email_address": self.email, "display_name": "Stand-in owner",
                            "has_claude_max": self.subscription == "max",
                            "has_claude_pro": self.subscription == "pro"},
                "organization": {"uuid": self.account["org"], "name": "Stand-in",
                                 "organization_type": f"claude_{self.subscription}",
                                 "rate_limit_tier": self.rate_limit_tier,
                                 "has_extra_usage_enabled": False}}

    # Issues and remembers a new access and refresh token for the account.
    # Returns: the token response body.
    def _issue(self) -> dict:
        acc = {"account": self.account["uuid"]}
        access, refresh = "sk-ant-oat01-standin-" + secrets.token_urlsafe(24), \
            "sk-ant-ort01-standin-" + secrets.token_urlsafe(24)
        self.access[access] = acc
        self.refresh[refresh] = acc
        life = self.lifetimes.pop(0) if self.lifetimes else 28800
        return {"access_token": access, "refresh_token": refresh, "expires_in": life,
                "token_type": "Bearer",
                "scope": "user:inference user:profile user:sessions:claude_code user:mcp_servers",
                "account": {"uuid": self.account["uuid"], "email_address": self.email},
                "organization": {"uuid": self.account["org"], "name": "Stand-in"}}

    # The token endpoint: an authorization code exchange (the code approved, the PKCE verifier matching
    # its challenge, the state and Claude Code's client id; recorded in `exchanges`) or a refresh (the
    # old refresh token is revoked).
    # Returns: the JSON response tuple; 400 invalid_grant or unsupported_grant_type otherwise.
    def _oauth(self, j: dict):
        grant = j.get("grant_type")
        with self._lock:
            if grant == "authorization_code":
                a = self.approved.pop(str(j.get("code") or ""), None)
                verifier = str(j.get("code_verifier") or "")
                made = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()
                                                ).decode().rstrip("=")
                ok = (a is not None and made == a["challenge"] and j.get("state") in (None, a["state"])
                      and j.get("client_id") == CLIENT_ID)
                self.exchanges.append({"ok": ok, "pkce": a is not None and made == a["challenge"],
                                       "client_id": j.get("client_id"),
                                       "redirect_uri": j.get("redirect_uri")})
                if not ok:
                    return self._json(400, {"error": "invalid_grant",
                                            "error_description": "stand-in: code not approved"})
                return self._json(200, self._issue())
            if grant == "refresh_token":
                tok = str(j.get("refresh_token") or "")
                if self.refresh_refused or tok in self.revoked or tok not in self.refresh:
                    return self._json(400, {"error": "invalid_grant",
                                            "error_description": "stand-in: refresh refused"})
                self.revoked.add(tok)
                renewed = self._json(200, self._issue())
        if grant == "refresh_token":
            time.sleep(self.renewal_held)
            return renewed
        return self._json(400, {"error": "unsupported_grant_type"})

    # Answers one Messages request (see the module comment): 401 without a live token, then the step,
    # streamed or whole, possibly faulty, held or delayed.
    # Side effects: records the request in `messages` (its token is a stand-in's own).
    def _messages(self, headers: dict, body: dict):
        token = self._token(headers)
        with self._lock:
            n = len(self.messages)
            self.messages.append({"auth": "bearer" if token else (
                                      "x-api-key" if headers.get("x-api-key") else ""),
                                  "key": headers.get("x-api-key", "")[:12], "body": body,
                                  # Which access token it carried (a stand-in's own, never real).
                                  "token": token,
                                  "beta": headers.get("anthropic-beta", "")})
        if not token or self._live(token) is None:
            return self._json(401, {"type": "error", "error": {
                "type": "authentication_error", "message": "stand-in: invalid or expired token"}})
        with self._lock:
            step = self.steps.pop(0) if self.steps else None
        if step is None and self.reply is not None:
            step = self.reply(body, n)
        if step is None:
            step = {"text": "Hello from the stand-in."}
        if step.get("sleep"):
            time.sleep(float(step["sleep"]))
        if step.get("hang"):
            with self._lock:
                self.hanging += 1
            deadline = time.monotonic() + 3600
            while not self._stop and time.monotonic() < deadline:
                time.sleep(0.05)
            return 0, {}, b""
        if step.get("status"):
            return self._json(int(step["status"]), step.get("body") or {
                "type": "error", "error": {"type": "api_error", "message": "stand-in"}},
                step.get("headers"))
        model = str(body.get("model") or "claude")
        if "blocks" in step:
            # Content blocks as given (a web search's `server_tool_use`,
            # `web_search_tool_result` and cited text: `web_search_answer`).
            blocks, stop = list(step["blocks"]), step.get("stop", "end_turn")
        elif "structured" in step:
            blocks, stop = [{"type": "tool_use", "name": "StructuredOutput",
                             "input": step["structured"]}], "tool_use"
        elif "tool" in step:
            blocks, stop = [{"type": "tool_use", "name": step["tool"],
                             "input": step.get("input") or {}}], "tool_use"
        else:
            blocks, stop = [{"type": "text", "text": str(step.get("text") or ""),
                             **({"pieces": list(step["pieces"])} if step.get("pieces") else {})}], \
                step.get("stop", "end_turn")
        headers_out = {"content-type": "text/event-stream", **ALLOWED, **(step.get("headers") or {})}
        events = _message(model, blocks, stop, step.get("usage"))
        fault = step.get("fault")
        if fault is not None and (body.get("stream") or fault == "bad_json"):
            return _faulty(events, fault, headers_out)
        if not body.get("stream"):
            return self._json(200, {"id": events[0]["message"]["id"], "type": "message",
                                    "role": "assistant", "model": model, "content": blocks,
                                    "stop_reason": stop, "usage": {"input_tokens": 900,
                                                                   "output_tokens": 40}},
                              {k: v for k, v in headers_out.items() if k != "content-type"})
        return 200, headers_out, _sse(events)


# ------------------------------------------------------------------ helpers for tests

# A skip mark for tests that need the pinned Claude Code (found by toolchains.claude_code()).
# Errors: RuntimeError instead of a skip when HASKAP_CLAUDE_TESTS=required (make test-browser).
def needs_claude_code():
    import pytest

    from harness.runtime import toolchains

    missing = toolchains.claude_code() is None
    if missing and os.environ.get("HASKAP_CLAUDE_TESTS") == "required":
        raise RuntimeError("HASKAP_CLAUDE_TESTS=required, and the pinned Claude Code is not "
                           "installed: run ./setup.sh install claude-code")
    return pytest.mark.skipif(missing, reason="the pinned Claude Code is not installed "
                                              "(./setup.sh install claude-code)")


# A value that satisfies `schema`: `value`'s fields where given, the least of each required one
# otherwise ($ref, anyOf, enum, objects and arrays followed).
def minimal(schema: dict, defs: dict | None = None, value=None):
    defs = defs if defs is not None else (schema.get("$defs") or {})
    while isinstance(schema, dict) and "$ref" in schema:
        schema = defs.get(schema["$ref"].rsplit("/", 1)[-1], {})
    if "anyOf" in schema and not schema.get("type"):
        alts = [a for a in schema["anyOf"] if not (isinstance(a, dict) and a.get("type") == "null")]
        return None if not alts else minimal(alts[0], defs, value)
    if "enum" in schema:
        return value if value in schema["enum"] else schema["enum"][0]
    t = schema.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), "null")
    if t == "object":
        given = value if isinstance(value, dict) else {}
        return {k: minimal(sub, defs, given.get(k)) for k, sub in (schema.get("properties") or {}).items()
                if k in given or k in (schema.get("required") or [])}
    if t == "array":
        items = schema.get("items") or {}
        return [minimal(items, defs, v) for v in value] if isinstance(value, list) else []
    if value is not None:
        return value
    return {"string": "stand-in", "integer": 0, "number": 0, "boolean": False}.get(t)

# The names of the tools a request offers.
def tools_offered(body: dict) -> list[str]:
    return [str(t.get("name")) for t in body.get("tools") or [] if isinstance(t, dict)]


# A request's tools as Haskap sorts them (harness.subscription.claude_placeholder.offered):
# Haskap's, Claude Code's inert placeholder by its exact entry, and anything else foreign.
def sorted_tools(body: dict):
    from harness.subscription.claude_placeholder import offered

    return offered(body.get("tools"))


# Whether a tool result is among the request's messages.
def acted(body: dict) -> bool:
    for m in body.get("messages") or []:
        for c in m.get("content") or [] if isinstance(m.get("content"), list) else []:
            if isinstance(c, dict) and c.get("type") == "tool_result":
                return True
    return False


# The answer schema `--json-schema` gave Claude Code, as it sent it: the StructuredOutput tool's
# input schema ({} when absent).
def answer_schema(body: dict) -> dict:
    for t in body.get("tools") or []:
        if isinstance(t, dict) and t.get("name") == "StructuredOutput":
            return t.get("input_schema") or {}
    return {}


# Everything the request carries as text: system prompt and messages (tool results as JSON).
def text_of(body: dict) -> str:
    parts = []
    sysp = body.get("system")
    if isinstance(sysp, list):
        parts += [str(s.get("text") or "") for s in sysp if isinstance(s, dict)]
    elif sysp:
        parts.append(str(sysp))
    for m in body.get("messages") or []:
        c = m.get("content")
        if isinstance(c, str):
            parts.append(c)
        elif isinstance(c, list):
            for b in c:
                if isinstance(b, dict):
                    parts.append(str(b.get("text") or ""))
                    if b.get("type") == "tool_result":
                        parts.append(json.dumps(b.get("content")))
    return "\n".join(parts)


# Serves a ClaudeWorld under argv[1] until interrupted, after writing its variables to
# standin.json (mode 0600) and stdout.
# Returns: 0.
def main() -> int:
    root = Path(sys.argv[1])
    world = ClaudeWorld(root)
    out = root / "standin.json"
    out.write_text(json.dumps(world.env()), encoding="utf-8")
    os.chmod(out, 0o600)
    print(json.dumps(world.env()), flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        world.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


# The walkthrough task's whole answer (tests/support/standin.py's careful builder): a
# partial last page counts, an empty list has no pages, and per_page below 1
# raises ValueError, each with a test.
_PAGINATE = ('def total_pages(items, per_page):\n'
             '    """How many pages ``items`` fill at ``per_page`` a page; a partial last page '
             'counts."""\n'
             '    if per_page < 1:\n'
             '        raise ValueError(f"per_page must be at least 1, not {per_page}")\n'
             '    return -(-len(items) // per_page)\n')
_TESTS = ('import pytest\n\nfrom src.paginate import total_pages\n\n\n'
          'def test_nothing():\n    pass\n\n\n'
          'def test_a_partial_last_page_counts():\n    assert total_pages([1, 2, 3], 2) == 2\n\n\n'
          'def test_an_empty_list_has_no_pages():\n    assert total_pages([], 2) == 0\n\n\n'
          'def test_per_page_below_one_is_refused():\n    with pytest.raises(ValueError):\n'
          '        total_pages([1], 0)\n')


# A one-line shell command that writes `text` to `path` with printf %b.
def _write(path: str, text: str) -> str:
    import shlex

    return ("printf %b " + shlex.quote(text.replace("\\", "\\\\").replace("\n", "\\n"))
            + " > " + path)


FIX = _write("src/paginate.py", _PAGINATE) + " && " + _write("test_paginate.py", _TESTS)


# What a model on the Claude subscription answers in a whole run, by the answer its role asks for:
# the builder makes the walkthrough task's change with one shell command and reports, a reviewer
# reads the file and passes it, research proposes two approaches, a helper reports. Everything is a
# step a model could take; the content is scripted.
def run_answer(body: dict, n: int) -> dict:
    schema = answer_schema(body)
    props = set(schema.get("properties") or {})
    done = acted(body)
    if "implemented" in props:
        if not done:
            return {"tool": "mcp__haskap__terminal", "input": {"command": FIX}}
        return {"structured": minimal(schema, value={
            "implemented": True, "what_changed": "Integer ceiling division, and a ValueError for "
            "per_page below 1, with tests for a partial page, an empty list and per_page 0.",
            "test_added": "test_a_partial_last_page_counts, test_an_empty_list_has_no_pages, "
                          "test_per_page_below_one_is_refused"})}
    if "verdict" in props:
        if not done:
            return {"tool": "mcp__haskap__terminal", "input": {"command": "cat src/paginate.py"}}
        return {"structured": minimal(schema, value={
            "verdict": "pass", "reasoning": "total_pages in src/paginate.py now rounds up; the "
            "new test covers 3 items at 2 per page.", "checked": ["src/paginate.py",
                                                                  "test_paginate.py"]})}
    if "approaches" in props:
        return {"structured": minimal(schema, value={"approaches": [
            {"id": "A1", "overview": "integer ceiling division", "tradeoffs": "no import"},
            {"id": "A2", "overview": "math.ceil", "tradeoffs": "reads plainly"}]})}
    if "report" in props:
        return {"structured": minimal(schema, value={"report": "Looked at the files asked for.",
                                                     "findings": []})}
    return {"structured": minimal(schema)}


# A stand-in answer to Claude Code's WebSearch side request (the Messages API's
# web_search_20250305 server tool), in the API's own blocks: server_tool_use with the query,
# web_search_tool_result with each result (web_search_result: url, title, encrypted_content,
# page_age) or an error (web_search_tool_result_error), then the model's summary as text whose
# citations (web_search_result_location) name the `cited` URLs. Claude Code 2.1.296 turns these
# into the tool result itself ("Web search results for query: ... Links: [...]").
# Returns: a step with those blocks and one web search request in its usage.
def web_search_answer(query: str, results: list[dict], text: str = "",
                      cited: list[str] = (), *, error: str = "") -> dict:
    sid = "srvtoolu_" + uuid.uuid4().hex[:20]
    content = ({"type": "web_search_tool_result_error", "error_code": error} if error else
               [{"type": "web_search_result", "url": r["url"], "title": r.get("title", ""),
                 "encrypted_content": "EncStandIn" + uuid.uuid4().hex[:8],
                 "page_age": r.get("page_age")} for r in results])
    blocks = [{"type": "server_tool_use", "id": sid, "name": "web_search",
               "input": {"query": query}},
              {"type": "web_search_tool_result", "tool_use_id": sid, "content": content}]
    if text:
        by_url = {r["url"]: r for r in results}
        blocks.append({"type": "text", "text": text, "citations": [
            {"type": "web_search_result_location", "url": u,
             "title": by_url.get(u, {}).get("title", ""), "cited_text": text[:150],
             "encrypted_index": "EncIdx" + uuid.uuid4().hex[:6]} for u in cited]})
    return {"blocks": blocks, "usage": {"server_tool_use": {"web_search_requests": 1}}}
