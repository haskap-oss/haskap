# tests/providers/test_quota_kimi.py
# Purpose: Checks Kimi Code's quota and plan tier through the one shared
#   snapshot (harness.providers.quota, quota_kimi), read by the pinned Kimi Code
#   CLI 2.1.1 (Haskap's own CLI server) from the stand-in Kimi account.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The stand-in account is tests/support/kimi_world.py, on 127.0.0.1 only.
# - A refresh asks the CLI server for /api/v1/oauth/usage and the account's
#   userinfo; Kimi's side sees only /usages and /me: no model request. Windows
#   (used and left), the Extra Usage wallet and the tier (userLevelName) are
#   kept as the connection's one snapshot, for that account.
# - Bounded: a second refresh within MIN_INTERVAL_S reads nothing.
# - A failed refresh keeps the last valid reading, stale with why; a window
#   Kimi did not report is absent, never 0 %; a window past its limit is 100 %
#   used, none left, and said.
# - Turned off, disconnected, or turned off while waiting for the lock: nothing
#   is sent.
# - A membership key has no usage read and nothing is sent; the person may
#   choose the tier, which decides the tier-limited models.
# - The tier decides K3.1 Pro's context (256K on Plus, 1M on Pro).

from __future__ import annotations

import json
from urllib.parse import urlsplit

import pytest

from harness.providers import accounts, availability, quota
from harness.runtime import provider_keys as pk
from tests.support.kimi_fixture import needs_real_cli
from tests.support.policy_lift import lifted

pytestmark = [pytest.mark.toolchain, needs_real_cli()]

ROUTE = "kimi-code"
KEY = "sk-kimi-code-standin-key-000000001"
HS = {"route": ROUTE, "model": "kimi-code/kimi-for-coding-highspeed"}
K31 = {"route": ROUTE, "model": "kimi-code/k3.1-pro"}


# Provides tmp_path as the working directory with KIMI_CODE_API_KEY unset;
# function scope.
@pytest.fixture
def here(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("KIMI_CODE_API_KEY", raising=False)
    return tmp_path


# Provides the Kimi stand-in on the pinned CLI, signed in to the stand-in
# account; function scope.
@pytest.fixture
def real(here, kimi):
    kimi.real()
    # The account lists K3.1 Pro too, as Kimi's do.
    kimi.world.models = [*kimi.world.models, {
        "id": "k3.1-pro", "context_length": 262144, "display_name": "K3.1 Pro",
        "supports_reasoning": True, "supports_image_in": True, "supports_tool_use": True}]
    kimi.sign_in()
    return kimi


# Returns the paths (without query) Kimi's side was asked, from index `since`.
def _kimi_paths(world, since: int = 0) -> list[str]:
    return [urlsplit(s["path"]).path for s in world.seen[since:]]


# --------------------------------------------------------------- the read itself

# A refresh reads only /usages and /me (no model request) and keeps each
# window's used and left share, the Extra Usage wallet in cents, the tier and
# an unverified Extra Usage setting as one tokenless snapshot for the account;
# a second refresh within the interval reads nothing.
def test_refresh_reads_windows_wallet_and_tier_through_the_cli_and_nothing_else(real):
    world = real.world
    # Read once at sign-in (kimi_signin); a refresh now, past the interval, reads again.
    assert quota.view(ROUTE)["read_at"] is not None
    n = len(world.seen)
    v = quota.refresh(ROUTE, min_interval=0)
    assert v["deduplicated"] is False and v["error"] is None and not v["stale"]
    # Kimi saw the usage and account reads only: no model request.
    asked = _kimi_paths(world, n)
    assert set(asked) == {"/coding/v1/usages", "/coding/v1/me"}, asked
    assert world.chat_requests() == []
    # Used and left per window, as Kimi reported each share.
    w = {x["id"]: x for x in v["windows"]}
    assert {k: (x["used_percent"], x["remaining_percent"]) for k, x in w.items()} == {
        "limit5h": (42.0, 58.0), "limit7d": (10.0, 90.0), "monthTotal": (25.0, 75.0),
        "monthCode": (30.0, 70.0)}
    assert w["limit5h"]["resets_at"] == "2030-01-01T05:00:00Z" and w["monthCode"]["resets_at"] is None
    assert not any(x["over_limit"] for x in w.values())
    # The wallet in cents ($25.00 bought, $5.00 left), kept apart from the windows.
    [b] = v["balances"]
    assert (b["id"], b["balance_cents"], b["total_cents"], b["monthly_used_cents"],
            b["monthly_cap_cents"], b["currency"]) == (
        "extra_usage_wallet", 500, 2500, 1500, 2000, "USD")
    # Kimi's userLevelName is the tier, the provider's word.
    assert v["tier"]["name"] == "Plus"
    assert accounts.plan_tier(ROUTE) == {"name": "Plus", "source": "provider", "choices": []}
    # The Extra Usage switch: not read, not verified.
    [s] = v["settings"]
    assert (s["id"], s["state"], s["verified"]) == ("extra_usage", None, False)
    # One snapshot, for this account, with no token in it.
    snap = json.loads(quota._path(ROUTE).read_text(encoding="utf-8"))
    assert snap["for"] == quota.account_key(ROUTE) and snap["ok"]["read_at"] == v["read_at"]
    assert "standin-access" not in quota._path(ROUTE).read_text(encoding="utf-8")

    # A second refresh within the interval answers from the snapshot.
    n = len(world.seen)
    again = quota.refresh(ROUTE)
    assert again["deduplicated"] is True and again["read_at"] == v["read_at"]
    assert _kimi_paths(world, n) == [], "nothing is read again within MIN_INTERVAL_S"


# A snapshot read for another account is not shown for the current one and
# does not stop the current account's read.
def test_a_reading_is_shown_only_for_the_account_it_was_read_for(real):
    from harness.subscription import kimi_signin

    first = quota.refresh(ROUTE)
    assert first["read_at"] is not None
    earlier = quota._path(ROUTE).read_text(encoding="utf-8")        # the first account's snapshot
    kimi_signin.disconnect()
    real.world.user_id, real.world.nickname = "u-standin-2", "otheruser"
    real.sign_in()
    assert json.loads(quota._path(ROUTE).read_text(encoding="utf-8"))["for"] == quota.account_key(ROUTE)
    assert json.loads(earlier)["for"] != quota.account_key(ROUTE)
    # The first account's snapshot, left in place: not shown for this account.
    quota._path(ROUTE).write_text(earlier, encoding="utf-8")
    v = quota.view(ROUTE)
    assert v["read_at"] is None and v["windows"] == [] and v["tier"] is None
    # Nor a reason to skip this account's read, however recent.
    n = len(real.world.seen)
    v = quota.refresh(ROUTE)
    assert v["deduplicated"] is False and "/coding/v1/usages" in _kimi_paths(real.world, n)
    assert v["read_at"] >= first["read_at"] and v["windows"]


# A failed refresh raises QuotaError ("account_error") and keeps the last
# reading marked stale with why; a later good refresh clears it.
def test_a_failed_refresh_keeps_the_last_reading_marked_stale(real):
    first = quota.refresh(ROUTE)
    real.world.usages_status = 500
    n = len(real.world.seen)
    with pytest.raises(quota.QuotaError) as e:
        quota.refresh(ROUTE, min_interval=0)
    assert e.value.code == "account_error"
    assert "/coding/v1/usages" in _kimi_paths(real.world, n), "the read was made, and failed"
    v = quota.view(ROUTE)
    assert v["read_at"] == first["read_at"], "the last valid reading is kept"
    assert v["stale"] and "refresh_failed" in v["stale_reasons"]
    assert v["error"]["code"] == "account_error"
    assert [(w["id"], w["used_percent"]) for w in v["windows"]] == [
        (w["id"], w["used_percent"]) for w in first["windows"]]
    real.world.usages_status = 200
    v = quota.refresh(ROUTE, min_interval=0)
    assert not v["stale"] and v["error"] is None and v["read_at"] > first["read_at"]


# A window Kimi did not report is absent (never 0 %), one past its limit is
# 100 % used with none left and marked over its limit, the notes name the
# missing windows, and with no wallet reported there is no balance.
def test_a_window_kimi_did_not_report_is_absent_never_zero_and_past_the_limit_is_said(real):
    from harness.providers import usage_command

    real.world.usages["usages"] = {
        "limit_5h": {"used_ratio": 1.25, "reset_time": "2030-01-01T05:00:00Z"},   # past its limit
        "limit_month_total": {"used_ratio": 0},                                  # truly none used
        "limit_month_code": {"reset_time": "2030-02-01T00:00:00Z"}}              # no share given
    v = quota.refresh(ROUTE, min_interval=0)
    w = {x["id"]: x for x in v["windows"]}
    assert set(w) == {"limit5h", "monthTotal"}, "limit7d and monthCode were not reported"
    assert (w["limit5h"]["used_percent"], w["limit5h"]["remaining_percent"],
            w["limit5h"]["over_limit"]) == (100.0, 0.0, True)
    assert (w["monthTotal"]["used_percent"], w["monthTotal"]["remaining_percent"],
            w["monthTotal"]["over_limit"]) == (0.0, 100.0, False)
    assert any("limit7d" in n and "monthCode" in n for n in v["notes"])
    rows = usage_command.summary(ROUTE, v)["windows"]
    assert {r["id"] for r in rows} == {"limit5h", "monthTotal"}
    # No wallet reported: no balance, never a zero one.
    real.world.usages["boosterWallet"] = None
    v = quota.refresh(ROUTE, min_interval=0)
    assert v["balances"] == []


# --------------------------------------------------------------- off and disconnected

# Turned off, a refresh raises "turned_off" and sends nothing; Disconnect
# removes the reading, and a refresh then raises "not_connected" and sends
# nothing.
def test_turned_off_or_disconnected_reads_nothing(real):
    quota.refresh(ROUTE)
    accounts.set_permitted(ROUTE, False)
    n = len(real.world.seen)
    with pytest.raises(quota.QuotaError) as e:
        quota.refresh(ROUTE, min_interval=0)
    assert e.value.code == "turned_off"
    assert _kimi_paths(real.world, n) == []
    assert not quota.view(ROUTE)["can_refresh"]
    accounts.set_permitted(ROUTE, True)
    accounts.disconnect(ROUTE)
    assert not quota._path(ROUTE).exists(), "the reading goes with the connection"
    n = len(real.world.seen)
    with pytest.raises(quota.QuotaError) as e:
        quota.refresh(ROUTE, min_interval=0)
    assert e.value.code == "not_connected"
    assert _kimi_paths(real.world, n) == [], "nothing is sent after Disconnect"


# Turned off between the first check and the check made once the lock is held,
# the refresh raises "turned_off" and sends nothing.
def test_turned_off_while_waiting_for_the_lock_sends_nothing(real, monkeypatch):
    calls = []
    check = quota.refusal

    # Wraps quota.refusal, turning Kimi Code off at the second check.
    def refusal(route, cwd=None):
        calls.append(route)
        if len(calls) == 2:              # the check made once the lock is held
            accounts.set_permitted(ROUTE, False)
        return check(route, cwd)

    monkeypatch.setattr(quota, "refusal", refusal)
    n = len(real.world.seen)
    with pytest.raises(quota.QuotaError) as e:
        quota.refresh(ROUTE, min_interval=0)
    assert e.value.code == "turned_off" and len(calls) == 2
    assert _kimi_paths(real.world, n) == []


# --------------------------------------------------------------- a membership key

# A membership key alone is restricted (route_policy) and reads nothing; with
# the rule lifted it still has no usage reading, the person may choose the
# tier, and the tier decides HighSpeed and K3.1 Pro's context; nothing is sent and no
# CLI server starts.
def test_a_membership_key_has_no_usage_read_and_the_owner_may_choose_the_tier(here, kimi):
    from harness.subscription import kimi_server as ks

    kimi.real()
    pk.save(ROUTE, KEY)
    # Haskap's own client may not send the membership key (route_policy): nothing
    # is read.
    with pytest.raises(quota.QuotaError) as e:
        quota.refresh(ROUTE)
    assert e.value.code == "restricted"
    with lifted("kimi-code:client"):
        assert accounts.routes()[ROUTE].state == "ready"
        with pytest.raises(quota.QuotaError) as e:
            quota.refresh(ROUTE)
        assert e.value.code == "no_reading" and "membership key" in str(e.value)
        assert quota.view(ROUTE)["read_at"] is None
        t = quota.tier(ROUTE)
        assert (t["name"], t["source"]) == ("", "") and {"Plus", "Pro"} <= set(t["choices"])
        assert availability.of(HS, ())["kind"] == "tier_unknown"
        quota.set_tier(ROUTE, "Pro")
        assert (quota.tier(ROUTE)["name"], quota.tier(ROUTE)["source"]) == ("Pro", "owner")
        a = availability.of(HS, ())
        assert a["kind"] != "tier_unknown" and a["available"], a
        assert availability.of(K31, ())["context"] == 1048576
        quota.set_tier(ROUTE, "Plus")
        assert availability.of(HS, ())["kind"] == "not_in_plan"
    assert kimi.world.seen == [] and ks.running() is None, "nothing was sent, nothing started"


# A tier name the catalogue does not know (Adagio) is shown as the provider's
# and leaves HighSpeed's tier unknown until the person chooses one.
def test_a_tier_name_the_catalogue_does_not_know_is_the_plan_as_kimi_names_it(here, kimi):
    # An account that lists HighSpeed (documented for Pro and above only).
    kimi.world.models.append({"id": "kimi-for-coding-highspeed", "context_length": 262144,
                              "display_name": "Kimi for Coding HighSpeed",
                              "supports_image_in": True, "supports_tool_use": True})
    kimi.real()
    kimi.sign_in()
    kimi.world.level = "Adagio"
    v = quota.refresh(ROUTE, min_interval=0)
    assert v["tier"]["name"] == "Adagio"
    # A tier Haskap's ladders do not have is still the plan, exactly as Kimi names it: signed
    # in, nothing refused because the list lacks it (the ladders only order known tiers).
    t = quota.tier(ROUTE, recorded=accounts._recorded_level(ROUTE))
    assert (t["name"], t["source"], t.get("known")) == ("Adagio", "provider", False)
    assert availability.of(HS, ())["available"]


# --------------------------------------------------------------- the plan's context

# The tier Kimi reports decides K3.1 Pro's context (models.yaml plan_context: 256K on
# Plus, 1M on Pro), and a refresh reporting Pro raises it at once.
def test_the_tier_kimi_reports_decides_k31_pro_s_context(real):
    assert accounts.plan_level(ROUTE) == "Plus"
    a = availability.of(K31, ())
    assert a["available"] and a["context"] == 262144
    c = availability.of({**K31, "min_context": 500_000}, ())
    assert c["kind"] == "context_limited" and c["context"] == 262144
    # Kimi now reports Pro; a refresh reads it, and the context follows at once.
    real.world.level = "Pro"
    assert quota.refresh(ROUTE, min_interval=0)["tier"]["name"] == "Pro"
    assert accounts.plan_tier(ROUTE)["source"] == "provider"
    assert availability.of(K31, ())["context"] == 1048576
    assert availability.of({**K31, "min_context": 500_000}, ())["available"]
