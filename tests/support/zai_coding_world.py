# tests/support/zai_coding_world.py
# Purpose: A stand-in for Z.ai's Anthropic-compatible coding endpoint, for the real pinned Claude Code on the GLM Coding Plan.
# Used by: tests/support/glm_coding_fixture.py, tests/support/journey_world.py, tests/support/planner_world.py,
#   scripts/demo_walkthrough.py, tests/subscriptions/test_glm_coding_runtime.py and 17 other test
#   modules.
# Every request Claude Code makes is recorded; none reaches Z.ai or Anthropic. It is built on
# tests/support/claude_standin.py's proxy and certificate authority (a Unix-socket proxy that
# answers CONNECT with a certificate for the host asked for) and replaces what answers inside: only
# api.z.ai is served, and only `POST /api/anthropic/v1/messages`, which is what Z.ai documents for
# Claude Code (https://docs.z.ai/devpack/tool/claude). The rest is as Z.ai documents it, or as the
# pinned Claude Code was seen to use it:
# * Authentication is `Authorization: Bearer <key>`; any other credential is answered 401 with
#   Z.ai's own body (code 1000, "Authentication Failed"). Only a prefix of the key is ever recorded.
# * Answers are scripted in the step format of ClaudeWorld.queue: {"text"}, {"tool", "input"},
#   {"structured"} (the StructuredOutput call `--json-schema` asks for), {"status", "body",
#   "headers"}, `sleep` and `hang`; and {"cut": "mid" | "nostop"} for a stream that ends before its
#   answer is complete. `refusal` and `limit` build Z.ai's business-code refusals
#   (`{"error": {"code": "1308", "message": ...}}`).
# * Everything is recorded (`requests`: host, method, path, how the request authenticated, a prefix
#   of the key, user agent and, for a Messages request, the model, thinking and tool names), and
#   counted by what it was answered with (`outcomes`).
# * Any other host is a violation. A request to api.anthropic.com, claude.ai, platform.claude.com,
#   a telemetry host or anything else is recorded in `foreign` and answered 404; the GLM Coding
#   Plan's Claude Code must never make one, and the tests assert that it stays empty.
# serve_tls() also listens on a TCP port of 127.0.0.1 with the same answers and a certificate for
# api.z.ai, which is what the allow-list gate (harness.subscription.zai_gate) connects to in its
# tests.

from __future__ import annotations

import collections
import contextlib
import datetime
import json
import socket
import ssl
import threading
import time

from tests.support.claude_standin import ClaudeWorld, _message, _read_request, _sse

HOST = "api.z.ai"
MESSAGES = "/api/anthropic/v1/messages"
KEY = "zai-standin-key-0123456789abcdef.ZaiStandInSecret"
AUTH_FAILED = {"error": {"code": "1000", "message": "Authentication Failed"}}

# The HTTP status Z.ai answers each business code with. Haskap decides by the
# code, never the status; these only make the stand-in's answers realistic.
STATUS = {"1000": 401, "1001": 401, "1003": 401, "1113": 429, "1211": 400, "1302": 429,
          "1305": 429, "1308": 429, "1309": 429, "1310": 429, "1311": 403, "1313": 429,
          "1316": 429, "1317": 429, "1301": 400, "1261": 400}


# A time as Z.ai words one in a refusal: RFC 3339 with its offset (`hours` east of UTC), or
# (zone=False) without one, which Haskap must not guess a zone for.
def stamp(at: float, *, hours: int = 8, zone: bool = True) -> str:
    tz = datetime.timezone(datetime.timedelta(hours=hours))
    text = datetime.datetime.fromtimestamp(at, tz).replace(microsecond=0).isoformat()
    return text if zone else text.rsplit("+", 1)[0].replace("T", " ")


# A step answering with Z.ai's refusal for a business code (its usual HTTP status unless given).
def refusal(code: str, message: str = "", *, status: int | None = None,
            headers: dict | None = None) -> dict:
    return {"status": status or STATUS.get(str(code), 500), "headers": headers or {},
            "body": {"error": {"code": str(code), "message": message or f"stand-in refusal {code}"}}}


# A usage-limit refusal, as Z.ai words it: "Usage limit reached for 5 hour. Your limit will reset
# at <time>"; without a time when none is given.
def limit(code: str = "1308", *, window: str = "5 hour", reset_at: float | None = None,
          zone: bool = True, hours: int = 8) -> dict:
    text = f"Usage limit reached for {window}."
    if reset_at is not None:
        text += f" Your limit will reset at {stamp(reset_at, hours=hours, zone=zone)}"
    return refusal(code, text)


# The stand-in Z.ai coding endpoint of one test, with what it saw (requests, foreign requests,
# outcome counts). `key` is the one key accepted; a test may change it (a revocation).
class ZaiCodingWorld(ClaudeWorld):
    # Starts the ClaudeWorld proxy and page under `root`, accepting `key` and answering with `answer`.
    def __init__(self, root, *, key: str = KEY, answer=None):
        super().__init__(root, answer=answer)
        self.key = key
        self.foreign: list[dict] = []
        self.outcomes: collections.Counter = collections.Counter()
        self._tcp: socket.socket | None = None
        self._tcp_ctx: ssl.SSLContext | None = None

    # What was asked

    # The Messages requests (the model calls), in order.
    def messages_requests(self) -> list[dict]:
        return [r for r in self.requests if r["host"] == HOST and r["method"] == "POST"
                and r["path"].split("?", 1)[0] == MESSAGES]

    # Every host a request named.
    def hosts(self) -> set[str]:
        return {r["host"] for r in self.requests}

    # Every path asked of api.z.ai, without its query.
    def paths(self) -> set[str]:
        return {r["path"].split("?", 1)[0] for r in self.requests if r["host"] == HOST}

    # How many requests were answered with `outcome`.
    def count(self, outcome: str) -> int:
        return self.outcomes[outcome]

    # The endpoint

    # How a request authenticated: bearer, x-api-key, other or "".
    def _auth_kind(self, headers: dict) -> str:
        a = headers.get("authorization", "")
        if a.lower().startswith("bearer "):
            return "bearer"
        return "x-api-key" if headers.get("x-api-key") else ("other" if a else "")

    # The credential a request carried (bearer token or x-api-key).
    def _credential(self, headers: dict) -> str:
        a = headers.get("authorization", "")
        return a[7:] if a.lower().startswith("bearer ") else headers.get("x-api-key", "")

    # Records the outcome a request was answered with.
    def _note(self, rec: dict, outcome: str) -> None:
        rec["outcome"] = outcome
        with self._lock:
            self.outcomes[outcome] += 1

    # Records the request and answers it: 404 (and `foreign`) for any host but api.z.ai, the Messages
    # endpoint, 404 for any other path there.
    def _answer(self, host: str, method: str, path: str, headers: dict, body: bytes):
        try:
            j = json.loads(body) if body else None
        except ValueError:
            j = None
        bare = path.split("?", 1)[0]
        got = self._credential(headers)
        rec = {"at": time.time(), "mono": time.monotonic(), "host": host, "method": method, "path": path,
               "auth": self._auth_kind(headers), "key": got[:6], "key_ok": got == self.key,
               "user_agent": headers.get("user-agent", ""), "beta": headers.get("anthropic-beta", ""),
               "version": headers.get("anthropic-version", ""), "outcome": ""}
        if isinstance(j, dict) and bare == MESSAGES:
            rec.update(model=j.get("model"), thinking=j.get("thinking"), stream=bool(j.get("stream")),
                       tools=[str(t.get("name")) for t in j.get("tools") or [] if isinstance(t, dict)],
                       max_tokens=j.get("max_tokens"))
        with self._lock:
            self.requests.append(rec)
        if host != HOST:
            with self._lock:
                self.foreign.append(rec)
            self._note(rec, "foreign")
            return self._json(404, {"type": "error", "error": {
                "type": "not_found_error", "message": f"stand-in: {host} is not served"}})
        if method == "POST" and bare == MESSAGES:
            return self._z_messages(rec, headers, j or {})
        self._note(rec, "unserved")
        return self._json(404, {"error": {"code": "404", "message": "stand-in: not served"}})

    # Answers one Messages request: 401 without the bearer key, then the queued step, the reply
    # function's or a short text; held, delayed, refused, cut or whole as the step says.
    def _z_messages(self, rec: dict, headers: dict, body: dict):
        if rec["auth"] != "bearer" or not rec["key_ok"]:
            self._note(rec, "unauthorized")
            return self._json(401, AUTH_FAILED)
        with self._lock:
            n = len(self.messages)
            self.messages.append({"auth": rec["auth"], "key": rec["key"], "body": body,
                                  "beta": rec["beta"]})
            step = self.steps.pop(0) if self.steps else None
        if step is None and self.reply is not None:
            step = self.reply(body, n)
        if step is None:
            step = {"text": "Hello from the stand-in."}
        if step.get("sleep"):
            time.sleep(float(step["sleep"]))
        if step.get("hang"):
            self._note(rec, "hang")
            deadline = time.monotonic() + 3600
            while not self._stop and time.monotonic() < deadline:
                time.sleep(0.05)
            return 0, {}, b""
        if step.get("status"):
            err = (step.get("body") or {}).get("error") or {}
            self._note(rec, "refused:" + str(err.get("code") or step["status"]))
            return self._json(int(step["status"]), step.get("body") or {
                "error": {"code": "500", "message": "stand-in"}}, step.get("headers"))
        model = str(body.get("model") or "glm")
        if "structured" in step:
            blocks, stop = [{"type": "tool_use", "name": "StructuredOutput",
                             "input": step["structured"]}], "tool_use"
        elif "tool" in step:
            blocks, stop = [{"type": "tool_use", "name": step["tool"],
                             "input": step.get("input") or {}}], "tool_use"
        else:
            blocks, stop = [{"type": "text", "text": str(step.get("text") or "")}], \
                step.get("stop", "end_turn")
        events = _message(model, blocks, stop, step.get("usage"))
        hdrs = {"content-type": "text/event-stream", **(step.get("headers") or {})}
        if step.get("cut") == "mid":
            # The connection drops half way through the stream: the headers
            # promised more than arrives.
            self._note(rec, "cut")
            return 200, {**hdrs, "x-standin-cut": "mid"}, _sse(events)
        if step.get("cut") == "nostop":
            # A well-formed end of the HTTP body, but the stream never says the
            # message is complete (no message_delta, no message_stop).
            self._note(rec, "cut")
            return 200, hdrs, _sse(events[:-2])
        self._note(rec, "ok")
        if not body.get("stream"):
            return self._json(200, {"id": events[0]["message"]["id"], "type": "message",
                                    "role": "assistant", "model": model, "content": blocks,
                                    "stop_reason": stop,
                                    "usage": {"input_tokens": 900, "output_tokens": 40}})
        return 200, hdrs, _sse(events)

    # Writes one HTTP response; status 0 sends nothing (a held request), and a "mid" cut sends half the
    # body.
    # Errors: OSError after a cut answer, so the connection ends.
    def _respond(self, f, status: int, headers: dict, data: bytes) -> None:
        if status == 0:
            return              # held: the connection is dropped
        cut = headers.pop("x-standin-cut", None) if headers else None
        f.write(f"HTTP/1.1 {status} {'OK' if status < 400 else 'Error'}\r\n".encode())
        for k, v in headers.items():
            f.write(f"{k}: {v}\r\n".encode())
        f.write(f"content-length: {len(data)}\r\nconnection: keep-alive\r\n\r\n".encode())
        f.write(data[: len(data) // 2] if cut else data)
        f.flush()
        if cut:
            raise OSError("stand-in: connection cut mid-stream")

    # A TCP listener with a certificate for api.z.ai, for the allow-list gate

    # Listens on 127.0.0.1 with the same answers, as the host the gate connects to
    # (`Gate(hosts, resolve=lambda h, p: world.serve_tls())`). Started once.
    # Returns: (host, port).
    def serve_tls(self) -> tuple[str, int]:
        if self._tcp is None:
            self._tcp_ctx = self.authority.context(HOST)
            self._tcp = socket.socket()
            self._tcp.bind(("127.0.0.1", 0))
            self._tcp.listen(32)
            threading.Thread(target=self._accept_tcp, daemon=True).start()
        return "127.0.0.1", self._tcp.getsockname()[1]

    # Accepts TLS connections until closed.
    def _accept_tcp(self) -> None:
        while not self._stop:
            try:
                conn, _ = self._tcp.accept()
            except OSError:
                return
            threading.Thread(target=self._tcp_client, args=(conn,), daemon=True).start()

    # Serves one TLS connection as api.z.ai.
    def _tcp_client(self, conn: socket.socket) -> None:
        try:
            tls = self._tcp_ctx.wrap_socket(conn, server_side=True)
            tf = tls.makefile("rwb")
            while True:
                req = _read_request(tf)
                if req is None:
                    break
                self._respond(tf, *self._answer(HOST, *req))
        except (OSError, ssl.SSLError, ValueError):
            pass
        finally:
            with contextlib.suppress(OSError):
                conn.close()

    # Closes the TCP listener and stops the proxy and page.
    def close(self) -> None:
        if self._tcp is not None:
            with contextlib.suppress(OSError):
                self._tcp.close()
        super().close()
