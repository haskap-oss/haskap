# tests/support/chain_world.py
# Purpose: The provider API stand-ins the connection and limit tests share: the Anthropic and
#   OpenAI APIs (Apis), the Kimi Platform (KimiApi) and the providers' own error answers.
# Used by: tests/providers/test_connection_switch.py, tests/providers/test_api_key_refusals_kept.py,
#   tests/journeys/test_recommendation_journey.py,
#   tests/spending/test_disabled_routes_not_dispatched.py.
# Only the providers are stand-ins: the Kimi Platform (tests/support/kimi_standin.py) and the
# Anthropic and OpenAI APIs (tests/support/provider_standin.py). Apis and KimiApi only put the
# keys their stand-ins accept in this process's credential store (credentials._SECRETS), which
# the egress proxy sends.

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
APPROACHES = [{"id": f"A{i}", "overview": f"approach {i}", "tradeoffs": "t", "risks": ""}
              for i in (1, 2, 3)]
FINISH_RESEARCH = {"message": "three approaches", "approaches": APPROACHES}


# The Anthropic and OpenAI APIs on one loopback stand-in, reached through the egress proxy.
# State: `replies` (for each provider, steps answered one per request in order), `fail` (an error
#   answered to every request of a provider or of one of its models, "anthropic/claude-x"), then
#   `default` for every later request.
class Apis:
    # Starts the provider stand-in, points the proxy's anthropic and openai routes at it and puts the
    # keys it accepts in the process's credential store, for the test's lifetime.
    def __init__(self, monkeypatch):
        from harness.runtime import credentials
        from harness.runtime import proxy as proxy_mod
        from tests.support import provider_standin

        self.srv = provider_standin.start()
        for route in ("anthropic", "openai"):
            monkeypatch.setitem(proxy_mod.UPSTREAM, route, self.srv.upstream()[route])
            monkeypatch.setitem(credentials._SECRETS,
                                {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}[route],
                                provider_standin.GOOD[route])
        self.replies: dict[str, list] = {"anthropic": [], "openai": []}
        # An error a provider (or one of its models: `"anthropic/claude-x"`)
        # answers every request with: a client library retries a 429 or a 5xx
        # on its own, so a failure that must persist through those retries is
        # not a one-off reply.
        self.fail: dict[str, dict] = {}
        self.default: dict[str, dict] = {
            "anthropic": {"tool": "finish", "args": FINISH_RESEARCH},
            "openai": {"tool": "finish", "args": FINISH_RESEARCH}}
        self.srv.script = self._script

    # The stand-in's answer for request `n` of `provider`: the next queued reply, else a standing
    # failure for the model or provider, else the default.
    def _script(self, provider, body, n):
        queue = self.replies[provider]
        if queue:
            return queue.pop(0)
        for key in (f"{provider}/{body.get('model')}", provider):
            if key in self.fail:
                return self.fail[key]
        return self.default[provider]

    # The Messages and Responses requests that arrived, optionally for one provider.
    def posts(self, provider: str | None = None) -> list[dict]:
        return [p for p in self.srv.posts if provider in (None, p["provider"])
                and p["path"] in ("/v1/messages", "/v1/responses")]

    # Stops the stand-in.
    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


# The Kimi Platform on a loopback stand-in, reached through the egress proxy: `replies` one per
# request in order, then `default` for every later one (a refusal that must outlast the client
# library's own retries is a `default`). `posts` are the chat requests that arrived.
class KimiApi:
    # Starts the Kimi stand-in, points the proxy's kimi route at it and puts the platform key in the
    # process's credential store, for the test's lifetime.
    def __init__(self, monkeypatch):
        from harness.runtime import credentials
        from harness.runtime import proxy as proxy_mod
        from tests.support import kimi_standin

        self.srv = kimi_standin.start()
        self.key = kimi_standin.PLATFORM_KEY
        monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi", self.srv.base + "/v1")
        monkeypatch.setitem(credentials._SECRETS, "KIMI_API_KEY", self.key)
        self.replies: list[dict] = []
        self.default: dict = {"tool_call": ("finish", FINISH_RESEARCH)}
        self.srv.script = self._script

    # The next queued reply, else the default.
    def _script(self, body):
        return self.replies.pop(0) if self.replies else self.default

    # The chat completion requests that arrived.
    @property
    def posts(self) -> list[dict]:
        return [p for p in self.srv.seen
                if p["method"] == "POST" and p["path"] == "/v1/chat/completions"]

    # Stops the stand-in.
    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


# The Kimi Platform's own answer for a balance that is used up (HTTP 429).
def kimi_balance() -> dict:
    return {"status": 429, "error": {"type": "exceeded_current_quota_error",
                                     "message": "Your account is suspended due to insufficient "
                                                "balance"}}


# The Kimi Platform's answer for a refused key (HTTP 401).
def kimi_key_refused() -> dict:
    return {"status": 401, "error": {"type": "invalid_authentication_error",
                                     "message": "Invalid Authentication"}}


# The Anthropic API's own answer for an overloaded service (HTTP 529).
def overloaded() -> dict:
    return {"status": 529, "error": {"type": "error", "error": {
        "type": "overloaded_error", "message": "Overloaded"}}}


# The Anthropic API's answer for a credit balance that is too low (HTTP 400).
def credit_balance_low() -> dict:
    return {"status": 400, "error": {"type": "error", "error": {
        "type": "invalid_request_error",
        "message": "Your credit balance is too low to access the Anthropic API."}}}


# OpenAI's answer for an exceeded quota (HTTP 429).
def insufficient_quota() -> dict:
    return {"status": 429, "error": {"error": {
        "type": "insufficient_quota", "code": "insufficient_quota",
        "message": "You exceeded your current quota"}}}


