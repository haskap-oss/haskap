# adapters/ralph_orchestrator_adapter/shim/haskap_ralph_telegram.py
# Purpose: Ralph's own Telegram bot (RObot, `ralph bot`) on the bot the person connected in
#   Haskap: Ralph speaks to its documented custom API address (RObot.telegram.api_url), which is
#   this, on the jail's loopback; each request goes on to api.telegram.org through the run's one
#   way out, where Haskap's key gate puts the real token in, so neither Ralph nor an agent holds
#   it. A message of anyone the person did not allow (TELEGRAM_ALLOWED_USERS) is not passed on:
#   Ralph itself takes its orders from whoever writes first.
# Used by: adapters/ralph_orchestrator_adapter/shim/haskap_ralph_build.py;
#   tests/entries/test_ralph_commands.py. Standard library only.

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

API = "https://api.telegram.org"


# Returns: The number of who sent update ``u`` (a message, a pressed button, ...), or "".
def sender(u: dict) -> str:
    for part in u.values():
        if isinstance(part, dict) and isinstance(part.get("from"), dict):
            return str(part["from"].get("id") or "")
    return ""


# Starts the relay on a free port of the loopback. ``allowed``: the numbers of who may write to
# the bot; ``api``: where it passes on to.
# Returns: (its address, the server).
def start(allowed: set[str], api: str = API) -> tuple[str, ThreadingHTTPServer]:
    # The first update not read yet once the ones left out are counted as read.
    after = [0]

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a) -> None:
            pass

        def _pass(self) -> None:
            data = self.rfile.read(int(self.headers.get("Content-Length") or 0)) or None
            updates = self.path.split("?")[0].lower().endswith("/getupdates")
            if updates:
                data = _from(data, after[0])
            head = {"Content-Type": self.headers.get("Content-Type") or "application/json"}
            ask = urllib.request.Request(api + self.path, data=data, headers=head,
                                         method=self.command)
            try:
                with urllib.request.urlopen(ask, timeout=120) as got:
                    code, body = got.status, got.read()
                    kind = got.headers.get("Content-Type") or "application/json"
            except urllib.error.HTTPError as exc:
                code, body, kind = exc.code, exc.read(), "application/json"
            except OSError as exc:
                code, kind = 502, "application/json"
                body = json.dumps({"ok": False, "error_code": 502, "description": str(exc)}).encode()
            if updates and code == 200:
                body = self._allowed(body)
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _pass

        # Returns: The updates in ``body`` without those of anyone not allowed.
        def _allowed(self, body: bytes) -> bytes:
            try:
                doc = json.loads(body)
                rows = list(doc["result"])
            except (ValueError, LookupError, TypeError):
                return body
            kept = [u for u in rows if sender(u) in allowed]
            left = [int(u.get("update_id") or 0) for u in rows if u not in kept]
            if left:
                after[0] = max(after[0], max(left) + 1)
            return json.dumps({**doc, "result": kept}).encode()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_address[1]}", server


# Returns: ``data`` (a getUpdates request, JSON) asking from update ``after`` on, where it asked
#   for an earlier one.
def _from(data: bytes | None, after: int) -> bytes | None:
    try:
        doc = json.loads(data or b"{}")
    except ValueError:
        return data
    if after and int(doc.get("offset") or 0) < after:
        doc["offset"] = after
    return json.dumps(doc).encode()
