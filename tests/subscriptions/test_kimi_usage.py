# tests/subscriptions/test_kimi_usage.py
# Purpose: Checks Kimi Code usage read for the account signed in with Continue with Kimi
#   through Haskap's own Kimi Code CLI server, kept apart from the Extra Usage setting
#   (never read, never vouched for) and from Haskap's local count.
# Used by: pytest (scripts/run_tests.py collects it).
# The CLI server is the one interface Kimi documents for reading usage. The stand-in CLI
# (tests/support/kimi_cli_standin.py) signs in to and reads from the stand-in Kimi
# account (tests/support/kimi_world.py), both on 127.0.0.1. No request leaves this
# machine: the suite's socket guard refuses any from this process, and the CLI is
# pointed at the stand-ins by its own variables.

from __future__ import annotations

import json
import os
import stat
import time
from datetime import UTC, datetime

import pytest

from harness.paths import kimi_code_usage_path
from harness.providers import kimi_usage as ku
from harness.runtime import provider_keys as pk
from tests.support.kimi_fixture import needs_real_cli
from tests.support.kimi_world import USAGES

KEY = "sk-kimi-code-standin-key-000000001"
OTHER_KEY = "sk-kimi-code-standin-key-000000002"
USAGES_WALLET = USAGES["boosterWallet"]


# Function-scoped fixture: runs the test in tmp_path without KIMI_CODE_API_KEY.
# Returns: tmp_path.
@pytest.fixture
def here(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("KIMI_CODE_API_KEY", raising=False)
    return tmp_path


# Asserts fn raises ku.UsageError with the given code.
# Returns: The raised error.
def _raises(code: str, fn, *a, **k) -> ku.UsageError:
    with pytest.raises(ku.UsageError) as err:
        fn(*a, **k)
    assert err.value.code == code, (err.value.code, str(err.value))
    return err.value


# --------------------------------------------------------------- reading usage

# Checks that usage is unavailable and nothing starts without a sign-in, and that after
# sign-in the windows, wallet and account come from Kimi's answer through the CLI with
# no token in the view or the saved file.
def test_usage_is_read_for_the_signed_in_account_through_haskaps_own_cli(here, kimi):
    from harness.subscription import kimi_server as ks

    v = ku.usage_view()
    assert not v["connected"] and v["source"] == "unavailable"
    assert "Continue with Kimi" in v["reason"] and "not for a membership key" in v["reason"]
    _raises("not_connected", ku.refresh)
    assert ks.running() is None, "nothing starts for a reading without a sign-in"

    kimi.sign_in()
    # Read once at sign-in, from Kimi's own answer.
    v = ku.usage_view()
    assert v["connected"] and v["source"] == "provider" and not v["stale"]
    before = time.time()
    v = ku.refresh()
    assert before <= v["read_at"] <= time.time() and v["error"] is None
    assert [(w["id"], w["used_ratio"], w["resets_at"]) for w in v["windows"]] == [
        ("limit5h", 0.42, "2030-01-01T05:00:00Z"),
        ("limit7d", 0.1, "2030-01-07T00:00:00Z"),
        ("monthTotal", 0.25, "2030-01-31T16:00:00Z"),       # +08:00 in the answer, as UTC
        ("monthCode", 0.3, None)]                            # Kimi gave no reset time
    assert v["wallet"] == {"balance_cents": 500, "total_cents": 2500,
                           "monthly_charge_limit_enabled": True,
                           "monthly_charge_limit_cents": 2000, "monthly_used_cents": 1500,
                           "currency": "USD"}
    assert v["account"] == {"nickname": "moonwalker", "level": "Plus"}
    assert v["server_version"] == "2.1.1" and v["experimental"] and "oauth/usage" in v["via"]
    assert v["scope"] == "Reported by Kimi for the account signed in with Continue with Kimi."
    # Kimi's account API answered the CLI; Haskap only asked the CLI.
    assert [s["path"] for s in kimi.world.seen if s["path"].endswith("/usages")]
    from harness.providers import connections

    text = json.dumps(connections.kimi_usage())
    assert ks.token() not in text and "standin-access" not in text
    assert "standin-access" not in kimi_code_usage_path().read_text(encoding="utf-8")


# Checks that a reading is marked stale when old, when a reset has passed, or when a
# refresh fails, keeping the last reading with the reason.
def test_a_reading_goes_stale_with_age_a_passed_reset_or_a_failed_refresh(here, kimi):
    kimi.sign_in()
    at = time.time()
    ku.refresh(now=at)
    assert not ku.usage_view(now=at + 60)["stale"]
    old = ku.usage_view(now=at + ku.STALE_AFTER_S + 1)
    assert old["stale"] and old["stale_reasons"] == ["old"] and old["source"] == "provider"
    later = datetime(2030, 1, 1, 6, tzinfo=UTC).timestamp()
    v = ku.usage_view(now=later)
    assert v["stale_reasons"] == ["old", "reset_passed"]
    assert {w["id"]: w["reset_passed"] for w in v["windows"]} == {
        "limit5h": True, "limit7d": False, "monthTotal": False, "monthCode": False}

    # Kimi ends the account's sessions: a refresh fails, the last reading
    # stays, marked stale, with why.
    kimi.world.revoke_all()
    _raises("account_error", ku.refresh, now=at + 30)
    v = ku.usage_view(now=at + 31)
    assert v["source"] == "provider" and v["read_at"] == at and len(v["windows"]) == 4
    assert v["stale_reasons"] == ["refresh_failed"] and v["error"]["code"] == "account_error"
    assert "Continue with Kimi again" in v["error"]["message"]


# Checks that disconnecting removes the reading and a reading kept for another account
# is not shown for this one.
def test_a_reading_belongs_to_its_account(here, kimi):
    from harness.subscription import kimi_signin

    kimi.sign_in()
    assert ku.refresh()["source"] == "provider"
    kimi_signin.disconnect()
    ku.disconnect()
    v = ku.usage_view()
    assert not v["connected"] and v["source"] == "unavailable" and v["windows"] == []
    # A reading kept for another account is not this one's.
    state = json.loads(kimi_code_usage_path().read_text(encoding="utf-8"))
    state["usage"] = {"for": "someone-else", "ok": {"windows": [{"id": "limit5h"}], "read_at": 1}}
    kimi_code_usage_path().write_text(json.dumps(state), encoding="utf-8")
    kimi.world.user_id, kimi.world.nickname = "u-standin-2", "otheruser"
    kimi.sign_in()
    assert ku.usage_view()["account"] == {"nickname": "otheruser", "level": "Plus"}


# What Kimi's ``/usages`` may say, and what the pinned CLI 2.1.1 makes of it
# (main.mjs: parseQuotaEntry 61332-61341, fixedPointToCents 61342-61346,
# parseMoney 61347-61355, parseBoosterWallet 61356-61378, intValue 61379-61386,
# ratioValue 61387-61393, FIXED_POINT_CENTS = 1e6 at 61471).
CLI_CASES = [
    ({"usages": {"limit_5h": {"used_ratio": "0.42", "reset_time": ""},   # numeric string; empty reset
                 "limit_7d": {"used_ratio": True},                        # a boolean: no entry
                 "limit_month_total": {"used_ratio": 1.25, "reset_time": 5},  # past the limit
                 "limit_month_code": {"reset_time": "2030-02-01T00:00:00Z"}},  # no ratio: no entry
      "boosterWallet": {"balance": {"type": "BOOSTER", "amount": 2_500_500_000,  # 2500.5 cents
                                    "amountLeft": 300_000},                      # 0.3 cent: 1
                        "monthlyChargeLimitEnabled": "true",
                        "monthlyChargeLimit": {"priceInCents": "2000", "currency": ""},
                        "monthlyUsed": {"priceInCents": 1500, "currency": "CNY"}}},
     {"usages": {"limit5h": {"usedRatio": 0.42}, "monthTotal": {"usedRatio": 1.25}},
      "extraUsage": {"balanceCents": 1, "totalCents": 2501, "monthlyChargeLimitEnabled": False,
                     "monthlyChargeLimitCents": 2000, "monthlyUsedCents": 1500,
                     "currency": "CNY"}}),
    ({"usages": {"limit_5h": {"used_ratio": 0, "reset_time": "2030-01-01T05:00:00Z"}},
      "boosterWallet": {"balance": {"type": "BOOSTER", "amount": "3000000"}}},
     {"usages": {"limit5h": {"usedRatio": 0, "resetAt": "2030-01-01T05:00:00Z"}},
      "extraUsage": {"balanceCents": 0, "totalCents": 3, "monthlyChargeLimitEnabled": False,
                     "monthlyChargeLimitCents": 0, "monthlyUsedCents": 0, "currency": "USD"}}),
    ({"usages": [], "boosterWallet": {"balance": {"type": "GIFT", "amount": 10**9}}},
     {"usages": {}, "extraUsage": None}),
    ({"usages": {}, "boosterWallet": {"balance": {"type": "BOOSTER", "amount": 0}}},
     {"usages": {}, "extraUsage": None}),
]


# Checks that the stand-in CLI and the pinned CLI report the same usage for the same
# /usages answers, and that reading usage sends no model request.
@pytest.mark.parametrize("cli", ["standin", pytest.param("pinned", marks=[
    pytest.mark.toolchain, needs_real_cli()])])
def test_the_stand_in_cli_reports_usage_exactly_as_the_pinned_cli(here, kimi, cli):
    from harness.subscription import kimi_server as ks

    if cli == "pinned":
        kimi.real()
    kimi.sign_in()
    for upstream, want in CLI_CASES:
        kimi.world.usages = json.loads(json.dumps(upstream))
        got = ks.request("GET", ku.USAGE_PATH)
        assert got == {"kind": "ok", "quota": want}, (cli, upstream, got)
    assert [s["path"] for s in kimi.world.seen if "/coding/v1/" in s["path"]
            and not s["path"].endswith(("/usages", "/models", "/me"))] == []


# Checks that documented windows absent from the answer are listed as missing, and that
# extraUsage null means no wallet rather than a missing field.
def test_documented_windows_a_plan_does_not_have_are_named_missing_not_zero():
    v = ku.parse_usage({"kind": "ok", "quota": {
        "usages": {"limit5h": {"usedRatio": 0.0, "resetAt": "2030-01-01T05:00:00Z"},
                   "monthTotal": {"usedRatio": 0.05}}, "extraUsage": None}})
    assert [(w["id"], w["used_ratio"]) for w in v["windows"]] == [("limit5h", 0.0), ("monthTotal", 0.05)]
    assert v["missing"] == ["limit7d", "monthCode"]
    # extraUsage: null is an answer (no wallet), not a missing field.
    assert v["wallet"] is None and "extraUsage" not in v["missing"] and v["unreadable"] == []
    v = ku.parse_usage({"kind": "ok", "quota": {"usages": {}}})
    assert v["wallet"] is None and "extraUsage" in v["missing"]


# Checks that fields of the wrong type or range are listed as unreadable and their
# windows dropped, never filled in.
def test_fields_not_as_documented_are_named_unreadable_and_never_filled_in():
    v = ku.parse_usage({"kind": "ok", "quota": {
        "usages": {"limit5h": {"usedRatio": "lots", "resetAt": "2030-01-01T05:00:00Z"},
                   "limit7d": {"usedRatio": True},
                   "monthTotal": {"usedRatio": 0.5, "resetAt": "next month"},
                   "monthCode": {"usedRatio": -0.1}},
        "extraUsage": {"balanceCents": "500", "totalCents": 2500,
                       "monthlyChargeLimitEnabled": "yes", "currency": "CNY"}}})
    assert [(w["id"], w["used_ratio"], w["resets_at"]) for w in v["windows"]] == [
        ("monthTotal", 0.5, None)]
    assert v["unreadable"] == ["limit5h.usedRatio", "limit7d.usedRatio", "monthTotal.resetAt",
                               "monthCode.usedRatio",
                               "extraUsage.balanceCents", "extraUsage.monthlyChargeLimitEnabled",
                               "extraUsage.monthlyChargeLimitCents", "extraUsage.monthlyUsedCents"]


# Checks that a used share above 1 is kept as reported and marked over the limit.
def test_a_window_used_past_its_limit_is_kept_as_reported_and_said_over_the_limit():
    v = ku.parse_usage({"kind": "ok", "quota": {"usages": {
        "limit5h": {"usedRatio": 1.25}, "limit7d": {"usedRatio": 1}, "monthTotal": {"usedRatio": 0.3}},
        "extraUsage": None}})
    assert [(w["id"], w["used_ratio"], w["over_limit"]) for w in v["windows"]] == [
        ("limit5h", 1.25, True), ("limit7d", 1.0, False), ("monthTotal", 0.3, False)]
    assert v["unreadable"] == []


# Checks that answers not in the documented shape raise UsageError.
@pytest.mark.parametrize("data", [None, {"quota": {"usages": {}}}, {"kind": "ok", "quota": {}},
                                  "<html>", {"kind": "error"}])
def test_an_answer_not_in_the_documented_shape_is_not_read(data):
    with pytest.raises(ku.UsageError):
        ku.parse_usage(data)


# --------------------------------------------------------------- Extra Usage

# Checks that Extra Usage stays not verified whatever the wallet says, with the
# account's own settings link and the reason.
def test_extra_usage_is_never_inferred_from_the_wallet_or_a_reading(here, kimi):
    kimi.sign_in()
    for wallet in (None, {"balance": {"type": "BOOSTER", "amount": 0}}, {},
                   USAGES_WALLET):
        kimi.world.usages["boosterWallet"] = wallet
        ku.refresh()
        e = ku.extra_usage_view(cwd=here)
        assert (e["state"], e["source"]) == ("not_verified", "none")
    assert e["provider_readable"] is False and e["can_disable"] is False
    # The stand-in account signed in to the international service (kimi.ai).
    assert e["settings_url"] == "https://www.kimi.ai/membership/subscription?tab=quota"
    assert "documents no way to read or change" in e["why"]


# --------------------------------------------------------------- which Kimi service

# Checks that the settings and console links follow the service the account signed in to
# (kimi.ai or kimi.com).
@pytest.mark.parametrize("region,host", [("global", "www.kimi.ai"), ("mainland-cn", "www.kimi.com")])
def test_the_usage_settings_link_is_the_signed_in_account_s_own_service(here, kimi, region, host):
    from urllib.parse import urlsplit

    from harness.providers import accounts, connections

    kimi.sign_in(region)
    e = ku.extra_usage_view(cwd=here)
    assert urlsplit(e["settings_url"]).hostname == host
    assert [x["url"] for x in e["links"]] == [e["settings_url"]], "one page: the account's own"
    rts = accounts.routes(cwd=here)
    card = connections.route_entry(rts["kimi-code"], rts, cwd=here)
    assert urlsplit(card["extra_usage"]["settings_url"]).hostname == host
    assert urlsplit(card["signin"]["console_url"]).hostname == host


# Checks that a membership key's link follows its saved region, and that a sign-in with
# no known region shows both services' pages, each named.
def test_a_key_follows_its_saved_region_and_an_unknown_service_shows_both_named(here, kimi,
                                                                              monkeypatch):
    from urllib.parse import urlsplit

    from harness.subscription import kimi_signin

    pk.save(ku.ROUTE, KEY)
    assert urlsplit(ku.extra_usage_view(cwd=here)["settings_url"]).hostname == "www.kimi.ai"
    pk.save(ku.ROUTE, KEY, region="cn")
    assert urlsplit(ku.extra_usage_view(cwd=here)["settings_url"]).hostname == "www.kimi.com"
    # A sign-in from before the service was kept, whose account answer named
    # no region: Haskap does not guess; both pages, each named.
    monkeypatch.setattr(kimi_signin, "account", lambda: {"account": "h1", "nickname": "n",
                                                         "state": "connected"})
    e = ku.extra_usage_view(cwd=here)
    assert e["settings_url"] is None and e["region"] == ""
    assert {urlsplit(x["url"]).hostname: x["label"] for x in e["links"]} == {
        "www.kimi.ai": "International (kimi.ai)", "www.kimi.com": "China (kimi.com)"}


# Checks that there is no confirmation function and that a confirmation stored by an
# earlier version, for a key or a sign-in, is ignored.
def test_extra_usage_is_always_not_verified_and_an_old_confirmation_is_ignored(here, kimi):
    from urllib.parse import urlsplit

    assert not hasattr(ku, "confirm"), "no confirmation is asked for or kept"
    pk.save(ku.ROUTE, KEY, region="cn")
    # What an earlier version kept when the person said "it is off".
    p = kimi_code_usage_path()
    state = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    state["extra_usage"] = {"state": "off", "confirmed_at": 1_800_000_000.0, "shown": "sk-***",
                            "key_fingerprint": pk.fingerprint(KEY)}
    pk._write_private(p, state)
    e = ku.extra_usage_view(cwd=here)
    assert (e["state"], e["source"]) == ("not_verified", "none")
    assert urlsplit(e["settings_url"]).hostname == "www.kimi.com"
    assert [x["url"] for x in e["links"]] == [e["settings_url"]]

    kimi.sign_in()
    s2 = json.loads(p.read_text(encoding="utf-8"))
    s2["extra_usage"] = {"state": "off", "confirmed_at": 1_800_000_100.0, "shown": "moonwalker",
                         "account": "u-standin-1"}
    pk._write_private(p, s2)
    e = ku.extra_usage_view(cwd=here)
    assert (e["state"], e["source"]) == ("not_verified", "none")
    assert urlsplit(e["settings_url"]).hostname == "www.kimi.ai", "the signed-in account's service"
    assert not ({"confirmed_at", "applies_to", "previous"} & set(e))


# Checks how Kimi's /me region values map to a service.
@pytest.mark.parametrize("raw,word", [("REGION_OVERSEA", "global"), ("region_oversea", "global"),
                                      ("oversea", "global"), ("REGION_CN", "cn"), (" cn ", "cn"),
                                      ("REGION_MARS", ""), (None, "")])
def test_kimi_s_own_region_words_name_the_service(raw, word):
    assert ku._region_word(raw) == word


# Checks that the account answer's region picks the service when no sign-in region was
# saved.
def test_an_account_answer_s_region_picks_the_service_when_no_sign_in_region_was_kept(
        here, kimi, monkeypatch):
    from urllib.parse import urlsplit

    from harness.subscription import kimi_signin

    for raw, host in (("REGION_OVERSEA", "www.kimi.ai"), ("REGION_CN", "www.kimi.com")):
        monkeypatch.setattr(kimi_signin, "account", lambda raw=raw: {
            "account": "h1", "nickname": "n", "state": "connected", "region": raw})
        assert urlsplit(ku.extra_usage_view(cwd=here)["settings_url"]).hostname == host


# --------------------------------------------------------------- the server

# Checks /api/providers and the usage refresh endpoint before and after sign-in, that
# the removed endpoints answer 404, that no token appears, and that the server token
# file is mode 0600.
def test_the_providers_api_carries_the_sign_in_usage_the_setting_and_the_count(journey, kimi):
    from harness.subscription import kimi_server as ks
    from tests.providers.test_provider_keys import _call

    status, listing = _call(journey, "GET", "/api/providers")
    kc = next(p for p in listing["providers"] if p["id"] == "kimi-code")
    assert kc["usage"]["source"] == "unavailable" and not kc["usage"]["connected"]
    assert kc["extra_usage"]["state"] == "not_verified"
    # Haskap's own count: the one every subscription has (usage_windows).
    assert kc["local_count"]["label"] == "Haskap's own requests"
    assert kc["connected"] is False and kc["signin"]["attempt"] is None
    assert kc["runtime"]["installed"] is True and kc["runtime"]["tool"] == "Kimi Code CLI"
    assert all(p["usage"] is None for p in listing["providers"]
               if p["id"] not in ("kimi-code", "glm-coding"))
    assert {p["id"] for p in listing["providers"] if "signin" in p} == {"kimi-code", "claude-code",
                                                                       "copilot"}

    kimi.sign_in()
    status, r = _call(journey, "POST", "/api/providers/kimi-code/usage/refresh")
    assert r["ok"] and r["usage"]["windows"][0]["id"] == "limit5h"
    assert set(r) == {"ok", "usage", "extra_usage", "local_count"}
    assert r["extra_usage"]["state"] == "not_verified"
    status, listing = _call(journey, "GET", "/api/providers")
    kc = next(p for p in listing["providers"] if p["id"] == "kimi-code")
    assert kc["connected"] and kc["account"] == {"name": "moonwalker"}
    assert kc["usage"]["source"] == "provider" and "via" not in kc["usage"]
    assert kc["extra_usage"]["state"] == "not_verified"
    # Nothing to confirm or turn off from here: those operations are gone.
    for gone in ("usage/connect", "usage/disconnect", "usage/elsewhere", "extra-usage/disable",
                 "extra-usage/confirm"):
        status, r = _call(journey, "POST", "/api/providers/kimi-code/" + gone)
        assert status == 404, gone
    text = json.dumps(listing)
    assert ks.token() not in text and "standin-access" not in text and "standin-refresh" not in text
    f = ks.cli_home() / "server.token"
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(f.stat().st_mode) == 0o600
