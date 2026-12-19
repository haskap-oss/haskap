# tests/providers/test_provider_adapters.py
# Purpose: Checks that provider routes are adapters and that the egress proxy
#   forwards by the grant's adapter.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Kimi's endpoints use OpenAI's request paths, so the upstream cannot be chosen
# by path: a grant names its adapter, and a request on it reaches that
# adapter's endpoint with that adapter's credential and Haskap's own client
# identity, or is refused. Kimi Code (a membership) and Kimi Platform (per
# token) are separate adapters with separate keys and accounting. A
# subscription run by its own command-line program (Claude Code, Codex, and the
# GLM Coding Plan through Claude Code) declares no protocol and is never spoken
# through the proxy. The upstreams are local stand-ins in the shapes Kimi
# documents (tests/support/kimi_standin.py); a second recorder stands where
# OpenAI would be, to show nothing reaches it.

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from harness import providers
from harness.providers import limits
from harness.runtime import provider_keys
from harness.runtime import proxy as proxy_mod
from harness.runtime.proxy import Proxy
from harness.subscription import classify
from tests.support import kimi_standin

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/models/providers-policy.md).
from tests.support.policy_lift import lift_kimi_key  # noqa: F401
from tests.support.product import USER_AGENT

SECRETS = {"KIMI_API_KEY": kimi_standin.PLATFORM_KEY, "KIMI_CODE_API_KEY": kimi_standin.CODE_KEY,
           "OPENAI_API_KEY": "sk-openai-must-not-leave", "ANTHROPIC_API_KEY": "sk-ant-x" * 3}


# Provides two Kimi stand-ins, one as the Kimi Platform and Kimi Code
# upstream and one recording where OpenAI would be; shuts both down
# afterwards. Function scope.
@pytest.fixture
def upstreams(monkeypatch):
    kimi = kimi_standin.start()
    openai = kimi_standin.start()           # stands where OpenAI is, and records
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi", kimi.base + "/v1")
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi-code", kimi.base + "/coding/v1")
    monkeypatch.setitem(proxy_mod.UPSTREAM, "openai", openai.base + "/v1")
    yield kimi, openai
    kimi.shutdown()
    openai.shutdown()


# Posts `body` as JSON with the bearer token; returns the status and the JSON
# answer ({} for an empty error body).
def _post(base: str, path: str, token: str, body: dict) -> tuple[int, dict]:
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


# Returns the proxy log's JSON lines.
def _rows(log):
    return [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines()]


# A grant on the Kimi Platform adapter reaches Kimi's endpoint with Kimi's key
# and Haskap's User-Agent, nothing reaches the OpenAI recorder, and the log
# row names the provider, billing, models and no key.
def test_a_kimi_request_goes_to_kimi_with_kimis_key_and_haskaps_identity(upstreams, tmp_path):
    kimi, openai = upstreams
    log = tmp_path / "proxy.jsonl"
    p = Proxy(SECRETS, log_path=log, run_id="run-k").start()
    try:
        token, _ = p.state.mint(role="builder", adapter="kimi")
        status, body = _post(p.base_url, "/chat/completions", token,
                             {"model": "kimi-k3", "messages": [{"role": "user", "content": "hi"}]})
    finally:
        p.stop()
    assert status == 200 and body["model"] == "kimi-k3"
    sent = [s for s in kimi.seen if s["method"] == "POST"]
    assert len(sent) == 1 and sent[0]["path"] == "/v1/chat/completions"
    assert sent[0]["headers"]["Authorization"] == "Bearer " + kimi_standin.PLATFORM_KEY
    assert sent[0]["headers"]["User-Agent"] == USER_AGENT
    assert openai.seen == [], "a Kimi request reached the OpenAI upstream"
    row = _rows(log)[0]
    assert row["provider"] == "kimi" and row["billing"] == "api"
    assert row["model"] == "kimi/kimi-k3" and row["answered_model"] == "kimi-k3"
    assert "sk-" not in json.dumps(row)


# Boundary: adapter protocols. A Kimi Platform grant used on the Anthropic
# Messages or OpenAI Responses path is refused with 403 and nothing is sent.
def test_a_route_its_adapter_does_not_speak_is_refused_unsent(upstreams):
    kimi, openai = upstreams
    p = Proxy(SECRETS).start()
    try:
        token, _ = p.state.mint(role="builder", adapter="kimi")
        status, _ = _post(p.base_url, "/v1/messages", token, {"model": "kimi-k3"})
        status2, _ = _post(p.base_url, "/responses", token, {"model": "kimi-k3"})
    finally:
        p.stop()
    assert status == 403 and status2 == 403
    assert kimi.seen == [] and openai.seen == []


# Boundary: adapters with no protocol. A grant naming a subscription run by its
# own program is refused with 403 unsent, so its key never leaves the
# supervisor for an API endpoint (the endpoint, not the key, decides what pays
# for a request).
def test_an_adapter_that_speaks_no_protocol_is_refused_unsent(upstreams):
    kimi, openai = upstreams
    silent = sorted(a.id for a in providers.registry().values() if not a.protocols)
    assert silent, "no adapter without a protocol: the test would prove nothing"
    p = Proxy({**SECRETS, "ZAI_CODING_API_KEY": "zai-plan-key"}).start()
    try:
        refused = {}
        for adapter in silent:
            token, _ = p.state.mint(role="builder", adapter=adapter)
            refused[adapter] = _post(p.base_url, "/chat/completions", token,
                                     {"model": "m", "messages": [{"role": "user", "content": "hi"}]})[0]
    finally:
        p.stop()
    assert refused == {a: 403 for a in silent}
    assert kimi.seen == [] and openai.seen == []


# A grant minted without an adapter is forwarded by path, reaching the OpenAI
# upstream for /chat/completions.
def test_a_pre_adapter_grant_still_reaches_openai_by_path(upstreams):
    _, openai = upstreams
    p = Proxy(SECRETS).start()
    try:
        token, _ = p.state.mint(role="builder")
        _post(p.base_url, "/chat/completions", token, {"model": "gpt-5.6-terra"})
    finally:
        p.stop()
    assert openai.seen and openai.seen[0]["path"] == "/v1/chat/completions"


# Each documented Kimi Code refusal answer is classified to its failure kind,
# confirmed or not, and no reset time is invented.
@pytest.mark.parametrize("mode,kind,confirmed", [
    ("5h", classify.EXHAUSTED, True),
    ("weekly", classify.EXHAUSTED, True),
    ("monthly", classify.EXHAUSTED, True),
    ("concurrency", classify.LIMITED, True),
    ("too_many", classify.LIMITED, True),
    ("overloaded", classify.OUTAGE, True),
    ("membership", classify.AMBIGUOUS, False),
    ("no_k3", classify.UNSUPPORTED, True),
    ("bad_key", classify.AUTH, True),
    ("undocumented", classify.RATE_UNKNOWN, False),
])
def test_kimi_code_limits_are_classified_from_the_documented_answers(upstreams, tmp_path, mode,
                                                                     kind, confirmed):
    kimi, _ = upstreams
    kimi.code_mode = mode
    log = tmp_path / "proxy.jsonl"
    p = Proxy(SECRETS, log_path=log, run_id="run-k").start()
    try:
        token, _ = p.state.mint(role="builder", adapter="kimi-code", call_id="call-9")
        _post(p.base_url, "/chat/completions", token, {"model": "k3", "messages": []})
        failure = p.state.failure_for("call-9")
    finally:
        p.stop()
    assert failure.kind == kind and failure.confirmed is confirmed
    assert failure.reset_at is None, "Kimi Code documents no reset time; none is invented"
    assert _rows(log)[0]["failure"]["kind"] == kind


# A Kimi Platform rate limit carries the reset time the provider stated.
def test_a_platform_rate_limit_carries_the_reset_the_provider_stated(upstreams):
    kimi, _ = upstreams
    kimi.platform_mode = "rate"
    p = Proxy(SECRETS).start()
    try:
        token, _ = p.state.mint(role="builder", adapter="kimi", call_id="c")
        _post(p.base_url, "/chat/completions", token, {"model": "kimi-k3", "messages": []})
        f = p.state.failure_for("c")
    finally:
        p.stop()
    assert f.kind == classify.LIMITED and f.reset_at is not None


# Only the documented limit message counts as a confirmed limit; a 403 with
# other text is an unconfirmed unknown rate refusal.
def test_only_the_documented_messages_count_as_a_limit():
    f = limits.classify_http("kimi-code", 403, {"error": {"message": "You've reached your 5-hour usage limit"}})
    assert f.kind == classify.EXHAUSTED and f.confirmed
    g = limits.classify_http("kimi-code", 403, {"error": {"message": "usage limit reached"}})
    assert g.kind == classify.RATE_UNKNOWN and not g.confirmed


# limits.reset_from_headers takes only a reset the provider stated (Kimi
# Platform's Unix time, Retry-After in seconds or as a date, OpenAI's durations
# and Anthropic's RFC 3339 times for a limit with nothing remaining); a reset
# for a limit with requests left, a missing or unreadable header gives none.
def test_a_reset_time_is_only_ever_one_the_provider_stated():
    now = 1_790_000_000.0
    r = limits.reset_from_headers
    assert r({"X-RateLimit-Reset": "1790000030"}, now=now) == 1790000030.0
    assert r({"retry-after": "56"}, now=now) == now + 56
    assert r({"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}, now=now) == 1792567680.0
    assert r({"x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "6m0s",
              "x-ratelimit-remaining-tokens": "100", "x-ratelimit-reset-tokens": "1s"},
             now=now) == now + 360
    assert r({"x-ratelimit-remaining-tokens": "0", "x-ratelimit-reset-tokens": "20ms"},
             now=now) == pytest.approx(now + 0.02)
    assert r({"anthropic-ratelimit-requests-remaining": "0",
              "anthropic-ratelimit-requests-reset": "2026-10-21T07:28:00Z"},
             now=now) == 1792567680.0
    # A reset for a limit with requests left is not this refusal's.
    assert r({"anthropic-ratelimit-tokens-remaining": "4000",
              "anthropic-ratelimit-tokens-reset": "2026-10-21T07:28:00Z"}, now=now) is None
    assert r({}, now=now) is None and r(None) is None
    assert r({"x-ratelimit-reset-requests": "soon", "x-ratelimit-remaining-requests": "0"}) is None
    f = limits.classify_http("anthropic", 429, {"error": {"type": "rate_limit_error"}},
                             r({"retry-after": "60"}, now=now))
    assert f.kind == classify.RATE_UNKNOWN and f.reset_at == now + 60 and not f.confirmed


# Refreshing models for Kimi Platform lists its models through /v1/models with
# Haskap's User-Agent; for Kimi Code and the GLM Coding Plan (no documented
# model list or free key check) it sends nothing, records nothing and leaves
# the key unchecked.
def test_the_key_check_lists_kimi_platform_models_and_sends_nothing_for_a_plan(monkeypatch, tmp_path):
    from tests.support import zai_standin

    kimi, zai = kimi_standin.start(), zai_standin.start()
    try:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
        monkeypatch.setenv(provider_keys.ENDPOINTS_ENV, json.dumps(
            {"kimi": kimi.base, "glm": zai.base, "glm-coding": zai.base}))
        provider_keys.save("kimi", kimi_standin.PLATFORM_KEY)
        provider_keys.save("kimi-code", kimi_standin.CODE_KEY)
        provider_keys.save("glm-coding", zai_standin.CODING_KEY)
        st = provider_keys.refresh_models("kimi", models=["kimi/kimi-k3", "kimi/kimi-k9"])
        plans = [provider_keys.refresh_models(r) for r in ("kimi-code", "glm-coding")]
    finally:
        kimi.shutdown()
        zai.shutdown()
    assert st["state"] == "accepted"
    assert st["check"]["listed"] == ["kimi/kimi-k3"] and st["check"]["missing"] == ["kimi/kimi-k9"]
    for plan in plans:
        assert plan["state"] == "unchecked" and not plan.get("check")
    assert provider_keys.saved_key("ZAI_CODING_API_KEY") == zai_standin.CODING_KEY
    assert zai.requests == [] and zai.gets == [] and zai.violations == []
    assert [s["path"] for s in kimi.seen] == ["/v1/models"]
    assert kimi.seen[0]["headers"]["User-Agent"] == USER_AGENT


# Reviewer independence is keyed on the training family: Kimi Code's aliases,
# Kimi Platform's models and Kimi served elsewhere are all "moonshot".
def test_a_different_route_is_not_a_different_family():
    from harness.review.families import model_family

    fams = {model_family(m) for m in ("kimi-code/k3", "kimi-code/kimi-for-coding",
                                      "kimi/kimi-k3", "deepinfra/moonshotai/Kimi-K2-Instruct")}
    assert fams == {"moonshot"}
    assert model_family("kimi-code/k3") != model_family("openai/gpt-5.6-terra")
