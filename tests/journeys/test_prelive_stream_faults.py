# tests/journeys/test_prelive_stream_faults.py
# Purpose: Pre-live checks of malformed and interrupted OpenAI streams at the egress proxy.
# Used by: pytest (scripts/run_tests.py collects it); tests/support/prelive.py indexes
#   its tests for make test-prelive.
#
# The faults: a stream whose data: lines are not JSON, an event of a type no protocol
# documents, a stream that ends where its answer should, a connection dropped half way, an
# answer without the usage it was asked for. What a broken request cost stays counted (its
# calculated cost when usage arrived, else its reservation, never $0). OpenAI's streams (Chat
# Completions and Responses) are checked at the egress proxy against HTTP stand-ins
# (tests/support/stream_standin.py, standin_responses.py).

from __future__ import annotations

import json
import urllib.request
from pathlib import Path

import pytest

from tests.support import stream_standin
from tests.support.policy_lift import (
    lift_claude_relay,  # noqa: F401 - signs Claude Code in
)

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"


# ================================================================== OpenAI, at the proxy

# Sends one streamed OpenAI request through the egress proxy to upstream, with the call
# admitted on a fresh ledger.
# Returns: (the proxy's row for it, the ledger).
def _through_proxy(tmp_path, upstream: str, path: str, body: dict, monkeypatch):
    from harness.record.budget import Ledger
    from harness.runtime import proxy as proxy_mod

    led = Ledger(run_usd_ceiling=5.0)
    led.admit(call_id="call-1", stage="spec", role="spec", model="openai/gpt-5.6-terra")
    monkeypatch.setitem(proxy_mod.UPSTREAM, "openai", upstream)
    p = proxy_mod.Proxy({"OPENAI_API_KEY": "sk-k"}, log_path=tmp_path / "proxy.jsonl",
                        run_id="run-o", ledger=led).start()
    try:
        token, _ = p.state.mint(role="spec", call_id="call-1", adapter="openai")
        req = urllib.request.Request(p.base_url + path, data=json.dumps(body).encode(),
                                     method="POST", headers={
                                         "Content-Type": "application/json",
                                         "Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            resp.read()
    finally:
        p.stop()
    [row] = [json.loads(x) for x in (tmp_path / "proxy.jsonl").read_text(encoding="utf-8").splitlines()]
    return row, led


# Asserts that the request is outstanding at its calculated cost when its usage arrived,
# else at its reservation, with nothing in flight.
def _charged_as(row: dict, led, usage_arrives: bool) -> None:
    if usage_arrives:
        assert row["usage_unknown"] is False and row["calculated_usd"] > 0
        assert led.outstanding["call-1"] == pytest.approx(row["calculated_usd"], abs=1e-6)
    else:
        assert row["usage_unknown"] is True and row["calculated_usd"] is None
        assert row["reserved_usd"] > 0
        assert led.outstanding["call-1"] == pytest.approx(row["reserved_usd"], abs=1e-6)
    assert led.inflight == {}


# At the proxy, a broken OpenAI Chat Completions stream (which asks for usage) is
# charged its usage when a garbled or undocumented event comes before it, else its
# reservation.
@pytest.mark.parametrize("fault, usage_arrives", [
    ("garbage", True), ("unknown_extra", True), ("cut", False), ("unknown_end", False),
    ("cut_last", False), ("no_usage", False)])
def test_an_openai_chat_stream_that_is_broken_is_charged_its_usage_or_its_reservation(
        fault, usage_arrives, tmp_path, monkeypatch):
    srv = stream_standin.start()
    srv.faults = [fault]
    try:
        row, led = _through_proxy(tmp_path, srv.base + "/v1", "/chat/completions", {
            "model": "gpt-5.6-terra", "stream": True, "max_completion_tokens": 4000,
            "messages": [{"role": "user", "content": "Which file paginates?"}]}, monkeypatch)
    finally:
        srv.shutdown()
        srv.server_close()
    assert srv.faulted == [fault] and len(srv.seen) == 1
    assert srv.seen[0]["body"]["stream_options"] == {"include_usage": True}
    _charged_as(row, led, usage_arrives)


# At the proxy, a broken OpenAI Responses stream, which reports usage only in its
# terminal event, is charged its reservation when that event never arrives with usage.
@pytest.mark.parametrize("reply, usage_arrives", [
    ({"fault": "garbage"}, True), ({"fault": "cut"}, False), ({"fault": "no_usage"}, False),
    ({"fail": {"code": "server_error", "message": "stand-in failure"}}, False)],
    ids=["garbage", "cut", "no_usage", "response.failed"])
def test_an_openai_responses_stream_that_is_broken_is_charged_its_usage_or_its_reservation(
        reply, usage_arrives, tmp_path, monkeypatch):
    from tests.support.standin_responses import Responses

    srv = Responses(lambda body, n: {"text": "ok", **reply})
    try:
        row, led = _through_proxy(tmp_path, srv.base_url, "/responses", {
            "model": "gpt-5.6-terra", "stream": True, "max_output_tokens": 4000,
            "input": "Which file paginates?"}, monkeypatch)
    finally:
        srv.close()
    assert len(srv.responses()) == 1
    _charged_as(row, led, usage_arrives)
