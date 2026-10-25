# tests/support/provider_standin.py
# Purpose: A local stand-in for the Anthropic and OpenAI APIs: model lists for the access check and inference endpoints.
# Used by: tests/support/standin.py, tests/support/chain_world.py, tests/support/journey_world.py,
#   tests/execution/test_chain_execution.py, tests/providers/test_api_credentials.py and 37 other
#   test modules.
# For the free access check (harness.runtime.provider_keys.check) and for the inference endpoints a
# run's roles send to. Accepts one key per provider (GOOD), rejects any other with the provider's
# own error shape, and can be switched (`down`) to answer the model list (GET) with 503 to stand
# for an outage (inference requests are not affected). Serves only
# loopback.
# Inference: `POST /v1/messages` (Anthropic Messages) and `POST /v1/responses` (OpenAI Responses),
# answered by `script(provider, body, n)` with one of `{"tool": name, "args": {...}}`,
# `{"text": "..."}` or `{"status": 429, "error": {...}, "headers": {...}}`.

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GOOD = {"anthropic": "sk-ant-standin-accepted-key-0001", "openai": "sk-standin-accepted-key-0002"}
# What each stand-in account lists at /v1/models: the models the tests' default chains name
# (tests/support/standin.py save_profiles, the Dependency check's Sonnet 4.6 among them, and
# the Agent profiles tests' GPT-5.6 Sol and Luna: six models, enough for a full chain of a
# primary and five backups), so a model list read again (Agent profiles reads the
# connections that are due when it opens) never makes one "not listed". Other catalogue
# models stay unlisted, as on an account without access to them.
MODELS = {"anthropic": ["claude-opus-5", "claude-sonnet-5", "claude-sonnet-4-6"],
          "openai": ["gpt-5.6-terra", "gpt-5.6-sol", "gpt-5.6-luna"]}


# The stand-in's request handler; a request with x-api-key is Anthropic's, any other OpenAI's.
class _Handler(BaseHTTPRequestHandler):
    server: _Server

    # Silences the default request log.
    def log_message(self, *a):
        return

    # Sends `body` as JSON with `code` and extra headers.
    def _reply(self, code: int, body: dict, headers: dict | None = None) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    # Which provider the request speaks for, and whether its key is the one accepted.
    def _who(self) -> tuple[str, bool]:
        if "x-api-key" in self.headers:
            return "anthropic", self.headers["x-api-key"] == GOOD["anthropic"]
        return "openai", self.headers.get("Authorization", "") == "Bearer " + GOOD["openai"]

    # Answers 401 in the provider's own shape for a wrong key.
    def _refuse(self, provider: str) -> None:
        if provider == "anthropic":
            return self._reply(401, {"type": "error", "error": {
                "type": "authentication_error", "message": "invalid x-api-key"}})
        return self._reply(401, {"error": {"code": "invalid_api_key",
                                           "message": "Incorrect API key provided"}})

    # Checks the account identifiers a provider documents as headers, as the provider does, when the
    # stand-in is told what the account has (`orgs`, `project`, `workspaces`): OpenAI's
    # OpenAI-Organization and OpenAI-Project, Anthropic's anthropic-workspace-id (required for a key not
    # scoped to one workspace: `identity_key`).
    # Returns: (status, body) in the provider's shape, or None when the request passes.
    def _identity_refusal(self, provider: str) -> tuple[int, dict] | None:
        srv = self.server
        if provider == "openai":
            org = self.headers.get("OpenAI-Organization")
            if org and srv.orgs is not None and org not in srv.orgs:
                return 401, {"error": {"message": f"No such organization: {org}.",
                                       "type": "invalid_request_error", "param": None,
                                       "code": "invalid_organization"}}
            proj = self.headers.get("OpenAI-Project")
            if proj and srv.project is not None and proj != srv.project:
                return 401, {"error": {"message": "OpenAI-Project header should match project "
                                                  "for API key",
                                       "type": "invalid_request_error", "param": None,
                                       "code": "mismatched_project"}}
            return None
        ws = self.headers.get("anthropic-workspace-id")
        if srv.identity_key and not ws:
            return 400, {"type": "error", "error": {
                "type": "invalid_request_error",
                "message": "anthropic-workspace-id is required when authenticating with an "
                           "identity-linked API key; send the id of the workspace this "
                           "request acts in."}}
        if ws and srv.workspaces is not None and ws not in srv.workspaces:
            return 404, {"type": "error", "error": {"type": "not_found_error",
                                                    "message": f"Workspace `{ws}` not found."}}
        return None

    # Records the request; answers 503 when down, the model list for /v1/models with an accepted key
    # (or the refusal), else 404.
    def do_GET(self):
        self.server.seen.append({"path": self.path, "headers": dict(self.headers)})
        if self.server.down:
            return self._reply(503, {"error": {"type": "overloaded_error"}})
        if self.path == "/v1/models" and ("x-api-key" in self.headers or self.headers.get(
                "Authorization", "").startswith("Bearer ")):
            provider, ok = self._who()
            refused = self._identity_refusal(provider) if ok else None
            if refused:
                return self._reply(*refused)
            if ok:
                return self._reply(200, {"data": [{"id": m}
                                                  for m in self.server.models[provider]]})
            return self._refuse(provider)
        return self._reply(404, {"error": "not found"})

    # Records the request (credential headers left out) and answers an inference request: 404 for other
    # paths, the refusal for a wrong key or identifier, then the scripted reply (after `delay`) in the
    # provider's shape, or its scripted error status.
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        provider, ok = self._who()
        with self.server.lock:
            n = len(self.server.posts)
            self.server.posts.append({"path": self.path, "provider": provider, "body": body,
                                      "headers": {k.lower(): v for k, v in self.headers.items()
                                                  if k.lower() not in ("x-api-key",
                                                                       "authorization")}})
        if self.path not in ("/v1/messages", "/v1/responses"):
            return self._reply(404, {"error": "not found"})
        if not ok:
            return self._refuse(provider)
        refused = self._identity_refusal(provider)
        if refused:
            return self._reply(*refused)
        if self.server.delay:
            time.sleep(self.server.delay)
        reply = self.server.script(provider, body, n) if self.server.script else {"text": "ok"}
        if "status" in reply:
            return self._reply(int(reply["status"]), reply.get("error") or {},
                               reply.get("headers") or {})
        out = (_anthropic if provider == "anthropic" else _openai)(body.get("model", ""), reply, n)
        return self._reply(200, out)


# A Messages response for `reply` (a tool_use block or text) with its usage.
def _anthropic(model: str, reply: dict, n: int) -> dict:
    content = ([{"type": "tool_use", "id": f"toolu_{n}", "name": reply["tool"],
                 "input": reply.get("args") or {}}]
               if reply.get("tool") else [{"type": "text", "text": reply.get("text", "")}])
    usage = reply.get("usage") or {"input_tokens": 1200, "output_tokens": 60}
    return {"id": f"msg_{n}", "type": "message", "role": "assistant", "model": model,
            "content": content, "stop_reason": "tool_use" if reply.get("tool") else "end_turn",
            "stop_sequence": None, "usage": usage}


# A Responses response for `reply` (a function_call or a message) with its usage and total.
def _openai(model: str, reply: dict, n: int) -> dict:
    output = ([{"type": "function_call", "id": f"fc_{n}", "call_id": f"call_{n}",
                "name": reply["tool"], "arguments": json.dumps(reply.get("args") or {}),
                "status": "completed"}]
              if reply.get("tool") else
              [{"type": "message", "id": f"msg_{n}", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": reply.get("text", ""),
                             "annotations": []}]}])
    u = reply.get("usage") or {"input_tokens": 1200, "output_tokens": 60}
    return {"id": f"resp_{n}", "object": "response", "created_at": int(time.time()),
            "status": "completed", "model": model, "output": output,
            "usage": {**u, "total_tokens": u["input_tokens"] + u["output_tokens"]}}


# The error answers the providers document (or give, where their current
# reference names the code only), as `script` replies: `{"status", "error",
# "headers"}`. Sources: the providers' API documentation.
DOCUMENTED = {
    "openai_bad_key": {"status": 401, "error": {"error": {
        "message": "Incorrect API key provided: sk-...0002.", "type": "invalid_request_error",
        "param": None, "code": "invalid_api_key"}}},
    "openai_no_credits": {"status": 429, "error": {"error": {
        "message": "Your organization has no prepaid credits remaining.",
        "type": "insufficient_quota", "param": None, "code": "credit_balance_exhausted"}}},
    "openai_quota": {"status": 429, "error": {"error": {
        "message": "You exceeded your current quota, please check your plan and billing "
                   "details.", "type": "insufficient_quota", "param": None,
        "code": "insufficient_quota"}}},
    "openai_spend_limit": {"status": 429, "error": {"error": {
        "message": "Your project has reached its spend limit.", "type": "insufficient_quota",
        "param": None, "code": "project_spend_limit_exceeded"}}},
    "openai_rate": {"status": 429, "error": {"error": {
        "message": "Rate limit reached for requests", "type": "requests", "param": None,
        "code": "rate_limit_exceeded"}},
        "headers": {"x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "20s"}},
    "openai_model": {"status": 404, "error": {"error": {
        "message": "The model `gpt-x` does not exist or you do not have access to it.",
        "type": "invalid_request_error", "param": None, "code": "model_not_found"}}},
    "openai_verify": {"status": 403, "error": {"error": {
        "message": "Your organization must be verified to use the model `gpt-x`.",
        "type": "invalid_request_error", "param": None, "code": None}}},
    "openai_country": {"status": 403, "error": {"error": {
        "message": "Country, region, or territory not supported", "type": "request_forbidden",
        "param": None, "code": "unsupported_country_region_territory"}}},
    "anthropic_bad_key": {"status": 401, "error": {"type": "error", "error": {
        "type": "authentication_error", "message": "invalid x-api-key"}}},
    "anthropic_credit": {"status": 400, "error": {"type": "error", "error": {
        "type": "invalid_request_error",
        "message": "Your credit balance is too low to access the Anthropic API. Please go to "
                   "Plans & Billing to upgrade or purchase credits."}}},
    "anthropic_billing": {"status": 402, "error": {"type": "error", "error": {
        "type": "billing_error", "message": "There's an issue with your billing."}}},
    "anthropic_own_limit": {"status": 400, "error": {"type": "error", "error": {
        "type": "invalid_request_error",
        "message": "You have reached your specified API usage limits. You will regain access "
                   "on 2026-11-01 at 00:00 UTC."}}},
    "anthropic_spend_cap": {"status": 429, "error": {"type": "error", "error": {
        "type": "rate_limit_error", "message": "Monthly spend limit reached for your tier.",
        "details": {"error_code": "enforced_spend_limit_reached"}}}},
    "anthropic_rate": {"status": 429, "error": {"type": "error", "error": {
        "type": "rate_limit_error", "message": "Number of request tokens has exceeded your "
                                               "per-minute rate limit"}},
        "headers": {"retry-after": "30"}},
    "anthropic_model": {"status": 404, "error": {"type": "error", "error": {
        "type": "not_found_error", "message": "model: claude-x"}}},
    "anthropic_permission": {"status": 403, "error": {"type": "error", "error": {
        "type": "permission_error", "message": "Your API key does not have permission to use "
                                               "the specified resource."}}},
    "anthropic_overloaded": {"status": 529, "error": {"type": "error", "error": {
        "type": "overloaded_error", "message": "Overloaded"}}},
}


# The stand-in server on 127.0.0.1 (a free port).
# State: requests seen (GET) and posts (POST, guarded by `lock`), the models listed, `script`,
#   `delay`, `down`, and the account identifiers checked (None: not checked).
class _Server(ThreadingHTTPServer):
    daemon_threads = True
    down = False

    # Binds a free port with the default models and no script.
    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.seen: list[dict] = []
        self.posts: list[dict] = []
        self.lock = threading.Lock()
        self.models = {k: list(v) for k, v in MODELS.items()}
        self.script = None
        self.delay = 0.0
        # What the account has, for the identifier headers (None: not checked).
        self.orgs: set[str] | None = None
        self.project: str | None = None
        self.workspaces: set[str] | None = None
        self.identity_key = False

    # The server's base URL.
    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    # What the egress proxy's UPSTREAM becomes for the two APIs.
    def upstream(self) -> dict[str, str]:
        return {"anthropic": self.base, "openai": self.base + "/v1"}


# Starts a stand-in serving on a daemon thread.
# Returns: the server.
def start() -> _Server:
    srv = _Server()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


# The JSON endpoint map (anthropic and openai at this stand-in) for HASKAP_PROVIDER_ENDPOINTS.
def endpoints(srv: _Server) -> str:
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    return json.dumps({"anthropic": base, "openai": base})
