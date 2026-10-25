# tests/providers/test_limit_reset_from_usage.py
# Purpose: Checks that a plan at its usage limit whose refusal named no reset
#   time takes the reset its provider's usage reading shows, says where it came
#   from, and is available again once that time passes.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The kept limit takes the reset time from the usage reading
# (accounts.record_limit / apply_usage_reading, quota.used_up_reset): read again
# when the kept reading does not show the window used up; only from a reading of
# the account the connection uses, fresh or made after the refusal; the latest
# reset of the used-up windows; never a tool-call allowance; never for a rate
# limit; never invented when no window is used up. The Kimi tests read through
# the pinned Kimi Code CLI from the stand-in Kimi account
# (tests/support/kimi_world.py); Claude's and Z.ai's readings are kept
# snapshots in their providers' shapes.

from __future__ import annotations

import time
from datetime import UTC, datetime

import pytest

from harness import providers
from harness.providers import accounts, quota
from harness.subscription import classify
from tests.support.kimi_fixture import needs_real_cli

EXHAUSTED = classify.EXHAUSTED


# Formats a Unix time as an ISO 8601 UTC string with a trailing Z.
def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# Provides the Kimi stand-in world on the real Kimi Code CLI, signed in, with
# the working directory in tmp_path; function scope.
@pytest.fixture
def kimi_at_limit(tmp_path, monkeypatch, kimi):
    monkeypatch.chdir(tmp_path)
    kimi.real()
    kimi.sign_in()
    return kimi


# Sets the stand-in account's 5-hour window to `ratio` used, resetting at `reset`.
def _use_up(world, reset: float, ratio: float = 1.0) -> None:
    world.usages["usages"]["limit_5h"] = {"used_ratio": ratio, "reset_time": _iso(reset)}


# A Kimi Code limit with no reset time triggers a fresh usage read (no model
# request) and takes that reading's reset, with its source named in the reason;
# the limit holds until then and ends by itself after it.
@pytest.mark.toolchain
@needs_real_cli()
def test_kimi_s_limit_takes_the_reset_its_usage_reading_shows(kimi_at_limit):
    world = kimi_at_limit.world
    reset = float(int(time.time()) + 2 * 3600)
    # The reading made at sign-in shows the window at 42 %: the refusal is
    # newer news, so the usage is read again.
    _use_up(world, reset)
    n = len(world.seen)
    st = accounts.record_limit("kimi-code", kind=EXHAUSTED, label="Plan usage limit reached",
                               reset_at=None, model="kimi-code/k3")
    assert "/coding/v1/usages" in [s["path"].split("?")[0] for s in world.seen[n:]]
    assert world.chat_requests() == [], "a usage read, never a model request"
    assert st["limited"] and st["reset_at"] == reset and not st["unknown_reset"]
    src = st["reset_source"]
    assert src["kind"] == "usage_reading" and src["reader"] == "Kimi" and src["read_at"]
    reason = accounts.limit_reason(providers.adapter("kimi-code"), st)
    assert "reset time from Kimi's usage reading at" in reason and "no reset time" not in reason
    # Every consumer reads the one record: unavailable now ...
    assert accounts.limit_of("kimi-code")["reset_at"] == reset
    # ... and available once the time passes, with nothing done.
    after = accounts.limit_of("kimi-code", now=reset + 1)
    assert not after["limited"] and not after["unknown_reset"]


# With no used-up window in the reading, the limit keeps an unknown reset and
# no reset source.
@pytest.mark.toolchain
@needs_real_cli()
def test_without_a_used_up_window_no_reset_is_invented(kimi_at_limit):
    st = accounts.record_limit("kimi-code", kind=EXHAUSTED, label="Plan usage limit reached",
                               reset_at=None, model="kimi-code/k3")
    assert st["unknown_reset"] and st["reset_at"] is None and "reset_source" not in st


# A limit recorded without reading usage gets its reset from a later quota
# refresh that shows the window past its limit, and ends after that time.
@pytest.mark.toolchain
@needs_real_cli()
def test_a_later_usage_read_gives_a_standing_limit_its_reset(kimi_at_limit):
    world = kimi_at_limit.world
    st = accounts.record_limit("kimi-code", kind=EXHAUSTED, label="Plan usage limit reached",
                               reset_at=None, model="kimi-code/k3", read_usage=False)
    assert st["unknown_reset"]
    reset = float(int(time.time()) + 3600)
    _use_up(world, reset, ratio=1.3)         # past its limit
    quota.refresh("kimi-code", min_interval=0)
    now = accounts.limit_of("kimi-code")
    assert now["limited"] and now["reset_at"] == reset and now["reset_source"]["reader"] == "Kimi"
    assert not accounts.limit_of("kimi-code", now=reset + 1)["limited"]


# ------------------------------------------- the reading's rules, for each provider

# Provides an in-memory limit record store and a function that writes a usage
# snapshot for a route, with quota.refresh stubbed to fail; returns
# (records, reading). Function scope.
@pytest.fixture
def kept(monkeypatch, tmp_path):
    records: dict = {}
    monkeypatch.setattr(quota, "_dir", lambda: tmp_path / "quota")
    monkeypatch.setattr(quota, "account_key", lambda route, cwd=None: "acct")
    monkeypatch.setattr(quota, "refresh", lambda *a, **k: (_ for _ in ()).throw(
        quota.QuotaError("refused", "not in this test")))
    monkeypatch.setattr(accounts, "limit_record", lambda route_id, **k: records.get(route_id))
    monkeypatch.setattr(accounts, "_write_limit",
                        lambda route_id, rec, **k: records.__setitem__(route_id, rec) or True)

    # Writes a usage snapshot with the given windows for the route's account.
    def reading(route, windows, read_at=None):
        quota._write(route, {"for": "acct", "ok": {"windows": windows,
                                                   "read_at": read_at or time.time()}})
    return records, reading


# For Claude and the GLM Coding Plan, the limit takes the latest reset among
# the used-up windows, ignoring a window below 100 % and Z.ai's monthly
# tool-call allowance, and names the reader and the windows.
@pytest.mark.parametrize("route,reader", [("claude-code", "Claude"), ("glm-coding", "Z.ai")])
def test_the_latest_reset_of_the_used_up_windows_is_the_limit_s(kept, route, reader):
    _records, reading = kept
    now = time.time()
    reading(route, [
        {"id": "five_hour", "name": "5-hour window", "used_percent": 100.0,
         "resets_at": now + 1800},
        {"id": "weekly", "name": "Weekly window", "used_percent": 100.0, "resets_at": now + 7200},
        {"id": "other", "name": "Other", "used_percent": 80.0, "resets_at": now + 99999},
        # Z.ai's monthly tool-call allowance is not where requests are counted.
        {"id": "tools_month", "name": "Monthly tool calls", "kind": "TIME_LIMIT",
         "used_percent": 100.0, "resets_at": now + 10 ** 6}])
    st = accounts.record_limit(route, kind=EXHAUSTED, label="x", reset_at=None, model="m")
    assert st["reset_at"] == pytest.approx(now + 7200) and st["reset_source"]["reader"] == reader
    assert st["reset_source"]["windows"] == ["5-hour window", "Weekly window"]


# A reading older than the staleness limit, made before the refusal, gives no
# reset.
def test_a_stale_reading_from_before_the_refusal_gives_no_reset(kept):
    _records, reading = kept
    now = time.time()
    reading("kimi-code", [{"id": "limit5h", "name": "5-hour window", "used_percent": 100.0,
                           "resets_at": now + 3600}], read_at=now - quota.STALE_AFTER_S - 60)
    st = accounts.record_limit("kimi-code", kind=EXHAUSTED, label="x", reset_at=None, model="m")
    assert st["unknown_reset"] and st["reset_at"] is None


# A reset the provider gave itself is kept without a reading, a rate limit
# never takes one, and ChatGPT's limit takes none from a reading.
def test_the_provider_s_own_reset_and_a_rate_limit_are_left_as_they_are(kept):
    records, reading = kept
    now = time.time()
    reading("claude-code", [{"id": "five_hour", "name": "5-hour window", "used_percent": 100.0,
                             "resets_at": now + 3600}])
    own = accounts.record_limit("claude-code", kind=EXHAUSTED, label="x", reset_at=now + 60,
                                model="m")
    assert own["reset_at"] == now + 60 and "reset_source" not in own
    records.clear()
    rate = accounts.record_limit("claude-code", kind=classify.LIMITED, label="x", reset_at=None,
                                 model="m")
    assert rate["unknown_reset"] and rate["reset_at"] is None
    # ChatGPT's limit comes with Codex's own reset: no reading is used for it.
    reading("chatgpt", [{"id": "primary", "name": "5-hour window", "used_percent": 100.0,
                         "resets_at": now + 3600}])
    st = accounts.record_limit("chatgpt", kind=EXHAUSTED, label="x", reset_at=None, model="m")
    assert st["unknown_reset"]


# A 429 of unknown kind on Kimi Code (the card then says "at its usage limit") reads the usage
# again, so the bars beside it are not older than the refusal; when the kept reading is older
# all the same (the read failed), the card's sentence says which is older; a reading after the
# refusal that shows no window used up says it may have been a short rate limit.
def test_a_limit_with_no_reset_says_how_old_the_usage_bars_beside_it_are(kept, monkeypatch):
    _records, reading = kept
    now = time.time()
    reads: list = []
    monkeypatch.setattr(quota, "refresh", lambda route, **k: reads.append(route))
    reading("kimi-code", [{"id": "limit5h", "name": "5-hour window", "used_percent": 0.0,
                           "resets_at": now + 3600}], read_at=now - 7 * 3600)
    st = accounts.record_limit("kimi-code", kind=classify.RATE_UNKNOWN, label="429",
                               reset_at=None, model="kimi-code/k3", now=now)
    assert reads == ["kimi-code"], "the usage is read again with the refusal"
    said = accounts.limit_reason(providers.adapter("kimi-code"), st)
    assert said.startswith("Kimi Code is at its usage limit; no reset time was given")
    assert "Its usage bars are from" in said and "before this refusal at" in said, said
    reading("kimi-code", [{"id": "limit5h", "name": "5-hour window", "used_percent": 0.0,
                           "resets_at": now + 3600}], read_at=now + 5)
    said = accounts.limit_reason(providers.adapter("kimi-code"), st)
    assert "after the refusal, shows no window used up" in said, said


# The sentence of a limited Kimi Code card reads the usage beside it from the kept reading only
# (quota.reading). It never asks whether the connection may be read (quota.refusal, which works
# out the routes again and so the same limited route's sentence): no nested sentence, not a
# chain to the recursion limit (the Model providers page waited ~56 s on it).
def test_a_limit_sentence_asks_for_the_usage_reading_once(kept, monkeypatch):
    _records, reading = kept
    now = time.time()
    reading("kimi-code", [{"id": "limit5h", "name": "5-hour window", "used_percent": 0.0,
                           "resets_at": now + 3600}], read_at=now - 7 * 3600)
    monkeypatch.setattr(quota, "refresh", lambda route, **k: None)
    st = accounts.record_limit("kimi-code", kind=classify.RATE_UNKNOWN, label="429",
                               reset_at=None, model="kimi-code/k3", now=now)
    sentences: list[str] = []

    # As accounts.routes does for a limited Kimi Code route: its sentence (then nothing refused).
    def refusal(route, cwd=None):
        sentences.append(accounts.limit_reason(providers.adapter("kimi-code"), st))

    monkeypatch.setattr(quota, "refusal", refusal)
    said = accounts.limit_reason(providers.adapter("kimi-code"), st)
    assert "Its usage bars are from" in said, said
    assert sentences == [], f"{len(sentences)} nested sentences"
    # The card's own view still asks it, and the sentence it then works out is the same.
    quota.view("kimi-code")
    assert sentences == [said], sentences
