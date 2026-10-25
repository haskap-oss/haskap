# tests/planning/test_role_setup.py
# Purpose: Checks each role's reasoning setting and what Apply writes from the recommended
#   setup's preview (harness.runtime.role_setup, profile_defaults).
# Used by: pytest (scripts/run_tests.py collects it).
# What is checked is state: the reasoning setting each call is sent, and what Apply writes:
# only empty and still-recommended profiles, a customised one only when named, nothing when the
# preview is stale. Which chains are proposed is checked as invariants in
# test_recommended_setup.py. Connection routes are built in memory; nothing is sent to any
# provider.

from __future__ import annotations

import json

import pytest

from harness import providers
from harness.providers import accounts
from harness.runtime import agent_profiles as ap
from harness.runtime import profile_defaults as pd
from harness.runtime import role_setup as rs

SUBS = ("claude-code", "chatgpt", "kimi-code", "glm-coding")
APIS = ("anthropic", "openai", "kimi")
FAMILY = {"claude-code": "anthropic", "anthropic": "anthropic", "chatgpt": "openai",
          "openai": "openai", "kimi-code": "moonshot", "kimi": "moonshot",
          "glm-coding": "zai", "glm": "zai"}
PLUS_HS = {"kimi-for-coding-highspeed": {"problem": "plan", "limited": True, "persistent": True,
                                          "reason": "Not included in your Kimi Code plan (Plus)."}}
NO_HAIKU = {"claude-haiku-5-5": {"problem": "plan", "limited": True, "persistent": True,
                                 "reason": "Not included in your Claude plan."}}


# Returns: an accounts.Route for adapter `aid` in `state` (an unsupported adapter that is not
#   "not_connected" reads as "unsupported"), with the given per-model limits.
def route(aid, state="ready", model_limits=None):
    a = providers.adapter(aid)
    if a.unsupported and state != "not_connected":
        state = "unsupported"
    return accounts.Route(adapter=a, connected=state != "not_connected", permitted=True,
                          state=state, reason="" if state == "ready" else "Connect it.",
                          model_limits=model_limits)


# Returns: {adapter id: Route} for every registered provider: `connected` ones ready, `off` ones
#   turned off, the rest not connected. Kimi Code always carries the Plus-plan highspeed limit.
def world(connected=SUBS, limits=None, off=()):
    limits = {"kimi-code": PLUS_HS, **(limits or {})}
    out = {}
    for a in providers.registry().values():
        if a.id in off:
            out[a.id] = accounts._off(a)
        elif a.id in connected:
            out[a.id] = route(a.id, model_limits=limits.get(a.id))
        else:
            out[a.id] = route(a.id, "not_connected")
    return out


# ------------------------------------------------------------------ particular worlds


# Maps each role call to its agent profile and each tier to its reasoning effort per route
# (none for Kimi Code, GLM Coding, or a GLM model on Claude Code); every profile has a tier.
def test_the_call_s_profile_and_effort():
    assert rs.profile_for_call("builder") == "builder"
    assert rs.profile_for_call("builder", delegation="h1") == "lead-builder"
    assert rs.profile_for_call("security_reviewer", delegation="h") == "lead-reviewer"
    assert rs.profile_for_call("helper", permissions="reader") == "research-helper"
    assert rs.profile_for_call("helper", permissions="reviewer") == "reviewer-helper"
    assert rs.profile_for_call("synthesizer") == "coordinator"
    assert rs.effort_for("lead-builder", "claude-code", "anthropic/claude-opus-5-5") == "high"
    assert rs.effort_for("lead-builder", "chatgpt", "openai/gpt-6.1-sol") == "medium"
    assert rs.effort_for("coordinator", "chatgpt", "openai/gpt-6-luna") == "low"
    assert rs.effort_for("coordinator", "claude-code", "anthropic/claude-haiku-5-5") == "medium"
    assert rs.effort_for("builder", "kimi-code", "kimi-code/kimi-for-coding") is None
    assert rs.effort_for("reviewer-helper", "glm-coding", "glm-coding/glm-5.3-flash") is None
    # A GLM model reached through Claude Code takes no Claude effort either.
    assert rs.effort_for("builder", "claude-code", "glm-coding/glm-5.3") is None
    assert set(rs.TIERS) == {p.id for p in ap.PROFILES}
    assert all(t.sources and all(s in rs.SOURCES for s in t.sources) for t in rs.TIERS.values())


# Claude Code's argv carries `--effort` only for a level it accepts, and none when unset; a
# turn on the GLM Coding Plan profile starts Claude Code with no `--effort` even when the call
# names one, while the same turn on the Claude profile passes it on.
# Setup: the sandbox launch is replaced by one that records the argv and refuses to start.
def test_claude_code_is_told_the_effort_but_not_for_glm(monkeypatch):
    from harness.subscription import claude_code as cc
    from harness.subscription import claude_runtime as cr

    base = {"model": "claude-opus-5-5", "instructions": "I", "mcp": None, "session": "s",
            "resume": False, "output_schema": None, "max_requests": None}
    argv = cr.flags(**base, effort="high")
    assert argv[argv.index("--effort") + 1] == "high"
    assert "--effort" not in cr.flags(**base)
    assert "--effort" not in cr.flags(**base, effort="bogus")
    launched = []

    # Stand-in cc.jail_argv: records the Claude Code argv, then refuses to start it.
    def refuse(argv, **_kw):
        launched.append(argv)
        raise cc.Unavailable("not started in this test")

    monkeypatch.setattr(cc, "jail_argv", refuse)
    for profile, model in ((cc.CLAUDE, "claude-opus-5-5"), (cc.GLM_CODING, "glm-coding/glm-5.3")):
        rt = cr.ClaudeRuntime(instructions="I", profile=profile)
        rt.model = model
        out = rt.run_turn("s", [], output_schema=None, effort="high")
        assert out.error["code"] == "haskapRuntimeUnavailable", out.error
    claude, glm = launched
    assert claude[claude.index("--effort") + 1] == "high"
    assert "--model" in glm and "--effort" not in glm, glm


# ------------------------------------------------------------------ Apply: preview, keep, digest


# A chain the person saved: Claude Opus on Claude Code.
MINE = {"route": "claude-code", "model": "anthropic/claude-opus-5-5"}


# Returns: the profiles in the agent profiles file, or {} when the file does not exist.
def _store() -> dict:
    p = ap._path()
    return json.loads(p.read_text())["profiles"] if p.exists() else {}


# Provides the default world's routes (accounts.routes patched to return them) with every
# agent profile cleared.
@pytest.fixture
def owner(monkeypatch):
    rts = world()
    monkeypatch.setattr(accounts, "routes", lambda cwd=None: rts)
    for d in ap.PROFILES:
        ap.clear(d.id)
    return rts


# The preview marks a customised profile "keep", fills the rest and writes nothing; Apply then
# fills only those, and a later Apply after Haiku leaves the plan updates them, keeping builder.
def test_the_preview_shows_what_apply_does_to_each_profile_and_keeps_a_customised_one(owner):
    ap.save("builder", MINE, [], rts=owner)
    before = _store()
    p = pd.plan(owner)
    acts = {a["profile"]: a["action"] for a in p["proposal"]["agents"]}
    assert acts["builder"] == "keep" and p["kept"] == ["builder"]
    assert all(acts[x.id] == "fill" for x in ap.PROFILES if x.id != "builder")
    row = next(a for a in p["proposal"]["agents"] if a["profile"] == "builder")
    assert row["current"] == [MINE] and row["proposed"] != [MINE]      # the diff is shown
    assert _store() == before                                          # a preview writes nothing
    out = pd.apply(owner, expected=p["digest"])
    assert ap.get("builder").chain() == [MINE]
    assert {c["profile"] for c in out["changes"]} == {x.id for x in ap.PROFILES} - {"builder"}
    # The profiles Apply wrote are the recommended setup's: a later Apply (here after Haiku leaves
    # the plan) updates them, still keeping builder.
    rts2 = world(limits={"claude-code": NO_HAIKU})
    p2 = pd.plan(rts2)
    acts2 = {a["profile"]: a["action"] for a in p2["proposal"]["agents"]}
    assert acts2["builder"] == "keep"
    assert "update" in acts2.values() and "fill" not in acts2.values()
    pd.apply(rts2, expected=p2["digest"])
    assert ap.get("builder").chain() == [MINE]
    assert all(e["model"] != "anthropic/claude-haiku-5-5" for c in ap.saved().values() for e in c.chain())


# A profile the person saves after Apply is kept by the next preview, even when the
# recommendation has changed.
def test_a_profile_the_owner_changes_after_apply_becomes_theirs(owner):
    pd.apply(owner, expected=pd.plan(owner)["digest"])
    ap.save("coordinator", MINE, [], rts=owner)
    p = pd.plan(world(limits={"claude-code": NO_HAIKU}))
    acts = {a["profile"]: a["action"] for a in p["proposal"]["agents"]}
    assert acts["coordinator"] == "keep"


# Apply replaces a customised profile when it is named in `include`, with the previewed chain.
def test_a_customised_profile_is_replaced_only_when_named(owner):
    ap.save("builder", MINE, [], rts=owner)
    p = pd.plan(owner)
    pd.apply(owner, include=["builder"], expected=p["digest"])
    assert ap.get("builder").chain() != [MINE]
    assert ap.get("builder").chain() == next(a["proposed"] for a in p["proposal"]["agents"]
                                             if a["profile"] == "builder")


# Apply refuses a preview whose digest no longer matches (PreviewChanged), writing no profiles
# and no backup.
def test_a_stale_preview_writes_nothing(owner):
    p = pd.plan(owner)
    ap.save("builder", MINE, [], rts=owner)                            # changed since the preview
    before = _store()
    with pytest.raises(pd.PreviewChanged):
        pd.apply(owner, expected=p["digest"])
    assert _store() == before and pd.backups() == []


# A state without the `recommended` marks (as an unsupported development version left it)
# marks nothing: no profile is read from the last Apply's backup, each reads as having no
# record of who chose it and is kept.
def test_a_state_without_recommended_marks_marks_nothing(owner):
    p = pd.plan(owner)
    pd.apply(owner, expected=p["digest"])
    st = pd.state()
    st.pop("recommended")
    pd._save_state(st)
    again = pd.plan(owner)
    acts = {a["profile"]: a["standing"] for a in again["proposal"]["agents"]}
    assert set(acts.values()) == {"unknown"} and again["changes"] == []


# After a restore every restored profile is the person's own (custom), even one that holds
# exactly what an earlier Apply wrote, at that time, and the next preview keeps every one.
def test_after_a_restore_every_restored_profile_is_custom(owner):
    pd.apply(owner, expected=pd.plan(owner)["digest"])
    rts2 = world(limits={"claude-code": NO_HAIKU})
    pd.apply(rts2, expected=pd.plan(rts2)["digest"])
    pd.restore(pd.backups()[0]["name"])                               # what the first Apply wrote
    assert pd.state()["recommended"] == {}
    standing = {a["profile"]: a["standing"] for a in pd.plan(owner)["proposal"]["agents"]}
    assert set(standing.values()) == {"custom"}, standing
    assert all(a["action"] in ("keep", "same") for a in pd.plan(rts2)["proposal"]["agents"])
