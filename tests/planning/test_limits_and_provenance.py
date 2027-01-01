# tests/planning/test_limits_and_provenance.py
# Purpose: Checks how Apply recommended setup reads usage limits and who chose a saved profile.
# Used by: pytest (scripts/run_tests.py collects it); its helpers are also imported by
#   tests/ui/test_defaults_preview.py.
# A limit record demotes a plan's models only while its state says limited now (a record open for
# one attempt counts as none), and the preview and the command line say the demotion. A saved
# profile with no record of who chose it is shown as unknown and kept unless ticked; a profile an
# earlier automatic fill wrote is recognised from that fill's event. Connections are simulated
# through the real accounts._limit_route (the one rule, limit_state) and the real availability;
# nothing is sent to any provider.

from __future__ import annotations

import json
import time

import pytest

from harness import providers
from harness.providers import accounts
from harness.runtime import agent_profiles as ap
from harness.runtime import profile_defaults as pd
from harness.runtime import recommend as rc

SUBS = ("claude-code", "chatgpt", "kimi-code", "glm-coding")
PLUS_HS = {"kimi-for-coding-highspeed": {"problem": "plan", "limited": True, "persistent": True,
                                          "reason": "Not included in your Kimi Code plan (Plus)."}}
NOW = time.time()
# The three states of a ChatGPT plan's limit record.
RECORDS = {
    "none": None,
    # At its usage limit until a reset a day from now, as all the tests together take hours: it stands.
    "standing": {"at": NOW - 600, "reset_at": NOW + 86_400},
    # Refused with no reset time, then a person allowed one attempt: open.
    "attempt_allowed": {"at": NOW - 900, "attempts": 1, "last_refused_at": NOW - 900,
                        "retry_granted_at": NOW - 60},
}
LINE = "ChatGPT plan is at its usage limit, so its models are placed after others."


# Builds simulated routes: ChatGPT with the given limit record, the other subscriptions ready
# (Kimi Code with its high-speed model marked as outside the Plus plan), every other provider not
# connected.
# Returns: A dict of route id to accounts.Route.
def world(chatgpt=None) -> dict:
    out = {}
    for a in providers.registry().values():
        if a.id == "chatgpt":
            out[a.id] = accounts._limit_route(a, chatgpt, None)
        elif a.id in SUBS:
            out[a.id] = accounts.Route(adapter=a, connected=True, permitted=True, state="ready",
                                       model_limits=PLUS_HS if a.id == "kimi-code" else None)
        else:
            out[a.id] = accounts.Route(adapter=a, connected=False, permitted=True,
                                       state="not_connected", reason="Connect it.")
    return out


# Returns: Each profile's proposed chain, for the agents that have one.
def chains(out) -> dict[str, list[dict]]:
    return {a["profile"]: a["proposed"] for a in out["agents"] if a["proposed"]}


# Returns: How many proposed chains have their primary on the given route.
def primaries_on(out, route: str) -> int:
    return sum(c[0]["route"] == route for c in chains(out).values())


# ChatGPT's models are placed after the others (never dropped) and the limit is said only for a
# standing limit; no record, or one open for an attempt, changes nothing.
@pytest.mark.parametrize("state", list(RECORDS))
def test_a_limit_counts_only_while_its_record_says_limited(state):
    rts = world(RECORDS[state])
    st = accounts.limit_state(RECORDS[state])
    opts = [o for o in rc.option_list("reviewer-security", rts) if o.route == "chatgpt"]
    assert opts
    assert {o.limit for o in opts} == {state == "standing"}, (state, st)
    calm = pd.for_profiles(world(None), saved={})
    out = pd.for_profiles(rts, saved={})
    if state == "standing":
        # Placed after the others, never dropped, and said.
        assert primaries_on(out, "chatgpt") < primaries_on(calm, "chatgpt")
        assert any(e["route"] == "chatgpt" for c in chains(out).values() for e in c), chains(out)
        assert out["limits"] == [LINE] and LINE in out["gaps"]
    else:
        # No record, or one that is open for an attempt: as if none, nothing said.
        assert chains(out) == chains(calm), state
        assert out["limits"] == [] and not [g for g in out["gaps"] if "usage limit" in g]


# The setup summary carries the demotion line and a "Note:" line for a standing limit, and no
# usage-limit line once the record is open for an attempt.
def test_the_preview_and_the_command_line_say_the_demotion(monkeypatch):
    rts = world(RECORDS["standing"])
    monkeypatch.setattr(accounts, "routes", lambda cwd=None: rts)
    for d in ap.PROFILES:
        ap.clear(d.id)
    s = pd.summary(rts)
    assert s["proposal"]["limits"] == [LINE]
    assert f"Note: {LINE}" in s["lines"]
    calm = world(RECORDS["attempt_allowed"])
    monkeypatch.setattr(accounts, "routes", lambda cwd=None: calm)
    assert not [x for x in pd.summary(calm)["lines"] if "usage limit" in x]


# ------------------------------------------------------------------ who chose a profile


# Provides simulated routes with no limit, accounts.routes patched to return them, every agent
# profile cleared and the setup's fill state emptied.
@pytest.fixture
def owner(monkeypatch):
    rts = world(None)
    monkeypatch.setattr(accounts, "routes", lambda cwd=None: rts)
    for d in ap.PROFILES:
        ap.clear(d.id)
    pd._save_state({})
    return rts


MINE = {"route": "claude-code", "model": "anthropic/claude-opus-5-5"}


# Writes profiles straight into the agent-profile file with no record of who chose them, as a
# hand edit leaves them.
# Side effects: Creates or updates the agent-profile file.
def _raw_write(profiles: dict) -> None:
    data = json.loads(ap._path().read_text(encoding="utf-8")) if ap._path().exists() else {"profiles": {}}
    data.setdefault("profiles", {}).update(profiles)
    ap._path().parent.mkdir(parents=True, exist_ok=True)
    ap._path().write_text(json.dumps(data), encoding="utf-8")


# Returns: Each profile's standing, action and action words from the current setup proposal.
def _acts(rts) -> dict[str, tuple[str, str, str]]:
    return {a["profile"]: (a["standing"], a["action"], a["action_words"])
            for a in pd.plan(rts)["proposal"]["agents"]}


# A profile nobody is recorded as choosing shows as unknown, is kept by Apply, and is replaced
# only when ticked; a recorded custom profile stays either way.
def test_a_profile_nobody_is_recorded_as_choosing_says_so_and_is_kept_unless_ticked(owner):
    _raw_write({"builder": {"primary": MINE, "backups": [], "saved_at": NOW - 86400}})
    ap.save("coordinator", MINE, [], rts=owner)                    # the owner's, recorded
    acts = _acts(owner)
    assert acts["builder"][:2] == ("unknown", "unknown"), acts["builder"]
    assert acts["builder"][2].startswith("No record of who chose this")
    assert acts["coordinator"][:2] == ("custom", "keep"), acts["coordinator"]
    p = pd.plan(owner)
    assert {"builder", "coordinator"} <= set(p["kept"]) and p["unknown"] == ["builder"]
    pd.apply(owner, expected=p["digest"])
    assert ap.get("builder").primary == MINE and ap.get("coordinator").primary == MINE
    # Ticked, it is replaced; the owner's own stays.
    p = pd.plan(owner, include=["builder"])
    pd.apply(owner, include=["builder"], expected=p["digest"])
    assert ap.get("builder").primary != MINE and ap.get("coordinator").primary == MINE


# A fill event without the fill's marks (a state as an unsupported development version left it)
# marks nothing: the profiles it lists read as unknown and Apply keeps them; the owner's own
# choice stays custom.
def test_a_fill_event_without_marks_marks_nothing(owner):
    stamp = NOW - 3600
    old = {"route": "kimi-code", "model": "kimi-code/kimi-for-coding"}
    _raw_write({pid: {"primary": old, "backups": [], "saved_at": stamp}
                for pid in ("builder", "test-engineer", "coordinator")})
    pd._save_state({"seen": list(SUBS), "events": [
        {"at": stamp + 0.02, "routes": ["kimi-code"], "filled": ["builder", "coordinator"]}]})
    ap.save("coordinator", MINE, [], rts=owner)                    # changed since, by the owner
    acts = _acts(owner)
    assert acts["builder"][:2] == ("unknown", "unknown")
    assert acts["coordinator"][:2] == ("custom", "keep")
    assert acts["test-engineer"][:2] == ("unknown", "unknown")
    p = pd.plan(owner)
    pd.apply(owner, expected=p["digest"])
    assert ap.get("builder").primary == old and ap.get("test-engineer").primary == old
    assert ap.get("coordinator").primary == MINE


# A profile restored from a setup backup counts as the person's own choice (custom, kept).
def test_restored_profiles_are_the_owners(owner):
    _raw_write({"builder": {"primary": MINE, "backups": [], "saved_at": NOW - 86400}})
    p = pd.plan(owner, include=["builder"])
    pd.apply(owner, include=["builder"], expected=p["digest"])
    pd.restore(pd.backups()[0]["name"])
    assert _acts(owner)["builder"][:2] == ("custom", "keep")
