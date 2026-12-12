# tests/support/kimi_cli_standin.py
# Purpose: A stand-in for the Kimi Code CLI (`kimi`): its local server (`kimi web`) and its ACP mode (`kimi acp`).
# Used by: tests/support/kimi_fixture.py and which name this file in
#   HASKAP_KIMI_CLI so Haskap's kimi_server and kimi_runtime start it in place of the pinned CLI
#   in a local-only process.
# For the tests and the demo, in the shapes the pinned version (2.1.1) serves, signing in to and
# calling the stand-in Kimi account of tests/support/kimi_world.py the way the CLI does. Standard
# library only, so it runs with the system Python inside the CLI's own sandbox:
#     python3 -I kimi_cli_standin.py --version
#     python3 -I kimi_cli_standin.py web rotate-token
#     python3 -I kimi_cli_standin.py web --no-open --port PORT
#     python3 -I kimi_cli_standin.py acp
# Where the Kimi account is comes from the CLI's own variables, KIMI_CODE_OAUTH_HOST and
# KIMI_CODE_BASE_URL; its data from KIMI_CODE_HOME, as the CLI keeps it: `server.token` (0600,
# read at each request so `rotate-token` applies at once), `credentials/` (0600 in 0700),
# `config.toml` (only `[tools] enabled` is read here) and each ACP session's journal
# `sessions/<dir>/<id>/agents/main/wire.jsonl` with the events Haskap reads (llm.tools_snapshot,
# llm.request, step.end with usage, turn.ended with its error).
# The server: `/api/*` and `/openapi.json` behind `Authorization: Bearer` (otherwise HTTP 401,
# code 40101; `/api/v1/healthz` is open), the envelope `{code, msg, data, request_id}`;
# `/openapi.json` serves the pinned operations (config/kimi-code/server-contract.json). The ACP
# mode offers its own tools (NATIVE_TOOLS) unless `[tools] enabled` or an agent file at
# `$HOME/.agents/agents/agent.md` with `override: true` narrows them, as the CLI does; its system
# prompt is that file's body.
# Switch files in $HASKAP_KIMI_STANDIN_SWITCHES: `schema-drift` (one operation answers in another
# shape), `version` (the version reported), and the streaming switches described at Acp.prompt.

from __future__ import annotations

import fnmatch
import hashlib
import json
import math
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PROVIDER = "managed:kimi-code"
VERSION = "2.1.1"
CLIENT_ID = "17e5f671-d194-4dfb-9706-5516cb48c098"
CONTRACT = Path(__file__).resolve().parents[2] / "config" / "kimi-code" / "server-contract.json"
NATIVE_TOOLS = ("Agent", "AskUserQuestion", "Bash", "Edit", "FetchURL", "Glob", "Grep", "Read",
                "Skill", "TodoList", "WebSearch", "Write")
_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ------------------------------------------------------------------ where things are

# Where nothing names a host, a closed loopback port: a stand-in never falls
# back to the real Kimi service (Haskap always names its stand-ins here).
_NOWHERE = "http://127.0.0.1:9"


# The CLI's home (KIMI_CODE_HOME), created with mode 0700.
# Errors: SystemExit when KIMI_CODE_HOME is not set.
def home() -> Path:
    named = os.environ.get("KIMI_CODE_HOME")
    if not named:
        # Haskap always names the CLI's home; the stand-in never writes the
        # person's ~/.kimi-code.
        raise SystemExit("kimi_cli_standin: KIMI_CODE_HOME is not set")
    h = Path(named)
    h.mkdir(parents=True, exist_ok=True)
    os.chmod(h, 0o700)
    return h


# The Kimi account's OAuth host, or a closed loopback port when none is named.
def oauth_host() -> str:
    return (os.environ.get("KIMI_CODE_OAUTH_HOST") or _NOWHERE).rstrip("/")


# The Kimi Code API base URL, or a closed loopback port when none is named.
def base_url() -> str:
    return (os.environ.get("KIMI_CODE_BASE_URL") or _NOWHERE + "/coding/v1").rstrip("/")


# The text of switch file `name`, or None when it does not exist.
def switch(name: str) -> str | None:
    d = os.environ.get("HASKAP_KIMI_STANDIN_SWITCHES")
    p = Path(d) / name if d else None
    return p.read_text(encoding="utf-8").strip() if p is not None and p.exists() else None


# Writes `text` to `p` atomically with mode 0600 in a 0700 directory.
def _private_write(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(p.parent, 0o700)
    tmp = p.with_name(p.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(text)
    os.replace(tmp, p)


# The stored sign-in's path under the CLI's home.
def cred_path() -> Path:
    return home() / "credentials" / "kimi-code.json"


# The stored sign-in, or None when it is missing, unreadable or a tombstone (no access token).
def creds() -> dict | None:
    try:
        d = json.loads(cred_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if d.get("access_token") else None


# Sends one request (form or JSON body, optional Bearer token) with no environment proxies.
# Returns: (status, decoded JSON); (0, an error body) when the connection failed.
def _http(method: str, url: str, *, form: dict | None = None, body: dict | None = None,
          token: str = "") -> tuple[int, dict]:
    data = (urllib.parse.urlencode(form).encode() if form is not None else
            json.dumps(body).encode() if body is not None else None)
    headers = {"Accept": "application/json", "User-Agent": f"kimi-code-cli/{VERSION} (standin)"}
    if form is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with _NO_PROXY.open(req, timeout=30) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read() or b"{}")
        except ValueError:
            return exc.code, {}
    except OSError as exc:
        return 0, {"error": {"message": f"connection failed: {type(exc).__name__}"}}


# Renews the stored sign-in with its refresh token.
# Returns: the new credentials, or None when refused; a refused refresh leaves a tombstone, as the
#   CLI does, so a new sign-in is needed.
# Side effects: rewrites the credentials file.
def _refresh(c: dict) -> dict | None:
    status, tok = _http("POST", oauth_host() + "/api/oauth/token",
                        form={"client_id": CLIENT_ID, "grant_type": "refresh_token",
                              "refresh_token": c.get("refresh_token", "")})
    if status != 200 or not tok.get("access_token"):
        # As the CLI does: a refused refresh leaves a tombstone, and a new
        # sign-in is needed.
        _private_write(cred_path(), json.dumps({**c, "access_token": ""}))
        return None
    new = {**tok, "expires_at": time.time() + float(tok.get("expires_in") or 3600)}
    _private_write(cred_path(), json.dumps(new))
    return new


# Sends a request to the Kimi Code API with the stored sign-in, renewed once on a 401.
# Returns: (status, body); 401 "Not logged in" without a sign-in, and an OAuthUnauthorizedError
#   body when the renewal is refused.
def api(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    c = creds()
    if c is None:
        return 401, {"error": {"message": "Not logged in"}}
    status, out = _http(method, base_url() + path, body=body, token=c["access_token"])
    if status == 401:
        c = _refresh(c)
        if c is None:
            return 401, {"error": {"message": "invalid_grant", "type": "OAuthUnauthorizedError"}}
        status, out = _http(method, base_url() + path, body=body, token=c["access_token"])
    return status, out


# ------------------------------------------------------------------ the sign-in

# The one device-code sign-in flow the server holds, polled on a background thread.
# State: the current flow (None before the first start), guarded by `lock`.
class Login:
    # No flow yet.
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.flow: dict | None = None

    # Starts a device-code flow (cancelling a pending one, as the CLI does), or reports
    # "authenticated" at once when already signed in.
    # Returns: the flow's public view.
    # Errors: RuntimeError when the device authorization request fails.
    # Side effects: starts the polling thread.
    def start(self, region: str) -> dict:
        with self.lock:
            if creds() is not None:
                return {"flow_id": "oauth_" + str(uuid.uuid4()), "provider": PROVIDER,
                        "status": "authenticated"}
            if self.flow and self.flow["status"] == "pending":
                # As the CLI does: a new start replaces the pending flow.
                self.flow["status"] = "cancelled"
            status, d = _http("POST", oauth_host() + "/api/oauth/device_authorization",
                              form={"client_id": CLIENT_ID})
            if status != 200:
                raise RuntimeError(f"Device authorization failed (HTTP {status})")
            now = time.time()
            self.flow = flow = {
                "flow_id": "oauth_" + str(uuid.uuid4()), "provider": PROVIDER, "status": "pending",
                "verification_uri": d.get("verification_uri") or d["verification_uri_complete"],
                "verification_uri_complete": d["verification_uri_complete"],
                "user_code": d["user_code"], "expires_in": int(d.get("expires_in") or 900),
                "interval": int(d.get("interval") or 5),
                "expires_at": time.strftime("%Y-%m-%dT%H:%M:%S.000Z",
                                            time.gmtime(now + int(d.get("expires_in") or 900))),
                "_device": d["device_code"], "_deadline": now + int(d.get("expires_in") or 900)}
        threading.Thread(target=self._poll, args=(flow,), daemon=True).start()
        return self.view(flow)

    # Polls the token endpoint until the flow resolves: authenticated (credentials and the model list
    # saved), denied, expired or cancelled.
    def _poll(self, flow: dict) -> None:
        while flow["status"] == "pending":
            time.sleep(max(0.2, min(flow["interval"], 1)))
            if flow["status"] != "pending":
                return
            if time.time() > flow["_deadline"]:
                self._resolve(flow, "expired")
                return
            status, tok = _http("POST", oauth_host() + "/api/oauth/token", form={
                "client_id": CLIENT_ID, "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "device_code": flow["_device"]})
            err = tok.get("error") if isinstance(tok, dict) else None
            if status == 200 and tok.get("access_token"):
                _private_write(cred_path(), json.dumps(
                    {**tok, "expires_at": time.time() + float(tok.get("expires_in") or 3600)}))
                _, models = api("GET", "/models")
                _private_write(home() / "standin-models.json", json.dumps(models.get("data") or []))
                self._resolve(flow, "authenticated")
                return
            if err == "authorization_pending" or err == "slow_down":
                continue
            self._resolve(flow, "expired" if err == "expired_token" else "denied",
                          str(err or f"HTTP {status}"))
            return

    # Sets a still-pending flow's final status, resolution time and error message.
    def _resolve(self, flow: dict, status: str, message: str = "") -> None:
        with self.lock:
            if flow["status"] == "pending":
                flow["status"] = status
                flow["resolved_at"] = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
                if message:
                    flow["error_message"] = message

    # Cancels the pending flow, if any.
    # Returns: whether one was cancelled and the flow's status.
    def cancel(self) -> dict:
        with self.lock:
            f = self.flow
            done = bool(f and f["status"] == "pending")
            if done:
                f["status"] = "cancelled"
            return {"cancelled": done, "status": (f or {}).get("status", "cancelled")}

    # The flow without its private fields (names starting with "_"), or None.
    @staticmethod
    def view(flow: dict | None) -> dict | None:
        return {k: v for k, v in flow.items() if not k.startswith("_")} if flow else None


# ------------------------------------------------------------------ the server

# The OpenAPI document of the pinned operations, reporting `version`.
# Inputs: drift adds a status value to GET /api/v1/oauth/login, an answer in another shape.
def openapi(version: str = VERSION, drift: bool = False) -> dict:
    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
    paths: dict = {}
    for name, op in contract["operations"].items():
        method, path = name.split(" ", 1)
        op = json.loads(json.dumps(op))
        if drift and name == "GET /api/v1/oauth/login":
            op["responses"]["200"]["content"]["application/json"]["schema"]["properties"][
                "data"]["anyOf"][0]["properties"]["status"]["enum"].append("approved")
        paths.setdefault(path, {})[method.lower()] = op
    return {"openapi": contract["openapi"], "info": {"title": contract["title"], "version": version},
            "paths": paths}


# The pinned CLI's own parsing of the upstream `/usages` answer, line for
# line: Kimi Code CLI 2.1.1, haskap-data/toolchains/kimi-code-2.1.1/node_modules/
# @moonshot-ai/kimi-code/dist/main.mjs (read 2026-10-11): parseManagedUsagePayload
# 61313-61322, parseQuotaUsages 61323-61331, parseQuotaEntry 61332-61341,
# fixedPointToCents 61342-61346, parseMoney 61347-61355, parseBoosterWallet
# 61356-61378, intValue 61379-61386, ratioValue 61387-61393, FIXED_POINT_CENTS =
# 1e6 at 61471; isRecord (an object, not an array or null) 59170-59172.
FIXED_POINT_CENTS = 1_000_000
_JS_DECIMAL = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")


# JavaScript's `Number(x)` for a number or a string; None for NaN or any other type (a boolean
# included: `typeof true !== "number"`).
def _js_number(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s:
        return 0.0                                   # Number("") === 0
    for prefix, base in (("0x", 16), ("0o", 8), ("0b", 2)):
        if s[:2].lower() == prefix:
            try:
                return float(int(s[2:], base)) if "_" not in s else None
            except ValueError:
                return None
    if s in ("Infinity", "+Infinity", "-Infinity"):
        return math.inf if s[0] != "-" else -math.inf
    return float(s) if _JS_DECIMAL.fullmatch(s) else None


# ratioValue (main.mjs 61387-61393): a finite number as given, or a numeric string's value.
def _ratio_value(value) -> float | int | None:
    n = _js_number(value)
    if n is None or not math.isfinite(n):
        return None
    return value if isinstance(value, (int, float)) else n


# intValue (main.mjs 61379-61386): Math.trunc of a finite number or numeric string, else None.
def _int_value(value) -> int | None:
    n = _js_number(value)
    return math.trunc(n) if n is not None and math.isfinite(n) else None


# fixedPointToCents (main.mjs 61342-61346): a value between 0 and 1 cent is 1; else Math.round
# (half up).
def _fixed_point_to_cents(value: int) -> int:
    cents = value / FIXED_POINT_CENTS
    if 0 < cents < 1:
        return 1
    return math.floor(cents + 0.5)


# The upstream `/usages` answer as the CLI reports it (parseManagedUsagePayload, main.mjs
# 61313-61322).
# Returns: {"usages": the windows present, "extraUsage": the booster wallet or None}.
def _quota(payload) -> dict:
    # One usage window (parseQuotaEntry), or None without a usable used_ratio.
    def entry(raw):
        # parseQuotaEntry (61332-61341): no usedRatio, no entry; resetAt only a
        # non-empty string (undefined is left out of the JSON).
        if not isinstance(raw, dict):
            return None
        ratio = _ratio_value(raw.get("used_ratio"))
        if ratio is None:
            return None
        out = {"usedRatio": ratio}
        reset = raw.get("reset_time")
        if isinstance(reset, str) and len(reset) > 0:
            out["resetAt"] = reset
        return out

    # An amount in cents with its currency (parseMoney), or None.
    def money(raw):
        # parseMoney (61347-61355).
        if not isinstance(raw, dict):
            return None
        cents = _int_value(raw.get("priceInCents"))
        if cents is None:
            return None
        cur = raw.get("currency")
        return {"cents": cents, "currency": cur if isinstance(cur, str) else ""}

    # The booster wallet (parseBoosterWallet), or None unless it has a positive BOOSTER balance.
    def booster(w):
        # parseBoosterWallet (61356-61378).
        if not isinstance(w, dict):
            return None
        bal = w.get("balance")
        if not isinstance(bal, dict) or bal.get("type") != "BOOSTER":
            return None
        amount = _int_value(bal.get("amount"))
        if amount is None or amount <= 0:
            return None
        left = _int_value(bal.get("amountLeft"))
        lim, used = money(w.get("monthlyChargeLimit")), money(w.get("monthlyUsed"))
        currency = (lim["currency"] if lim and lim["currency"] else
                    used["currency"] if used and used["currency"] else "USD")
        return {"balanceCents": _fixed_point_to_cents(left) if left is not None else 0,
                "totalCents": _fixed_point_to_cents(amount),
                "monthlyChargeLimitEnabled": w.get("monthlyChargeLimitEnabled") is True,
                "monthlyChargeLimitCents": lim["cents"] if lim else 0,
                "monthlyUsedCents": used["cents"] if used else 0,
                "currency": currency}

    if not isinstance(payload, dict):
        return {"usages": {}, "extraUsage": None}
    u = payload.get("usages")
    # parseQuotaUsages (61323-61331): an entry that is undefined is left out.
    usages = {k: v for k, v in (("limit5h", entry(u.get("limit_5h"))),
                                ("limit7d", entry(u.get("limit_7d"))),
                                ("monthTotal", entry(u.get("limit_month_total"))),
                                ("monthCode", entry(u.get("limit_month_code"))))
              if v is not None} if isinstance(u, dict) else {}
    return {"usages": usages, "extraUsage": booster(payload.get("boosterWallet"))}


# The `kimi web` server's request handler: every method goes to `_route`.
class Handler(BaseHTTPRequestHandler):
    server: Server

    # Silences the default request log.
    def log_message(self, *a):
        return

    # Sends a raw response.
    def _reply(self, status: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # Sends the CLI's envelope `{code, msg, data, request_id}`.
    def _ok(self, data, code: int = 0, msg: str = "success", status: int = 200) -> None:
        self._reply(status, json.dumps({"code": code, "msg": msg, "data": data,
                                        "request_id": "01JZX4A6E7M8V0R3Q0N2K2M5Q9"}).encode())

    # Whether the request carries the current server token (read from disk at each request).
    def _authorized(self) -> bool:
        try:
            tok = (home() / "server.token").read_text(encoding="utf-8").strip()
        except OSError:
            return False
        return bool(tok) and self.headers.get("Authorization") == f"Bearer {tok}"

    # Answers one request: healthz (open), a page for non-API paths, 401 code 40101 without the token,
    # then openapi.json, meta, auth state, shutdown, the OAuth login flow (POST start, DELETE cancel,
    # GET state), logout, user info, usage and models from the account; 40401 otherwise.
    def _route(self, method: str) -> None:
        parts = urllib.parse.urlsplit(self.path)
        path = parts.path
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        if path == "/api/v1/healthz":
            return self._ok({"ok": True})
        if not path.startswith("/api/") and path != "/openapi.json":
            return self._reply(200, b"<!doctype html><title>Kimi Code</title>", "text/html")
        if not self._authorized():
            return self._ok(None, 40101, "Unauthorized", 401)
        version = switch("version") or VERSION
        if path == "/openapi.json":
            return self._reply(200, json.dumps(openapi(version, bool(switch("schema-drift")))).encode())
        if path == "/api/v1/meta":
            return self._ok({"server_version": version, "capabilities": {"terminal": True},
                             "server_id": "standin", "started_at": "2030-01-01T00:00:00Z",
                             "open_in_apps": [], "dangerous_bypass_auth": False, "backend": "v2",
                             "experimental_flags": {}, "features": []})
        if path == "/api/v1/auth":
            try:
                c = json.loads(cred_path().read_text(encoding="utf-8"))
            except (OSError, ValueError):
                c = None
            mp = None if c is None else {"name": PROVIDER, "status": "authenticated"
                                         if c.get("access_token") else "unauthenticated"}
            return self._ok({"models_ready": bool(c), "providers_count": int(bool(c)),
                             "managed_provider": mp})
        if path == "/api/v1/shutdown" and method == "POST":
            self._ok({"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return None
        if path == "/api/v1/oauth/login":
            if method == "POST":
                try:
                    body = json.loads(raw or b"{}")
                except ValueError:
                    body = None
                if not isinstance(body, dict):
                    return self._ok(None, 40001, "Validation failed")
                try:
                    return self._ok(self.server.login.start(body.get("region") or "mainland-cn"))
                except RuntimeError as exc:
                    return self._ok(None, 50001, str(exc))
            if method == "DELETE":
                return self._ok(self.server.login.cancel())
            return self._ok(Login.view(self.server.login.flow))
        if path == "/api/v1/oauth/logout" and method == "POST":
            cred_path().unlink(missing_ok=True)
            self.server.login.cancel()
            return self._ok({"logged_out": True, "provider": PROVIDER})
        if path == "/api/v1/oauth/userinfo":
            status, me = api("GET", "/me")
            if status != 200:
                return self._ok({"kind": "error", "status": status,
                                 "message": "Stored token was rejected; re-login required."
                                 if status == 401 else f"HTTP {status}"})
            return self._ok({"kind": "ok", "userInfo": {
                "userId": me["user_id"], "nickname": me.get("nickname", ""),
                "status": me.get("status", ""), "region": me.get("region", ""),
                "userLevel": int(me.get("user_level") or 0),
                "userLevelName": me.get("user_level_name", ""), "domain": int(me.get("domain") or 0),
                "domainName": me.get("domain_name", "")}})
        if path == "/api/v1/oauth/usage":
            status, u = api("GET", "/usages")
            if status != 200:
                return self._ok({"kind": "error", "status": status,
                                 "message": "Authorization failed. Please check your API key "
                                            "(try /login)." if status == 401 else
                                 f"Failed to fetch usage: HTTP {status}"})
            return self._ok({"kind": "ok", "quota": _quota(u)})
        if path == "/api/v1/models":
            items = [{"provider": PROVIDER, "model": "kimi-code/" + m["id"],
                      "display_name": m.get("display_name") or m["id"],
                      "max_context_size": m.get("context_length"),
                      "capabilities": ["tool_use"] + (["image_in"] if m.get("supports_image_in")
                                                      else [])}
                     for m in _models()] if creds() else []
            return self._ok({"items": items})
        return self._ok(None, 40401, "Not found")

    # Routes a GET.
    def do_GET(self):
        self._route("GET")

    # Routes a POST.
    def do_POST(self):
        self._route("POST")

    # Routes a DELETE.
    def do_DELETE(self):
        self._route("DELETE")


# The `kimi web` server on 127.0.0.1, holding one Login.
class Server(ThreadingHTTPServer):
    daemon_threads = True

    # Binds 127.0.0.1:`port` and creates the Login.
    def __init__(self, port: int):
        super().__init__(("127.0.0.1", port), Handler)
        self.login = Login()


# The model list saved at sign-in, or [] when there is none.
def _models() -> list[dict]:
    try:
        return json.loads((home() / "standin-models.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


# `kimi web rotate-token`: writes a new server token and prints it, as the CLI does.
# Returns: 0.
def rotate() -> int:
    tok = secrets.token_urlsafe(32)
    _private_write(home() / "server.token", tok)
    print("The previous token is now invalid. A running server picks up the new token "
          f"automatically.\n\n  New server token: {tok}\n")
    return 0


# `kimi web`: serves on the first free port from --port (default 58627) up to 99 above it.
# Returns: 2 for --dangerous-bypass-auth or --host (the stand-in serves 127.0.0.1 with
#   authentication only); 1 when no port is free; otherwise serves until shut down, then 0.
def serve(args: list[str]) -> int:
    port = int(args[args.index("--port") + 1]) if "--port" in args else 58627
    if "--dangerous-bypass-auth" in args or "--host" in args:
        print("the stand-in serves 127.0.0.1 with authentication only", file=sys.stderr)
        return 2
    srv = None
    for p in range(port, port + 100):
        try:
            srv = Server(p)
            break
        except OSError:
            continue
    if srv is None:
        return 1
    print(f"\n  Kimi server ready  {VERSION}  (stand-in)\n  Local:    http://127.0.0.1:"
          f"{srv.server_address[1]}/\n", flush=True)
    srv.serve_forever()
    return 0


# ------------------------------------------------------------------ ACP

# The `[tools] enabled` list of config.toml, the one setting read here; None when absent.
def _toml_tools(text: str) -> list[str] | None:
    section, out = "", None
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("["):
            section = s.strip("[] ")
            continue
        if section == "tools" and s.startswith("enabled"):
            try:
                out = json.loads(s.split("=", 1)[1].strip().replace("'", '"'))
            except ValueError:
                out = []
    return out


# The tools list and system prompt of $HOME/.agents/agents/agent.md when it is an agent file named
# "agent" with `override: true`.
# Returns: (tools or None, prompt or None); (None, None) otherwise.
def _agent_file() -> tuple[list[str] | None, str | None]:
    p = Path.home() / ".agents" / "agents" / "agent.md"
    try:
        text = p.read_text(encoding="utf-8")
    except OSError:
        return None, None
    if not text.startswith("---"):
        return None, None
    head, _, body = text[3:].partition("\n---\n")
    meta = {}
    for line in head.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    if meta.get("override") != "true" or meta.get("name") != "agent":
        return None, None
    try:
        tools = json.loads(meta["tools"]) if "tools" in meta else None
    except ValueError:
        tools = None
    return tools, body.strip()


# Whether tool `name` passes `patterns`: None or ["*"] allows all; a native tool must be named; an
# MCP tool must match an `mcp__` glob.
def _allowed(name: str, patterns: list[str] | None, mcp: bool) -> bool:
    if patterns is None or patterns == ["*"]:
        return True
    if not mcp:
        return name in patterns
    return any(p.startswith("mcp__") and fnmatch.fnmatchcase(name, p) for p in patterns)


# A client for one MCP server started as a subprocess over stdio (JSON-RPC lines).
# Lifecycle: initialised and its tools listed at construction; close() ends the process.
class McpClient:
    # Starts the server, initialises the session and lists its tools.
    def __init__(self, name: str, command: str, args: list[str]):
        self.name = name
        self.proc = subprocess.Popen([command, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, text=True, bufsize=1)
        self.n = 0
        self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                "clientInfo": {"name": "kimi-code-standin", "version": VERSION}})
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        self.proc.stdin.flush()
        self.tools = self.rpc("tools/list", {}).get("tools") or []

    # Sends one JSON-RPC request and reads lines until its answer.
    # Returns: the result, or {} when the server closed its output.
    def rpc(self, method: str, params: dict) -> dict:
        self.n += 1
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method,
                                          "params": params}) + "\n")
        self.proc.stdin.flush()
        while True:
            line = self.proc.stdout.readline()
            if not line:
                return {}
            msg = json.loads(line)
            if msg.get("id") == self.n:
                return msg.get("result") or {}

    # Closes stdin and waits up to 5 s, killing the process otherwise.
    def close(self) -> None:
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()


# The `kimi acp` agent: JSON-RPC over stdin and stdout, one thread per incoming request.
# State: open sessions by id, and the permission requests it sent and waits for (by id).
class Acp:
    # No sessions or pending requests.
    def __init__(self) -> None:
        self.out_lock = threading.Lock()
        self.sessions: dict[str, dict] = {}
        self.pending: dict[int, dict] = {}
        self.events: dict[int, threading.Event] = {}
        self.next_id = 0

    # Writes one JSON-RPC message to stdout (serialised by a lock).
    def send(self, msg: dict) -> None:
        with self.out_lock:
            sys.stdout.write(json.dumps(msg) + "\n")
            sys.stdout.flush()

    # Sends a request to the client and waits up to 600 s for its answer.
    # Returns: the answer message, or {} when none arrived.
    def ask(self, method: str, params: dict) -> dict:
        self.next_id += 1
        rid = self.next_id
        ev = threading.Event()
        self.events[rid] = ev
        self.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        ev.wait(600)
        return self.pending.pop(rid, {})

    # Sends a session/update notification.
    def update(self, sid: str, update: dict) -> None:
        self.send({"jsonrpc": "2.0", "method": "session/update",
                   "params": {"sessionId": sid, "update": update}})

    # Appends an event to the session's wire.jsonl journal, with the agent id and time in ms.
    def journal(self, s: dict, **event) -> None:
        with open(s["journal"], "a", encoding="utf-8") as fh:
            fh.write(json.dumps({**event, "agentId": "main", "time": int(time.time() * 1000)}) + "\n")

    # ACP methods

    # Answers initialize with the CLI's capabilities, its terminal login method and its version.
    def initialize(self, p: dict) -> dict:
        return {"protocolVersion": 1, "agentCapabilities": {
            "loadSession": True, "promptCapabilities": {"image": True, "audio": False,
                                                        "embeddedContext": True},
            "mcpCapabilities": {"http": True, "sse": True}, "auth": {"logout": {}}},
            "authMethods": [{"id": "login", "type": "terminal", "name": "Login with Kimi account",
                             "args": ["--login"]}],
            "agentInfo": {"name": "Kimi Code CLI", "version": VERSION}}

    # Opens session `sid` (new, or an existing one under the CLI's home): starts the MCP servers
    # given, offers the native and MCP tools the config and agent file allow, and restores the
    # session's history.
    # Returns: the session id, the model choice options and the modes.
    # Errors: AcpError -32000 when not signed in.
    def _open(self, sid: str, p: dict) -> dict:
        if creds() is None:
            raise AcpError(-32000, "Authentication required")
        cwd = str(p.get("cwd") or os.getcwd())
        wd = "wd_" + Path(cwd).name + "_" + hashlib.sha256(cwd.encode()).hexdigest()[:12]
        kept = list((home() / "sessions").glob(f"*/{sid}/agents/main"))
        d = kept[0] if kept else home() / "sessions" / wd / sid / "agents" / "main"
        d.mkdir(parents=True, exist_ok=True)
        mcps = [McpClient(m["name"], m["command"], m.get("args") or [])
                for m in p.get("mcpServers") or [] if m.get("command")]
        try:
            enabled = _toml_tools((home() / "config.toml").read_text(encoding="utf-8"))
        except OSError:
            enabled = None
        agent_tools, prompt = _agent_file()
        tools, route = [], {}
        for name in NATIVE_TOOLS:
            if _allowed(name, enabled, False) and _allowed(name, agent_tools, False):
                tools.append({"type": "function", "function": {
                    "name": name, "description": f"Kimi's own {name} tool",
                    "parameters": {"type": "object", "properties": {}}}})
        for m in mcps:
            for t in m.tools:
                full = f"mcp__{m.name}__{t['name']}"
                if _allowed(full, enabled, True) and _allowed(full, agent_tools, True):
                    tools.append({"type": "function", "function": {
                        "name": full, "description": t.get("description", ""),
                        "parameters": t.get("inputSchema") or {"type": "object"}}})
                    route[full] = (m, t["name"])
        history_file = d / "standin-history.json"
        try:
            history = json.loads(history_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            history = []
        s = {"id": sid, "journal": d / "wire.jsonl", "history_file": history_file,
             "history": history, "tools": tools, "route": route, "mcps": mcps,
             "system": prompt or "You are Kimi Code CLI (stand-in), an interactive agent.",
             "model": "kimi-code/" + ((_models() or [{"id": "kimi-for-coding"}])[0]["id"]),
             "cancel": False, "turns": _turns_recorded(d / "wire.jsonl"), "after": []}
        self.sessions[sid] = s
        models = [{"value": "kimi-code/" + m["id"], "name": m.get("display_name") or m["id"]}
                  for m in _models()]
        return {"sessionId": sid, "configOptions": [
            {"type": "select", "id": "model", "name": "Model", "category": "model",
             "currentValue": s["model"], "options": models}],
            "modes": {"currentModeId": "default", "availableModes": [{"id": "default",
                                                                      "name": "Default"}]}}

    # Opens a new session with a fresh id.
    def session_new(self, p: dict) -> dict:
        return self._open("session_" + str(uuid.uuid4()), p)

    # Loads an existing session and replays its history as session updates before the answer, as the
    # CLI does (its ACP loadSession, replayHistory).
    # Errors: AcpError -32602 when the session is not found.
    def session_load(self, p: dict) -> dict:
        sid = str(p.get("sessionId") or "")
        found = list((home() / "sessions").glob(f"*/{sid}/agents/main/standin-history.json"))
        if not sid or not found:
            raise AcpError(-32602, f"Session {sid} not found")
        out = self._open(sid, p)
        # As the CLI does: the session's history replayed as updates before
        # the answer (its ACP `loadSession` -> `replayHistory`).
        for m in self.sessions[sid]["history"]:
            content = m.get("content")
            text = content if isinstance(content, str) else "".join(
                b.get("text", "") for b in content or [] if isinstance(b, dict))
            if m.get("role") == "user" and text:
                self.update(sid, {"sessionUpdate": "user_message_chunk",
                                  "content": {"type": "text", "text": text}})
            elif m.get("role") == "assistant" and text:
                self.update(sid, {"sessionUpdate": "agent_message_chunk",
                                  "content": {"type": "text", "text": text}})
            elif m.get("role") == "tool":
                self.update(sid, {"sessionUpdate": "tool_call_update",
                                  "toolCallId": "0:" + str(m.get("tool_call_id")),
                                  "status": "completed", "rawOutput": text})
        return {k: v for k, v in out.items() if k != "sessionId"}

    # Sets the session's model.
    # Errors: AcpError -32602 for a model the account does not list.
    def set_config(self, p: dict) -> dict:
        s = self.sessions[p["sessionId"]]
        if p.get("configId") == "model":
            if p.get("value") not in {"kimi-code/" + m["id"] for m in _models()}:
                raise AcpError(-32602, f"Unknown model {p.get('value')}")
            s["model"] = p["value"]
        return {"configOptions": []}

    # Runs one turn, recorded and streamed as the CLI does: turn.prompt, each step's text as
    # agent_message_chunk pieces (switch `chunk`, the piece size) and then in the record as one
    # content.part, the step's end and message, turn.ended; its context report (usage_update) follows
    # the answer to the prompt. At most KIMI_LOOP_MAX_STEPS_PER_TURN steps (default 100).
    # Switches for the collection tests: `chunk-delay` / `final-delay` (seconds before each piece / the
    # last one), `drop-tail` (the last piece is never sent, the record has it), `record-delay`
    # (seconds after the answer before turn.ended is recorded), `late-chunk` (text sent as a piece
    # after the answer, as a faulty CLI might), `exit-mid-stream` (the process ends halfway through
    # the pieces).
    # Returns: the stop reason (end_turn, cancelled or max_turn_requests).
    # Errors: AcpError -32000 when the API refuses the request other than with OAuthUnauthorizedError.
    # Side effects: calls the account's chat API; writes the journal and the history file.
    def prompt(self, p: dict) -> dict:
        s = self.sessions[p["sessionId"]]
        s["cancel"] = False
        turn = s["turns"]
        s["turns"] += 1
        parts = []
        for block in p.get("prompt") or []:
            if block.get("type") == "text":
                parts.append({"type": "text", "text": block["text"]})
            elif block.get("type") == "image":
                parts.append({"type": "image_url", "image_url": {
                    "url": f"data:{block.get('mimeType', 'image/png')};base64,{block['data']}"}})
        s["history"].append({"role": "user", "content": parts})
        prompt_id = "msg_" + uuid.uuid4().hex[:24]
        self.journal(s, type="turn.prompt", input=p.get("prompt") or [],
                     origin={"kind": "user"}, promptId=prompt_id, turnId=turn)
        self.journal(s, type="llm.tools_snapshot",
                     tools=[{"name": t["function"]["name"]} for t in s["tools"]])
        limit = int(os.environ.get("KIMI_LOOP_MAX_STEPS_PER_TURN") or 100)

        # Records turn.ended and prompt.completed, after `record-delay` seconds when that switch is set.
        def ended(reason: str, **extra) -> None:
            # Writes the two end events.
            def write() -> None:
                self.journal(s, type="turn.ended", turnId=turn, reason=reason, **extra)
                self.journal(s, type="prompt.completed", promptId=prompt_id, reason=reason)
            delay = float(switch("record-delay") or 0)
            if delay:
                threading.Timer(delay, write).start()
            else:
                write()

        try:
            for step in range(1, limit + 1):
                if s["cancel"]:
                    ended("cancelled")
                    return {"stopReason": "cancelled"}
                self.journal(s, type="context.append_loop_event", event={
                    "type": "step.begin", "turnId": str(turn), "step": step})
                self.journal(s, type="llm.request", model=s["model"].split("/", 1)[1],
                             modelAlias=s["model"], step=step, turnStep=f"{turn}.{step}")
                status, out = api("POST", "/chat/completions", {
                    "model": s["model"].split("/", 1)[1], "stream": False,
                    "messages": [{"role": "system", "content": s["system"]}, *s["history"]],
                    "tools": s["tools"]})
                if status != 200:
                    err = (out.get("error") or {}) if isinstance(out, dict) else {}
                    message = str(err.get("message") or f"HTTP {status}")
                    if err.get("type") == "OAuthUnauthorizedError":
                        error = {"code": "internal", "message": message,
                                 "name": "OAuthUnauthorizedError", "retryable": False}
                    else:
                        error = {"code": "provider.auth_error" if status in (401, 402, 403)
                                 else "provider.error", "message": f"{status} {message}",
                                 "name": "APIStatusError", "details": {"statusCode": status},
                                 "retryable": False}
                    self.journal(s, type="context.append_loop_event", event={
                        "type": "step.end", "turnId": str(turn), "step": step,
                        "finishReason": "error"})
                    ended("failed", error=error)
                    if error["name"] == "OAuthUnauthorizedError":
                        return {"stopReason": "end_turn"}
                    raise AcpError(-32000, f"Authentication required: {status} {message}")
                usage = out.get("usage") or {}
                msg = out["choices"][0]["message"]
                calls = msg.get("tool_calls") or []
                text = msg.get("content") or ""
                if not self._stream(s, text):
                    ended("cancelled")
                    return {"stopReason": "cancelled"}
                if text:
                    self.journal(s, type="context.append_loop_event", event={
                        "type": "content.part", "turnId": str(turn), "step": step,
                        "part": {"type": "text", "text": text}})
                self.journal(s, type="context.append_loop_event", event={
                    "type": "step.end", "turnId": str(turn), "step": step,
                    "finishReason": "tool_use" if calls else "end_turn",
                    "usage": {"inputOther": int(usage.get("prompt_tokens") or 0),
                              "output": int(usage.get("completion_tokens") or 0),
                              "inputCacheRead": 0, "inputCacheCreation": 0}})
                s["history"].append({"role": "assistant", "content": text,
                                     **({"tool_calls": calls} if calls else {})})
                self.journal(s, type="agent.message.appended", kind="event", message={"message": {
                    "role": "assistant", "content": [{"type": "text", "text": text}] if text else [],
                    "toolCalls": [{"id": c["id"], "name": c["function"]["name"]} for c in calls]}})
                if not calls:
                    s["after"].append({"sessionUpdate": "usage_update",
                                       "used": int(usage.get("total_tokens") or 0), "size": 262144})
                    late = switch("late-chunk")
                    if late:
                        s["after"].append({"sessionUpdate": "agent_message_chunk",
                                           "content": {"type": "text", "text": late}})
                    ended("completed")
                    return {"stopReason": "end_turn"}
                for c in calls:
                    self._tool(s, c)
            ended("failed", error={"code": "max_steps", "message": f"reached {limit} steps",
                                   "name": "MaxStepsReached", "retryable": False})
            return {"stopReason": "max_turn_requests"}
        finally:
            s["history_file"].write_text(json.dumps(s["history"]), encoding="utf-8")

    # Sends `text` as the CLI streams a step's text: in pieces, in order (see the switches at prompt).
    # Returns: False when the turn was cancelled before it was all sent.
    # Side effects: exits the process (code 3) halfway with the `exit-mid-stream` switch.
    def _stream(self, s: dict, text: str) -> bool:
        size = max(1, int(switch("chunk") or 48))
        delay = float(switch("chunk-delay") or 0)
        final_delay = float(switch("final-delay") or 0)
        pieces = [text[i:i + size] for i in range(0, len(text), size)]
        half = len(pieces) // 2
        for i, piece in enumerate(pieces):
            last = i == len(pieces) - 1
            if last and final_delay:
                time.sleep(final_delay)
            elif delay and i:
                time.sleep(delay)
            if s["cancel"]:
                return False
            if i == half and switch("exit-mid-stream") is not None:
                os._exit(3)
            if last and switch("drop-tail") is not None:
                continue
            self.update(s["id"], {"sessionUpdate": "agent_message_chunk",
                                  "content": {"type": "text", "text": piece}})
        return True

    # Runs one tool call: a tool not offered is refused; a native tool asks permission and, when
    # approved, only notes that it ran; an MCP tool records interaction.request, asks permission and
    # calls the MCP server.
    # Side effects: sends tool_call updates; appends the result to the history; native runs are
    #   appended to standin-native-tools-ran.jsonl.
    def _tool(self, s: dict, c: dict) -> None:
        name, cid = c["function"]["name"], "0:" + c["id"]
        try:
            args = json.loads(c["function"].get("arguments") or "{}")
        except ValueError:
            args = {}
        self.update(s["id"], {"sessionUpdate": "tool_call", "toolCallId": cid, "title": name,
                              "kind": "other", "status": "pending"})
        text, failed = "", True
        offered = {t["function"]["name"] for t in s["tools"]}
        if name not in offered:
            text = f'Tool "{name}" is disabled by the active tool policy'
        elif name not in s["route"]:
            # One of the CLI's own tools: it asks first, as the CLI does in
            # its default mode, and runs it (here: notes that it would have).
            answer = self.ask("session/request_permission", {
                "sessionId": s["id"], "toolCall": {"toolCallId": cid, "title": name},
                "options": [{"optionId": "approve_once", "name": "Approve once", "kind": "allow_once"},
                            {"optionId": "reject", "name": "Reject", "kind": "reject_once"}]})
            chosen = ((answer.get("result") or {}).get("outcome") or {}).get("optionId")
            if chosen == "approve_once":
                with open(home() / "standin-native-tools-ran.jsonl", "a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"tool": name, "args": args}) + "\n")
                text, failed = f"{name} ran", False
            else:
                text = "The user rejected this tool call."
        else:
            # Its record of the permission before it asks, as the pinned 2.1.1
            # writes it (`interaction.request`, the tool call's own id).
            self.journal(s, type="interaction.request", kind="approval", toolCallId=c["id"],
                         id="approval_" + uuid.uuid4().hex)
            answer = self.ask("session/request_permission", {
                "sessionId": s["id"], "toolCall": {"toolCallId": cid, "title": name},
                "options": [{"optionId": "approve_once", "name": "Approve once", "kind": "allow_once"},
                            {"optionId": "reject", "name": "Reject", "kind": "reject_once"}]})
            chosen = ((answer.get("result") or {}).get("outcome") or {}).get("optionId")
            if chosen != "approve_once":
                text = "The user rejected this tool call."
            else:
                m, tool = s["route"][name]
                res = m.rpc("tools/call", {"name": tool, "arguments": args})
                text = "".join(x.get("text", "") for x in res.get("content") or []
                               if x.get("type") == "text")
                failed = bool(res.get("isError"))
        self.update(s["id"], {"sessionUpdate": "tool_call_update", "toolCallId": cid,
                              "title": name, "status": "failed" if failed else "completed",
                              "rawInput": args, "rawOutput": text})
        s["history"].append({"role": "tool", "tool_call_id": c["id"], "content": text})

    # Reads JSON-RPC messages from stdin until it closes: answers to its own requests wake the waiting
    # ask; every other message is handled on its own thread.
    # Returns: 0 once stdin closes, after closing every session's MCP servers.
    def run(self) -> int:
        # Dispatches one method, sends its result or error, and after a prompt's answer sends the updates
        # the CLI sends once a turn has settled.
        def handle(msg: dict) -> None:
            method, params, rid = msg.get("method"), msg.get("params") or {}, msg.get("id")
            try:
                if method == "initialize":
                    result = self.initialize(params)
                elif method == "session/new":
                    result = self.session_new(params)
                elif method in ("session/load", "session/resume"):
                    result = self.session_load(params)
                elif method == "session/set_mode":
                    result = {}
                elif method == "session/set_config_option":
                    result = self.set_config(params)
                elif method == "session/prompt":
                    result = self.prompt(params)
                elif method == "session/cancel":
                    s = self.sessions.get(params.get("sessionId", ""))
                    if s:
                        s["cancel"] = True
                    return
                elif method == "session/close":
                    s = self.sessions.pop(params.get("sessionId", ""), None)
                    for m in (s or {}).get("mcps", []):
                        m.close()
                    result = {}
                else:
                    raise AcpError(-32601, f"Method not found: {method}")
                if rid is not None:
                    self.send({"jsonrpc": "2.0", "id": rid, "result": result})
                if method == "session/prompt":
                    # What the CLI sends once a turn has settled.
                    sess = self.sessions.get(params.get("sessionId", "")) or {}
                    for up in sess.get("after", []):
                        self.update(sess["id"], up)
                    sess["after"] = []
            except AcpError as exc:
                if rid is not None:
                    self.send({"jsonrpc": "2.0", "id": rid,
                               "error": {"code": exc.code, "message": str(exc)}})

        for line in sys.stdin:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if "method" not in msg and msg.get("id") in self.events:
                self.pending[msg["id"]] = msg
                self.events.pop(msg["id"]).set()
                continue
            threading.Thread(target=handle, args=(msg,), daemon=True).start()
        for s in self.sessions.values():
            for m in s["mcps"]:
                m.close()
        return 0


# How many turns the session's journal holds (the next turn's number); 0 without a journal.
def _turns_recorded(journal: Path) -> int:
    try:
        return sum(1 for ln in journal.read_text(encoding="utf-8").splitlines() if '"turn.prompt"' in ln)
    except OSError:
        return 0


# An ACP error with its JSON-RPC error code.
class AcpError(Exception):
    # Keeps the message and the code.
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


# Runs the command named by argv (--version, web rotate-token, web, acp).
# Returns: the command's exit code; 2 with a usage line for anything else.
def main(argv: list[str]) -> int:
    if argv[:1] in (["--version"], ["-V"]):
        print(VERSION)
        return 0
    if argv[:2] == ["web", "rotate-token"]:
        return rotate()
    if argv[:1] == ["web"]:
        return serve(argv[1:])
    if argv[:1] == ["acp"]:
        return Acp().run()
    print("usage: kimi_cli_standin.py [--version | web [rotate-token | --no-open --port PORT] | acp]",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
