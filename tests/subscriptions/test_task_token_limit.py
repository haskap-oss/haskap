# tests/subscriptions/test_task_token_limit.py
# Purpose: Checks the task token usage limit: one user-facing number, held on each route
#   as harness.subscription.token_enforcement says, with unknown usage counted as
#   unknown and never 0, and no global context or output number.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/subscriptions/test_token_limit_in_flight.py imports _limit. Since 2026-11-20 the
#   owner removed the limit for plans: a plan turn is sent whatever the task limit.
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

import json
from pathlib import Path

import pytest

from harness.catalog import capabilities as cap
from harness.record.budget import BudgetExceeded
from harness.runtime import token_settings
from harness.subscription import classify, plan_role, request_limit, token_enforcement
from tests.spending.test_spending_admission import SONNET, _ledger, _post, _Upstream

ROOT = Path(__file__).resolve().parents[2]


# Sets the task token limit for this process through token_settings.ENV.
def _limit(monkeypatch, value: int) -> None:
    monkeypatch.setenv(token_settings.ENV, json.dumps({"task_limit": value}))


# Autouse fixture: resets the request limit and the token stops before and after each
# test.
@pytest.fixture(autouse=True)
def _fresh_ledger():
    request_limit.reset()
    token_enforcement._STOPS.clear()
    yield
    request_limit.reset()
    token_enforcement._STOPS.clear()


# ------------------------------------------------------------------ the setting

# Checks the default, that only task_limit exists, that it is saved inside the request
# settings and survives their saves, that a bad value is refused by field, and the
# handoff to a run.
def test_one_setting_with_its_default_saved_beside_the_request_settings(monkeypatch):
    from harness.runtime import request_settings

    monkeypatch.delenv(token_settings.ENV, raising=False)
    assert token_settings.current().task_limit == 8_000_000
    # There is no per-request context or output number.
    assert set(token_settings.FIELDS) == {"task_limit"}
    assert not token_settings.save({"context_per_request": 300_000})["ok"]
    assert request_settings.save({"ceiling": 700})["ok"]
    assert token_settings.save({"task_limit": 9_000_000})["ok"]
    doc = json.loads(request_settings._path().read_text())
    assert doc["tokens"]["task_limit"] == 9_000_000 and doc["ceiling"] == 700
    assert request_settings.save({"ceiling": 800})["ok"]
    assert token_settings.current().task_limit == 9_000_000, "the request settings keep it"
    bad = token_settings.save({"task_limit": 100})
    assert not bad["ok"] and bad["error"].startswith("Task token usage limit: ")
    assert set(bad["errors"]) == {"task_limit"}
    assert token_settings.current().task_limit == 9_000_000
    monkeypatch.setenv(token_settings.ENV, token_settings.handoff())
    assert token_settings.current().task_limit == 9_000_000


# Checks that the only output number is HASKAP_MAX_OUTPUT_TOKENS, None when unset.
def test_the_owner_output_bound_is_the_only_output_number(monkeypatch):
    from harness.record import prices

    monkeypatch.delenv("HASKAP_MAX_OUTPUT_TOKENS", raising=False)
    assert prices.owner_output_bound() is None
    monkeypatch.setenv("HASKAP_MAX_OUTPUT_TOKENS", "20000")
    assert prices.owner_output_bound() == 20_000


# ------------------------------------------------------------------ which route holds it how

# Checks that the token limit is hard exactly on routes whose requests pass Haskap's
# proxy, that unknown usage is possible everywhere and estimates only there, and that
# the request enforcement table agrees.
def test_hard_only_where_haskap_sees_every_request_before_it_is_sent():
    from harness.subscription import request_enforcement as req

    rows = {r["route"]: r for r in token_enforcement.routes_view()}
    assert set(rows) == set(token_enforcement.TASK_LIMIT) == set(req.TABLE)
    for provider, h in token_enforcement.TASK_LIMIT.items():
        route = cap.route("openai" if provider == "api" else cap.route_of(provider))
        # Hard exactly where every request passes Haskap's own proxy.
        assert (h.enforcement == token_enforcement.HARD) is (route.runtime == "haskap"), provider
        # Unknown usage is possible on every route; an estimate only where
        # Haskap measures the request itself.
        assert token_enforcement.UNKNOWN in h.usage
        assert (token_enforcement.ESTIMATED in h.usage) is (route.runtime == "haskap")
        if h.enforcement == token_enforcement.BEST_EFFORT:
            assert "a turn already running is not cut" in h.by
        assert rows[provider]["requests"]["kind"] == req.TABLE[provider].kind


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


# Checks that a large request inside the model's window is sent whole, one past the
# window less the answer's room is refused unsent, and the refusal is a bound that does
# not move the chain.
def test_a_request_too_large_for_its_models_window_is_not_sent_nor_cut(tmp_path, monkeypatch):
    from harness.agents import chain
    from harness.agents.sdk_stages import _refused

    window = cap.window("anthropic", SONNET, "")
    p, up, led, hold, token = _proxy(tmp_path, monkeypatch)
    try:
        # 250,000 tokens: well inside the model's window.
        assert _ask(p, token, 1_000_000)[0] == 200
        # Its window less the answer's room, plus a little: refused whole.
        code, body = _ask(p, token, 4 * (window - 64_000 + 100), max_tokens=64_000)
    finally:
        p.stop()
        up.close()
    assert code == 400 and f"({window - 64_000:,})" in body["error"]["message"]
    assert len(up.seen) == 1 and len(up.seen[0]["messages"][0]["content"]) == 1_000_000
    stop = _refused(led, hold)
    assert isinstance(stop, plan_role.RequestBoundReached) and isinstance(stop, BudgetExceeded)
    assert (stop.failure.kind, stop.failure.code) == (classify.BOUND, token_enforcement.CONTEXT_CODE)
    assert "nothing was cut" in str(stop) and chain.cause_of(stop.failure) is None


# Checks that a request that would pass the task limit is refused unsent, and that a
# repeated note for the same turn is counted once.
def test_the_task_limit_is_hard_on_api_keys_and_each_answer_is_counted_once(tmp_path, monkeypatch):
    from harness.agents.sdk_stages import _refused

    _limit(monkeypatch, 500_000)
    p, up, led, hold, token = _proxy(tmp_path, monkeypatch)
    try:
        assert _ask(p, token, 2_000)[0] == 200
        got = request_limit.tokens_used()
        assert (got["input"], got["unknown"]) == (53_000, 0)
        request_limit.note_tokens("earlier-turn", input=446_000)
        request_limit.note_tokens("earlier-turn", input=446_000)   # counted once
        assert request_limit.tokens_used()["input"] == 499_000
        code, body = _ask(p, token, 5_000)
    finally:
        p.stop()
        up.close()
    assert code == 400 and "carried 499,000 input tokens of its limit of 500,000" \
        in body["error"]["message"]
    assert len(up.seen) == 1, "the second request was not sent"
    stop = _refused(led, hold)
    assert stop.failure.code == token_enforcement.RUN_INPUT_CODE
    assert "Task token usage limit" in str(stop)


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


# ------------------------------------------------------------------ unknown usage

# Checks that a plan turn that reported no token usage is counted as one unknown, never
# 0, and the words say "at least".
def test_a_plan_turn_that_reported_no_usage_is_unknown_never_zero(tmp_path, monkeypatch):
    from pydantic import BaseModel

    from harness.config import ModelSpec, load_config
    from harness.models import Role

    # Minimal response schema for the synthesizer.
    class Out(BaseModel):
        summary: str

    # Stand-in plan session whose turn completes with two requests and no usage.
    class Sess:
        on_item = on_started = None

        # Returns a completed turn with two requests and no usage.
        def turn(self, **_kw):
            return {"status": "completed", "text": json.dumps({"summary": "ok"}), "requests": 2}

        # Does nothing.
        def close(self):
            pass

    monkeypatch.setattr(plan_role, "session", lambda **kw: (Sess(), {"thread_id": "t"}))
    request_limit.configure(limit=50, run_dir=tmp_path)
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs", "repo_path": tmp_path})
    import asyncio

    asyncio.run(plan_role.run_role_on_plan(
        role=Role.SYNTHESIZER, spec=ModelSpec(model="anthropic/claude-opus-5-5", api_key_env="X"),
        message="m", response_schema=Out, config=config,
        config_path=ROOT / "config/pipeline.yaml", provider="claude-code"))
    got = request_limit.tokens_used()
    assert (got["input"], got["unknown"]) == (0, 1)
    assert token_enforcement.run_input_words(100, 50, unknown=got["unknown"]).count("at least") == 1


# Creates a run folder whose audit log holds only run_start with resumed_from.
# Returns: The run folder.
def _lineage_run(root: Path, run_id: str, resumed_from: str = "") -> Path:
    d = root / run_id
    d.mkdir(parents=True)
    (d / "audit.jsonl").write_text(json.dumps({"event": "run_start", "run_id": run_id,
                                               "resumed_from": resumed_from or None}) + "\n")
    return d


# Checks across killed and resumed processes that each resume starts from what the runs
# it continues carried, the unrecorded run counts as unknown, the refusal says "at
# least", and recording the lineage twice does not multiply it.
def test_a_resume_gets_what_is_left_and_a_run_without_records_is_unknown(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from harness import cli

    root = tmp_path / "runs"
    config = SimpleNamespace(runs_root=root)
    _lineage_run(root, "run-0")                         # no token records: unknown
    r1 = _lineage_run(root, "run-1", "run-0")
    request_limit.configure(limit=500, run_dir=r1)
    cli._record_token_lineage(None, "run-1", "run-0", config)
    assert request_limit.tokens_used()["unknown"] == 1
    request_limit.note_tokens("t1", input=3_000_000)
    request_limit.note_tokens("t2", input=3_000_000)
    request_limit.reset()                               # killed
    r2 = _lineage_run(root, "run-2", "run-1")
    request_limit.configure(limit=500, run_dir=r2)
    cli._record_token_lineage(None, "run-2", "run-1", config)
    got = request_limit.tokens_used()
    assert (got["before"], got["run_input"], got["input"], got["unknown"]) == (
        6_000_000, 0, 6_000_000, 1)
    before = json.loads(next(x for x in (r2 / "request_ledger.jsonl").read_text().splitlines()
                             if '"tokens_before"' in x))
    assert [(r["run_id"], r["input"], r["recorded"]) for r in before["runs"]] == [
        ("run-1", 6_000_000, True), ("run-0", None, False)]
    request_limit.note_tokens("t3", input=1_900_000)
    p, up, _led, _hold, token = _proxy(tmp_path, monkeypatch)
    try:
        assert _ask(p, token, 100_000)[0] == 200       # 25,000 of the 100,000 left
        code, body = _ask(p, token, 200_000)           # 50,000 more: past the task's total
    finally:
        p.stop()
        up.close()
    msg = body["error"]["message"]
    assert code == 400 and "carried at least 7,953,000 input tokens (1 with no usage on " \
        "record, counted as unknown) of its limit of 8,000,000" in msg
    assert "6,000,000 of them in the runs this one continues" in msg
    request_limit.reset()                               # killed again
    r3 = _lineage_run(root, "run-3", "run-2")
    request_limit.configure(limit=500, run_dir=r3)
    cli._record_token_lineage(None, "run-3", "run-2", config)
    assert request_limit.tokens_used()["before"] == 7_953_000
    cli._record_token_lineage(None, "run-3", "run-2", config)       # written once
    assert request_limit.tokens_used()["input"] == 7_953_000


# ------------------------------------------------------------------ plan calls (pinned Codex)

from harness.runtime import confine
from tests.subscriptions.test_subscription_codex import (  # noqa: F401
    NS,
    _run,
    plan,
)
from tests.subscriptions.test_subscription_codex import (
    world as codex_world,  # noqa: F401
)
from tests.support.plan_standin import needs_codex

pin = pytest.mark.toolchain
landlock = pytest.mark.skipif(confine.abi() < 1, reason="no Landlock on this kernel")


# Checks on the pinned Codex that once a compacted session is still over its window the
# next retry is not sent.
@pin
@needs_codex()
@landlock
def test_a_retry_is_not_sent_once_a_compacted_session_is_still_over_its_window(
        plan, codex_world, config, monkeypatch):  # noqa: F811
    from tests.support.standin_responses import call, text

    monkeypatch.setattr(classify, "BACKOFF_SECONDS", (0.2, 0.2))
    # Over the 272,000 the builder's model has on the ChatGPT plan.
    big = {"input_tokens": 280_000, "output_tokens": 50}
    busy = {"status": 429, "error": {"code": "rate_limit_exceeded", "message": "slow down"}}
    steps = [call("terminal", {"command": "echo hi"}, namespace=NS, usage=big), busy,
             text("summary", usage=big), busy]
    plan["script"] = lambda body, n: steps[n] if n < len(steps) else text(
        '{"answer": "ok", "note": null}')
    with pytest.raises(plan_role.RequestBoundReached) as exc:
        _run(codex_world, config)
    assert exc.value.failure.code == token_enforcement.CONTEXT_CODE
    assert "still 280,000 tokens after the runtime compacted it, above the 272,000-token " \
        "window" in str(exc.value)
    assert len(plan["api"].responses()) == 4, "the second retry was not sent"
    assert request_limit.tokens_used()["input"] >= 560_000


# Checks the owner's decision (2026-11-20): a plan is never limited by Haskap's task token
# limit, so a Codex turn is still sent once that number is used; the plan's own limits
# and the model's window still apply.
@pin
@needs_codex()
@landlock
def test_a_plan_turn_is_sent_whatever_the_tasks_token_limit(plan, codex_world, config,  # noqa: F811
                                                            monkeypatch):
    _limit(monkeypatch, 500_000)
    request_limit.note_tokens("earlier", input=500_000)
    try:
        _run(codex_world, config)
    except plan_role.RequestBoundReached as exc:
        assert exc.failure.code != token_enforcement.RUN_INPUT_CODE, "a plan is not held to the task limit"
    assert plan["api"].responses(), "the turn was sent"
