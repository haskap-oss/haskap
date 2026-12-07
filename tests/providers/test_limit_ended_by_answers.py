# tests/providers/test_limit_ended_by_answers.py
# Purpose: Checks that a recorded usage limit ends when the provider answers
#   again on the route, and what ended it is kept.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Answered requests in a turn begun after the limit's last refusal end it
# (accounts.answered_after_limit from broker.Session), and the evidence is kept
# (`limit_cleared`: when, which turn, how many answered requests, the limit). A
# turn with no answered request, a turn refused at the limit, and a turn
# already under way when the limit was recorded end nothing. No provider is
# reached: the runtime is a stand-in returning the turn's outcome.

from __future__ import annotations

import time

from harness.providers import accounts
from harness.subscription import broker
from harness.subscription.codex_runtime import TurnResult
from tests.support.limit_world import SLUG, connect, hit_limit

PROVIDER = {"chatgpt": "openai", "claude-code": broker.CLAUDE, "glm-coding": broker.GLM,
            "kimi-code": broker.KIMI}


# Stand-in runtime for one turn: run_turn optionally calls `before`, then
# returns the given TurnResult.
class _Runtime:
    # Keeps the turn result and the optional callback run before it returns.
    def __init__(self, result: TurnResult, before=None):
        self.result, self.before, self.boundary = result, before, {}

    # Runs `before` when set and returns the stored TurnResult.
    def run_turn(self, *a, **kw) -> TurnResult:
        if self.before is not None:
            self.before()
        return self.result


# Builds a broker.Session for the route without its constructor, around the
# stand-in runtime, and returns the result of one Session._turn.
def _turn(route: str, result: TurnResult, before=None) -> dict:
    s = object.__new__(broker.Session)
    s.provider, s.route, s.model = PROVIDER[route], route, SLUG[route]
    s.server, s.thread_id, s._cut, s.renewals = _Runtime(result, before), "t-1", False, 0
    return s._turn([], text="go", output_schema=None, effort=None, timeout=60,
                   cancelled=lambda: False)


# Returns the connection's own saved record, where the limit and its ending are
# kept ({} when none).
def _kept(route: str) -> dict:
    if route == "chatgpt":
        from harness.subscription import store

        return store.load("openai") or {}
    if route == "kimi-code":
        from harness.subscription import kimi_signin

        return kimi_signin.account() or {}
    if route == "claude-code":
        from harness.subscription import claude_signin

        return claude_signin.account() or {}
    from harness.subscription import glm_coding

    return glm_coding.account() or {}


# Returns whether the route's recorded limit is still in force.
def _limited(route: str) -> bool:
    return accounts.limit_state(accounts.limit_record(route))["limited"]


# A turn refused with usageLimitExceeded leaves the limit in force.
def test_a_turn_refused_at_the_limit_ends_nothing(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    connect(monkeypatch, "chatgpt")
    hit_limit("chatgpt")
    time.sleep(0.01)
    refused = {"message": "You've hit your usage limit.",
               "codexErrorInfo": "usageLimitExceeded"}
    _turn("chatgpt", TurnResult(turn_id="turn-r", status="failed", error=refused, requests=2))
    assert _limited("chatgpt") and "limit_cleared" not in _kept("chatgpt")
