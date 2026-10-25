# tests/security/test_damaged_settings_fail_restricted.py
# Purpose: Checks that saved settings files holding values Haskap cannot use (wrong type, empty,
#   null, negative, NaN, infinite, huge, partly written) never crash a reader and never widen a
#   limit, a cap or a permission.
# Used by: pytest (scripts/run_tests.py collects it).
# Each test writes a damaged file into the test's own settings folder and reads it through the
# functions that enforce it: the dispatch decision (harness.runtime.dispatch_gate), the request
# and token limits a run is given, the provider switch and disconnection state, remote access,
# and the agent profiles, the recommended setup and the saved teams. A value that cannot be used
# reads as its restricted value (off, the lowest limit) and is named on the settings page; the
# other values in the file are kept; reading never rewrites the file. Nothing is sent to any
# provider.

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from harness import paths, providers
from harness.providers import accounts
from harness.research import search_policy
from harness.runtime import agent_profiles as ap
from harness.runtime import dispatch_gate as dg
from harness.runtime import profile_defaults as pd
from harness.runtime import provider_keys, remote_access, saved_teams
from harness.runtime import request_settings as rs
from harness.runtime import search_settings as ss
from harness.runtime import token_settings as ts

# Values that are not a usable on/off switch or a whole number in range, as a hand edit, an
# older writer or a partial write could leave them (json.dumps writes NaN and Infinity, which
# json.loads reads back).
NOT_SWITCHES = ["false", "off", "true", "", 0, 1, None, [], {}, 1.5]
NOT_WHOLE = ["20", "", None, 20.5, -1, 0, 10 ** 12, float("nan"), float("inf"), True, [], {}]


# Writes doc as JSON to <settings folder>/name and returns the path.
def _put(name: str, doc) -> Path:
    path = paths.config_dir() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(doc if isinstance(doc, str) else json.dumps(doc), encoding="utf-8")
    return path


# A search the Claude subscription would run for an agent allowed to search, decided now.
def _search(route: str = "claude-code", **auth) -> dg.Decision:
    return dg.decide(route, purpose=dg.SEARCH, state="on",
                     auth=dg.Authorization(search=True, **auth))


# ------------------------------------------------------------------ web search


# An unusable global web search switch reads as off: the dispatch decision refuses every
# search, the page names the value, and an untouched valid file still searches.
@pytest.mark.parametrize("bad", NOT_SWITCHES)
def test_an_unusable_web_search_switch_is_off_and_blocks_every_search(bad):
    _put(ss.NAME, {"version": 1, "enabled": True})
    assert _search().ok, "the valid file searches (the case below is not refused for another reason)"
    path = _put(ss.NAME, {"version": 1, "enabled": bad, "limit_per_run": 7})
    before = path.read_bytes()
    s = ss.saved()
    assert s.enabled is False and s.limit_per_run == 7, "the other value is kept"
    assert ss.current().enabled is False
    d = _search()
    assert not d.ok and d.code == dg.SEARCH_OFF
    assert "Allow agents to search the web" in s.view()["notice"]
    assert path.read_bytes() == before, "reading never rewrites the file"


# An unusable paid search switch (or a paid object of the wrong type) reads as off: a paid
# search approved by the run is still refused as not authorized.
@pytest.mark.parametrize("bad", [{"enabled": x} for x in NOT_SWITCHES] + ["on", True, 1, None, []])
def test_an_unusable_paid_search_switch_never_allows_paid_search(bad):
    _put(ss.NAME, {"version": 1, "enabled": True, "paid": bad})
    s = ss.saved()
    assert s.paid_enabled is False
    d = _search("kimi", paid_search=True)
    assert not d.ok and d.code == dg.PAID_SEARCH
    assert d.reason == search_policy.UNAVAILABLE[search_policy.PAID_NOT_AUTHORIZED]
    assert "Allow paid search" in s.view()["notice"]


# An unusable searches-per-run limit reads as the lowest allowed (1), never the default or
# more; a missing one is the default.
@pytest.mark.parametrize("bad", NOT_WHOLE + [101])
def test_an_unusable_search_limit_reads_as_the_lowest(bad):
    from harness.research import routes

    _put(ss.NAME, {"version": 1})
    assert ss.saved().limit_per_run == routes.MAX_SEARCHES_PER_RUN
    _put(ss.NAME, {"version": 1, "limit_per_run": bad})
    assert ss.saved().limit_per_run == ss.LIMIT_MIN == 1
    assert "Searches per run" in ss.saved().view()["notice"]


# Strict search limits that cannot be read stay on; an agent profile whose mode cannot be read is
# Off (not its role's Auto), and a profiles value of the wrong type turns every agent Off.
def test_unusable_strict_limits_and_profile_modes_read_as_the_restricted_value():
    _put(ss.NAME, {"strict": "no", "profiles": {"research": "always", "builder": None,
                                                "documentation": "on"}})
    s = ss.saved()
    assert s.strict is True
    assert ss.role_default("research") == ss.AUTO and s.mode_of("research") == ss.OFF
    assert s.mode_of("builder") == ss.OFF and s.mode_of("documentation") == ss.ON
    assert s.mode_of("spec") == ss.AUTO, "a profile not saved keeps its role default"
    for bad in (["research"], "on", 3, None):
        _put(ss.NAME, {"profiles": bad})
        s = ss.saved()
        assert {s.mode_of(p.id) for p in ap.PROFILES} == {ss.OFF}, bad
        assert "every agent's is off" in s.view()["notice"]


# A file that is not JSON, not an object or not UTF-8 reads as the defaults without raising
# (nothing in it can be the person's restricted choice), and the page says nothing.
@pytest.mark.parametrize("raw", ["", "{", "[1, 2]", "null", "\"on\"", "{\"enabled\": fal"])
def test_a_partly_written_web_search_file_reads_as_the_defaults(raw):
    _put(ss.NAME, raw)
    s = ss.saved()
    assert s.enabled is False and s.problems == ()
    (paths.config_dir() / ss.NAME).write_bytes(b"\xff\xfe{\"enabled\": false}")
    assert ss.saved().problems == ()


# ------------------------------------------------------------------ request and token limits


# A request limit that cannot be read is the strictest the setting allows (never the default
# 500 or more): the ceiling a run can be given, the margin, the threshold for asking, and the
# Task Planner's requests; the valid fields beside it are kept; the page names each. (0 is a
# valid margin, so it is left out here; it is below the ceiling's range in the next case.)
@pytest.mark.parametrize("bad", [x for x in NOT_WHOLE if x != 0] + [-5, 10001])
def test_an_unusable_request_limit_is_the_strictest_never_wider(bad):
    from harness.subscription import planning_requests, request_budget

    path = _put(rs.NAME, {"version": 1, "ceiling": bad, "margin_pct": bad, "fallback": 250,
                          "ask_above_pct": bad, "planning": bad, "revisions": bad,
                          "tokens": {"task_limit": 900_000}})
    before = path.read_bytes()
    s = rs.current()
    assert (s.ceiling, s.margin_pct, s.ask_above_pct, s.planning, s.revisions) == (10, 0, 0, 5, 1)
    assert s.fallback == 250, "a valid field beside it is kept"
    assert request_budget.ceiling() == 10
    assert planning_requests.default_allowance() == 5
    assert request_budget.approve_above(40) <= 40, "no room above the allowance without asking"
    assert ts.current().task_limit == 900_000
    notice = s.view()["notice"]
    for words in rs.WORDS.values():
        if words != rs.WORDS["fallback"]:
            assert words in notice
    assert rs.WORDS["fallback"] not in notice
    # The sandboxed run is handed the strict values, never the defaults.
    assert json.loads(rs.handoff())["ceiling"] == 10
    assert path.read_bytes() == before


# A missing request settings file, or one with none of the fields, gives the defaults.
def test_missing_request_fields_are_their_defaults():
    assert rs.current() == rs.Settings()
    _put(rs.NAME, {"version": 1, "tokens": {"task_limit": 900_000}})
    assert rs.current().ceiling == rs.CEILING_DEFAULT and rs.current().view()["notice"] == ""


# A task token limit that cannot be read (or a tokens value of the wrong type) is the lowest
# allowed, the limit runs are held to, and is handed to the sandbox as such.
@pytest.mark.parametrize("bad", [{"task_limit": x} for x in NOT_WHOLE + [499_999, 200_000_001]]
                         + ["8000000", 8_000_000, [], None])
def test_an_unusable_task_token_limit_is_the_lowest(bad):
    from harness.subscription import token_enforcement

    _put(rs.NAME, {"ceiling": 300, "tokens": bad})
    s = ts.current()
    if bad is None:
        assert s.task_limit == ts.TASK_DEFAULT and not s.saved
        return
    assert s.task_limit == 500_000 and s.saved
    assert token_enforcement.run_input_limit() == 500_000
    assert json.loads(ts.handoff())["task_limit"] == 500_000
    assert "Task token usage limit" in s.view()["notice"]
    assert rs.current().ceiling == 300


# ------------------------------------------------------------------ provider switches


# A connection switch saved as anything but true or false is off where requests are decided,
# for a paid API and a subscription; a "permitted" value of the wrong type turns every
# connection off; a switch saved as true, or not saved, is on.
@pytest.mark.parametrize("bad", NOT_SWITCHES)
def test_an_unusable_connection_switch_is_off_where_requests_are_decided(bad):
    _put("providers.json", {"version": 1, "permitted": {"anthropic": bad, "claude-code": bad,
                                                        "openai": True}})
    for route in ("anthropic", "claude-code"):
        assert accounts.gate_state(route) == "off"
        d = dg.decide(route, auth=dg.Authorization(position=0))
        assert not d.ok and d.code == dg.TURNED_OFF
        assert accounts.permissions()[route] is False
    assert accounts.gate_state("openai") == "on" and accounts.gate_state("chatgpt") == "on"
    _put("providers.json", {"version": 1, "permitted": [bad]})
    assert {accounts.gate_state(r) for r in providers.registry()} == {"off"}
    assert set(accounts.permissions().values()) == {False}


# Turning one connection on keeps the other saved switches as they were: a damaged one stays
# off, it is not rewritten as on.
def test_turning_one_connection_on_leaves_a_damaged_switch_off():
    _put("providers.json", {"version": 1, "permitted": {"anthropic": "yes", "openai": False}})
    accounts.set_permitted("openai", True)
    doc = json.loads((paths.config_dir() / "providers.json").read_text())
    assert doc["permitted"] == {"anthropic": "yes", "openai": True}
    assert accounts.gate_state("anthropic") == "off" and accounts.gate_state("openai") == "on"


# A disconnection marker map of the wrong type disconnects every connection; a marker with a
# time that is not a number still disconnects its connection.
@pytest.mark.parametrize("marks", [["anthropic"], "anthropic", 1, None, True])
def test_unusable_disconnection_markers_never_connect_a_route(marks):
    _put("providers.json", {"version": 1, "disconnected": marks})
    assert {accounts.gate_state(r) for r in providers.registry()} == {"disconnected"}
    assert set(accounts.disconnected()) == set(providers.registry())
    _put("providers.json", {"version": 1, "disconnected": {"anthropic": "yesterday",
                                                           "openai": float("nan")}})
    assert accounts.gate_state("anthropic") == accounts.gate_state("openai") == "disconnected"
    assert accounts.gate_state("chatgpt") == "on"


# A revoked fingerprint stays revoked whatever its generation reads as. A damaged generation
# makes the route read as disconnected (on the page too), so nothing held from before a
# Disconnect is admitted, not even under the generation read now; connecting it again writes a
# new generation above every earlier count, and only then is a fresh credential admitted.
def test_a_damaged_generation_or_revocation_keeps_old_credentials_refused():
    fp = provider_keys.fingerprint("sk-ant-" + "x" * 30)
    _put("providers.json", {"version": 1, "revoked": {"anthropic": {fp: "2"}},
                            "generation": {"anthropic": 3}})
    assert accounts.gate_state("anthropic", fingerprint=fp) == "disconnected"
    assert fp in accounts.revoked("anthropic")
    _put("providers.json", {"version": 1, "revoked": {"anthropic": [fp]}})
    assert accounts.gate_state("anthropic", fingerprint=fp) == "disconnected"
    for bad in ("3", -1, 2.0, None, [3]):
        _put("providers.json", {"version": 1, "generation": {"anthropic": bad}})
        now = accounts.generation("anthropic")
        assert now >= int(time.time()) - 5
        for held in (None, 0, 1, 2, 3, 4, now):
            assert accounts.gate_state("anthropic", generation=held) == "disconnected", (bad, held)
        assert "anthropic" in accounts.disconnected()
        assert accounts.credential_stale("anthropic", generation=accounts.generation("anthropic"))
        assert accounts.gate_state("openai", generation=0) == "on"
    # Connected again (a key saved, a sign-in completed): a new generation is written.
    assert accounts.clear_disconnected("anthropic")
    fresh = accounts.generation("anthropic")
    assert fresh >= int(time.time()) - 5 and "anthropic" not in accounts.disconnected()
    assert accounts.gate_state("anthropic", generation=fresh) == "on"
    for held in (0, 1, 2, 3, 4):
        assert accounts.gate_state("anthropic", generation=held) == "disconnected"
    # A "generation" value of the wrong type: every route; reconnecting one leaves the others so.
    _put("providers.json", {"version": 1, "generation": "lots"})
    assert {accounts.gate_state(r, generation=0) for r in providers.registry()} == {"disconnected"}
    assert accounts.clear_disconnected("openai")
    assert accounts.gate_state("openai", generation=accounts.generation("openai")) == "on"
    assert accounts.gate_state("chatgpt", generation=0) == "disconnected"
    assert accounts.gate_state("openai", generation=0) == "disconnected"


# Remote access is on only when the file says exactly true: "false", 1, "yes" or null leave
# other devices out; an enabled_at that is not a number does not break the request check.
@pytest.mark.parametrize("bad", ["false", "true", 1, "yes", None, [], {"on": True}])
def test_remote_access_is_on_only_when_saved_as_exactly_true(bad):
    _put("remote-access.json", {"enabled": bad, "origin": "https://haskap.example.org"})
    assert remote_access.load().enabled is False
    _put("remote-access.json", {"enabled": True, "origin": "https://haskap.example.org",
                                "enabled_at": "noon"})
    r = remote_access.load()
    assert r.enabled is True and r.enabled_at == 0.0


# ------------------------------------------------------------------ keys, profiles, teams


# A key file or check results file whose sections have the wrong type reads as no saved key and
# no check, without raising, and an unknown recorded check state reads as not checked.
@pytest.mark.parametrize("bad", [[], "x", 3, None])
def test_damaged_key_and_status_files_read_as_nothing_saved(bad):
    _put("provider-keys.json", {"version": 1, "keys": bad})
    _put("provider-status.json", {"version": 1, "checks": bad, "verified": bad})
    assert provider_keys.saved_key("ANTHROPIC_API_KEY") is None
    assert provider_keys.status("anthropic")["state"] == "not_configured"
    assert provider_keys.offered("anthropic") is None
    key = "sk-ant-" + "k" * 40
    provider_keys.save("anthropic", key)
    _put("provider-status.json", {"version": 1, "checks": {
        "ANTHROPIC_API_KEY": {"fingerprint": provider_keys.fingerprint(key), "state": "great"}}})
    assert provider_keys.status("anthropic")["state"] == "unchecked"


# Agent profiles whose "profiles" or "backups" have the wrong type read as nothing saved (no
# crash on loading, the page or model selection); a save keeps the damaged file aside first.
@pytest.mark.parametrize("bad", [["builder"], "builder", 3])
def test_damaged_agent_profiles_read_as_unsaved_and_are_kept_aside(bad):
    path = _put("agent-profiles.json", {"version": 1, "profiles": bad})
    assert ap.get("builder") is None and ap.saved() == {}
    assert pd.profile_seats(ap.saved())
    mine = {"route": "claude-code", "model": "anthropic/claude-opus-5-5"}
    _put("agent-profiles.json", {"version": 1, "profiles": {
        "builder": {"primary": mine, "backups": 5, "saved_at": "noon"}}})
    got = ap.get("builder")
    assert got.primary == mine and got.backups == [] and got.saved_at == 0.0
    _put("agent-profiles.json", {"version": 1, "profiles": bad})
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(ap, "validate", lambda *a, **k: [])
        ap.save("builder", mine, [])
    assert ap.get("builder").primary == mine
    kept = list(path.parent.glob("agent-profiles.json.damaged-*"))
    assert kept and json.loads(kept[0].read_text())["profiles"] == bad


# The recommended setup's state file with every key of the wrong type, damaged stamps, events
# and backups neither breaks the summary, Apply, the fill or the notice, nor makes a saved
# profile read as Haskap's own to replace: a stamp that is not a number never matches.
def test_a_damaged_recommended_setup_state_breaks_nothing_and_keeps_the_saved_choice(monkeypatch):
    from tests.planning.test_profile_defaults import world

    rts = world()
    monkeypatch.setattr(accounts, "routes", lambda cwd=None: rts)
    mine = {"route": "claude-code", "model": "anthropic/claude-opus-5-5"}
    ap._write({"builder": {"primary": mine, "backups": "none", "saved_at": "12"}})
    damaged = {"seen": 5, "auto": ["builder"], "recommended": "all", "owner": [1],
               "events": {"at": 1}, "applied": "x"}
    _put("profile-defaults.json", damaged)
    bdir = paths.config_dir() / pd.BACKUP_DIR
    bdir.mkdir(parents=True, exist_ok=True)
    (bdir / "agent-profiles-20260101-000000.json").write_text(json.dumps(
        {"taken_at": "noon", "profiles": {}, "changes": 4}))
    out = pd.summary(rts)
    assert out["backups"][0]["changed"] == 0 and out["backups"][0]["taken_at"] > 0
    builder = next(a for a in out["proposal"]["agents"] if a["profile"] == "builder")
    assert builder["standing"] == "unknown" and "builder" in out["kept"]
    # Marks and owner records with stamps that are not numbers: still never "recommended".
    for stamp in ("12", None, float("nan"), True, [12]):
        _put("profile-defaults.json", {
            "recommended": {"builder": {"chain": [mine], "saved_at": stamp}},
            "owner": {"builder": stamp},
            "events": [{"at": stamp, "filled": ["builder"]}, {"at": time.time(), "filled": 3},
                       "junk"]})
        p = pd.plan(rts)
        assert pd.standing("builder", pd._profiles_raw(), p["marks"], pd.state()) == "unknown"
        assert not any(c["profile"] == "builder" for c in p["changes"])
        assert pd.notice() == ""
    # The fill and Apply run on a damaged state and keep the person's choice.
    _put("profile-defaults.json", damaged)
    pd.fill_new_connections(rts)
    assert ap.get("builder").primary == mine
    pd.apply(rts)
    assert ap.get("builder").primary == mine
    assert all(isinstance(x, str) for x in pd.state()["seen"])


# Saved teams with a saved_at or version that is not a number are listed (as 0), newest first.
def test_saved_teams_with_unusable_numbers_are_listed():
    d = saved_teams.teams_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / "a.json").write_text(json.dumps({"name": "A", "saved_at": "noon", "version": "v4",
                                          "parameters": {}}))
    (d / "b.json").write_text(json.dumps({"name": "B", "saved_at": 5.0, "parameters": {}}))
    teams = saved_teams.list_teams()
    assert [t["id"] for t in teams] == ["b", "a"]
    assert teams[1]["saved_at"] == 0.0 and teams[1]["version"] == 0
