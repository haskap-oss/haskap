# tests/support/zai_quota_standin.py
# Purpose: A stand-in for Z.ai's GLM Coding Plan quota query, on 127.0.0.1.
# Used by: tests/providers/test_quota.py, tests/ui/test_quota_cards_ui.py,
#   tests/journeys/test_journey_ssh_tunnel.py.
# It answers `GET /api/monitor/usage/quota/limit` as Z.ai's own tools read it, and records every
# request (method, path, how it authenticated, never the whole key). Any other path is recorded
# as `foreign` and answered 404: a quota read must never reach a model endpoint.
# The answer's shape is Z.ai's, as its official tools read it (sources read 2026-10-11):
# * github.com/zai-org/zai-coding-plugins, plugins/glm-plan-usage/skills/
#   usage-query-skill/scripts/query-usage.mjs: GET with `Authorization: <key>` and no Bearer
#   (L119-123), no query (L169), prints `json.data` (L143-147); `currentUsage: item.currentValue`,
#   `totol: item.usage` (L101-102).
# * github.com/zai-org/ZCode (aac4755): `bigmodelUsageQuotaMapper.ts` L24-50
#   (`{code, msg, success, data: {level, limits: [{type, unit, number, usage, currentValue,
#   remaining, percentage, nextResetTime, usageDetails}]}}`);
#   `docs/bigmodel-coding-plan-usage-quota.md` L32-65 (the sample the default answer copies),
#   L71 (`level`: lite / pro / max), L72-80 (unit 3 hours, 5 months, 6 weeks; `remaining` tool
#   calls left; `nextResetTime` ms); `docs/coding-plan-quota-remaining-api.md` L41-46
#   (`percentage` is the share USED); success is `success !== false` and code 0/200 (provider
#   L1253-1259); no plan: code 500, success false, "当前用户不存在coding plan".

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PATH = "/api/monitor/usage/quota/limit"
KEY = "0123456789abcdef0123456789abcdef.QuotaStandinKey"


# Builds Z.ai's quota answer, shaped as its tools read it (see the sources above): a five-hour
# token window, a weekly token window and a monthly tool-call window.
# Inputs: a `None` percentage leaves that field out, as Z.ai does for a window it does not
#   report; now_ms fixes the clock for the reset times.
# Returns: the answer dict.
def answer(level: str = "lite", *, five_hour_used: float | None = 37,
           weekly_used: float | None = 12, now_ms: int | None = None) -> dict:
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    five = {"type": "TOKENS_LIMIT", "unit": 3, "number": 5,
            "nextResetTime": now_ms + 2 * 3600 * 1000}
    if five_hour_used is not None:
        five["percentage"] = five_hour_used
    week = {"type": "TOKENS_LIMIT", "unit": 6, "number": 1, "usage": 10000,
            "currentValue": 1200, "nextResetTime": now_ms + 4 * 86400 * 1000}
    if weekly_used is not None:
        week["percentage"] = weekly_used
    tools = {"type": "TIME_LIMIT", "unit": 5, "number": 1, "usage": 100, "currentValue": 7,
             "remaining": 93, "percentage": 7, "nextResetTime": now_ms + 20 * 86400 * 1000,
             "usageDetails": [{"modelCode": "search-prime", "usage": 5},
                              {"modelCode": "web-reader", "usage": 2},
                              {"modelCode": "zread", "usage": 0}]}
    return {"code": 200, "msg": "Operation successful", "success": True,
            "data": {"level": level, "limits": [five, week, tools]}}


NO_PLAN = {"code": 500, "msg": "当前用户不存在coding plan", "success": False}


# The quota stand-in server. State: `requests` (quota reads), `foreign` (any other request),
# `body` and `status` (the answer to give; a test may change them), the accepted `key`.
# Lifecycle: serves on a daemon thread from construction until close().
class QuotaStandin:
    # Starts the server on 127.0.0.1:`port` (0 picks a free port) accepting `key`; sets `origin`.
    def __init__(self, port: int = 0, key: str = KEY):
        self.key = key
        self.requests: list[dict] = []
        self.foreign: list[dict] = []
        self.body: dict = answer()
        self.status = 200
        self._lock = threading.Lock()
        outer = self

        # The request handler: GET, POST and PUT go to `_any`.
        class H(BaseHTTPRequestHandler):
            # Silences the default request log.
            def log_message(self, *a):
                pass

            # Records the request, then answers: 404 for anything but GET of the quota path, Z.ai's
            # authentication refusal (401, code 1001) for a wrong key, else the configured status and body.
            def _any(self):
                auth = self.headers.get("Authorization") or ""
                rec = {"method": self.command, "path": self.path,
                       "bearer": auth.lower().startswith("bearer "),
                       "key_ok": auth == outer.key, "key_prefix": auth[:6],
                       "accept_language": self.headers.get("Accept-Language") or ""}
                with outer._lock:
                    if self.command == "GET" and self.path == PATH:
                        outer.requests.append(rec)
                    else:
                        outer.foreign.append(rec)
                        return self._send(404, {"code": 404, "msg": "not found"})
                if not rec["key_ok"]:
                    # Z.ai's own authentication refusal (code 1000/1001).
                    return self._send(401, {"code": 1001, "msg": "Authentication Failed",
                                            "success": False})
                return self._send(outer.status, outer.body)

            # Sends `obj` as a JSON response with `status`.
            def _send(self, status, obj):
                data = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = _any

        self.server = ThreadingHTTPServer(("127.0.0.1", port), H)
        self.origin = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    # Stops the server and closes its socket.
    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
