# tests/providers/test_live_bounds.py
# Purpose: Checks the output-token and retry bounds for live API use, through
#   the production path of one Task Planner turn.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The path is spec.metered_run and advance (as the sandboxed turn runs them),
# the SDK and litellm, the egress proxy, and the Anthropic and OpenAI stand-ins
# (tests/support/provider_standin.py).
# - HASKAP_MAX_OUTPUT_TOKENS: the request the provider receives carries the
#   smallest of that bound, the model's own limit and what the allowance
#   covers, and requests.jsonl records the bound and the forwarded limit.
# - HASKAP_API_RETRIES=0: a 429 or a 5xx is one request and a clear failure,
#   never a retry and never another model.
# The Kimi Platform stand-in (tests/support/kimi_standin.py) receives the bound
# in the field it documents.

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from harness.agents import spec as spec_mod
from harness.decide import spec_session
from harness.runtime import credentials
from harness.runtime import proxy as proxy_mod
from tests.support import chain_world as cw
from tests.support import kimi_standin
from tests.support.planner_world import connected
from tests.support.provider_standin import DOCUMENTED

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"

ASKED = {"message": "asked", "ready": False, "reply": "Which module?", "ticket": None}
MODELS = {"anthropic": "anthropic/claude-opus-5", "openai": "openai/gpt-5.6-terra",
          "kimi": "kimi/kimi-k2.6"}
# Where each API takes its output limit (Anthropic Messages, OpenAI Responses).
FIELD = {"anthropic": "max_tokens", "openai": "max_output_tokens"}


# Provides the Anthropic and OpenAI API stand-ins (chain_world.Apis); closes
# them afterwards. Function scope.
@pytest.fixture
def apis(monkeypatch):
    srv = cw.Apis(monkeypatch)
    yield srv
    srv.close()


# The conversation's allowance: room for the planner's first request at its
# worst case, its whole instructions and tools priced as written to the cache
# (about $0.40 at Opus 5's rates) and the smallest output worth sending.
ALLOWANCE = 1.0


# Runs one metered Task Planner turn on the route's model with the given
# allowance; returns (result or None, the exception raised or None, the run's
# requests.jsonl rows).
def _turn(tmp_path, config, route: str, *, allowance: float = ALLOWANCE,
          run_id: str = "spec-b-1"):
    (tmp_path / "app.py").write_text("def total(xs):\n    return sum(xs) + 1\n")
    tickets = tmp_path / "tickets"
    model = MODELS[route]
    s = spec_session.Session(
        session_id=spec_session.new_session_id(), objective="total() is off by one",
        repo_path=str(tmp_path),
        planner={"model": model, "route": route, "chain": [{"route": route, "model": model}],
                 "allowance_usd": allowance})
    spec_session.append(s, "human", "total() is off by one")
    spec_session.save(s, tickets)
    cfg = config.model_copy(update={"repo_path": tmp_path, "runs_root": tmp_path / "runs"})

    # Drives one spec.advance step for the session.
    async def drive(tracer, ledger):
        return await spec_mod.advance(session=s, config=cfg, config_path=CONFIG,
                                      tickets_root=tickets, tracer=tracer, ledger=ledger)

    err = None
    try:
        done = asyncio.run(spec_mod.metered_run(session=s, run_id=run_id, config=cfg,
                                                config_path=CONFIG, tickets_root=tickets,
                                                drive=drive))
    except Exception as exc:  # noqa: BLE001 - the failure is what some tests look at
        done, err = None, exc
    req = tmp_path / "runs" / run_id / "requests.jsonl"
    rows = [json.loads(x) for x in req.read_text().splitlines()] if req.exists() else []
    return done, err, rows


# Provides the Kimi Platform stand-in as the proxy's Kimi upstream with its
# platform key; shuts it down afterwards. Function scope.
@pytest.fixture
def kimi_api(monkeypatch):
    srv = kimi_standin.start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi", srv.base + "/v1")
    monkeypatch.setitem(credentials._SECRETS, "KIMI_API_KEY", kimi_standin.PLATFORM_KEY)
    yield srv
    srv.shutdown()
    srv.server_close()


# With a bound of 512, the Kimi Platform request carries
# max_completion_tokens 512 and the request row records it.
def test_the_kimi_platform_receives_the_bound_in_its_own_field(tmp_path, config, monkeypatch,
                                                                kimi_api):
    route = "kimi"
    monkeypatch.setenv("HASKAP_MAX_OUTPUT_TOKENS", "512")
    connected(monkeypatch, route)
    kimi_api.replies = [{"tool_call": ("finish", ASKED)}]
    done, err, rows = _turn(tmp_path, config, route)
    assert err is None and done.status == "awaiting_human", err
    [post] = [s for s in kimi_api.seen if s["method"] == "POST"]
    assert post["body"]["max_completion_tokens"] == 512
    [row] = rows
    assert (row["provider"], row["output_bound"], row["forwarded_output"]) == (route, 512, 512)


# With a bound of 512, the Anthropic or OpenAI request carries 512 in its
# output field, below the model's own limit, and the row records the bound and
# a price bound within the allowance.
@pytest.mark.parametrize("route", ["anthropic", "openai"])
def test_the_owner_s_output_bound_is_the_limit_the_provider_receives_and_is_recorded(
        route, tmp_path, config, monkeypatch, apis):
    monkeypatch.setenv("HASKAP_MAX_OUTPUT_TOKENS", "512")
    connected(monkeypatch, route)
    apis.replies[route] = [{"tool": "finish", "args": ASKED}]
    done, err, rows = _turn(tmp_path, config, route)
    assert err is None and done.status == "awaiting_human", err
    [post] = apis.posts(route)
    assert post["body"][FIELD[route]] == 512, "the provider is asked for at most 512 tokens"
    [row] = rows
    assert (row["provider"], row["output_bound"], row["forwarded_output"]) == (route, 512, 512)
    assert row["max_output_tokens"] > 512, "the model's own limit was larger: the bound lowered it"
    assert 0 < row["bound_usd"] < ALLOWANCE


# Without HASKAP_MAX_OUTPUT_TOKENS there is no Haskap bound: the request carries
# the model's own limit, or less when the allowance covers less.
def test_without_the_owner_s_bound_the_model_s_own_limit_is_sent(tmp_path, config, monkeypatch,
                                                                 apis):
    monkeypatch.delenv("HASKAP_MAX_OUTPUT_TOKENS", raising=False)
    connected(monkeypatch, "anthropic")
    apis.replies["anthropic"] = [{"tool": "finish", "args": ASKED}]
    _, err, rows = _turn(tmp_path, config, "anthropic")
    assert err is None
    [row] = rows
    assert row["output_bound"] is None
    # (The allowance may lower it: never above the model's own.)
    assert 512 < row["forwarded_output"] <= row["max_output_tokens"]
    [post] = apis.posts("anthropic")
    assert post["body"]["max_tokens"] == row["forwarded_output"]


# The bound never raises a limit: when the allowance covers fewer output tokens
# than the bound, the allowance's figure is sent. The allowance still covers the
# Task Planner's first request (its input bound, about $0.55 at Opus prices, and
# the 4,096-token minimum output).
def test_the_allowance_lowers_the_limit_below_the_owner_s_bound(tmp_path, config, monkeypatch,
                                                               apis):
    monkeypatch.setenv("HASKAP_MAX_OUTPUT_TOKENS", "100000")
    connected(monkeypatch, "anthropic")
    apis.replies["anthropic"] = [{"tool": "finish", "args": ASKED}]
    _, err, rows = _turn(tmp_path, config, "anthropic", allowance=0.9)
    assert err is None
    [row] = rows
    assert row["output_bound"] == 100000
    assert 0 < row["forwarded_output"] < min(100000, row["max_output_tokens"]), row
    [post] = apis.posts("anthropic")
    assert post["body"]["max_tokens"] == row["forwarded_output"]


# With HASKAP_API_RETRIES=0, a rate-limited or overloaded refusal is sent once,
# no other provider or model is asked, and the turn ends with a PlannerStop
# naming the one model.
@pytest.mark.parametrize("route,error", [("anthropic", "anthropic_rate"),
                                         ("anthropic", "anthropic_overloaded"),
                                         ("openai", "openai_rate")])
def test_with_no_api_retries_a_refused_request_is_sent_once_and_fails_plainly(
        route, error, tmp_path, config, monkeypatch, apis):
    monkeypatch.setenv("HASKAP_API_RETRIES", "0")
    connected(monkeypatch, route)
    apis.fail[route] = DOCUMENTED[error]
    _, err, rows = _turn(tmp_path, config, route)
    assert len(apis.posts(route)) == 1, "one attempt: no retry"
    assert apis.posts() == apis.posts(route), "no other provider or model was asked"
    assert len(rows) == 1 and rows[0]["provider"] == route
    # The turn ends as a stop the page explains, naming the one model asked.
    assert isinstance(err, spec_mod.PlannerStop), repr(err)
    assert [e.get("model") for e in err.view.get("entries") or []] == [MODELS[route]], err.view


# With HASKAP_API_RETRIES unset, OpenAI's own 3 attempts hold; with "1", there
# are two attempts. The client's waits are shortened to 1 s.
@pytest.mark.parametrize("setting,attempts", [(None, 3), ("1", 2)])
def test_unset_the_model_s_own_retries_hold_and_n_allows_n_retries(
        setting, attempts, tmp_path, config, monkeypatch, apis):
    from harness.workflow import v4

    if setting is None:
        monkeypatch.delenv("HASKAP_API_RETRIES", raising=False)
    else:
        monkeypatch.setenv("HASKAP_API_RETRIES", setting)
    real = v4.spec_for
    # The client's waits shortened; the number of attempts is the model's own.
    monkeypatch.setattr(v4, "spec_for", lambda *a, **k: real(*a, **k).model_copy(
        update={"retry_min_wait": 1, "retry_max_wait": 1, "retry_multiplier": 1.0}))
    connected(monkeypatch, "openai")
    apis.fail["openai"] = DOCUMENTED["openai_rate"]
    _, err, _ = _turn(tmp_path, config, "openai")
    assert err is not None
    assert len(apis.posts("openai")) == attempts
