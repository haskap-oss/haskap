# tests/support/kimi_world.py
# Purpose: A stand-in Kimi account for the Kimi Code CLI: Kimi's authorization host and the Kimi Code API on 127.0.0.1.
# Used by: tests/support/kimi_fixture.py, tests/support/planner_world.py,
#   tests/subscriptions/test_kimi_signin_run.py, tests/subscriptions/test_kimi_runtime.py and 25 other
#   test modules.
# In the shapes the pinned CLI (2.1.1) sends and reads. The real CLI is pointed here by its own
# documented variables (KIMI_CODE_OAUTH_HOST, KIMI_CODE_BASE_URL; `env()`); so is the stand-in CLI
# (tests/support/kimi_cli_standin.py). Nothing here makes a request.
# Authorization host (device-code flow, RFC 8628, as the CLI uses it):
# * `POST /api/oauth/device_authorization` (form client_id): a device code, a user_code,
#   verification_uri and verification_uri_complete (this server's /device page), expires_in,
#   interval;
# * `POST /api/oauth/token`: grant_type device code (authorization_pending, access_denied,
#   expired_token, or the tokens once approved, once only) or refresh token (new tokens; the old
#   refresh token stops working);
# * `GET /device`: the simulated Kimi page. It shows the code; Continue with Google (simulated)
#   approves the device, Deny refuses it.
# Kimi Code API, under /coding/v1, each request needing an access token this server issued:
# `GET /models` (data, with context_length), `GET /usages` (usages.limit_5h and so on,
# boosterWallet), `GET /me` (user_id, nickname, ...), and `POST /chat/completions` (streamed or
# not), answered by `script(body, n)`; `mode` makes it answer with a documented Kimi Code error
# (CODE_MODES of tests.support.kimi_standin).
# Every request is kept in `seen` (method, path, headers, body) for a test to check what the CLI sent.

from __future__ import annotations

import html
import json
import secrets
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CLIENT_ID = "17e5f671-d194-4dfb-9706-5516cb48c098"
MODELS = (
    {"id": "kimi-for-coding", "context_length": 262144, "display_name": "Kimi for Coding",
     "supports_reasoning": True, "supports_image_in": True, "supports_tool_use": True},
    {"id": "k3", "context_length": 262144, "display_name": "K3", "supports_reasoning": True,
     "supports_image_in": True, "supports_tool_use": True},
)
USAGES = {
    "usages": {
        "limit_5h": {"used_ratio": 0.42, "reset_time": "2030-01-01T05:00:00Z"},
        "limit_7d": {"used_ratio": 0.1, "reset_time": "2030-01-07T00:00:00Z"},
        "limit_month_total": {"used_ratio": 0.25, "reset_time": "2030-02-01T00:00:00+08:00"},
        "limit_month_code": {"used_ratio": 0.3},
    },
    # Amounts in Kimi's fixed point, 1e6 to the cent (FIXED_POINT_CENTS, main.mjs
    # 61471 of the pinned CLI 2.1.1): $25.00 bought, $5.00 left.
    "boosterWallet": {"balance": {"type": "BOOSTER", "amount": 2500 * 1_000_000,
                                  "amountLeft": 500 * 1_000_000},
                      "monthlyChargeLimitEnabled": True,
                      "monthlyChargeLimit": {"priceInCents": 2000, "currency": "USD"},
                      "monthlyUsed": {"priceInCents": 1500, "currency": "USD"}},
}
PAGE = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width">
<title>Kimi (stand-in): authorize a device</title>
<body style="font:16px system-ui;margin:2em;max-width:34em">
<p style="color:#a33">Simulated page for local trials. This is not Kimi.</p>
<h1>Authorize Kimi Code CLI</h1>
{body}
</body>"""


# A scripted chat reply with text only.
def reply_text(text: str) -> dict:
    return {"text": text}


# A scripted chat reply that calls tool `name` with `args`.
def reply_call(name: str, args: dict) -> dict:
    return {"tool": name, "args": args}


# The request handler for both the authorization host and the API (see the module comment).
class _Handler(BaseHTTPRequestHandler):
    server: _Server

    # Silences the default request log.
    def log_message(self, *a):
        return

    # Sends a response with no-store caching and extra headers.
    def _send(self, status: int, body: bytes, ctype: str = "application/json",
              headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    # Sends `obj` as JSON with `status`.
    def _json(self, status: int, obj) -> None:
        self._send(status, json.dumps(obj).encode())

    # The request body bytes.
    def _read(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    # Parses the body (JSON or a form) and records the request in the world's `seen`.
    # Returns: the parsed body ({} when it cannot be parsed).
    def _record(self, method: str, raw: bytes) -> dict:
        try:
            body = json.loads(raw) if raw and raw[:1] in b"{[" else dict(
                urllib.parse.parse_qsl(raw.decode()))
        except ValueError:
            body = {}
        entry = {"method": method, "path": self.path, "headers": dict(self.headers), "body": body,
                 "at": time.time(), "mono": time.monotonic()}
        self.server.world.seen.append(entry)
        return body

    # Routes a GET.
    def do_GET(self):
        self._route("GET", b"")

    # Routes a POST with its body.
    def do_POST(self):
        self._route("POST", self._read())

    # Answers by path: the device authorization, the token endpoint, the device page and its
    # approve/deny forms, and the API (401 for a token it did not issue); 404 otherwise.
    def _route(self, method: str, raw: bytes) -> None:
        w = self.server.world
        body = self._record(method, raw)
        parts = urllib.parse.urlsplit(self.path)
        path, query = parts.path, dict(urllib.parse.parse_qsl(parts.query))
        if path == "/api/oauth/device_authorization" and method == "POST":
            return self._json(*w.authorize(body))
        if path == "/api/oauth/token" and method == "POST":
            return self._json(*w.token(body))
        if path == "/device" and method == "GET":
            return self._send(200, w.page(query.get("user_code", "")).encode(),
                              "text/html; charset=utf-8")
        if path in ("/device/approve", "/device/deny") and method == "POST":
            ok = (w.approve if path.endswith("approve") else w.deny)(body.get("user_code", ""))
            text = ("Device authorized. You can close this tab and return to Haskap."
                    if ok and path.endswith("approve") else
                    "Authorization denied. You can close this tab." if ok else
                    "This code is not waiting for approval.")
            return self._send(200, PAGE.format(body=f"<p id=done>{html.escape(text)}</p>").encode(),
                              "text/html; charset=utf-8")
        if path.startswith("/coding/v1/"):
            tok = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
            if tok not in w.access_tokens:
                return self._json(401, {"error": {"type": "invalid_authentication_error",
                                                  "message": "Invalid Authentication"}})
            sub = path[len("/coding/v1"):]
            if sub == "/models" and method == "GET":
                return self._json(200, {"object": "list", "data": [dict(m) for m in w.models]})
            if sub == "/usages" and method == "GET":
                if w.usages_status != 200:
                    return self._json(w.usages_status, {"error": {"type": "server_error",
                                                                  "message": "internal error"}})
                return self._json(200, w.usages)
            if sub == "/me" and method == "GET":
                # region as Kimi writes it: the pinned CLI maps "REGION_CN" and
                # "REGION_OVERSEA" (mapAccountRegion, main.mjs 469205-469209).
                return self._json(200, {"user_id": w.user_id, "nickname": w.nickname,
                                        "status": "active", "region": w.region, "user_level": 3,
                                        "user_level_name": w.level, "domain": 1,
                                        "domain_name": "Kimi"})
            if sub == "/chat/completions" and method == "POST":
                return self._chat(body)
        return self._json(404, {"error": {"message": "not found"}})

    # Answers a chat completion: the `mode` error, a scripted status, or the scripted reply (text,
    # one or several tool calls), whole or streamed.
    # Inputs: when streaming, the reply's `think` streams reasoning deltas first, `stall` sends one
    #   reasoning delta and holds the stream open without a finish (recorded in `stalls`), `piece`
    #   and `pause` split the text into deltas.
    def _chat(self, body: dict) -> None:
        w = self.server.world
        with w.lock:
            w.calls += 1
            n = w.calls
        if w.mode:
            from tests.support.kimi_standin import CODE_MODES

            status, message = CODE_MODES[w.mode]
            return self._json(status, {"error": {"message": message, "type": "error"}})
        reply = w.script(body, n) if w.script else reply_text("ok")
        if "status" in reply:
            return self._json(reply["status"], reply.get("error") or {})
        model = body.get("model") or "kimi-for-coding"
        if reply.get("tool") or reply.get("tools"):
            # Text before the call (`text` beside `tool`), as a model may
            # write; `tools`: several calls at once (`reply_call` each).
            message = {"role": "assistant", "content": reply.get("text", ""), "tool_calls": [{
                "id": "call_" + secrets.token_hex(4), "type": "function",
                "function": {"name": r["tool"], "arguments": json.dumps(r["args"])}}
                for r in (reply.get("tools") or [reply])]}
            finish = "tool_calls"
        else:
            message = {"role": "assistant", "content": reply.get("text", "")}
            finish = "stop"
        usage = reply.get("usage") or {"prompt_tokens": 120, "completion_tokens": 30,
                                        "total_tokens": 150}
        if not body.get("stream"):
            return self._json(200, {"id": f"chatcmpl-{n}", "object": "chat.completion",
                                    "created": int(time.time()), "model": model,
                                    "choices": [{"index": 0, "message": message,
                                                 "finish_reason": finish}],
                                    "usage": usage})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()

        # Writes one server-sent chunk with `delta`, an optional finish reason and usage.
        def chunk(delta: dict, fin=None, use=None) -> None:
            obj = {"id": f"chatcmpl-{n}", "object": "chat.completion.chunk",
                   "created": int(time.time()), "model": model,
                   "choices": [{"index": 0, "delta": delta, "finish_reason": fin}]}
            if use is not None:
                obj["usage"] = use
            self.wfile.write(b"data: " + json.dumps(obj).encode() + b"\n\n")
            self.wfile.flush()

        chunk({"role": "assistant", "content": ""})
        # `think` ({"deltas": n, "pause": s}): reasoning first, streamed as
        # `reasoning_content` in n deltas s seconds apart.
        think = reply.get("think") or {}
        for i in range(int(think.get("deltas") or 0)):
            time.sleep(float(think.get("pause") or 0))
            chunk({"reasoning_content": f"step {i}. "})
        # `stall` (seconds): one reasoning delta, then nothing, the stream held
        # open until the client goes or the time passes (`stalls`), and closed
        # without a finish.
        if reply.get("stall"):
            chunk({"reasoning_content": "Thinking. "})
            w.stalls.append(self._hold(float(reply["stall"])))
            return
        # `piece`: the text in deltas of this many characters (`pause`
        # seconds apart), as a long answer streams; otherwise one delta.
        size = int(reply.get("piece") or 0) or len(message["content"]) or 1
        for i in range(0, len(message["content"]), size):
            if i and reply.get("pause"):
                time.sleep(float(reply["pause"]))
            chunk({"content": message["content"][i:i + size]})
        for k, tc in enumerate(message.get("tool_calls") or ()):
            chunk({"tool_calls": [{"index": k, "id": tc["id"], "type": "function",
                                   "function": {"name": tc["function"]["name"], "arguments": ""}}]})
            chunk({"tool_calls": [{"index": k, "function": {"arguments": tc["function"]["arguments"]}}]})
        chunk({}, finish, usage)
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


    # Holds the connection open for up to `seconds`, watching whether the client closes it.
    # Returns: {"closed_by_client", "held"} (seconds held, to 0.1 s).
    def _hold(self, seconds: float) -> dict:
        import select
        import socket

        start = time.monotonic()
        # poll, not select: this test process can hold descriptors numbered 1024 or higher.
        # Windows has no poll, and its select counts sockets, whatever their numbers.
        if hasattr(select, "poll"):
            poller = select.poll()
            poller.register(self.connection, select.POLLIN)
            ready = lambda: poller.poll(200)
        else:
            ready = lambda: select.select([self.connection], [], [], 0.2)[0]
        while time.monotonic() - start < seconds:
            if ready():
                try:
                    gone = not self.connection.recv(1, socket.MSG_PEEK)
                except OSError:
                    gone = True
                if gone:
                    return {"closed_by_client": True, "held": round(time.monotonic() - start, 1)}
                time.sleep(0.2)
        return {"closed_by_client": False, "held": round(time.monotonic() - start, 1)}


# The stand-in's threading server on 127.0.0.1 (a free port), holding its KimiWorld.
class _Server(ThreadingHTTPServer):
    daemon_threads = True

    # Binds a free port for `world`.
    def __init__(self, world: KimiWorld):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.world = world


# One stand-in Kimi account: its authorization host and its API, serving on a daemon thread from
# construction until close().
# State: device flows, issued access and refresh tokens, the models and usages it reports, the
#   account's name, tier and region, `script` and `mode` for chat answers, `usages_status` (another
#   status makes /usages fail), every request seen and every held stream. Guarded by `lock`.
class KimiWorld:
    # Sets the account's defaults and starts the server.
    def __init__(self, *, expires_in: int = 900, nickname: str = "moonwalker", script=None):
        self.lock = threading.Lock()
        self.seen: list[dict] = []
        self.stalls: list[dict] = []
        self.flows: dict[str, dict] = {}
        self.access_tokens: set[str] = set()
        self.refresh_tokens: set[str] = set()
        self.expires_in, self.nickname = expires_in, nickname
        self.user_id = "u-standin-1"
        self.models = [dict(m) for m in MODELS]
        self.usages = json.loads(json.dumps(USAGES))
        # Set to another status to make `/usages` fail (a failed refresh).
        self.usages_status = 200
        self.script = script
        self.mode = ""
        # The membership tier `/me` names (`userLevelName` once the CLI reads it).
        self.level = "Plus"
        # The account's service, as `/me` names it ("REGION_CN" for kimi.com).
        self.region = "REGION_OVERSEA"
        self.calls = 0
        self.server = _Server(self)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    # The server's base URL.
    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    # The CLI's variables that point it at this account.
    def env(self) -> dict[str, str]:
        return {"KIMI_CODE_OAUTH_HOST": self.base, "KIMI_CODE_BASE_URL": self.base + "/coding/v1"}

    # Authorization

    # Starts a device flow for the CLI's client id.
    # Returns: (status, body): the device code, user code and verification addresses; 400
    #   invalid_client for another client id.
    def authorize(self, form: dict) -> tuple[int, dict]:
        if form.get("client_id") != CLIENT_ID:
            return 400, {"error": "invalid_client"}
        code = "-".join(secrets.token_hex(2).upper() for _ in range(2))
        device = secrets.token_urlsafe(24)
        with self.lock:
            self.flows[device] = {"user_code": code, "status": "pending",
                                  "expires_at": time.time() + self.expires_in}
        return 200, {"device_code": device, "user_code": code,
                     "verification_uri": f"{self.base}/device",
                     "verification_uri_complete": f"{self.base}/device?user_code={code}",
                     "expires_in": self.expires_in, "interval": 1}

    # Issues and remembers a new access and refresh token pair.
    # Returns: the token response body.
    def _issue(self) -> dict:
        access, refresh = "standin-access-" + secrets.token_hex(12), "standin-refresh-" + secrets.token_hex(12)
        self.access_tokens.add(access)
        self.refresh_tokens.add(refresh)
        return {"access_token": access, "refresh_token": refresh, "expires_in": 3600,
                "scope": "kimi-code", "token_type": "Bearer"}

    # The token endpoint: a refresh (the old refresh token is consumed) or a device code poll
    # (pending, denied, expired, or the tokens once approved, after which the code is used).
    # Returns: (status, body).
    def token(self, form: dict) -> tuple[int, dict]:
        grant = form.get("grant_type", "")
        with self.lock:
            if grant == "refresh_token":
                old = form.get("refresh_token", "")
                if old not in self.refresh_tokens:
                    return 401, {"error": "invalid_grant"}
                self.refresh_tokens.discard(old)
                return 200, self._issue()
            f = self.flows.get(form.get("device_code", ""))
            if f is None:
                return 400, {"error": "invalid_grant"}
            if f["status"] == "pending" and time.time() > f["expires_at"]:
                f["status"] = "expired"
            if f["status"] == "pending":
                return 400, {"error": "authorization_pending"}
            if f["status"] == "denied":
                return 400, {"error": "access_denied"}
            if f["status"] == "expired":
                return 400, {"error": "expired_token"}
            if f["status"] == "approved":
                f["status"] = "used"
                return 200, self._issue()
            return 400, {"error": "invalid_grant"}

    # The flow waiting for approval under user code `code` and not expired, or None.
    def _pending(self, code: str) -> dict | None:
        return next((f for f in self.flows.values() if f["user_code"] == code
                     and f["status"] == "pending" and time.time() <= f["expires_at"]), None)

    # Approves the pending flow for `code`.
    # Returns: whether one was waiting.
    def approve(self, code: str) -> bool:
        with self.lock:
            f = self._pending(code)
            if f is not None:
                f["status"] = "approved"
            return f is not None

    # Denies the pending flow for `code`.
    # Returns: whether one was waiting.
    def deny(self, code: str) -> bool:
        with self.lock:
            f = self._pending(code)
            if f is not None:
                f["status"] = "denied"
            return f is not None

    # The simulated device page for `code`: approve and deny forms, or a note that nothing waits.
    def page(self, code: str) -> str:
        with self.lock:
            f = self._pending(code)
        if f is None:
            return PAGE.format(body="<p id=done>There is no sign-in waiting for this code.</p>")
        c = html.escape(code)
        return PAGE.format(body=(
            "<p>Check that this code matches the one Haskap shows:</p>"
            f"<p id=code style='font:600 28px ui-monospace;letter-spacing:.1em'>{c}</p>"
            "<form method=post action=/device/approve>"
            f"<input type=hidden name=user_code value='{c}'>"
            "<button id=approve style='font-size:16px;padding:.6em 1em'>"
            "Continue with Google (simulated)</button></form><p></p>"
            "<form method=post action=/device/deny>"
            f"<input type=hidden name=user_code value='{c}'><button id=deny>Deny</button></form>"))

    # Ends every session of the account, as Kimi's Device Management does: every token stops working.
    def revoke_all(self) -> None:
        with self.lock:
            self.access_tokens.clear()
            self.refresh_tokens.clear()

    # The chat completion requests seen.
    def chat_requests(self) -> list[dict]:
        return [s for s in self.seen if s["path"].endswith("/chat/completions")]

    # Stops the server.
    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
