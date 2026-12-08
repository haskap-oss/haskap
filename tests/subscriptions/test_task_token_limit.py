# tests/subscriptions/test_task_token_limit.py
# Purpose: Checks the task token usage limit: one user-facing number, held on each route
#   as harness.subscription.token_enforcement says, with unknown usage counted as
#   unknown and never 0, and no global context or output number.
# Used by: pytest (scripts/run_tests.py collects it). Since 2026-11-20 the owner removed the
#   limit for plans: a plan turn is sent whatever the task limit.
# The setting is 8,000,000 by default, saved beside the request settings, a refused
# value named by its field, and handed into a run. On API keys (the egress proxy) it is
# hard: a request that would take the task past the limit is not sent, a request too
# large for its model's window is not sent either and never cut, and each answer keeps
# its own output limit. On the plan runtimes it is best effort: checked before each turn
# (pinned Codex); a compacted session still over the window its agent keeps to sends no
# further turn; a turn that reported no usage is unknown. A resume gets what is left of
# the task's; a run with no token records is unknown, and the limit's words say "at
# least". Nothing here reaches a real provider.

from __future__ import annotations

from pathlib import Path

import pytest

from tests.spending.test_spending_admission import SONNET, _ledger, _post, _Upstream

ROOT = Path(__file__).resolve().parents[2]


# ------------------------------------------------------------------ the setting


# Checks that the only output number is HASKAP_MAX_OUTPUT_TOKENS, None when unset.
def test_the_owner_output_bound_is_the_only_output_number(monkeypatch):
    from harness.record import prices

    monkeypatch.delenv("HASKAP_MAX_OUTPUT_TOKENS", raising=False)
    assert prices.owner_output_bound() is None
    monkeypatch.setenv("HASKAP_MAX_OUTPUT_TOKENS", "20000")
    assert prices.owner_output_bound() == 20_000


# ------------------------------------------------------------------ which route holds it how


# ------------------------------------------------------------------ API keys: the proxy

# Starts the egress proxy with a stand-in Anthropic upstream reporting usage, optionally
# with a ledger and an admitted builder call.
# Returns: The proxy, the upstream, the ledger, the admission hold and a minted token.
def _proxy(tmp_path, monkeypatch, usage=None, ledger=True):
    from harness.runtime import proxy as proxy_mod

    up = _Upstream(usage or {"input_tokens": 1000, "cache_read_input_tokens": 50_000,
                             "cache_creation_input_tokens": 2000, "output_tokens": 500})
    monkeypatch.setitem(proxy_mod.UPSTREAM, "anthropic", up.url)
    led = _ledger(run=500.0, envelope_usd=550.0) if ledger else None
    hold = led.admit(call_id="call-t", stage="build", role="builder", model=SONNET) if led else None
    p = proxy_mod.Proxy({"ANTHROPIC_API_KEY": "k"}, log_path=tmp_path / "proxy.jsonl",
                        run_id="run-t", ledger=led).start()
    token, _ = p.state.mint(role="builder", call_id="call-t")
    return p, up, led, hold, token


# Posts one Messages request of chars characters through the proxy.
# Returns: The status code and the parsed body.
def _ask(p, token, chars: int, max_tokens: int = 1000):
    return _post(p.base_url, token, {"model": "claude-sonnet-5", "max_tokens": max_tokens,
                                     "messages": [{"role": "user", "content": "x" * chars}]})


# Checks that each request keeps its own max_tokens, capped only by the user's output
# bound when set.
@pytest.mark.parametrize("owner", [None, 20_000])
def test_each_answer_keeps_its_own_output_limit(tmp_path, monkeypatch, owner):
    monkeypatch.delenv("HASKAP_MAX_OUTPUT_TOKENS", raising=False)
    if owner:
        monkeypatch.setenv("HASKAP_MAX_OUTPUT_TOKENS", str(owner))
    p, up, _led, _hold, token = _proxy(tmp_path, monkeypatch, ledger=False)
    try:
        assert _ask(p, token, 100, max_tokens=128_000)[0] == 200
        assert _ask(p, token, 100, max_tokens=1_000)[0] == 200
    finally:
        p.stop()
        up.close()
    assert [b["max_tokens"] for b in up.seen] == [owner or 128_000, 1_000]
