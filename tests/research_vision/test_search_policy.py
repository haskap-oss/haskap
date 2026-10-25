# tests/research_vision/test_search_policy.py
# Purpose: Checks the web search permission policy (harness.research.search_policy), its
#   settings (harness.runtime.search_settings) and the record a run keeps of it.
# Used by: pytest (scripts/run_tests.py collects it); tests/ui/test_search_permission.py
#   imports it.
#
# Checked as behaviour: the precedence for every combination of the global
# switch, the run level, the profile's setting, an override and the task's
# decision; the Auto decision for example tasks; the record a run keeps, which
# later changes never widen; what each permission lets a call have (web_search,
# fetch_url); and the reason given for each cause of a required search that
# cannot run. Stand-ins only: no request leaves this machine and nothing here
# starts a search.

from __future__ import annotations

import itertools
import json

import pytest

from harness.research import routes
from harness.research import search_policy as sp
from harness.runtime import agent_profiles as ap
from harness.runtime import search_settings as ss
from harness.workflow import v4
from tests.support import team_world as tw
from tests.support.team_world import (
    ANTHROPIC_API,
    CLAUDE,
    CLAUDE_SUB,
    GPT,
    OPENAI_API,
    sel,
)


# Function-scoped fixture: scratch XDG directories and stand-in routes.
# Returns: The routes, the configuration and the scratch directory.
@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv(ss.ENV, raising=False)
    rts = tw.routes(monkeypatch)
    return {"rts": rts, "cfg": tw.config(), "tmp": tmp_path}


# Saves a team with research on research (default the Claude subscription) and builds
# its parameters.
# Returns: The parameters.
def _team(world, stack=None, research=None, **kw):
    tw.save_team(world["rts"], research=research or [sel(CLAUDE_SUB, CLAUDE)])
    return v4.build_parameters(world["cfg"], stack, **kw)


# ------------------------------------------------------------------ precedence

# Returns: The expected reason from the six precedence steps in order: global switch,
#   run Disable, profile Off (or an override), run Enable, profile On, then the task's
#   decision.
def _oracle(enabled, mode, setting, override, task):
    if not enabled:
        return sp.GLOBAL_OFF                                  # 1
    if mode == sp.DISABLE:
        return sp.RUN_OFF                                     # 2
    if setting == "off":
        return sp.OVERRIDE if override else sp.PROFILE_OFF    # 3
    if mode == sp.ENABLE:
        return sp.RUN_ENABLED                                 # 4
    if setting == "on":
        return sp.PROFILE_ON                                  # 5
    return sp.AUTO_TASK if task else sp.AUTO_NOT_NEEDED       # 6


# For every combination of switch, run level, setting, override and task, the decision's
# reason, search and fetch follow the six precedence steps, and fetch is refused only by
# an explicit restriction.
@pytest.mark.parametrize("enabled,mode,setting,override,task", list(itertools.product(
    (True, False), sp.RUN_MODES, ("auto", "on", "off"), (False, True), (False, True))))
def test_the_precedence_holds_for_every_combination(enabled, mode, setting, override, task):
    agents = {"research": {"profile": "research", "parent": None, "role": "rnd_compare"}}
    got = sp.decide(agents, enabled=enabled, mode=mode, settings={"research": setting},
                    overrides={"research"} if override else set(),
                    task=sp.TaskDecision(task, "t"))["research"]
    want = _oracle(enabled, mode, setting, override, task)
    assert got.reason == want
    assert got.search is (want in (sp.RUN_ENABLED, sp.PROFILE_ON, sp.OVERRIDE, sp.AUTO_TASK))
    # External research is prohibited only by an explicit restriction: an
    # agent that just does not need to search still reads named pages.
    assert got.fetch is (want not in (sp.GLOBAL_OFF, sp.RUN_OFF, sp.PROFILE_OFF))


# The precedence rules hold one by one: global off beats Enable and an override, Disable
# beats On, Enable never overrides an explicit Off without the person's override, and
# Auto follows the task.
def test_the_owners_rules_read_as_a_table():
    a = {"r": {"profile": "research", "parent": None, "role": "rnd_compare"}}

    # Returns: The research agent's decision with the defaults changed by kw.
    def one(**kw):
        base = {"enabled": True, "mode": sp.PROFILE, "settings": {"research": "auto"}, "overrides": set(),
                    "task": sp.TaskDecision(False)}
        return sp.decide(a, **{**base, **kw})["r"]

    # Global disable beats a run-level Enable and an override.
    assert one(enabled=False, mode=sp.ENABLE, overrides={"r"}).reason == sp.GLOBAL_OFF
    # Run-level Disable beats a profile On.
    assert one(mode=sp.DISABLE, settings={"research": "on"}).reason == sp.RUN_OFF
    # Run-level Enable never silently overrides an explicit Off ...
    assert one(mode=sp.ENABLE, settings={"research": "off"}).search is False
    # ... only the person's override for this run does.
    assert one(mode=sp.ENABLE, settings={"research": "off"}, overrides={"r"}).reason == sp.OVERRIDE
    # Run-level Enable lets an Auto agent search whatever the task decided.
    assert one(mode=sp.ENABLE).reason == sp.RUN_ENABLED
    # Auto is neither On nor Off: it follows the task.
    assert one(task=sp.TaskDecision(True)).reason == sp.AUTO_TASK
    assert one(task=sp.TaskDecision(False)).reason == sp.AUTO_NOT_NEEDED
    assert one(settings={"research": "on"}, task=sp.TaskDecision(False)).reason == sp.PROFILE_ON
    assert one(settings={"research": "off"}, task=sp.TaskDecision(True)).reason == sp.PROFILE_OFF


# A helper under a lead that is Off is denied, an override of the helper does not lift
# its lead's Off, and a helper Off under an On lead stays Off unless overridden.
def test_a_helper_never_has_more_than_its_lead():
    agents = {"lead": {"profile": "lead-researcher", "parent": None, "role": "rnd_compare"},
              "h1": {"profile": "research-helper", "parent": "lead", "role": "helper"}}

    # Returns: The decisions for the lead and helper with the given settings.
    def run(lead, helper, mode=sp.PROFILE, overrides=()):
        return sp.decide(agents, enabled=True, mode=mode,
                         settings={"lead-researcher": lead, "research-helper": helper},
                         overrides=set(overrides), task=sp.TaskDecision(True))

    got = run("off", "on")
    assert got["h1"].reason == sp.PARENT_DENIED and not got["h1"].search and not got["h1"].fetch
    got = run("auto", "auto")
    assert got["lead"].search and got["h1"].search
    got = run("on", "off")
    assert got["lead"].search and got["h1"].reason == sp.PROFILE_OFF
    got = run("on", "off", overrides=["h1"])
    assert got["h1"].reason == sp.OVERRIDE and got["h1"].search
    # An override of the helper does not lift its lead's Off.
    got = run("off", "off", mode=sp.ENABLE, overrides=["h1"])
    assert got["h1"].reason == sp.PARENT_DENIED


# ------------------------------------------------------------------ Auto

EXAMPLES = [
    (("Look up the current documentation for the requests library's Session.mount and "
     "summarise how adapters are chosen."), True),
    ("Research recent developments in WebGPU support across the major browsers.", True),
    (("Refactor the parser module: extract the tokenizer into its own file and rename the "
     "helper functions."), False),
    ("Review the local changes in src/auth.py for bugs and missing tests.", False),
    (("Is our pinned pydantic 2.7 compatible with FastAPI 0.120? Check current compatibility "
     "and upgrade if needed."), True),
    ("Generate documentation for the CLI commands in this repository.", False),
    (("Update the README installation guide and verify the upstream install instructions and "
     "links are still correct."), True),
    ("Compute the mean and variance of the numbers in data.csv supplied with the task.", False),
    # Choosing among outside libraries, with current sources cited: discovery.
    ("Compare CSV libraries and pick one. The choice cites current sources.", True),
    ("total_pages floors where it must round up: use ceiling division and add a test.", False),
]


# Auto's rules classify each example task as needing search or not, with a reason.
@pytest.mark.parametrize("text,searches", EXAMPLES)
def test_auto_decides_from_the_task(text, searches):
    d = sp.classify(text)
    assert d.search is searches and d.by == "rules" and d.why


# Auto names research and the builder for a compatibility check, research and
# Documentation for a documentation check, and does not search for an offline task.
def test_auto_names_who_searches_for_a_compatibility_or_documentation_check():
    assert set(sp.classify(EXAMPLES[4][0]).members) == {"research", "builder"}
    assert set(sp.classify(EXAMPLES[6][0]).members) == {"research", "documentation"}
    assert sp.classify("Do this offline: latest docs are not needed").search is False


# The planner's decision overrides the rules, required search means search, the rules
# read the task without a planner decision, and a builder searches under Auto only when
# named.
@pytest.mark.usefixtures("web_search_on")
def test_the_planners_decision_wins_over_the_rules_and_required_means_search(world):
    p = _team(world)
    rec = {"search": {"use": False, "why": "Local refactor.", "members": []}}
    got = sp.attach(p, planner=rec, task_text=EXAMPLES[0][0])
    assert got["search_task"] == {"search": False, "why": "Local refactor.", "by": "planner",
                                  "members": []}
    assert got["search_policy"]["agents"]["research"]["reason"] == sp.AUTO_NOT_NEEDED
    got = sp.attach(p, planner={**rec, "search_required": True})
    assert got["search_task"]["search"] is True
    # No planner decision: the rules read the task.
    got = sp.attach(p, task_text=EXAMPLES[1][0])
    assert got["search_task"]["by"] == "rules"
    assert got["search_policy"]["agents"]["research"]["reason"] == sp.AUTO_TASK
    # A builder searches under Auto only when the decision names it.
    got = sp.attach(p, planner={"search": {"use": True, "why": "x", "members": ["builder"]}})
    agents = got["search_policy"]["agents"]
    assert agents["builder-a"]["reason"] == sp.AUTO_TASK
    assert agents["research"]["reason"] == sp.AUTO_NOT_NEEDED
    # The planner's own output reaches the recommendation.
    from harness.agents import schemas

    out = schemas.SetupOut(search=schemas.SearchPlanOut(use=True, why="Current docs.",
                                                        members=["research"]))
    assert out.search.use is True
    assert sp.from_planner({"search": {"use": True, "why": "w", "members": ["research"]}}) \
        == sp.TaskDecision(True, "w", by="planner", members=("research",))


# ------------------------------------------------------------------ settings and migration

# Web search is off until the person turns it on; reviewers and the Evaluator default to Off
# and the other listed roles to Auto; only values the person saved are written, and invalid
# values or profiles are refused.
def test_defaults_by_role_and_saved_values_are_kept(world):
    s = ss.current()
    assert s.enabled is False and s.fallback == "" and s.paid_enabled is False
    assert s.limit_per_run == routes.MAX_SEARCHES_PER_RUN
    assert {p.id for p in ap.PROFILES if s.mode_of(p.id) == "off"} == {
        "evaluator", "reviewer-security", "reviewer-architecture", "lead-reviewer",
        "reviewer-helper", "cad-reviewer"}
    for pid in ("research", "lead-researcher", "spec", "builder", "lead-builder",
                "documentation", "test-engineer"):
        assert s.mode_of(pid) == "auto"
    # A value the person saved is kept, defaults included (an explicit Auto
    # for a reviewer stays Auto); nothing else is written for them.
    assert ss.save_profile("reviewer-security", "auto")["ok"]
    assert ss.save_profile("research", "off")["ok"]
    from harness.runtime import private_json

    doc = json.loads((private_json.config_dir() / ss.NAME).read_text())
    assert doc["profiles"] == {"research": "off", "reviewer-security": "auto"}
    s = ss.current()
    assert s.mode_of("reviewer-security") == "auto" and s.mode_of("research") == "off"
    assert s.mode_of("reviewer-architecture") == "off"
    assert not ss.save_profile("research", "sometimes")["ok"]
    assert not ss.save_profile("nobody", "on")["ok"]


# Changing or clearing a profile's models keeps its web search setting.
def test_switching_models_never_changes_web_search(world):
    rts = world["rts"]
    tw.save("research", sel(CLAUDE_SUB, CLAUDE), rts=rts)
    ss.save_profile("research", "on")
    tw.save("research", sel(OPENAI_API, GPT), sel(ANTHROPIC_API, CLAUDE), rts=rts)
    assert ss.current().mode_of("research") == "on"
    ap.clear("research")
    assert ss.current().mode_of("research") == "on"


# Settings refuse a fallback search, a limit outside 1 to 100 and a non-boolean switch,
# and keep valid values.
def test_settings_refuse_what_they_cannot_hold(world):
    bad = ss.save({"fallback": "kimi"}, rts=world["rts"])
    assert not bad["ok"] and "never a fallback" in bad["errors"]["fallback"]
    assert not ss.save({"fallback": "openai"}, rts=world["rts"])["ok"]
    assert not ss.save({"limit_per_run": 0})["ok"]
    assert not ss.save({"limit_per_run": 101})["ok"]
    assert not ss.save({"enabled": "yes"})["ok"]
    assert ss.current() == ss.Settings(limit_per_run=routes.MAX_SEARCHES_PER_RUN)
    assert ss.save({"enabled": False, "limit_per_run": 5, "paid_enabled": True})["ok"]
    s = ss.current()
    assert (s.enabled, s.limit_per_run, s.paid_enabled) == (False, 5, True)


# Inside the sandbox, where the configuration folder is hidden, the run reads the
# settings its supervisor handed in, with each built-in profile's Network in commands (a run
# started inside the sandbox keeps it from there, search_policy.compute).
def test_a_sandboxed_run_reads_the_settings_its_supervisor_handed_in(world, monkeypatch):
    ss.save({"enabled": True})
    ss.save_profile("research", "off")
    assert ss.save_network("builder", True)["ok"]
    handed = ss.handoff()
    # Inside the sandbox the configuration folder is hidden: an empty one here, read as the
    # defaults (web search off).
    monkeypatch.setenv("XDG_CONFIG_HOME", str(world["tmp"] / "hidden"))
    assert ss.current().enabled is False
    monkeypatch.setenv(ss.ENV, handed)
    s = ss.current()
    assert s.enabled is True and s.mode_of("research") == "off"
    assert s.network == {"builder": True}
    assert sp.network_profiles({"builder-a": {"profile": "builder"}}, s) == ["builder"]


# ------------------------------------------------------------------ the run's record

# The team keeps each agent's permission; Disable turns everyone off and sets web_search
# off, Enable lists a profile Off for the person to allow, an override allows it, and a
# forged record or run level fails validation.
@pytest.mark.usefixtures("web_search_on")
def test_the_team_keeps_its_permissions_and_the_run_level_controls_them(world):
    p = _team(world)
    p = sp.attach(p, task_text=EXAMPLES[1][0])
    pol = p["search_policy"]
    assert pol["agents"]["research"]["search"] is True
    assert pol["agents"]["security-reviewer"]["reason"] == sp.PROFILE_OFF
    assert pol["agents"]["research"]["capable"] is True
    # A builder can be given web search when the run allows (as every role can).
    assert pol["agents"]["builder-a"]["capable"] is True
    # Disable for this run: nobody searches, and every route reads it from search_mode
    # (no other switch is written); choosing another level gives search back.
    off = sp.attach({**p, "search_mode": "disable"})
    assert "web_search" not in off and routes.selection(off).off
    assert not any(e["search"] or e["fetch"] for e in off["search_policy"]["agents"].values())
    back = sp.attach({**off, "search_mode": "profile"})
    assert not routes.selection(back).off and back["search_policy"]["agents"]["research"]["search"]
    # A profile Off is listed for the person to allow, never allowed for them.
    ss.save_profile("research", "off")
    on = sp.attach({**p, "search_mode": "enable"})
    assert on["search_policy"]["agents"]["research"]["reason"] == sp.PROFILE_OFF
    # (The reviewers, Off by their role's default, are listed too: every
    # role can be given web search, and only the person can allow it.)
    assert sp.affected(on) == [
        {"agent": "research", "profile": "research", "allowed": False},
        {"agent": "security-reviewer", "profile": "reviewer-security", "allowed": False},
        {"agent": "design-reviewer", "profile": "reviewer-architecture", "allowed": False}]
    ok = sp.attach({**on, "search_overrides": ["research"]})
    assert ok["search_policy"]["agents"]["research"]["reason"] == sp.OVERRIDE
    assert sp.affected(ok)[0]["allowed"] is True
    # Every field validates; a forged record does not.
    assert v4.check_parameters(ok, world["cfg"], tw.CONFIG) == []
    forged = {**ok, "search_policy": {"agents": {"research": {"search": "yes"}}}}
    assert [x.path for x in v4.check_parameters(forged, world["cfg"], tw.CONFIG)] == [
        "parameters.search_policy"]
    assert [x.path for x in v4.check_parameters({**ok, "search_mode": "always"}, world["cfg"],
                                                tw.CONFIG)] == ["parameters.search_mode"]


# Paid search selected while off in Settings is a parameter problem; once on, the route
# still waits for the run's spending approval.
def test_paid_search_is_never_implied_and_needs_settings_and_the_run(world):
    p = sp.attach({**_team(world), "search_connection": "kimi", "search_mode": "enable"})
    probs = v4.check_parameters(p, world["cfg"], tw.CONFIG)
    assert [x.path for x in probs] == ["parameters.search_connection"]
    assert "Paid search is off" in probs[0].message
    ss.save({"paid_enabled": True})
    p = sp.attach(p)
    assert v4.check_parameters(p, world["cfg"], tw.CONFIG) == []
    # Enabled everywhere and allowed by every rule, it is still not approved:
    # the route waits for the run's spending approval and cap.
    r = routes.resolve("claude-code", selected="kimi", rts=world["rts"])
    assert not r.ok and "approval" in r.refusal


# A run's kept record is not widened by later profile changes, and turning web search
# off in Settings narrows it until turned on again.
@pytest.mark.usefixtures("web_search_on")
def test_later_changes_never_widen_a_kept_record_and_global_off_narrows_it(world):
    ss.save_profile("research", "off")
    p = sp.attach(_team(world), task_text=EXAMPLES[1][0])
    definition = {"parameters": p}
    assert sp.for_run(definition).allows("web_search", "research") is False
    # The person turns research On and enables a run level elsewhere: this
    # run's record is what it was.
    ss.save_profile("research", "on")
    kept = sp.for_run(definition)
    assert kept.allows("web_search", "research") is False
    assert kept.allows("fetch_url", "research") is False
    # Turning web search off in Settings is absolute, for running runs too.
    ss.save_profile("research", "auto")
    p2 = sp.attach(_team(world), task_text=EXAMPLES[1][0])
    assert sp.for_run({"parameters": p2}).allows("web_search", "research") is True
    ss.save({"enabled": False})
    narrowed = sp.for_run({"parameters": p2})
    assert narrowed.narrowed and not narrowed.allows("web_search", "research")
    assert not narrowed.allows("fetch_url", "research")
    # Turned on again: the record as kept, nothing more.
    ss.save({"enabled": True})
    assert sp.for_run({"parameters": p2}) == sp.persisted({"parameters": p2})


# A new run works out its record from its ticket and keeps it; a definition without a
# record is worked out narrowing only.
@pytest.mark.usefixtures("web_search_on")
def test_a_fresh_run_keeps_its_record_and_a_reviewed_one_is_never_changed(world, tmp_path):
    p = _team(world)
    d = {"version": 4, "parameters": p}
    t = tmp_path / "ticket.md"
    t.write_text("# Task\n\nRefactor the parser into two modules.\n")
    fresh = sp.for_new_run(d, ticket=str(t))
    assert fresh["parameters"]["search_task"]["search"] is False
    assert fresh["parameters"]["search_policy"]["agents"]["research"]["reason"] \
        == sp.AUTO_NOT_NEEDED
    assert sp.for_new_run(fresh, objective="Research the latest release notes") is fresh
    # A definition from before records were kept: worked out, narrowing only.
    older = {"version": 4, "parameters": {k: v for k, v in p.items() if k != "search_policy"}}
    assert sp.for_run(older).allows("web_search", "research") is True
    ss.save_profile("research", "off")
    assert sp.for_run(older).allows("web_search", "research") is False


# A call's web tools follow its permission, never more than declared; an unnamed call is
# its role's top-level agent, and an agent not in the reviewed team gets no search.
@pytest.mark.parametrize("reason,search,fetch", [
    (sp.PROFILE_OFF, False, False), (sp.RUN_OFF, False, False), (sp.GLOBAL_OFF, False, False),
    (sp.AUTO_NOT_NEEDED, False, True), (sp.AUTO_TASK, True, True), (sp.OVERRIDE, True, True)])
def test_what_a_call_may_have_follows_its_permission(reason, search, fetch):
    kept = sp.Persisted(agents={"research": {"search": search, "fetch": fetch, "reason": reason}})
    web = kept.web_for({"web_search", "fetch_url", "file_viewer"}, agent="research")
    assert ("web_search" in web) is search and ("fetch_url" in web) is fetch
    assert "file_viewer" in web
    # Never more than declared.
    assert kept.web_for({"fetch_url"}, agent="research") <= {"fetch_url"}
    # A call not named is the top-level agent of its role.
    assert kept.web_for({"web_search"}, role="rnd_compare") == kept.web_for(
        {"web_search"}, agent="research")
    # An agent the reviewed team did not have gets no search.
    assert "web_search" not in kept.web_for({"web_search"}, agent="stranger")


# ------------------------------------------------------------------ required search

# Returns: The team's parameters with search required and extra, the policy attached.
def _required(world, research=None, **extra):
    p = _team(world, research=research)
    return sp.attach({**p, "search_required": True, **extra}, task_text="x")


# Each cause of a required search that cannot run (disabled, profile restricted, no
# connection, allowance exhausted, provider refused, unsupported, paid not authorized,
# limit exceeded) has its code, message and fix.
@pytest.mark.usefixtures("web_search_on")
def test_each_cause_of_a_required_search_that_cannot_run_has_its_code(world):
    from harness import providers
    from harness.providers import accounts
    from harness.research import refusals

    rts = world["rts"]

    # Returns: (code, message, fix) of the required search's unavailability, or None.
    def code(params, r=rts):
        u = sp.required_unavailable(params, rts=r)
        return (u.code, u.message, u.fix) if u else None

    assert code(_required(world)) is None
    ss.save({"enabled": False})
    c = code(_required(world))
    assert c[0] == sp.USER_DISABLED and "Settings" in c[1] and c[2] == sp.SETTINGS_AT
    ss.save({"enabled": True})
    c = code(_required(world, search_mode="disable"))
    assert c[0] == sp.USER_DISABLED and "for this run" in c[1] and c[2] == sp.RUN_AT
    ss.save_profile("research", "off")
    c = code(_required(world))
    assert c[0] == sp.PROFILE_RESTRICTED and "Research" in c[1] and "Allow it" in c[1]
    assert code(_required(world, search_overrides=["research"])) is None
    ss.save_profile("research", "auto")
    # The research agent's subscription disconnected, and no other
    # subscription that could search for it (Automatic) is connected.
    alone = {**rts, **{c: tw.route(c, "not_connected", "x")
                       for c in ("chatgpt", "kimi-code", "glm-coding")}}
    gone = {**alone, "claude-code": accounts._gone(providers.adapter("claude-code"))}
    c = code(_required(world), gone)
    assert c[0] == sp.NO_CONNECTION and "Model providers" in c[1]
    # At its usage limit.
    limited = {**alone, "claude-code": tw.route("claude-code", "limited", "at its limit")}
    assert code(_required(world), limited)[0] == sp.ALLOWANCE_EXHAUSTED
    # The provider refused search for this sign-in.
    refusals.record("claude-code", "http 403 Forbidden")
    c = code(_required(world), alone)
    assert c[0] == sp.PROVIDER_REFUSED and "Check again" in c[1]
    refusals.clear("claude-code")
    # An API connection that cannot search.
    # (No subscription connected that could search for it instead.)
    no_subs = {**alone, "claude-code": tw.route("claude-code", "not_connected", "x")}
    c = code(_required(world, research=[sel(OPENAI_API, GPT)]), no_subs)
    assert c[0] == sp.UNSUPPORTED
    # Paid search selected: off in Settings, then not approved.
    c = code(_required(world, research=[sel(OPENAI_API, GPT)], search_connection="kimi"))
    assert c[0] == sp.PAID_NOT_AUTHORIZED and "Settings" in c[1]
    ss.save({"paid_enabled": True})
    c = code(_required(world, research=[sel(OPENAI_API, GPT)], search_connection="kimi"))
    assert c[0] == sp.PAID_NOT_AUTHORIZED and "approval" in c[1]
    # The run's searches used up: the runtime's failure kind has its code too.
    assert sp.FAILURE_CODES["limit"] == sp.LIMIT_EXCEEDED
    assert "limit" in sp.UNAVAILABLE[sp.LIMIT_EXCEEDED]
    assert set(sp.UNAVAILABLE) == {sp.USER_DISABLED, sp.PROFILE_RESTRICTED, sp.NO_CONNECTION,
                                   sp.PROVIDER_REFUSED, sp.ALLOWANCE_EXHAUSTED,
                                   sp.LIMIT_EXCEEDED, sp.UNSUPPORTED, sp.PAID_NOT_AUTHORIZED}


# Start's availability check refuses a required search with research Off with the
# policy's reason and fix, as the search view says.
@pytest.mark.usefixtures("web_search_on")
def test_start_is_refused_with_the_policys_reason_and_its_fix(world):
    from harness.workflow import agents

    ss.save_profile("research", "off")
    p = _required(world)
    got = agents.availability(agents.derive(p), world["rts"])["problems"]
    req = [x for x in got if x.code == "search_required_no_route"]
    assert len(req) == 1 and "web search Off in its profile" in req[0].message
    assert req[0].anchor == sp.RUN_AT
    view = sp.view(p, rts=world["rts"])
    assert view["unavailable"]["code"] == sp.PROFILE_RESTRICTED
    from harness.ui import search_view

    assert search_view.team(agents.derive(p), world["rts"])["blocked"] == \
        view["unavailable"]["message"]


# The pre-start preview graph shows each agent's permission and reason, and the
# canonical definition keeps the policy.
@pytest.mark.usefixtures("web_search_on")
def test_the_pre_start_preview_shows_each_agents_permission(world):
    from harness.ui import review_graph
    from harness.workflow import agents

    ss.save_profile("research", "off")
    p = sp.attach({**_team(world), "search_mode": "enable", "search_overrides": ["research"]},
                  task_text=EXAMPLES[1][0])
    derived = agents.derive(p)
    checked = {"ok": True, "definition": v4.canonical(derived, world["cfg"], tw.CONFIG),
               "team": agents.team_view(derived, problems=[]), "problems": []}
    g = review_graph.graph_of(checked)
    shown = {n["agent"]: n["web_search"] for n in g["nodes"] if n.get("web_search")}
    assert shown["research"]["search"] is True and shown["research"]["reason"] == sp.OVERRIDE
    assert "you allowed it for this run" in shown["research"]["line"]
    # Every agent of the run has web tools when allowed, and is said to: a
    # builder under Enable may search; a reviewer Off by default may not.
    assert shown["builder-a"]["search"] is True and shown["builder-a"]["reason"] == sp.RUN_ENABLED
    assert shown["security-reviewer"]["reason"] == sp.PROFILE_OFF
    assert checked["definition"]["parameters"]["search_policy"] == p["search_policy"]


# An older (version 1 or 2) definition gets no search record written into its
# parameters.
def test_only_a_team_of_agents_keeps_the_record_in_its_definition():
    older = {"version": 2, "parameters": {"template": "focused-change", "builders": 1}}
    assert sp.for_new_run(older, objective="Research the latest releases") is older
    assert "search_policy" not in older["parameters"]
    assert sp.for_run(older) is not None
