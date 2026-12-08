# tests/support/limit_world.py
# Purpose: What the usage-limit tests share: subscription connections as their records show them and recorded limits.
# Used by: tests/providers/test_limit_availability.py, tests/providers/test_limit_retry_world.py,
#   tests/providers/test_connection_switch.py, tests/execution/test_spending_limit_runs.py,
#   tests/subscriptions/test_limit_kimi_key_run.py and 7 other test modules.
# The four subscription connections as their own records show them, a limit recorded the way the
# broker records it. No
# provider is reached.

from __future__ import annotations

import time
from pathlib import Path

from harness.providers import accounts
from harness.runtime import provider_keys
from harness.subscription import (
    classify,
    claude_code,
    claude_signin,
    kimi_server,
    kimi_signin,
    store,
)

INSTALLED = {"version": "2.1.285", "home": Path("/nonexistent"), "binary": Path("/nonexistent/claude")}
# The four subscription connections, each with a model that can take Haskap and a builder's work.
# `kimi-code:key` is Kimi Code reached with its membership key (no sign-in): the same connection, with
# a limit record of its own (`kimi_key`).
MODELS = {"chatgpt": "openai/gpt-5.6-terra", "claude-code": "anthropic/claude-sonnet-5",
          "glm-coding": "glm-coding/glm-5.3", "kimi-code": "kimi-code/kimi-for-coding",
          "kimi-code:key": "kimi-code/kimi-for-coding"}
SLUG = {"chatgpt": "gpt-5.6-terra", "claude-code": "claude-sonnet-5", "glm-coding": "glm-5.3",
        "kimi-code": "kimi-for-coding", "kimi-code:key": "kimi-for-coding"}
NAMES = {"chatgpt": "The ChatGPT plan", "claude-code": "The Claude subscription",
         "glm-coding": "The GLM Coding Plan", "kimi-code": "Kimi Code", "kimi-code:key": "Kimi Code"}
KIMI_KEY = "sk-kimi-code-standin-0002"


# The connection's id for a name that may carry its mode (`kimi-code:key`).
def rid(route: str) -> str:
    return route.split(":", 1)[0]


# Writes the connection's own record as it is once connected, with its runtime on this computer
# (what Continue with ... or saving the key writes, no more).
# Returns: the selection {"route", "model"}.
# Errors: AssertionError when the route is not ready afterwards (or, for kimi-code:key, when a Kimi
#   sign-in exists).
# Side effects: monkeypatches the runtime's `installed` where needed; saves records and keys.
def connect(monkeypatch, route: str) -> dict:
    sel = {"route": rid(route), "model": MODELS[route]}
    if route == "chatgpt":
        store.save("openai", {"refresh_token": "r", "access_token": "a", "expires_at": time.time() + 3600,
                              "email": "owner@example.test", "plan": "plus", "connected_at": time.time(),
                              "models": [SLUG[route]]})
    elif route == "claude-code":
        monkeypatch.setattr(claude_code, "installed", lambda: INSTALLED)
        claude_signin._save_account({"version": 1, "state": "connected", "auth_method": "claude.ai",
                                     "email": "owner@example.org", "org": "0123456789abcdef",
                                     "subscription": "max", "connected_at": time.time() - 60,
                                     "verified": {}, "limit": None, "cli_version": "2.1.285",
                                     "checked_at": time.time()})
    elif route == "glm-coding":
        monkeypatch.setattr(claude_code, "installed", lambda: INSTALLED)
        provider_keys.save("glm-coding", "0123456789abcdef0123456789abcdef.LimitTestKeyOne")
    elif route == "kimi-code":
        monkeypatch.setattr(kimi_server, "installed", lambda: {"version": "t", "standin": True})
        kimi_signin._save_account({"version": 1, "state": "connected", "nickname": "Owner",
                                   "level": "Andante", "region": "global", "account": "0123abcd",
                                   "connected_at": time.time() - 60, "models": [SLUG[route]]})
    elif route == "kimi-code:key":
        provider_keys.save("kimi-code", KIMI_KEY)
        assert kimi_signin.account() is None
    assert accounts.routes()[rid(route)].state == "ready", accounts.routes()[rid(route)].reason
    return sel


# Records that the provider refused a call at its usage limit, as the broker records it.
# Returns: the recorded limit.
# Errors: AssertionError when nothing is recorded.
def hit_limit(route: str, reset_at: float | None = None) -> dict:
    got = accounts.record_limit(rid(route), kind=classify.EXHAUSTED, label="Plan usage limit reached",
                                reset_at=reset_at, model=SLUG[route], code="stand_in_limit")
    assert got is not None
    return got


# The connection's current Route.
def at(route: str) -> accounts.Route:
    return accounts.routes()[rid(route)]


# Every model request the stand-in provider has seen, the refused ones included (Kimi's stand-in
# refuses at its edge, before the script that fills `plan.requests()`).
def asked(plan) -> int:
    if plan.route == "kimi-code":
        return len(plan.world.chat_requests())      # (the sign-in's world, or the membership key's stand-in)
    return len(plan.requests())


# The class of planner_world.Plan for Kimi Code reached with its membership key: the Task
# Planner's turn runs through Haskap's own model client and the egress proxy of the sandboxed turn
# against the Kimi Code stand-in (tests/support/kimi_standin.py), and no Kimi sign-in exists.
# Returns: the KimiKey class.
def kimi_key_plan():
    import os
    from types import SimpleNamespace

    from harness.runtime.provider_keys import ENDPOINTS_ENV
    from tests.support import kimi_standin
    from tests.support.planner_world import Plan, human_part, spec_fields

    # A Plan whose model is the Kimi Code stand-in reached with the membership key.
    class KimiKey(Plan):
        route, model, name = "kimi-code", "kimi-code/kimi-for-coding", "Kimi Code"

        # Starts the Kimi stand-in answering with the planner's fields; `root` is unused.
        def __init__(self, root):
            self.seen: list[dict] = []
            self.srv = kimi_standin.start()
            self.srv.script = self._answer
            self.world = SimpleNamespace(chat_requests=lambda: [
                s for s in self.srv.seen if s["method"] == "POST" and s["path"].endswith("/chat/completions")])

        # Records the transcript and answers with the planner's finish.
        def _answer(self, body):
            self.seen.append({"transcript": human_part(body)})
            return {"tool_call": ("finish", {"message": "asked", **spec_fields(human_part(body))})}

        # Saves the membership key and points the kimi-code endpoint at the stand-in.
        # Side effects: changes HASKAP_PROVIDER_ENDPOINTS in os.environ.
        def connect(self) -> None:
            import json

            provider_keys.save("kimi-code", kimi_standin.CODE_KEY)
            # The proxy of a local-only process sends Kimi Code's calls to this stand-in (the endpoint override
            # names loopback only); the stand-in installation's own provider stand-in stays as it was.
            where = json.loads(os.environ.get(ENDPOINTS_ENV) or "{}")
            os.environ[ENDPOINTS_ENV] = json.dumps({**where, "kimi-code": self.srv.base})

        # The transcripts it answered.
        def requests(self) -> list[dict]:
            return list(self.seen)

        # Makes the stand-in answer with Kimi Code's five-hour limit; `reset_at` is unused.
        def limit(self, reset_at) -> None:
            self.srv.code_mode = "5h"

        # Makes the stand-in answer normally again.
        def clear(self) -> None:
            self.srv.code_mode = "ok"

        # The limit recorded on the membership key's account, or None.
        def recorded_limit(self):
            from harness.subscription import kimi_key

            return (kimi_key.account() or {}).get("limit")

        # Nothing to do for this connection.
        def expire_limit(self) -> None:
            pass

        # Stops the stand-in.
        def close(self) -> None:
            self.srv.shutdown()

    return KimiKey
