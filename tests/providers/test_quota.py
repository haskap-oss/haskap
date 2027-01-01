# tests/providers/test_quota.py
# Purpose: Checks subscription quota and plan tier through one shared snapshot
#   per connection (harness.providers.quota), mainly on the GLM Coding Plan.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The GLM tests run against a stand-in of Z.ai's quota query
# (tests/support/zai_quota_standin.py, which reproduces the schema Z.ai's own
# tools read and cites them).
# - A refresh is a metadata read only: the stand-in sees exactly one GET of the
#   quota path, with the key as Z.ai's plugin sends it (no Bearer), and no
#   other path; saving the key sends nothing.
# - Bounded and shared: refreshes closer than the minimum interval, from
#   threads and from another process, read once; the snapshot is one file.
# - A failed refresh keeps the last valid reading, marked stale.
# - A value Z.ai did not give is unknown, never 0 % used or a full quota.
# - Turning the connection off, or disconnecting it, stops reads.
# - The tier is Z.ai's `level`, else the person's choice for that key; and
#   what the tier changes in availability.of (tier_unknown, plan context).
# - `harness usage refresh` prints a sanitized summary and sends no model
#   request.

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from harness.platform import native
from harness.providers import accounts, availability, connections, quota, usage_command
from harness.runtime import provider_keys
from harness.subscription import claude_code
from tests.support import zai_quota_standin as zs

ROOT = Path(__file__).resolve().parents[2]
# Whether the pinned Claude Code is installed here: another process of Haskap's finds it itself.
INSTALLED = claude_code.installed() is not None
NEEDS_CLAUDE_CODE = pytest.mark.skipif(not INSTALLED, reason="Claude Code is not installed here")


# Provides the Z.ai quota stand-in as HASKAP_ZAI_QUOTA_ORIGIN, with the working
# directory in tmp_path and ZAI_CODING_API_KEY unset; closes it afterwards.
# Function scope.
@pytest.fixture
def zai(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ZAI_CODING_API_KEY", raising=False)
    srv = zs.QuotaStandin()
    monkeypatch.setenv("HASKAP_ZAI_QUOTA_ORIGIN", srv.origin)
    # The plan is used through Claude Code, which reading its quota never starts: where it is not
    # installed, one is said to be, so the plan is ready.
    if not INSTALLED:
        monkeypatch.setattr(claude_code, "installed", lambda: {
            "binary": tmp_path / "claude", "version": claude_code.pinned_version()})
    yield srv
    srv.close()


# Saves the stand-in's key for the GLM Coding Plan and asserts the route is
# ready.
def _connect(srv) -> None:
    provider_keys.save("glm-coding", srv.key)
    assert accounts.routes()["glm-coding"].state == "ready", accounts.routes()["glm-coding"]


# --------------------------------------------------------------- the read itself

# Saving the key sends nothing; a refresh makes one GET of the quota path with
# the key as Z.ai's plugin sends it and reads the tier, windows and resets, an
# unverified automatic-recharge setting with the billing page, and keeps no key
# in the snapshot.
def test_saving_the_key_sends_nothing_and_refresh_reads_only_the_quota(zai):
    _connect(zai)
    assert zai.requests == [] and zai.foreign == [], "saving a key sends nothing"
    assert quota.view("glm-coding")["read_at"] is None
    v = quota.refresh("glm-coding")
    assert not v["deduplicated"]
    # One GET of the quota path, the key as Z.ai's plugin sends it.
    assert [(r["method"], r["path"]) for r in zai.requests] == [("GET", zs.PATH)]
    assert zai.requests[0]["key_ok"] and not zai.requests[0]["bearer"]
    assert zai.foreign == [], "no other path, so no model request"
    # The reading: Z.ai's level as the tier; used and left per window; resets.
    assert v["tier"]["name"] == "Lite"
    w = {x["id"]: x for x in v["windows"]}
    assert (w["five_hour"]["used_percent"], w["five_hour"]["remaining_percent"]) == (37, 63)
    assert (w["weekly"]["used"], w["weekly"]["limit"]) == (1200, 10000)
    assert w["tools_month"]["remaining"] == 93
    assert all(x["resets_at"] and not x["reset_passed"] for x in v["windows"])
    # Automatic recharge cannot be read with the key: not verified, and the
    # region's billing page.
    [s] = v["settings"]
    assert (s["id"], s["verified"], s["state"]) == ("auto_recharge", False, None)
    assert s["url"] == "https://z.ai/manage-apikey/billing"
    # The key is nowhere in what is kept or shown.
    assert zai.key not in (quota._path("glm-coding").read_text(encoding="utf-8") + json.dumps(v))
    # The tier is the provider's, everywhere.
    assert accounts.plan_tier("glm-coding") == {"name": "Lite", "source": "provider",
                                                 "choices": []}


# A window Z.ai reports without a share has unknown used and remaining
# percentages, and its count is never taken for its size.
def test_a_window_zai_does_not_report_is_unknown_never_zero_or_full(zai):
    _connect(zai)
    zai.body = zs.answer(five_hour_used=None)
    v = quota.refresh("glm-coding")
    w = {x["id"]: x for x in v["windows"]}
    assert w["five_hour"]["used_percent"] is None and w["five_hour"]["remaining_percent"] is None
    # Z.ai's window count is never taken for its size.
    assert w["five_hour"]["used"] is None and w["five_hour"]["limit"] is None
    rows = usage_command.summary("glm-coding", v)["windows"]
    assert next(r for r in rows if r["id"] == "five_hour")["used_percent"] is None


# An account with no plan raises QuotaError ("no_plan") and keeps no reading.
def test_no_plan_and_a_refused_key_are_said_and_keep_no_reading(zai):
    _connect(zai)
    zai.body = zs.NO_PLAN
    with pytest.raises(quota.QuotaError) as e:
        quota.refresh("glm-coding")
    assert e.value.code == "no_plan"
    v = quota.view("glm-coding")
    assert v["read_at"] is None and v["error"]["code"] == "no_plan" and v["windows"] == []


# --------------------------------------------------------------- bounded and shared

# Six concurrent refreshes and a refresh from another process read once; past
# the interval a refresh reads again.
@NEEDS_CLAUDE_CODE
def test_refreshes_close_together_read_once_across_threads_and_processes(zai):
    _connect(zai)
    results: list[dict] = []
    ts = [threading.Thread(target=lambda: results.append(quota.refresh("glm-coding")))
          for _ in range(6)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    assert len(results) == 6 and len(zai.requests) == 1, zai.requests
    assert sum(1 for r in results if not r["deduplicated"]) == 1
    # Another process, sharing only the state directory: answered from the snapshot.
    code = ("from harness.providers import quota; import json; "
            "print(json.dumps(quota.refresh('glm-coding')['deduplicated']))")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                         env={**os.environ, "HASKAP_LOCAL_ONLY": "1"}, timeout=120, check=False)
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip().splitlines()[-1] == "true" and len(zai.requests) == 1
    # Past the interval, a refresh reads again.
    quota.refresh("glm-coding", min_interval=0)
    assert len(zai.requests) == 2


# A failed refresh keeps the last reading marked stale with an error; a later
# good refresh clears it.
def test_a_failed_refresh_keeps_the_last_reading_marked_stale(zai):
    _connect(zai)
    first = quota.refresh("glm-coding")
    zai.status = 503
    with pytest.raises(quota.QuotaError):
        quota.refresh("glm-coding", min_interval=0)
    v = quota.view("glm-coding")
    assert v["read_at"] == first["read_at"], "the last valid reading is kept"
    assert v["stale"] and "refresh_failed" in v["stale_reasons"] and v["error"]
    assert [w["used_percent"] for w in v["windows"]] == [w["used_percent"]
                                                         for w in first["windows"]]
    zai.status = 200
    v = quota.refresh("glm-coding", min_interval=0)
    assert not v["stale"] and v["error"] is None


# --------------------------------------------------------------- off and disconnected

# Turned off, a refresh raises "turned_off", the view offers no refresh and
# `usage refresh` skips it; after Disconnect nothing is sent and the reading is
# removed.
def test_turned_off_or_disconnected_reads_nothing(zai):
    _connect(zai)
    quota.refresh("glm-coding")
    accounts.set_permitted("glm-coding", False)
    with pytest.raises(quota.QuotaError) as e:
        quota.refresh("glm-coding", min_interval=0)
    assert e.value.code == "turned_off" and len(zai.requests) == 1
    assert not quota.view("glm-coding")["can_refresh"]
    rows = usage_command.refresh_all("glm-coding")
    assert rows[0]["skipped"] and len(zai.requests) == 1
    accounts.set_permitted("glm-coding", True)
    accounts.disconnect("glm-coding")
    with pytest.raises(quota.QuotaError):
        quota.refresh("glm-coding", min_interval=0)
    assert len(zai.requests) == 1, "nothing is sent after Disconnect"
    assert not quota._path("glm-coding").exists(), "the reading goes with the connection"


# Turned off between the first check and the check after the lock is taken, the
# refresh raises and sends nothing.
def test_turned_off_while_waiting_for_the_lock_sends_nothing(zai, monkeypatch):
    _connect(zai)
    calls = []
    real = quota.refusal

    # Wraps quota.refusal, turning the plan off at the second check.
    def refusal(route, cwd=None):
        calls.append(route)
        if len(calls) == 2:              # the check made after the lock was taken
            accounts.set_permitted("glm-coding", False)
        return real(route, cwd)

    monkeypatch.setattr(quota, "refusal", refusal)
    with pytest.raises(quota.QuotaError):
        quota.refresh("glm-coding")
    assert zai.requests == []


# --------------------------------------------------------------- tier and eligibility

# Without a reading the person may choose the tier for that key (not another
# key's), an unknown tier name is refused, and Z.ai's own level wins once read;
# on the Coding Plan the tier changes no model's eligibility.
def test_a_tier_choice_is_the_owners_for_that_key_and_the_providers_word_wins(zai):
    _connect(zai)
    t = accounts.plan_tier("glm-coding")
    assert (t["name"], t["source"]) == ("", "") and t["choices"] == ["Lite", "Pro", "Max"]
    quota.set_tier("glm-coding", "Pro")
    assert accounts.plan_tier("glm-coding")["source"] == "owner"
    assert accounts.plan_level("glm-coding") == "Pro"
    with pytest.raises(quota.QuotaError):
        quota.set_tier("glm-coding", "Ultra")
    # Another key is another account: the choice does not follow it.
    provider_keys.save("glm-coding", "fedcba9876543210fedcba9876543210.OtherKey")
    assert accounts.plan_tier("glm-coding")["name"] == ""
    provider_keys.save("glm-coding", zai.key)
    assert accounts.plan_tier("glm-coding")["name"] == "Pro"
    # Z.ai's own word, once read, wins over the choice.
    quota.refresh("glm-coding")
    assert accounts.plan_tier("glm-coding") == {"name": "Lite", "source": "provider",
                                                 "choices": []}
    entry = connections.route_entry(accounts.routes()["glm-coding"], accounts.routes())
    assert entry["tier"]["source"] == "provider" and entry["quota"]["read_at"]
    assert entry["warning_label"] == "Warning" and entry["help"] == "provider-glm-coding"
    # The plan changes no model's eligibility on the Coding Plan: no choice is offered.
    assert entry["tier"]["choice_matters"] is False


# Kimi Code HighSpeed (documented for Pro and above) is tier_unknown with no
# tier, not in the plan on Plus and available on Pro, kimi-for-coding stays
# available, and K3.1 Pro's context follows the tier.
def test_an_unknown_tier_never_makes_a_tier_limited_model_available(monkeypatch):
    from tests.subscriptions.test_plan_access import _signed_in

    _signed_in(monkeypatch, "")
    hs = {"route": "kimi-code", "model": "kimi-code/kimi-for-coding-highspeed"}
    k31 = {"route": "kimi-code", "model": "kimi-code/k3.1-pro"}
    kfc = {"route": "kimi-code", "model": "kimi-code/kimi-for-coding"}
    assert availability.of(hs, ())["kind"] == "tier_unknown"
    assert availability.of(kfc, ())["available"]
    opts = {o["model"]: o for o in availability.options("builder") if o["route"] == "kimi-code"}
    assert not opts[hs["model"]]["available"] and opts[hs["model"]]["kind"] == "tier_unknown"
    quota.set_tier("kimi-code", "Plus")
    assert availability.of(hs, ())["kind"] == "not_in_plan"
    a = availability.of(k31, ())
    assert a["available"] and a["context"] == 262144
    assert availability.of({**k31, "min_context": 500_000}, ())["kind"] == "context_limited"
    quota.set_tier("kimi-code", "Pro")
    assert availability.of(hs, ())["available"]
    assert availability.of(k31, ())["context"] == 1048576
    assert availability.of({**k31, "min_context": 500_000}, ())["available"]


# --------------------------------------------------------------- the CLI

# `harness usage refresh --route glm-coding --json` prints the tier and windows
# without the key and reads only the quota path; without --route the
# unconnected subscriptions are skipped with nothing sent, and the GLM read is
# deduplicated.
@NEEDS_CLAUDE_CODE
def test_the_cli_prints_a_sanitized_summary_and_sends_no_model_request(zai):
    _connect(zai)
    env = {**os.environ, "HASKAP_LOCAL_ONLY": "1", "OPENHANDS_SUPPRESS_BANNER": "1"}
    out = subprocess.run([sys.executable, "-m", "harness.cli", "usage", "refresh",
                          "--route", "glm-coding", "--json"], cwd=ROOT, env=env,
                         capture_output=True, text=True, timeout=180, check=False)
    assert out.returncode == 0, out.stderr[-3000:]
    rows = json.loads(out.stdout[out.stdout.index("["):])
    [row] = rows
    assert row["tier"] == "Lite" and row["windows"] and not row["error"]
    assert zai.key not in out.stdout and zai.key[:12] not in out.stdout
    assert [r["path"] for r in zai.requests] == [zs.PATH] and zai.foreign == []
    # Every other subscription, not connected here, is skipped with nothing sent.
    out = subprocess.run([sys.executable, "-m", "harness.cli", "usage", "refresh"], cwd=ROOT,
                         env=env, capture_output=True, text=True, timeout=180, check=False)
    assert "chatgpt: skipped, nothing sent" in out.stdout
    assert len(zai.requests) == 1, "deduplicated within the minimum interval"


# A tier-limited model is refused as a new choice while the tier is unknown,
# but once saved it is kept as saved, never eligible, and the backup is used.
def test_a_tier_limited_choice_is_refused_new_and_kept_once_saved(monkeypatch):
    from harness.runtime import agent_profiles as ap
    from tests.subscriptions.test_plan_access import _signed_in

    _signed_in(monkeypatch, "")
    hs = {"route": "kimi-code", "model": "kimi-code/kimi-for-coding-highspeed"}
    kfc = {"route": "kimi-code", "model": "kimi-code/kimi-for-coding"}
    with pytest.raises(ap.SelectionRefused):
        ap.save("builder", hs, [kfc])
    quota.set_tier("kimi-code", "Pro")
    ap.save("builder", hs, [kfc])
    quota.set_tier("kimi-code", "")
    # Kept as saved (re-saving it is accepted), never eligible: the backup is used.
    ap.save("builder", hs, [kfc])
    assert [(e["route"], e["model"]) for e in ap.get("builder").chain()] == [
        (hs["route"], hs["model"]), (kfc["route"], kfc["model"])]
    st = availability.agent_status("builder", ap.get("builder").chain())
    assert st["index"] == 1 and st["entries"][0]["kind"] == "tier_unknown"


# A share, a length or an entry that is not as documented is not known, never nothing used or all of it, and takes
# nothing else with it.
def test_what_is_not_as_documented_is_not_known(tmp_path):
    part = native.part("quota")
    for odd in (None, "x", False, {}, float("nan")):
        (w,) = part.kimi_reading({"windows": [{"id": "limit5h", "used_ratio": odd}]}, "", "")["windows"]
        assert (w["used_percent"], w["remaining_percent"], w["over_limit"]) == (None, None, False), odd
        if odd is not None:
            rec = {"quota": {"chat": {"remaining_percent": odd}, "completions": {"remaining_percent": 40}}}
            chat, code = part.copilot_reading(rec, "", "")["windows"]
            assert (chat["used_percent"], chat["remaining_percent"], chat["over_limit"]) == (None, None, False), odd
            assert (code["used_percent"], code["over_limit"]) == (60.0, False)
    (w,) = part.copilot_reading({"quota": {"chat": {"remaining_percent": 0}}}, "", "")["windows"]
    assert (w["used_percent"], w["over_limit"]) == (100.0, True)
    windows = native.part("usage_windows")
    for length in ("", 0, False, -60, "0"):
        (w,) = windows.windows_of_codex({"primary": {"windowDurationMins": length}})
        assert w["name"] == "Main window", length
    kept = tmp_path / "usage.json"
    sent = [{"at": 100.0, "requests": 2, "input": 5, "output": 1}, 7, {"at": "x"}, {"at": 101.0, "requests": 1}]
    kept.write_text(json.dumps({"routes": {"r": {"local": sent}}}))
    first = windows.local_count(kept, "r", 102.0)["windows"][0]
    assert (first["requests"], first["input_tokens"], first["without_usage"]) == (3, 5, 1)
    for usage in (7, {"for": "a", "attempt": 7}):
        kept.write_text(json.dumps({"usage": usage}))
        assert native.part("kimi_usage").usage_view(kept, {"account": "a"}, 1.0)["reason"] == "Not read yet."
