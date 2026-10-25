# tests/installation/test_setup_api.py
# Purpose: Checks the setup endpoints: the Task Planner a conversation will use
#   before its first turn, and the team built from the saved agent profiles with
#   every agent's chain and availability.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Runs through the real UI server (the `ui` fixture of
# tests/support/github_world.py) with isolated configuration, where the saved
# profiles live, and connections stood in for by tests.support.team_world.routes.
# Definitions are workflow version 4. No model is ever chosen, recommended or
# filled in by anything but the person's own saved profile.

from __future__ import annotations

import json
import urllib.request
from pathlib import Path

import pytest

from harness.decide import spec_session
from harness.runtime import agent_profiles as ap
from tests.support import signin
from tests.support import team_world as tw
from tests.support.github_world import get
from tests.support.team_world import (
    ANTHROPIC_API,
    CHATGPT,
    CLAUDE,
    CLAUDE2,
    GPT,
    GPT2,
    KIMI,
    KIMI2,
    KIMI_API,
    OPENAI_API,
    sel,
)


# POSTs JSON to the UI with the signed-in session.
# Returns: (status, decoded body), also for HTTP errors.
def _post(ui, path, body):
    req = urllib.request.Request(ui["base"] + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json",
                                          **signin.headers(ui["session"])})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


# Provides, per test, every route connected and the session's turn start replaced
# by a recorder.
# Returns: {"rts": the stand-in routes, "started": session ids whose turn started}.
@pytest.fixture
def connected(monkeypatch, ui):
    rts = tw.routes(monkeypatch)
    started = []
    monkeypatch.setattr(ui["state"], "_start_turn", lambda sid: started.append(sid))
    return {"rts": rts, "started": started}


# Saves a ready Task Planner session with the given recommendation.
# Returns: its session id.
def _ready_session(ui, **recommendation) -> str:
    tickets = Path(ui["state"].tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="fix totals",
                             status="ready", ticket_path="", recommendation=recommendation)
    spec_session.save(s, tickets)
    return s.session_id


# ------------------------------------------------------------------ the Task Planner

# Checks that with no saved Task Planner profile /api/planner says why and links
# to it, and opening a conversation answers 409 no_planner, starting and saving
# nothing.
def test_with_no_task_planner_profile_there_is_no_conversation_and_the_page_says_why(ui, connected):
    planner = get(ui, "/api/planner")
    assert planner["configured"] is False and planner["selected"] is None
    assert planner["selected"] is None and planner["chain"] == []
    assert "Agent profiles" in planner["why"] and planner["anchor"] == "#agent-profiles/spec"
    status, body = _post(ui, "/api/session", {"objective": "fix total", "request_id": "req-0000001"})
    assert status == 409 and body["kind"] == "no_planner"
    assert body["anchor"] == "#agent-profiles/spec"
    assert connected["started"] == [] and ap.saved() == {}, "nothing started, nothing filled in"


# Checks that the conversation runs on the saved profile's chain, ignores a model
# sent by the page, and records the chain and allowance.
def test_the_conversation_runs_on_the_saved_profile_and_records_its_chain(ui, connected):
    ap.save("spec", sel(ANTHROPIC_API, CLAUDE2), [sel(OPENAI_API, GPT)], rts=connected["rts"])
    planner = get(ui, "/api/planner")
    assert planner["configured"] and planner["selected"]["model"] == CLAUDE2
    assert [c["slot"] for c in planner["chain"]] == ["primary", "backup 1"]
    assert all(c["state"] == "Available" for c in planner["chain"])
    assert planner["allowance_usd"] is not None
    # What a page sends as a pick is not read: the model is the saved one.
    status, body = _post(ui, "/api/session", {"objective": "fix total", "request_id": "req-0000002",
                                              "planner": {"model": GPT}})
    assert status == 202, body
    s = spec_session.load(ui["state"].tickets_root, body["session_id"])
    assert s.planner["model"] == CLAUDE2 and s.planner["profile"] == "spec"
    assert s.planner["chain"] == [sel(ANTHROPIC_API, CLAUDE2), sel(OPENAI_API, GPT)]
    assert s.planner["allowance_usd"] == planner["allowance_usd"]
    assert connected["started"] == [body["session_id"]]


# Checks that an unavailable primary starts the conversation on the first backup,
# keeps the saved choice, records what was unavailable, and that with nothing
# available the open is refused with the reason and no other model is tried.
def test_an_unavailable_primary_starts_on_the_first_backup_and_the_record_says_so(ui, connected,
                                                                                  monkeypatch):
    ap.save("spec", sel(ANTHROPIC_API, CLAUDE2), [sel(OPENAI_API, GPT)], rts=connected["rts"])
    tw.routes(monkeypatch, connected=("openai",))                      # Anthropic is gone
    planner = get(ui, "/api/planner")
    assert [c["available"] for c in planner["chain"]] == [False, True]
    assert planner["chain"][0]["reason"] and planner["selected"]["model"] == GPT
    assert ap.get("spec").primary == sel(ANTHROPIC_API, CLAUDE2), "the saved choice is kept"
    status, body = _post(ui, "/api/session", {"objective": "x", "request_id": "req-0000003"})
    assert status == 202
    s = spec_session.load(ui["state"].tickets_root, body["session_id"])
    assert s.planner["chain"] == [sel(OPENAI_API, GPT)]
    assert [u["model"] for u in s.planner["unavailable_at_open"]] == [CLAUDE2]
    # Nothing can run: refused with the reason of the primary, and no unlisted model is tried.
    tw.routes(monkeypatch, connected=())
    status, body = _post(ui, "/api/session", {"objective": "x", "request_id": "req-0000004"})
    assert status == 409 and body["kind"] == "no_planner" and body["error"]


# ------------------------------------------------------------------ the team

# Checks that with no profiles saved the setup lists each missing profile with a
# link, gives no estimate, fills nothing, and the workflow check agrees.
def test_setup_with_no_profiles_saved_lists_what_is_missing_and_fills_nothing(ui, connected):
    out = get(ui, "/api/setup?stack=prepare,implement,independent-review")
    assert out["ok"] and out["parameters"]["models"] == {}
    team = out["team"]
    assert "estimate" not in out, "no cost forecast"
    assert all(a["chain"] == [] and a["configured"] is False for a in team["agents"])
    missing = {m["profile"]: m for m in team["missing"] if m["blocks_start"]}
    # A change's team has the Documentation role (it runs on every
    # build), so a new installation is missing its model too.
    assert set(missing) == {"research", "builder", "documentation", "reviewer-security",
                            "reviewer-architecture", "coordinator", "dependency-check",
                            "escalation"}
    assert all(m["anchor"] == f"#agent-profiles/{m['profile']}" for m in missing.values())
    assert [p["code"] for p in team["problems"]] == ["not_configured"] * 8
    assert ap.saved() == {}
    # The check agrees, and returns the team for the parameters as posted.
    checked = _post(ui, "/api/workflow/check", {"version": 4, "parameters": out["parameters"]})[1]
    assert checked["ok"] is False and "definition" not in checked
    assert {p["code"] for p in checked["problems"]} == {"not_configured"}
    assert checked["team"]["missing"] == team["missing"]


# Checks that the team comes from the saved chains with routing facts and no price
# estimate, and that the check refuses it until the allowance is approved.
def test_setup_builds_the_team_from_the_saved_profiles_and_the_start_needs_the_allowance(ui,
                                                                                         connected):
    tw.save_team(connected["rts"], builder=[sel(CHATGPT, GPT), sel(OPENAI_API, GPT)])
    out = get(ui, "/api/setup?stack=prepare,implement,independent-review")
    assert out["ok"] and out["team"]["missing"] == []
    by = {a["id"]: a for a in out["team"]["agents"]}
    assert [(e["route"], e["model"]) for e in by["builder-a"]["chain"]] == [
        (CHATGPT, GPT), (OPENAI_API, GPT)]
    assert by["builder-a"]["chain"][0]["route_kind"] == "subscription"
    assert by["builder-a"]["configured"] and by["builder-a"]["saved_chain"] == [
        sel(CHATGPT, GPT), sel(OPENAI_API, GPT)]
    routing = out["team"]["routing"]
    assert routing["requires_allowance"] is True
    assert [r["agent"] for r in routing["subscription_with_backup"]] == ["builder-a"]
    assert {r["agent"] for r in routing["api_assigned"]} >= {"research", "coordinator"}
    assert "estimate" not in out and "estimate_summary" not in out, "no speculative price"
    params = out["parameters"]
    refused = _post(ui, "/api/workflow/check", {"version": 4, "parameters": params})[1]
    assert refused["ok"] is False
    assert [p["path"] for p in refused["problems"]] == ["parameters.allowance_approved"]
    assert [p["code"] for p in refused["problems"]] == ["allowance_not_approved"]
    assert refused["definition"]["parameters"]["agents"] == params["agents"]
    ok = _post(ui, "/api/workflow/check", {"version": 4,
                                           "parameters": {**params, "allowance_approved": True}})[1]
    assert ok["ok"] and ok["problems"] == [] and ok["definition"]["version"] == 4
    assert ok["sha256"] and ok["team"]["allowance"]["approved"] is True


# Checks that a per-run chain edit is checked and used without changing the saved
# profiles, and that a bad model or an orphan helper is refused with its path.
def test_a_run_edit_is_checked_and_never_written_to_the_profile(ui, connected):
    tw.save_team(connected["rts"])
    saved = {k: v.view() for k, v in ap.saved().items()}
    params = get(ui, "/api/setup?stack=prepare,implement,independent-review")["parameters"]
    params["agents"]["builder-a"] = {**params["agents"]["builder-a"], "edited": True,
                                     "chain": [sel(KIMI_API, KIMI2), sel(ANTHROPIC_API, CLAUDE)]}
    params["allowance_approved"] = True
    out = _post(ui, "/api/workflow/check", {"version": 4, "parameters": params})[1]
    assert out["ok"], out
    assert out["definition"]["parameters"]["models"]["builder-a"] == KIMI2
    row = next(a for a in out["team"]["agents"] if a["id"] == "builder-a")
    assert row["edited"] and [e["model"] for e in row["chain"]] == [KIMI2, CLAUDE]
    assert {k: v.view() for k, v in ap.saved().items()} == saved
    # A refused edit says which agent and which field, in one sentence.
    params["agents"]["builder-a"]["chain"] = [sel(OPENAI_API, "openai/gpt-nope")]
    bad = _post(ui, "/api/workflow/check", {"version": 4, "parameters": params})[1]
    assert bad["ok"] is False
    [p] = bad["problems"]
    assert p["path"] == "parameters.agents.builder-a.chain" and p["message"]
    assert bad["team"]["problems"] == bad["problems"]
    params["agents"]["builder-a"]["chain"] = [sel(OPENAI_API, GPT)]
    params["agents"]["orphan"] = {"profile": "builder-helper", "parent": "builder-a",
                                  "chain": [sel(KIMI_API, KIMI)], "edited": True}
    bad = _post(ui, "/api/workflow/check", {"version": 4, "parameters": params})[1]
    assert [p["path"] for p in bad["problems"]] == ["parameters.agents.orphan.parent"]


# Checks that the planner's proposed lead and helper shape the team with the saved
# models in the right order, that asking for no leads restores the plain team, and
# that the recommendation names no model.
def test_the_task_planners_proposed_hierarchy_shapes_the_team_with_the_saved_models(ui, connected):
    tw.save_team(connected["rts"])
    tw.save("lead-builder", sel(OPENAI_API, GPT2), rts=connected["rts"])
    tw.save("builder-helper", sel(KIMI_API, KIMI), rts=connected["rts"])
    sid = _ready_session(ui, stack=["prepare", "implement", "independent-review"], delegation=True,
                         variants={"builder": "lead-builder"},
                         hierarchy={"leads": [{"role": "builder", "lead": "lead-builder",
                                               "children": ["builder-helper"], "why": ""}],
                                    "limits": {"max_depth": 1, "max_children": 3}})
    out = get(ui, "/api/setup?session=" + sid)
    p = out["parameters"]
    assert p["variants"] == {"builder": "lead-builder"}
    assert p["agents"]["builder-a"]["profile"] == "lead-builder"
    assert p["agents"]["builder-a"]["chain"] == [sel(OPENAI_API, GPT2)]
    assert p["agents"]["builder-a--builder-helper"]["chain"] == [sel(KIMI_API, KIMI)]
    assert p["delegation"]["max_depth"] == 1 and p["delegation"]["max_children"] == 3
    assert out["team"]["tree"] == [
        {"id": "research", "children": []},
        {"id": "builder-a", "children": [{"id": "builder-a--builder-helper", "children": []}]},
        # Documentation after the builders and before the reviewers,
        # the order it runs in and the Agent profiles page lists it in.
        *[{"id": i, "children": []} for i in ("documentation", "security-reviewer",
                                              "design-reviewer", "coordinator",
                                              "dependency-check", "escalation")]]
    # The page can switch it back by asking for no leads: exactly what it sent.
    plain = get(ui, "/api/setup?session=" + sid + "&variants=")
    assert plain["parameters"]["agents"]["builder-a"]["profile"] == "builder"
    assert not [a for a in plain["parameters"]["agents"].values() if a["parent"]]
    # Models are never proposed: nothing in a recommendation names one.
    assert GPT2 not in json.dumps(get(ui, "/api/setup?session=" + sid)["recommendation"])


# Checks that the page's stack says Implementation's Use helpers option: with the Task
# Planner's Lead Builder proposed, a stack naming the plain implementation runs without the lead
# (it is not put back), and one naming the delegated part runs with it.
def test_the_page_s_stack_turns_use_helpers_off_and_on(ui, connected):
    tw.save_team(connected["rts"])
    tw.save("lead-builder", sel(OPENAI_API, GPT2), rts=connected["rts"])
    tw.save("builder-helper", sel(KIMI_API, KIMI), rts=connected["rts"])
    sid = _ready_session(ui, stack=["prepare", "implement-delegated", "independent-review"],
                         delegation=True, variants={"builder": "lead-builder"},
                         hierarchy={"leads": [{"role": "builder", "lead": "lead-builder",
                                               "children": ["builder-helper"], "why": ""}],
                                    "limits": {}})
    off = get(ui, f"/api/setup?session={sid}&stack=prepare,implement,independent-review")
    assert off["stack"] == ["prepare", "implement", "independent-review"], off.get("error")
    assert off["parameters"]["agents"]["builder-a"]["profile"] == "builder"
    assert not off["parameters"].get("variants", {}).get("builder")
    on = get(ui, f"/api/setup?session={sid}&stack=prepare,implement-delegated,independent-review")
    assert on["parameters"]["agents"]["builder-a"]["profile"] == "lead-builder"
    assert on["parameters"]["variants"] == {"builder": "lead-builder"}


# Checks that a visual inspector with no vision route reports a recovery (no
# credentials, then not permitted with how to allow it).
def test_a_role_that_needs_images_says_what_would_let_it_run_once(ui, connected, monkeypatch):
    tw.save_team(connected["rts"])
    tw.routes(monkeypatch, connected=("glm-coding",))
    out = get(ui, "/api/setup?stack=prepare,implement,browser-validation,browser-screenshots,independent-review")
    [miss] = [m for m in out["team"]["missing"] if m["profile"] == "visual-inspector"]
    assert miss["blocks_start"] and miss["recovery"]["capability"] == "vision"
    assert miss["recovery"]["state"] == "no_credentials" and miss["recovery"]["links"]
    assert out["vision_recovery"] == miss["recovery"]
    tw.routes(monkeypatch, connected=("glm-coding", "openai"),
              openai=tw.route("openai", "not_permitted", "Turned off in Model providers.",
                              permitted=False))
    again = get(ui, "/api/setup?stack=prepare,implement,browser-validation,browser-screenshots,independent-review")
    [miss] = [m for m in again["team"]["missing"] if m["profile"] == "visual-inspector"]
    assert miss["recovery"]["state"] == "not_permitted"
    assert "Use this connection" in miss["recovery"]["message"]


# Checks that saving a team stores allowance_approved as False whatever was posted.
def test_a_saved_team_never_carries_an_approval(ui, connected):
    tw.save_team(connected["rts"])
    params = get(ui, "/api/setup?stack=prepare,implement,independent-review")["parameters"]
    status, out = _post(ui, "/api/teams/save", {"name": "mine", "version": 4,
                                                "parameters": {**params,
                                                               "allowance_approved": True}})
    assert status == 200 and out["ok"], out
    assert out["team"]["parameters"]["allowance_approved"] is False
    assert out["team"]["parameters"]["agents"] == params["agents"]


# Checks that saving keeps a team of agents that validates even when it cannot start now
# (its builder's connection went away: an availability problem Start checks again when the
# team is used), and refuses one that does not validate, storing nothing.
def test_a_saved_team_is_kept_when_it_validates_and_refused_when_it_does_not(ui, connected,
                                                                             monkeypatch):
    tw.save_team(connected["rts"])
    params = get(ui, "/api/setup?stack=prepare,implement,independent-review")["parameters"]
    tw.routes(monkeypatch, connected=())
    checked = _post(ui, "/api/workflow/check", {"version": 4, "parameters": params})[1]
    assert checked["ok"] is False and checked["definition"] and checked["problems"], checked
    status, out = _post(ui, "/api/teams/save", {"name": "later", "version": 4,
                                                "parameters": params})
    assert status == 200 and out["ok"] and out["team"]["name"] == "later", out
    assert [t["name"] for t in get(ui, "/api/teams")["teams"]] == ["later"]
    status, out = _post(ui, "/api/teams/save", {"name": "broken", "version": 4,
                                                "parameters": tw.one_each()})
    assert status == 200 and out["ok"] is False and out["problems"], out
    assert [t["name"] for t in get(ui, "/api/teams")["teams"]] == ["later"]


# Checks that a saved team of another workflow version (as an unsupported development
# version saved it) is listed as unsupported, for removal only, its file unchanged by the
# listing, and that a current team is not.
def test_a_saved_team_of_another_version_is_listed_as_unsupported(ui, connected):
    from harness.runtime import saved_teams

    tw.save_team(connected["rts"])
    params = get(ui, "/api/setup?stack=prepare,implement,independent-review")["parameters"]
    assert _post(ui, "/api/teams/save", {"name": "now", "version": 4,
                                         "parameters": params})[1]["ok"]
    old = saved_teams.teams_dir() / "old.json"
    old.write_text(json.dumps({"name": "old", "mode": "", "saved_at": 1.0, "version": 3,
                               "parameters": {**params, "template": "coding"}}))
    before = old.read_bytes()
    teams = {t["name"]: t for t in get(ui, "/api/teams")["teams"]}
    assert teams["old"]["unsupported"] is True and teams["now"]["unsupported"] is False
    assert old.read_bytes() == before
    assert _post(ui, "/api/teams/forget", {"id": "old"})[1]["ok"] is True
    assert [t["name"] for t in get(ui, "/api/teams")["teams"]] == ["now"]


# Checks that parameters without agents' chains are refused as unsupported,
# definition, with nothing resolved.
def test_a_definition_without_agents_is_refused(ui, connected):
    p = tw.one_each()
    out = _post(ui, "/api/workflow/check", {"version": 4, "parameters": p})[1]
    assert out["ok"] is False and "definition" not in out and "team" not in out, out
    assert [x["path"] for x in out["problems"]] == ["parameters.agents"]
    assert "each agent's model chain" in out["problems"][0]["message"]


# Checks that Start refuses an unapproved definition and spawns nothing, passes the
# checked definition unchanged with an approval, and refuses again when a
# connection went away after the check.
def test_start_needs_the_allowance_approved_and_the_run_carries_the_frozen_chains(
        ui, connected, monkeypatch):
    tw.save_team(connected["rts"], builder=[sel(CHATGPT, GPT), sel(OPENAI_API, GPT)])
    argv: list[str] = []

    # Stand-in spawned process that never ends.
    class _P:
        pid = 1

        # Returns None (still running).
        def poll(self):
            return None

    ui["state"].spawn = lambda a, **kw: argv.extend(a) or _P()
    params = get(ui, "/api/setup?stack=prepare,implement,independent-review")["parameters"]
    refused = _post(ui, "/api/workflow/check", {"version": 4, "parameters": params})[1]
    status, out = _post(ui, "/api/run", {"objective": "x", "workflow": refused["definition"]})
    assert status == 400 and "allowance" in out["error"].lower() and argv == [], out
    ok = _post(ui, "/api/workflow/check", {"version": 4,
                                           "parameters": {**params, "allowance_approved": True}})[1]
    assert ok["ok"], ok
    status, out = _post(ui, "/api/run", {"objective": "x", "workflow": ok["definition"]})
    assert status == 200, out
    sent = json.loads(argv[argv.index("--workflow-json") + 1])
    assert sent == ok["definition"], "what was checked is what runs"
    assert sent["parameters"]["agents"]["builder-a"]["chain"] == [sel(CHATGPT, GPT),
                                                                  sel(OPENAI_API, GPT)]
    # A connection that went after the check: Start refuses with the reason and runs nothing.
    argv.clear()
    tw.routes(monkeypatch, connected=("anthropic", "glm-coding"))
    status, out = _post(ui, "/api/run", {"objective": "x", "workflow": ok["definition"]})
    assert status == 400 and out["error"] and argv == []


# Checks that /api/run with no workflow, None or a bare name answers 400 naming the
# team and spawns nothing.
def test_a_run_started_with_no_team_is_refused_and_nothing_spawns(ui, connected):
    argv: list[str] = []
    ui["state"].spawn = lambda a, **kw: argv.extend(a)
    for body in ({"objective": "x"}, {"objective": "x", "workflow": None},
                 {"objective": "x", "workflow": "focused-change"}):
        status, out = _post(ui, "/api/run", body)
        assert status == 400 and "team" in out["error"], (body, out)
    assert argv == []
