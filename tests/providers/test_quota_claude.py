# tests/providers/test_quota_claude.py
# Purpose: Checks the Claude subscription's quota and tier
#   (harness.providers.quota_claude), read by the real pinned Claude Code
#   (config/toolchains.yaml) against the stand-in Anthropic.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The stand-in (tests/support/claude_standin.py) answers GET /api/oauth/usage in
# the schema the pinned binary reads (cited at ClaudeWorld.usage_body). What the
# pinned Claude Code does, and so what these tests rely on (the @numbers are
# byte offsets in the binary where each was read; they were not re-checked
# against the current pin, 2.1.296):
# - `get_usage` (its stream-json control request, schema @197735871) answers
#   from Claude Code's /usage read: GET api.anthropic.com/api/oauth/usage with
#   `anthropic-beta: oauth-2025-04-20` (@202206418, @202207331), its windows
#   {utilization: 0-100 | null, resets_at} (@197736419) under rate_limits. No
#   model request is made.
# - With CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 it does not make that read
#   (@198422001), which is why quota_claude._env drops the variable.
# - It keeps the last answer in its own configuration (.claude.json
#   cachedUsageUtilization, fetchedAtMs) and answers from it without asking
#   while it is under 60 s old (Mgt=60000, @203922243); when the read fails it
#   answers from that snapshot up to 1 h old (lVn=3600000) without its
#   `limits` (u3t/seeded; quota_claude.parse adds a note then, since the answer
#   carries no date), and only past that reports no plan usage
#   (rate_limits: null). The failure test ages that snapshot (a test-only edit
#   of Claude Code's file) instead of waiting an hour.

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest

from harness.providers import accounts, quota, quota_claude, usage_command
from harness.subscription import claude_code as cc
from tests.support.claude_fixture import needs_claude, sign_in

pytestmark = needs_claude()
ROOT = Path(__file__).resolve().parents[2]
ROUTE = "claude-code"
USAGE = "/api/oauth/usage"


# Returns the stand-in's /api/oauth/usage requests from index `since`.
def _usage_reads(world, since: int = 0) -> list[dict]:
    return [r for r in world.requests[since:] if r["path"].split("?")[0] == USAGE]


# Asserts that the stand-in received no model request.
def _no_inference(world) -> None:
    assert world.messages == [], "no model request"
    assert not [r for r in world.requests if r["path"].startswith("/v1/messages")]


# Returns a reading's windows by id.
def _windows(v: dict) -> dict:
    return {w["id"]: w for w in v["windows"]}


# Returns the access and refresh tokens the stand-in issued; asserts there are
# some.
def _secrets(world) -> list[str]:
    toks = list(world.access) + list(world.refresh)
    assert toks, "the sign-in issued tokens"
    return toks


# Makes Claude Code's own usage snapshot (cachedUsageUtilization in its
# .claude.json) `seconds` older.
def _age_claude_codes_snapshot(seconds: float) -> None:
    p = cc.config_dir() / ".claude.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    snap = data["cachedUsageUtilization"]
    snap["fetchedAtMs"] -= int(seconds * 1000)
    p.write_text(json.dumps(data), encoding="utf-8")


# Records the argv of every subprocess.Popen started in this test process while
# still starting them.
class _Spawned:
    # Replaces subprocess.Popen with a spy that records each argv.
    def __init__(self, monkeypatch):
        self.argv: list[list[str]] = []
        real = subprocess.Popen

        # Records the argv and starts the process with the real Popen.
        def spy(args, *a, **kw):
            self.argv.append([str(x) for x in (args if isinstance(args, list | tuple) else [args])])
            return real(args, *a, **kw)

        monkeypatch.setattr(subprocess, "Popen", spy)

    # Returns the recorded argvs that start Claude Code (on Windows a jail's launcher, whose
    # plan names the program: harness.runtime.windows_launch).
    def claude(self) -> list[list[str]]:
        import json
        from pathlib import Path

        def names(a: list[str]) -> list[str]:
            plans = [Path(x) for x in a if x.endswith("plan.json") and Path(x).is_file()]
            return a + [str(y) for p in plans
                        for y in json.loads(p.read_text(encoding="utf-8")).get("argv", [])]
        return [a for a in self.argv if any("claude-code" in x for x in names(a))]


# --------------------------------------------------------------- the read

# A refresh makes one /usage read with Claude Code's own sign-in and the oauth
# beta header, and no model request; it keeps the windows (used, left and
# resets), the tier "max", the usage credits in cents and the credits setting,
# with no token or email in what is kept or shown.
def test_refresh_reads_windows_tier_and_credits_with_no_model_request(claude):
    sign_in(claude.world)
    world = claude.world
    assert accounts.routes()[ROUTE].state == "ready", accounts.routes()[ROUTE]
    n0 = len(world.requests)
    before = time.time()
    v = quota.refresh(ROUTE)
    assert not v["deduplicated"] and v["error"] is None and not v["stale"]
    # Claude Code made its /usage read, with its own sign-in, and nothing else
    # was asked of a model.
    [read] = _usage_reads(world, n0)
    assert (read["method"], read["host"], read["auth"]) == ("GET", "api.anthropic.com", "bearer")
    assert "oauth-2025-04-20" in read["beta"]
    _no_inference(world)
    # The windows: Claude Code's percent used, what is left, when each resets.
    w = _windows(v)
    assert set(w) == {"five_hour", "seven_day", "seven_day_opus", "seven_day_sonnet"}, \
        "seven_day_oauth_apps was null: not shown"
    assert (w["five_hour"]["used_percent"], w["five_hour"]["remaining_percent"]) == (37.0, 63.0)
    assert (w["seven_day"]["used_percent"], w["seven_day"]["remaining_percent"]) == (12.5, 87.5)
    assert (w["seven_day_opus"]["used_percent"], w["seven_day_sonnet"]["used_percent"]) == (4.0, 8.0)
    reset = datetime.fromisoformat(w["five_hour"]["resets_at"]).timestamp()
    assert abs(reset - (before + 3 * 3600)) < 120
    reset = datetime.fromisoformat(w["seven_day"]["resets_at"]).timestamp()
    assert abs(reset - (before + 100 * 3600)) < 120
    # The tier Claude Code reports (subscription_type), kept as the provider's.
    assert v["tier"]["name"] == "max"
    assert quota.reported_tier(ROUTE) == "max"
    # Usage credits, in cents as Anthropic gives them, and whether they pay.
    [credits] = v["balances"]
    assert (credits["used_cents"], credits["monthly_limit_cents"], credits["currency"]) == \
        (1234, 5000, "USD")
    assert credits["no_cap_of_its_own"] is False and credits["used_percent"] == 24.7
    [setting] = v["settings"]
    assert (setting["id"], setting["state"], setting["verified"]) == ("usage_credits", "on", True)
    # The token and the address are nowhere in what is kept or shown.
    kept = quota._path(ROUTE).read_text(encoding="utf-8") + json.dumps(v) + json.dumps(quota.view(ROUTE))
    for secret in _secrets(world):
        assert secret not in kept and secret[:24] not in kept
    assert world.email not in kept


# A window reported as null is unknown (no percentages or reset), and usage
# credits with no monthly limit are said as having no cap of their own.
def test_a_null_window_is_unknown_and_no_cap_is_said(claude):
    world = claude.world
    full = world.usage_body()
    world.usage_body = lambda: {
        **full, "five_hour": {"utilization": None, "resets_at": None},
        "extra_usage": {"is_enabled": False, "monthly_limit": None, "used_credits": None,
                        "utilization": None, "disabled_reason": "overage_not_provisioned"}}
    sign_in(world)
    v = quota.refresh(ROUTE)
    assert len(_usage_reads(world)) == 1
    _no_inference(world)
    w = _windows(v)
    # Not reported is None, never 0 % used or a full window.
    assert w["five_hour"]["used_percent"] is None and w["five_hour"]["remaining_percent"] is None
    assert w["five_hour"]["resets_at"] is None and w["seven_day"]["used_percent"] == 12.5
    [credits] = v["balances"]
    assert credits["no_cap_of_its_own"] is True and credits["monthly_limit_cents"] is None
    assert credits["used_cents"] is None and credits["used_percent"] is None
    [setting] = v["settings"]
    assert (setting["state"], setting["verified"]) == ("off", True)


# Under 60 s Claude Code answers from its own snapshot without asking; past
# 60 s a failed read still answers from that snapshot with a note and marks
# the reading stale ("earlier_reading"); past 1 h a failed read (500, then 429)
# raises "no_reading" and Haskap keeps its last valid reading, stale.
def test_a_failed_refresh_keeps_the_last_reading_marked_stale(claude):
    world = claude.world
    sign_in(world)
    first = quota.refresh(ROUTE)
    assert len(_usage_reads(world)) == 1 and not first["stale"]
    assert first["notes"] == [], "a fresh answer carries Claude Code's ``limits``"
    good = _windows(first)

    # 1. Under 60 s later Claude Code answers from its own snapshot and does
    #    not ask: the stand-in's 429 is never seen, and the reading is the same.
    world.usage_status = 429
    v = quota.refresh(ROUTE, min_interval=0)
    assert not v["deduplicated"], "Haskap did read again"
    assert len(_usage_reads(world)) == 1, "Claude Code did not ask (its <60 s snapshot)"
    assert _windows(v)["five_hour"]["used_percent"] == 37.0 and not v["stale"]

    # 2. Its snapshot over 60 s old (and under 1 h): it asks, gets 429, and
    #    answers from that snapshot all the same, without ``limits`` and with
    #    no date: a success to Haskap, the old values, said with a note.
    _age_claude_codes_snapshot(61)
    v = quota.refresh(ROUTE, min_interval=0)
    reads = _usage_reads(world)
    assert len(reads) == 2, "Claude Code asked again"
    assert _windows(v)["five_hour"]["used_percent"] == 37.0 and v["error"] is None
    assert len(v["notes"]) == 1, "the answer may be Claude Code's earlier reading"
    assert v["stale"] and v["stale_reasons"] == ["earlier_reading"], "the card marks it as possibly out of date"

    # 3. Its snapshot over 1 h old: the failed read (500 here, then 429)
    #    reports no plan usage; Haskap keeps its last valid reading, stale.
    read_at = v["read_at"]
    for status in (500, 429):
        world.usage_status = status
        _age_claude_codes_snapshot(3601)
        n = len(_usage_reads(world))
        with pytest.raises(quota.QuotaError) as exc:
            quota.refresh(ROUTE, min_interval=0)
        assert exc.value.code == "no_reading"
        assert len(_usage_reads(world)) == n + 1, f"Claude Code asked ({status})"
        v = quota.view(ROUTE)
        assert v["stale"] and "refresh_failed" in v["stale_reasons"], v
        assert v["read_at"] == read_at and v["error"]["code"] == "no_reading"
        assert {k: x["used_percent"] for k, x in _windows(v).items()} == \
            {k: x["used_percent"] for k, x in good.items()}, "the last valid reading is kept"
        assert v["tier"]["name"] == "max"
    _no_inference(world)


# --------------------------------------------------------------- nothing sent

# Never signed in, a refresh raises "not_connected"; signed in and turned off,
# "turned_off": in both cases no Claude Code process starts and nothing is
# sent. Turned on again, it reads.
def test_signed_out_or_turned_off_starts_nothing_and_sends_nothing(claude, monkeypatch):
    world = claude.world
    spawned = _Spawned(monkeypatch)
    # Never signed in.
    with pytest.raises(quota.QuotaError) as exc:
        quota.refresh(ROUTE)
    assert exc.value.code == "not_connected"
    assert world.requests == [] and spawned.claude() == []
    assert quota.view(ROUTE)["read_at"] is None
    # Signed in, then turned off.
    sign_in(world)
    accounts.set_permitted(ROUTE, False)
    n, m = len(world.requests), len(spawned.claude())
    with pytest.raises(quota.QuotaError) as exc:
        quota.refresh(ROUTE, min_interval=0)
    assert exc.value.code == "turned_off"
    assert len(world.requests) == n and len(spawned.claude()) == m, "nothing started or sent"
    assert _usage_reads(world) == []
    assert not quota.view(ROUTE)["can_refresh"]
    # Turned on again: it reads.
    accounts.set_permitted(ROUTE, True)
    quota.refresh(ROUTE, min_interval=0)
    assert len(_usage_reads(world)) == 1 and len(spawned.claude()) > m


# --------------------------------------------------------------- the process's environment

# The usage process's environment drops CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC
# (which every other Claude Code process has) and turns telemetry, error
# reporting and the auto-updater off by their own switches; with the variable
# kept, Claude Code makes no usage read.
def test_the_usage_process_allows_only_the_usage_read(claude, monkeypatch):
    env = quota_claude._env()
    # Every other Claude Code process has it; this one does not, and turns
    # telemetry and error reporting off by their own switches instead.
    assert cc.env().get("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC") == "1"
    assert "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC" not in env
    assert env["DISABLE_TELEMETRY"] == "1" and env["DISABLE_ERROR_REPORTING"] == "1"
    assert env["DISABLE_AUTOUPDATER"] == "1"
    # Why: with the variable kept, Claude Code makes no usage read and reports
    # no windows.
    world = claude.world
    sign_in(world)
    monkeypatch.setattr(quota_claude, "_env",
                        lambda: {**env, "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"})
    with pytest.raises(quota.QuotaError) as exc:
        quota.refresh(ROUTE)
    assert exc.value.code == "no_reading"
    assert _usage_reads(world) == [] and quota.view(ROUTE)["windows"] == []
    _no_inference(world)


# --------------------------------------------------------------- the CLI

# `harness usage refresh --route claude-code` prints the windows and tier (JSON
# and text, the second deduplicated) with no token or email, and the
# in-process summary holds neither.
def test_the_cli_prints_windows_and_tier_and_no_token_or_address(claude):
    world = claude.world
    sign_in(world)
    env = {**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1"}
    assert env["HASKAP_LOCAL_ONLY"] == "1" and env["HASKAP_CLAUDE_STANDIN"]
    out = subprocess.run([sys.executable, "-m", "harness.cli", "usage", "refresh", "--route",
                          ROUTE, "--json"], cwd=ROOT, env=env, capture_output=True, text=True, check=False,
                         timeout=240)
    assert out.returncode == 0, out.stderr[-3000:]
    [row] = json.loads(out.stdout[out.stdout.index("["):])
    assert row["route"] == ROUTE and not row["error"] and not row["skipped"]
    assert row["tier"] == "max"
    w = {x["id"]: x for x in row["windows"]}
    assert (w["five_hour"]["used_percent"], w["five_hour"]["remaining_percent"]) == (37.0, 63.0)
    assert len(_usage_reads(world)) == 1
    _no_inference(world)
    printed = out.stdout + out.stderr
    for secret in _secrets(world):
        assert secret not in printed and secret[:24] not in printed
    assert world.email not in printed
    # The text form, from the snapshot (deduplicated: nothing sent again).
    out = subprocess.run([sys.executable, "-m", "harness.cli", "usage", "refresh", "--route",
                          ROUTE], cwd=ROOT, env=env, capture_output=True, text=True, timeout=240,
                         check=False)
    assert out.returncode == 0 and "tier: max" in out.stdout
    assert len(_usage_reads(world)) == 1
    assert world.email not in out.stdout
    # In-process, the summary holds no address or token either.
    [row] = usage_command.refresh_all(ROUTE)
    dumped = json.dumps(row)
    assert world.email not in dumped and not any(s in dumped for s in _secrets(world))
