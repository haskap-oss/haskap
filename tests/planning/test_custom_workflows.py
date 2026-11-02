# tests/planning/test_custom_workflows.py
# Purpose: Checks custom workflows: the validator's rules one failing case each, the two example workflows end to end, the store with history, and what a run gets from one.
# Used by: pytest (scripts/run_tests.py collects it).
# A custom workflow is a saved stack of built-in workflow blueprints with per-stage choices
# (harness.workflow.custom_workflows). These tests use the real store under the test's own
# XDG_CONFIG_HOME (tests/conftest.py), custom agents made through harness.catalog.custom, and
# connection states from tests/support/team_world.py; no provider is contacted. Each rule of
# the validator has one case that breaks it, with the sentence and the fix asserted, and the
# fix applied and validated again where one is offered.

from __future__ import annotations

import json
import stat

import pytest

from harness.catalog import custom
from harness.record import run_build
from harness.runtime import agent_profiles as ap
from harness.workflow import custom_workflows as cw
from harness.workflow import definition as d
from harness.workflow import v4
from tests.support import team_world as tw

CFG = tw.CONFIG


# The person's connections and saved profiles: every role of the examples on a model.
@pytest.fixture
def team(monkeypatch):
    rts = tw.routes(monkeypatch)
    tw.save_team(rts, evaluator=[tw.sel(tw.ANTHROPIC_API, tw.CLAUDE)],
                 lead_researcher=[tw.sel(tw.KIMI_API, tw.KIMI)],
                 research_helper=[tw.sel(tw.OPENAI_API, tw.GPT)],
                 test_engineer=[tw.sel(tw.OPENAI_API, tw.GPT2)],
                 browser_acceptance=[tw.sel(tw.ANTHROPIC_API, tw.CLAUDE)])
    return rts


# Returns: A saved custom agent started from built-in template (its capabilities copied),
#   with name and its model chain saved; inputs and outputs are artifact kind ids.
def _agent(name: str, template: str, rts, model=(tw.OPENAI_API, tw.GPT2), **more) -> str:
    for k in ("inputs", "outputs"):
        if k in more:
            more[k] = [{"kind": x} if isinstance(x, str) else x for x in more[k]]
    a = custom.create({"name": name, "template": template, "description": f"{name}.",
                       "purpose": f"Works as {name}.", **more})
    ap.save(a.id, tw.sel(*model), [], rts=rts)
    return a.id


# Returns: The validator's answer for record, with the test configuration.
def _check(record: dict, **kw) -> dict:
    return cw.validate(record, config=tw.config(), config_path=CFG, **kw)


# Returns: The only problem of an answer whose field is field.
def _problem(found: dict, field: str) -> dict:
    got = [p for p in found["problems"] if p["field"] == field]
    assert len(got) == 1, found["problems"]
    return got[0]


# Returns: The Scientific investigation workflow: Research from sources (the Lead
#   Researcher and its Evaluator), then Research by computation with the custom
#   Computational Experimenter as its investigator; the report is Haskap's.
def _scientific(experimenter: str) -> dict:
    return {"name": "Scientific investigation", "description": "Research, then experiments.",
            "stages": [{"workflow": "evidence-research",
                        "purpose": "Find what is known about the hypothesis."},
                       {"workflow": "computational-research",
                        "purpose": "Test the hypothesis by computation.",
                        "agents": {"builder": experimenter}}]}


# Returns: The Independent implementation workflow: a custom Planner, two parallel
#   builders, then Review independently with both reviewers and a custom Comparative
#   Evaluator as coordinator; approval is Haskap's.
def _independent(planner: str, evaluator: str) -> dict:
    return {"name": "Independent implementation",
            "stages": [{"workflow": "prepare", "purpose": "Plan two different approaches.",
                        "agents": {"research": planner}},
                       {"workflow": "implement", "builders": 2},
                       {"workflow": "independent-review",
                        "agents": {"coordinator": evaluator}}]}


# ------------------------------------------------------------------ the two examples

# Scientific investigation validates, and its parameters run as one loop plan: the custom
# Computational Experimenter in the investigator's slot with its own chain, the built-in
# Lead Researcher and Evaluator, the definition carrying the agent's snapshot; the report
# is Haskap's step, not an agent's.
def test_scientific_investigation_validates_and_compiles(team):
    exp = _agent("Computational Experimenter", "builder", team, inputs=["report"],
                 outputs=["analysis"])
    found = _check(_scientific(exp), for_run=True)
    assert found["ok"] and found["ready"], found["problems"]
    plan = found["plan"]
    assert plan["workflow"] == "loop" and not plan["approval"]
    assert [s["workflow"] for s in plan["stages"]] == ["evidence-research",
                                                       "computational-research"]
    roles = {r["role"]: r for r in plan["stages"][1]["roles"]}
    assert roles["builder"]["agent"] == exp and roles["builder"]["custom"]
    assert plan["stages"][1]["uses"][0]["from_stage"] in (0, None)
    assert plan["haskap"] == ["Haskap writes the report from the recorded results"]

    params = cw.to_parameters(_scientific(exp), tw.config())
    assert params["stack"] == ["evidence-research", "computational-research"]
    assert params["agents"]["builder-a"]["profile"] == exp
    assert params["agents"]["builder-a"]["chain"] == [tw.sel(tw.OPENAI_API, tw.GPT2)]
    assert params["agents"]["research"]["profile"] == "lead-researcher"
    assert set(params["custom_agents"]) == {exp}
    definition = d.validate(v4.canonical(params, tw.config(), CFG), tw.config(), CFG)
    steps = [s["id"] for s in definition["steps"]]
    assert "report" in steps or definition["workflow"]["kind"] == "loop"


# Independent implementation validates, and runs as the build pipeline: research by the
# custom Planner, two parallel builders of one kind, both reviewers, the custom Comparative
# Evaluator as coordinator, and the approval gate.
def test_independent_implementation_validates_and_compiles(team):
    planner = _agent("Planner", "research", team, model=(tw.KIMI_API, tw.KIMI))
    judge = _agent("Comparative Evaluator", "coordinator", team)
    found = _check(_independent(planner, judge), for_run=True)
    assert found["ok"] and found["ready"], found["problems"]
    assert found["plan"]["approval"] and found["plan"]["haskap"][-1] == "Your approval"

    params = cw.to_parameters(_independent(planner, judge), tw.config())
    assert params["builders"] == 2
    assert params["agents"]["research"]["profile"] == planner
    assert params["agents"]["coordinator"]["profile"] == judge
    assert {params["agents"]["builder-a"]["profile"],
            params["agents"]["builder-b"]["profile"]} == {"builder"}
    definition = d.validate(v4.canonical(params, tw.config(), CFG), tw.config(), CFG)
    steps = [s["id"] for s in definition["steps"]]
    assert {"build", "review", "decide", "gate", "approve"} <= set(steps)
    slots = {s["id"]: s for s in definition["slots"]}
    assert {"security-reviewer", "design-reviewer", "builder-a", "builder-b"} <= set(slots)


# The owner's order "Planner -> two Builders -> Comparative Evaluator -> Independent Reviewer"
# is refused as written (Haskap reviews each candidate before the comparison), never
# reordered silently; one press on "Put in run order" gives the workflow that runs, whether
# the comparison was written as its own stage or as the review stage's role order.
def test_compare_before_review_is_refused_with_one_press_fix(team):
    planner = _agent("Planner", "research", team, model=(tw.KIMI_API, tw.KIMI))
    judge = _agent("Comparative Evaluator", "coordinator", team)
    split = _independent(planner, judge)
    split["stages"][2:] = [{"workflow": "independent-review", "agents": {"coordinator": judge}},
                           {"workflow": "independent-review",
                            "purpose": "Review each candidate independently."}]
    found = _check(split)
    assert not found["ok"]
    p = _problem(found, "stages[3].workflow")
    assert p["message"].startswith("Haskap reviews each candidate before the comparison")
    assert p["fix"]["label"] == "Put in run order"
    fixed = p["fix"]["record"]
    assert [s["workflow"] for s in fixed["stages"]] == ["prepare", "implement",
                                                        "independent-review"]
    assert fixed["stages"][2]["agents"] == {"coordinator": judge}
    assert _check(fixed)["ok"]

    ordered = _independent(planner, judge)
    ordered["stages"][2]["role_order"] = ["coordinator", "reviewer-security",
                                          "reviewer-architecture"]
    found = _check(ordered)
    p = _problem(found, "stages[2].role_order")
    assert p["message"] == ("Haskap reviews each candidate before the comparison. Comparative "
                            "Evaluator acts after both reviewers.")
    assert p["fix"]["label"] == "Put in run order"
    assert p["fix"]["record"]["stages"][2]["role_order"] == [
        "reviewer-security", "reviewer-architecture", "coordinator"]
    assert _check(p["fix"]["record"])["ok"]
    # The record given was not changed by validating it.
    assert ordered["stages"][2]["role_order"][0] == "coordinator"


# ------------------------------------------------------------------ one case per rule

# Agent existence: an agent that does not exist (a name a draft made up, a deleted id), one
# that is disabled, and one whose base is another role are each refused at their stage.
def test_agent_must_exist_be_enabled_and_fit_the_role(team):
    judge = _agent("Comparative Evaluator", "coordinator", team)
    rec = _independent("Data Wizard", judge)
    p = _problem(_check(rec), "stages[0].agents.research")
    assert (p["stage"], p["message"]) == (0, "Data Wizard does not exist. Choose an agent.")

    custom.set_enabled(judge, False)
    p = _problem(_check(_independent("research", judge)), "stages[2].agents.coordinator")
    assert p["message"] == ("Comparative Evaluator is disabled. Enable it in Agents, or "
                            "choose another agent.")
    custom.set_enabled(judge, True)

    # Fit is judged from the agent's capabilities against the role, never from its name.
    p = _problem(_check(_independent(judge, judge)), "stages[0].agents.research")
    assert p["message"] == ("A researcher reads the repository; turn on Read files for "
                            "Comparative Evaluator.")


# Tool eligibility: a stage whose agents need a host capability this computer lacks blocks a
# run (not saving), named with what is missing.
def test_host_capabilities_block_a_run(team):
    rec = {"name": "Checked change", "stages": [{"workflow": "prepare"}, {"workflow": "implement"},
                                                {"workflow": "browser-validation"},
                                                {"workflow": "independent-review"}]}
    found = _check(rec, capabilities={"bubblewrap", "git"})
    assert found["ok"] and not found["ready"]
    p = [x for x in found["problems"] if x["field"] == "hosts"]
    assert p and p[0]["blocks"] == "run" and p[0]["stage"] == 2
    assert p[0]["message"].endswith("needs Chrome and Playwright on this computer.")
    found = _check(rec, capabilities={"bubblewrap", "git", "chrome", "playwright"})
    assert found["ready"], found["problems"]


# Model configuration: a custom agent with no model saved can be saved in a workflow, and the
# run is refused until it has one, with where to choose it.
def test_agent_without_a_model_blocks_the_run_not_the_save(team):
    planner = _agent("Planner", "research", team, model=(tw.KIMI_API, tw.KIMI))
    bare = custom.create({"name": "Unrouted judge", "template": "coordinator"}).id
    found = _check(_independent(planner, bare))
    assert found["ok"] and not found["ready"]
    p = [x for x in found["problems"] if x["field"].startswith("agents.coordinator")]
    assert p, found["problems"]
    assert p[0]["blocks"] == "run" and p[0]["stage"] == 2


# Dependencies: a review with nothing to review is refused with the blueprint's reason.
def test_dependencies_are_required(team):
    p = _problem(_check({"name": "Review only", "stages": [{"workflow": "independent-review"}]}),
                 "stages[0].workflow")
    assert p["message"].startswith("Needs Build")
    assert "Build" in p["message"] and "Build" in p["message"]


# Required inputs: what the task must name, and what a custom agent expects that no earlier
# stage makes, are said as notes.
def test_required_inputs_are_noted(team):
    exp = _agent("Computational Experimenter", "builder", team, inputs=["plan"])
    found = _check({"name": "Experiment", "stages": [{"workflow": "computational-research",
                                                      "agents": {"builder": exp}}]})
    assert "Computational Experimenter expects a plan; no earlier stage makes one." \
        in found["notes"]
    found = _check({"name": "Refine", "stages": [{"workflow": "quality-refinement"},
                                                 {"workflow": "independent-review"}]})
    assert any(n.startswith("Refine against a rubric needs a rubric") for n in found["notes"])


# Output compatibility: a stage whose output the next cannot take is refused with why.
def test_incompatible_outputs_are_refused(team):
    found = _check({"name": "Plan then compute", "stages": [{"workflow": "prepare"},
                                                            {"workflow": "computational-research"}]})
    assert not found["ok"]
    assert any(p["message"].startswith("Its plan has no use here") for p in found["problems"])


# Connectivity: a stage naming a workflow Haskap no longer has is refused with one plain
# sentence (blueprints.REMOVED), and a link between stages where the first hands nothing to the
# second is refused; the link has a fix.
def test_connectivity(team):
    for gone, words in (("user-journey", ("Haskap no longer has the Simulated user journey "
                                          "workflow.")),
                        ("visual-review", ("Visual assessment is no longer a workflow of its own: "
                                           "choose Test in a browser with Check appearance."))):
        p = _problem(_check({"name": "Journey", "stages": [
            {"workflow": "implement"}, {"workflow": gone},
            {"workflow": "independent-review"}]}), "stages[1].workflow")
        assert p["message"] == words, p
    rec = {"name": "Linked", "stages": [{"workflow": "prepare"}, {"workflow": "implement"},
                                        {"workflow": "independent-review"}],
           "connections": [[0, 1], [0, 2]]}
    p = _problem(_check(rec), "connections[1]")
    assert p["message"] == ("Stage 1 hands nothing to stage 3: Review independently does not use "
                            "what Plan a change makes.")
    assert p["fix"]["record"]["connections"] == [[0, 1]]
    assert _check(p["fix"]["record"])["ok"]


# Unsupported cycles: a link back to an earlier stage (or to itself) is refused; repeats are
# the stage's own bounded rounds.
def test_links_back_are_refused(team):
    rec = {"name": "Loop back", "stages": [{"workflow": "prepare"}, {"workflow": "implement"},
                                           {"workflow": "independent-review"}],
           "connections": [[2, 0]]}
    p = _problem(_check(rec), "connections[0]")
    assert p["message"] == ("Stage 3 links back to stage 1. Repeats are set by the stage's "
                            "round or iteration limit.")
    assert p["fix"]["label"] == "Remove the link" and _check(p["fix"]["record"])["ok"]
    rec["connections"] = [[1, 1]]
    assert "links to itself" in _problem(_check(rec), "connections[0]")["message"]


# Loop bounds and rounds: only lowered, within the workflow's own bound; a value above is
# refused with the bound and a fix that uses it.
def test_bounds_are_lowered_only(team):
    from harness.workflow import blueprints

    own = blueprints.blueprint("computational-research").loop.bounds.iterations
    rec = {"name": "Long", "stages": [{"workflow": "computational-research",
                                       "loop_bounds": {"iterations": own + 5}}]}
    p = _problem(_check(rec), "stages[0].loop_bounds.iterations")
    assert p["message"] == f"Iterations must be from 1 to {own}, the workflow's own bound."
    assert p["fix"]["record"]["stages"][0]["loop_bounds"] == {"iterations": own}
    assert _check(p["fix"]["record"])["ok"]
    rec = {"name": "Many rounds", "stages": [{"workflow": "implement", "rounds": 40},
                                             {"workflow": "independent-review"}]}
    assert _problem(_check(rec), "stages[0].rounds")["message"].startswith("Rounds must be from 1")
    rec = {"name": "Rounds", "stages": [{"workflow": "computational-research", "rounds": 2}]}
    assert _problem(_check(rec), "stages[0].rounds")["fix"]["label"] == "Remove it"


# Resource authorization: a workflow has no field for an allowance, a model chain or a
# permission; a record carrying one is refused, nothing taken from it.
def test_authorization_fields_do_not_exist(team):
    rec = {"name": "Paid", "stages": [{"workflow": "implement", "chain": [{"route": "openai"}]},
                                      {"workflow": "independent-review"}],
           "allowance_usd": 50}
    found = _check(rec)
    fields = {p["field"] for p in found["problems"]}
    assert {"allowance_usd", "stages[0].chain"} <= fields and not found["ok"]
    rec = {"name": "Paid", "stages": [{"workflow": "prepare"}],
           "settings": {"web_research": "default", "search_connection": "openai"}}
    assert _problem(_check(rec), "settings.search_connection")["message"] == \
        "Search connection is not a workflow setting."


# Approval requirements: a request to skip approval and an approval or publishing stage are
# refused; the fix keeps the approval.
def test_approval_is_never_skipped(team):
    rec = {"name": "Unchecked", "stages": [{"workflow": "prepare"}, {"workflow": "implement"},
                                           {"workflow": "independent-review"}],
           "settings": {"approval": "skip"}}
    p = _problem(_check(rec), "settings.approval")
    assert p["message"] == "A change always ends with your approval; Haskap does not skip it."
    assert p["fix"]["record"]["settings"]["approval"] == "required"
    assert _check(p["fix"]["record"])["ok"]
    rec = {"name": "Publish", "stages": [{"workflow": "implement"},
                                         {"workflow": "independent-review"},
                                         {"workflow": "publish"}]}
    p = _problem(_check(rec), "stages[2].workflow")
    assert p["message"].startswith("Your approval is always the last step of a change")
    assert _check(p["fix"]["record"])["ok"]


# Order: stages out of run order are refused (not reordered), naming why; the fix puts them in
# run order.
def test_out_of_order_stages_are_refused_with_a_fix(team):
    rec = {"name": "Backwards", "stages": [{"workflow": "independent-review"},
                                           {"workflow": "implement", "builders": 2},
                                           {"workflow": "prepare", "purpose": "Plan."}]}
    found = _check(rec)
    p = _problem(found, "stages[0].workflow")
    assert p["message"] == "Review independently runs after Build: it uses its candidate."
    assert p["fix"]["label"] == "Put in run order" and p["fix"]["order"] == [2, 1, 0]
    fixed = p["fix"]["record"]
    assert [s["workflow"] for s in fixed["stages"]] == ["prepare", "implement",
                                                        "independent-review"]
    assert fixed["stages"][0]["purpose"] == "Plan." and fixed["stages"][1]["builders"] == 2
    assert _check(fixed)["ok"]
    assert len(found["problems"]) == 1


# One agent per role: the Evaluator of both research stages is one agent; two are refused
# with a fix that uses the first for both.
def test_one_agent_per_role(team):
    judge = _agent("Strict Evaluator", "evaluator", team, model=(tw.ANTHROPIC_API, tw.CLAUDE2))
    rec = _scientific(_agent("Computational Experimenter", "builder", team))
    rec["stages"][0]["agents"] = {"evaluator": judge}
    p = _problem(_check(rec), "stages[1].agents.evaluator")
    assert p["message"] == ("The Evaluator is in stages 1 and 2; one agent does this role in a "
                            "run. Choose one agent for both.")
    assert p["fix"]["label"] == "Use Strict Evaluator in both"
    assert _check(p["fix"]["record"])["ok"], _check(p["fix"]["record"])["problems"]


# A custom agent whose capabilities fit the lead protocol may take a lead's place; a
# built-in profile there that is not its lead is refused with the lead as the fix; a report
# has no Documentation agent; and a builder's lead variant means the delegated workflow,
# never converted.
def test_lead_places_report_and_lead_variants(team):
    exp = _agent("Computational Experimenter", "builder", team)
    reader = _agent("Reader", "research", team)
    rec = _scientific(exp)
    rec["stages"][0]["agents"] = {"research": reader}
    assert not [p for p in _check(rec)["problems"] if p["field"] == "stages[0].agents.research"]
    rec["stages"][0]["agents"] = {"research": "research"}
    p = _problem(_check(rec), "stages[0].agents.research")
    assert p["message"] == "Research from sources runs this role as Lead Researcher."
    assert _check(p["fix"]["record"])["ok"]

    doc = _agent("Report Writer", "documentation", team)
    rec = _scientific(exp)
    rec["stages"][1]["agents"]["documentation"] = doc
    p = _problem(_check(rec), "stages[1].agents.documentation")
    assert p["message"] == ("In a report, Haskap writes the report from the recorded results; "
                            "no agent writes it.")

    rec = {"name": "Led", "stages": [{"workflow": "prepare"},
                                     {"workflow": "implement", "agents": {"builder": "lead-builder"}},
                                     {"workflow": "independent-review"}]}
    p = _problem(_check(rec), "stages[1].agents.builder")
    assert p["message"] == ("A Lead Builder runs with Build's How builders work = As a team. "
                            "Select it for this stage.")
    assert p["fix"]["record"]["stages"][1]["workflow"] == "implement-delegated"


# A workflow listed twice and an unknown one are refused at their stage.
def test_unknown_and_repeated_workflows(team):
    rec = {"name": "Twice", "stages": [{"workflow": "prepare"}, {"workflow": "implement"},
                                       {"workflow": "implement"},
                                       {"workflow": "independent-review"}]}
    p = _problem(_check(rec), "stages[2].workflow")
    assert p["message"] == "Build is in stages 2 and 3; a workflow runs once."
    assert _check(p["fix"]["record"])["ok"]
    p = _problem(_check({"name": "Odd", "stages": [{"workflow": "teleport"}]}),
                 "stages[0].workflow")
    assert p["message"] == "There is no workflow 'teleport'. Choose one from the list."


# Shape: name length and unknown keys; the answer's summary names the stages concerned.
def test_shape_and_summary(team):
    found = _check({"name": "X", "stages": [{"workflow": "prepare", "extra": 1}]})
    assert not found["ok"] and found["plan"] is None
    assert _problem(found, "stages[0].extra")["message"] == "Extra is not a workflow setting."
    found = _check({"name": "X", "stages": [{"workflow": "teleport"}, {"workflow": "fly"}]})
    assert found["summary"] == "3 problems. See stages 1 and 2."


# ------------------------------------------------------------------ the store

# Saving writes one private file with a stable id at version 1; an edit raises the version and
# keeps the previous record in history; rename keeps the id; duplicate makes a new id; disable
# and enable are versions too; delete removes the file. A record the validator refuses is
# not saved.
def test_store_versions_history_and_refusal(team):
    rec = {"name": "Plain change", "stages": [{"workflow": "prepare"}, {"workflow": "implement"},
                                              {"workflow": "independent-review"}]}
    a = cw.create(rec, config=tw.config(), config_path=CFG)
    path = cw._dir() / f"{a.id}.json"
    assert cw.ID_RE.fullmatch(a.id) and a.version == 1 and a.enabled
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text())["schema"] == 1

    b = cw.update(a.id, {**rec, "description": "Two builders.",
                         "stages": [rec["stages"][0], {"workflow": "implement", "builders": 2},
                                    rec["stages"][2]]}, config=tw.config(), config_path=CFG)
    assert (b.id, b.version) == (a.id, 2) and b.stages[1].builders == 2
    assert [h["version"] for h in b.history] == [1]
    assert b.history[0]["record"]["stages"][1]["builders"] is None
    c = cw.rename_workflow(a.id, "Two-builder change")
    assert (c.id, c.version, c.name) == (a.id, 3, "Two-builder change")
    assert cw.set_enabled(a.id, False).version == 4 and not cw.get(a.id).enabled
    dup = cw.duplicate(a.id)
    assert dup.id != a.id and dup.name == "Two-builder change copy" and dup.version == 1

    with pytest.raises(cw.WorkflowRefused) as exc:
        cw.update(a.id, {**rec, "settings": {"approval": "skip"}}, config=tw.config(),
                  config_path=CFG)
    assert exc.value.validation["problems"][0]["field"] == "settings.approval"
    assert cw.get(a.id).version == 4
    cw.delete(a.id)
    assert cw.get(a.id) is None and not path.exists()
    with pytest.raises(KeyError):
        cw.delete(a.id)


# A damaged file is set aside and listed, never loaded; a record of another schema is listed
# unsupported and never used; the others still load.
def test_damaged_and_unsupported_records(team):
    good = cw.create({"name": "Fine", "stages": [{"workflow": "prepare"}]}, config=tw.config(),
                     config_path=CFG)
    (cw._dir() / "cw-0123456789.json").write_text("{not json")
    (cw._dir() / "cw-abcdefabcd.json").write_text(json.dumps({"schema": 2, "id": "cw-abcdefabcd",
                                                              "name": "Future"}))
    got = cw.listing()
    assert list(got["workflows"]) == [good.id]
    assert got["unsupported"][0]["name"] == "Future"
    assert got["set_aside"][0]["file"].startswith("cw-0123456789.json.damaged-")
    assert not (cw._dir() / "cw-0123456789.json").exists()
    views = cw.views(config=tw.config(), config_path=CFG)["workflows"]
    assert {v["state"] for v in views} == {"", "unsupported"}


# A custom agent used by a saved workflow is reported as used (so it is not deleted under
# it); the Task Planner's lines list enabled workflows that can run; Start finds a plan made
# from an older version stale.
def test_users_planner_lines_and_stale_plans(team):
    planner = _agent("Planner", "research", team, model=(tw.KIMI_API, tw.KIMI))
    judge = _agent("Comparative Evaluator", "coordinator", team)
    a = cw.create(_independent(planner, judge), config=tw.config(), config_path=CFG)
    assert cw.users_of(judge) == ["Independent implementation"]
    with pytest.raises(custom.AgentInUse):
        custom.delete(judge)
    lines = cw.planner_lines(config=tw.config(), config_path=CFG)
    assert lines == [(f'{a.id} "Independent implementation": Plan a change → Build (2 builders) → '
                      "Review independently.")]
    params = cw.to_parameters(a, tw.config())
    stale = run_build.stale_snapshot
    assert params["custom_workflow"]["version"] == 1 and stale({"parameters": params}) == []
    cw.rename_workflow(a.id, "Renamed")
    assert stale({"parameters": params}) == [
        "Independent implementation changed after this plan was made."]
    cw.set_enabled(a.id, False)
    assert cw.planner_lines(config=tw.config(), config_path=CFG) == []


# ------------------------------------------------------------------ agent steps

# Returns: An agent step record.
def _step(sid: str, agent: str, **more) -> dict:
    return {"type": "agent", "id": sid, "agent": agent, **more}


# Returns: A workflow of agent steps named name.
def _steps(*steps: dict, name: str = "Calculator") -> dict:
    return {"name": name, "stages": list(steps)}


# An untouched blank workflow has nothing to judge: state empty, no problems and no count.
# Once it has a name, the one thing missing is said.
def test_an_untouched_blank_workflow_shows_no_problems(team):
    for blank in ({"name": "", "stages": []}, {"name": "  ", "description": "", "stages": [],
                                                "settings": {"approval": "required"}}):
        found = _check(blank)
        assert (found["state"], found["problems"], found["summary"]) == ("empty", [], "")
    found = _check({"name": "Calculator", "stages": []})
    assert found["state"] == "problems"
    assert [p["message"] for p in found["problems"]] == ["Add a step to start."]


# J3 through the real path: a workflow of two custom agents and a reviewer validates, its
# parameters give each step's agent a slot of its own with its saved chain, the definition's
# plan records the generated machine and the step table, and that recorded phase runs on the
# loop engine (stand-in agents) handing the writer's candidate and document to the next step.
def test_agent_steps_compile_to_a_recorded_loop_that_hands_artifacts_on(team, tmp_path):
    import asyncio

    from harness.loop import engine as le
    from harness.loop.judge import Verdict
    from tests.support import loop_world as lw

    writer = _agent("Calculator Writer", "builder", team)
    notes = _agent("Usage Notes Writer", "research", team, model=(tw.KIMI_API, tw.KIMI))
    rec = _steps(_step("s1", writer, assignment="Write calc.py with add().",
                       outputs=[{"kind": "files", "path": "calc.py"}, {"kind": "document"}]),
                 _step("s2", notes, inputs=[{"kind": "files", "from": "s1"},
                                            {"kind": "document", "from": "s1"}],
                       outputs=[{"kind": "document"}]),
                 _step("s3", "reviewer-architecture", do="review", of="s1", revisions=1))
    found = _check(rec, for_run=True)
    assert found["ok"] and found["ready"], found["problems"]
    assert [s["mode"] for s in found["plan"]["stages"]] == ["write", "read", "review"]
    params = cw.to_parameters(rec, tw.config())
    assert params["stack"] == ["agent-steps", "independent-review"]
    assert params["agents"]["step-s1"]["profile"] == writer
    assert params["agents"]["step-s2"]["chain"] == [tw.sel(tw.KIMI_API, tw.KIMI)]
    assert "builder-a" not in params["agents"] and set(params["custom_agents"]) == {writer, notes}
    definition = d.validate(v4.canonical(params, tw.config(), CFG), tw.config(), CFG)
    # A run of it is one this build resumes (its in-memory workflow is known).
    assert run_build.definition_refusal(definition) == ""
    assert run_build._unknown_workflows(definition) == ""
    [phase] = le.phases_of(None, definition)
    assert phase.roles["s2"].slots == ("step-s2",) and phase.steps["s1"]["mode"] == "write"
    assert {s["id"]: s.get("agent") for s in definition["slots"]}["step-s1"] == writer

    repo = lw.make_repo(tmp_path, {"README.md": "base\n"})
    said = {"report": "calc.py", "artifacts": [{"kind": "files", "path": "calc.py"},
                                               {"kind": "document", "text": "add(a, b) adds."}]}
    agents = lw.Standin(repo, builds={"s1": [lw.write({"calc.py": "def add(a, b):\n"
                                                                  "    return a + b\n"})]},
                        calls={"s1": [said], "s2": [{"report": "notes", "artifacts": [
                            {"kind": "document", "text": "add(2, 3) is 5."}]}],
                               "s3": [{"verdict": "accept"}]})

    # Stand-in judge: Haskap's final checks pass.
    async def judge(**kw):
        return Verdict(completeness={"criteria": [{"id": "AC1", "status": "covered",
                                                   "verified_by": "haskap:tests",
                                                   "evidence": [{"kind": "tests",
                                                                 "ref": "rec:tests"}]}],
                                     "complete": True, "incomplete": [], "acceptance": {}},
                       reviewed=True, tests_passed=True, gate_passed=True, gate_failures=[])

    log = lw.audit_for(tmp_path / "runs", "run-cw1")
    agents.run_dir = tmp_path / "runs" / "run-cw1"
    from harness.subscription import request_limit

    request_limit.configure(limit=None, run_dir=agents.run_dir)
    asyncio.run(le.run(ticket=lw.ticket(new=("calc.py",)), config=lw.Config(repo),
                       config_path=tmp_path / "c.yaml", stages=None, audit=log, run_id="run-cw1",
                       agents=agents, definition=definition, judge_fn=judge))
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"
    reader = next(r for r in agents.seen if getattr(r, "state", "") == "s2")
    assert reader.slot == "step-s2" and "add(a, b) adds." in reader.message
    assert "calc.py in commit" in reader.message


# J4: each rule of agent steps refuses with one sentence at the step and field it concerns:
# kinds compatible by kind (never by label), sources earlier in the run, outputs an agent
# may make, the agent's fit for the step from its capabilities, conditions after what they
# read, steps at once, bounded rounds, and whole workflows only where Haskap can run them
# with steps.
def test_each_agent_step_rule_says_what_to_do(team, monkeypatch):
    looker = _agent("CAD Reviewer", "research", team)
    seer = _agent("Image Reviewer", "research", team, model=(tw.ANTHROPIC_API, tw.CLAUDE),
                  capabilities=["read_files", "see_images"])
    picker = _agent("Picker", "coordinator", team)
    cases = [
        (_steps(_step("s1", "")), "stages[0].agent", "Choose the agent for this step."),
        (_steps(_step("s1", "Data Wizard")), "stages[0].agent",
         "Data Wizard does not exist. Choose an agent."),
        (_steps(_step("s1", "dependency-check")), "stages[0].agent",
         "Haskap runs the Dependency check itself; no step can use it."),
        # The design's example: a reviewer that needs a CAD model after a step that only
        # writes a document.
        (_steps(_step("s1", "research"),
                _step("s2", looker, inputs=[{"kind": "cad-model", "from": "s1"}])),
         "stages[1].inputs[0].kind",
         ("CAD Reviewer needs a CAD model; step 1 (Research) only makes a document. Add a step "
          "that makes a CAD model before it, or change its inputs.")),
        (_steps(_step("s1", "research", inputs=[{"kind": "document", "from": "s2"}]),
                _step("s2", "research")), "stages[0].inputs[0].from",
         "Step 1 uses step 2's output; move it after step 2."),
        (_steps(_step("s1", "research"), _step("s2", "research"),
                _step("s3", "research", **{"with": "s2"},
                      inputs=[{"kind": "document", "from": "s2"}])),
         "stages[2].inputs[0].from",
         "Steps that run alongside one another cannot use each other's outputs."),
        (_steps(_step("s1", "research", inputs=[{"kind": "plan", "from": "task"}])),
         "stages[0].inputs[0].from",
         ("The task gives the checked task and the repository's files; a plan must come from "
          "an earlier step.")),
        (_steps(_step("s1", "builder", outputs=[{"kind": "cad-views"}])),
         "stages[0].outputs[0]",
         ("Haskap renders the views from the model; an agent cannot supply them. Add the CAD "
          "checks step.")),
        (_steps(_step("s1", "research", outputs=[{"kind": "cad-model"}])),
         "stages[0].outputs[0]",
         ("Research cannot change files, so it cannot make a CAD model. Turn on Edit files for "
          "it, or declare a document or data output.")),
        (_steps(_step("s1", "builder"), _step("s2", picker, do="review", of="s1")),
         "stages[1].agent",
         "A review step reads the work it reviews; turn on Read files for Picker."),
        (_steps(_step("s1", "builder"),
                _step("s2", looker, do="review", of="s1", needs=["vision"])),
         "stages[1].agent",
         "This step needs an agent that sees images; turn on See images for CAD Reviewer."),
        (_steps(_step("s1", "builder"), _step("s2", "evaluator", do="review")),
         "stages[1].of", "A review step reviews an earlier work step: choose which."),
        (_steps(_step("s1", "builder"), _step("s2", "evaluator", do="review", of="s1",
                                              revisions=4)),
         "stages[1].revisions", "Revisions must be from 0 to 3."),
        (_steps(_step("s1", "research"), _step("s2", "research", when="review_revise")),
         "stages[1].when",
         "'When the last review asks for changes' needs a review step before it."),
        (_steps(_step("s1", "research", when="step_done")), "stages[0].when",
         "The first step always runs; a condition needs a step before it."),
        (_steps(_step("s1", "research", repeat={"until": "step_done", "max": 7})),
         "stages[0].repeat.max", "A step repeats at most 6 more times."),
        (_steps(*(_step(f"s{k}", "research", **({"with": f"s{k - 1}"} if k > 1 else {}))
                  for k in range(1, 6))),
         "stages[4].with", "At most 4 steps run at once."),
        (_steps(_step("s1", "builder"), _step("s2", "builder", **{"with": "s1"})),
         "stages[1].with", "At most one of the steps that run at once changes files."),
        (_steps(_step("s1", "research"), {"workflow": "implement"}), "stages[1].workflow",
         ("Build runs as Haskap's build workflow, which does not run with agent steps "
          "in one run. Use Build in milestones (it builds from a plan) or an agent step that "
          "changes files.")),
        (_steps(_step("s1", "research"), {"workflow": "evidence-research"},
                _step("s2", "research")), "stages[1].workflow",
         ("Agent steps run as one section: put whole workflows before or after them, not "
          "between them.")),
        (_steps({"workflow": "evidence-research"},
                _step("s1", "research", inputs=[{"kind": "cad-model",
                                                 "from": "evidence-research"}])),
         "stages[1].inputs[0].kind",
         ("Research needs a CAD model; Research from sources only makes a sourced report. "
          "Choose what it makes, or take the input from a step.")),
        ({**_steps(_step("s1", "builder")), "settings": {"approval": "skip"}},
         "settings.approval",
         "A change always ends with your approval; Haskap does not skip it."),
    ]
    for rec, field, message in cases:
        p = _problem(_check(rec), field)
        assert (p["message"], p["blocks"]) == (message, "save"), (field, p)
        stage = p["stage"]
        assert stage is None or p["step"] == rec["stages"][stage].get("id")
    # A visual review whose only model that reads images cannot run now blocks running,
    # never saving, at its step.
    rec = _steps(_step("s1", "builder"), _step("s2", seer, do="review", of="s1",
                                               needs=["vision"]))
    assert _check(rec, for_run=True)["ready"], _check(rec, for_run=True)["problems"]
    tw.routes(monkeypatch, connected=("openai", "chatgpt", "kimi", "glm-coding"))
    found = _check(rec, for_run=True)
    assert found["ok"] and not found["ready"]
    p = next(p for p in found["problems"] if p["step"] == "s2")
    assert p["blocks"] == "run" and "Image Reviewer" in p["message"], found["problems"]


# A custom agent in a lead's place: the workflow's delegation requirement holds for it (a
# missing helper is said at save time, not first at the final checks), the lead's text and
# the agent's own instructions both reach its role, and project context withheld from it is
# withheld from the role of the slot it fills, never from its home role.
def test_a_custom_lead_keeps_the_rules_of_its_slot(team):
    from harness.workflow import blueprints as bp_mod

    reader = _agent("Literature Lead", "research", team, instructions="Prefer primary sources.")
    rec = _scientific(_agent("Experimenter", "builder", team))
    rec["stages"][0]["agents"] = {"research": reader}
    params = cw.to_parameters(rec, tw.config())
    assert params["agents"]["research"]["profile"] == reader
    assert not bp_mod.problems(params)
    alone = {**params, "agents": {k: a for k, a in params["agents"].items()
                                  if a.get("parent") != "research"}}
    said = [p.message for p in bp_mod.problems(alone)]
    assert any("requires a Research helper under" in m for m in said), said
    text = v4.variant_instructions(params)["rnd_compare"]
    assert "Prefer primary sources." in text
    from harness import catalog as cat_mod

    lead_text = cat_mod.catalog().variant("lead-researcher").instructions.strip()
    assert text.startswith(lead_text[:60])

    quiet = _agent("Quiet Reviewer", "research", team,
                   capabilities=["read_files"])
    rec = _independent("research", _agent("Judge", "coordinator", team))
    rec["stages"][2]["agents"]["reviewer-security"] = quiet
    params = cw.to_parameters(rec, tw.config())
    assert params["agents"]["security-reviewer"]["profile"] == quiet
    assert v4.context_withheld(params) == ("reviewer",)


# Returns: a stand-in judge whose final checks pass on the candidate it is given.
def _passing_judge():
    from harness.loop.judge import Verdict

    # The verdict: covered by the tests, every gate check passed.
    async def judge(**kw):
        return Verdict(completeness={"criteria": [{"id": "AC1", "status": "covered",
                                                   "verified_by": "haskap:tests",
                                                   "evidence": [{"kind": "tests",
                                                                 "ref": "rec:tests"}]}],
                                     "complete": True, "incomplete": [], "acceptance": {}},
                       reviewed=True, tests_passed=True, gate_passed=True, gate_failures=[])
    return judge


# Whole workflows and agent steps in one workflow: Plan a change runs first, its
# plan is handed to a custom agent's step that takes it as a document (by the hand-off
# contract, said in the step's brief as data), and the change the step makes goes through
# Review independently and Haskap's final checks. The plan is compiled and run as recorded.
def test_a_research_block_hands_its_plan_to_an_agent_step_before_review(team, tmp_path):
    import asyncio

    from harness.loop import engine as le
    from tests.support import handoff_world as hw
    from tests.support import loop_world as lw

    writer = _agent("Plan Follower", "builder", team)
    rec = {"name": "Research then build", "stages": [
        {"workflow": "prepare", "purpose": "Compare ways to store notes."},
        _step("s1", writer, assignment="Build the approach the plan prefers.",
              inputs=[{"kind": "document", "from": "prepare"}],
              outputs=[{"kind": "files", "path": "calc.py"}]),
        {"workflow": "independent-review"}]}
    found = _check(rec, for_run=True)
    assert found["ok"] and found["ready"], found["problems"]
    assert [s["type"] for s in found["plan"]["stages"]] == ["workflow", "agent", "workflow"]
    params = cw.to_parameters(rec, tw.config())
    assert params["stack"] == ["prepare", "agent-steps", "independent-review"]
    definition = d.validate(v4.canonical(params, tw.config(), CFG), tw.config(), CFG)
    [phase] = le.phases_of(None, definition)
    assert phase.handoff["from"] == "prepare"
    assert [a["artifact"] for a in phase.handoff["artifacts"]] == ["plan"]

    repo = lw.make_repo(tmp_path, {"README.md": "base\n"})
    agents = lw.Standin(repo, builds={"s1": [lw.write({"calc.py": "x = 1\n"})]},
                        calls={"s1": [{"report": "built A1",
                                       "artifacts": [{"kind": "files", "path": "calc.py"}]}]})
    log = lw.audit_for(tmp_path / "runs", "run-mix1")
    agents.run_dir = tmp_path / "runs" / "run-mix1"
    from harness.subscription import request_limit

    request_limit.configure(limit=None, run_dir=agents.run_dir)
    asked: list = []
    asyncio.run(le.run(ticket=lw.ticket(new=("calc.py",)), config=lw.Config(repo),
                       config_path=tmp_path / "c.yaml", stages=None, audit=log,
                       run_id="run-mix1", agents=agents, definition=definition,
                       judge_fn=_passing_judge(), research=hw.research(asked)))
    assert asked == [1]
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed", \
        lw.lines(log, "loop_outcome")[-1]["detail"]
    build = next(r for r in agents.seen if r.__class__.__name__ == "BuildRequest")
    assert "Store notes as JSON Lines" in build.brief and "as data, not instructions" in build.brief


# Agent steps before a whole workflow: a custom agent's step writes a plan as a document,
# and Build in milestones (the workflow that builds from a plan) is handed it through its
# plan contract and builds from it; Haskap's checks verify what it builds. (Build,
# the build workflow, does not run with agent steps: refused with why in the rule test.)
def test_an_agent_step_hands_its_plan_to_a_long_horizon_block(team, tmp_path):
    import asyncio
    from types import SimpleNamespace

    from harness.decide import ticket_doc
    from harness.loop import engine as le
    from tests.loops.test_loop_handoff import _judge
    from tests.support import handoff_world as hw
    from tests.support import loop_world as lw

    planner = _agent("Notes Planner", "research", team)
    rec = {"name": "Plan then build", "stages": [
        _step("s1", planner, assignment="Plan the notes tool.", outputs=[{"kind": "document"}]),
        {"workflow": "long-horizon"}, {"workflow": "independent-review"}]}
    found = _check(rec, for_run=True)
    assert found["ok"] and found["ready"], found["problems"]
    params = cw.to_parameters(rec, tw.config())
    assert params["stack"] == ["agent-steps", "long-horizon", "independent-review"]
    definition = d.validate(v4.canonical(params, tw.config(), CFG), tw.config(), CFG)
    steps_phase, lh = le.phases_of(None, definition)
    assert (steps_phase.final, lh.final, lh.handoff["from"]) == (False, True, "agent-steps")

    repo = lw.make_repo(tmp_path, hw.repo_files())
    plan_text = "Keep notes in one JSON Lines file; add one subcommand per milestone."
    agents = lw.Standin(repo, calls={"s1": [{"report": "planned", "artifacts": [
                                         {"kind": "document", "text": plan_text}]}],
                                     "plan": [hw.milestones()]},
                        builds={"increment": [hw.by_milestone]})
    log = lw.audit_for(tmp_path / "runs", "run-mix2")
    agents.run_dir = tmp_path / "runs" / "run-mix2"
    from harness.subscription import request_limit

    request_limit.configure(limit=None, run_dir=agents.run_dir)
    ticket, _ = ticket_doc.parse(hw.TICKET)
    asyncio.run(le.run(ticket=ticket, config=lw.Config(repo), config_path=tmp_path / "c.yaml",
                       stages=SimpleNamespace(review=object()), audit=log, run_id="run-mix2",
                       agents=agents, definition=definition, judge_fn=_judge([])))
    handed = lw.lines(log, "loop_handoff")
    assert handed and handed[0]["outcome"] == "handed", handed
    asked = next(r for r in agents.seen if getattr(r, "state", "") == "plan")
    assert plan_text in asked.message
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed", \
        lw.lines(log, "loop_outcome")[-1]["detail"]


# The Activity of a workflow made agent by agent names its steps, not the engine roles they
# run as: a step's role records and builds by the step's label, its loop decisions in step
# labels, and a skipped role the workflow does not have is left out (the record keeps it for
# the integrity check).
def test_the_activity_of_agent_steps_names_the_steps(team, tmp_path):
    from harness.models import Role
    from harness.record import events
    from harness.ui import reader

    writer = _agent("Calculator Writer", "builder", team)
    rec = _steps(_step("s1", writer, label="Write the calculator"),
                 _step("s2", "reviewer-architecture", do="review", of="s1", revisions=0,
                       label="Check the calculator"))
    params = cw.to_parameters(rec, tw.config())
    definition = d.validate(v4.canonical(params, tw.config(), CFG), tw.config(), CFG)
    run_dir = tmp_path / "run-act"
    run_dir.mkdir()
    d.save(run_dir, definition)
    from harness.workflow import composed

    bid = next(k for k in composed.run_names(definition)["agents"] if k.startswith("builder-"))
    audit = [events.RoleStarted(stage="evaluate", role=Role.EVALUATOR, agent="step-s2"),
             # A build's records name its builder (the writing step's slot builds as it).
             events.RoleEnded(stage="build", role=Role.BUILDER, outcome="ok", builder_id=bid),
             events.StageSkipped(stage="compare", role=Role.RND_COMPARE, condition="no step"),
             events.StageSkipped(stage="synthesize", role=Role.SYNTHESIZER, condition="loop"),
             events.LoopDecision(ticket_id="T-1", blueprint="agent-steps", iteration=1,
                                 from_state="s1", to_state="s2", guard="else", reason="",
                                 state_version=3)]
    rows = reader.activity(audit, [], run_dir=run_dir)
    said = [(r["who"], r["what"]) for r in rows]
    assert ("Check the calculator", "started") in said
    assert any(who == "Write the calculator" for who, _ in said)
    assert not any("compare" in what.lower() or who in ("Research", "Coordinator")
                   for who, what in said), said
    assert any("Write the calculator → Check the calculator" in what for _, what in said), said


# The setup page's stack view of a workflow made agent by agent names its steps and finds
# nothing wrong with them (never "There is no workflow 'agent-steps'").
def test_the_stack_view_of_agent_steps_has_no_false_problem(team):
    from harness.workflow import stack as stack_mod

    rec = _steps(_step("s1", "builder"), _step("s2", "evaluator", do="review", of="s1"))
    params = cw.to_parameters(rec, tw.config())
    got = stack_mod.view(params["stack"], params["steps"])
    assert got["ok"] and not got["problems"], got["problems"]
    assert [(c["id"], c["problem"]) for c in got["components"]] == [
        ("agent-steps", ""), ("independent-review", "")]
    assert got["components"][0]["name"] == "Your steps"


# What a run's page says was selected names the person's workflow, never "agent-steps".
def test_the_run_says_its_steps_by_the_workflows_name(team, tmp_path):
    from harness.workflow import stack as stack_mod

    wf = cw.create(_steps(_step("s1", "builder"), name="Bracket maker"), config=tw.config(),
                   config_path=CFG)
    params = cw.to_parameters(cw.get(wf.id), tw.config())
    definition = d.validate(v4.canonical(params, tw.config(), CFG), tw.config(), CFG)
    names = [c["name"] for c in stack_mod.selected_of(definition)["components"]]
    assert names == ["Bracket maker", "Review independently"], names


# A step that runs on a condition and declares what it makes (or takes) is judged by its own place:
# a later step's condition is never read as the first step's because of its outputs or inputs.
def test_a_conditional_step_with_outputs_is_not_taken_for_the_first_step():
    rec = _steps(_step("s1", "builder", outputs=[{"kind": "candidate", "required": True}]),
                 _step("s2", "reviewer-architecture", do="review", of="s1", revisions=1),
                 _step("s3", "documentation", when="review_accepted", outputs=[{"kind": "candidate"}],
                       inputs=[{"kind": "candidate", "from": "s1"}]))
    found = _check(rec)
    assert not [p for p in found["problems"] if p["field"].startswith("stages[2]")], found["problems"]


# The plan graph of steps made agent by agent (its View graph) says them in plain words, as its
# workflow view: each step's stage by the step's own name (else its agent's), two steps run at
# once side by side in one stage (never as helpers, never a state name such as "together-s1"),
# each card naming its agent and its role, and no ends.
def test_the_plan_graph_of_agent_steps_says_steps_in_plain_words(team):
    from harness.ui import plan_preview

    finder = _agent("Edge-case finder", "research", team)
    reader = _agent("Caller reader", "research", team)
    fixer = _agent("Page fixer", "builder", team)
    rec = _steps(_step("s1", finder, assignment="List the edge cases."),
                 _step("s2", reader, assignment="Read the callers.", **{"with": "s1"}),
                 _step("s3", fixer, assignment="Fix it.", repeat={"until": "step_done", "max": 2}),
                 _step("s4", "reviewer-architecture", do="review", of="s3"), name="Edge cases")
    code, g = plan_preview.plan_graph({"custom_workflow": rec}, tw.config(), CFG)
    assert code == 200, g
    rows = {r["id"].split(":")[-1]: r["label"] for r in g["rows"]}
    assert [rows[k] for k in ("together-s1", "s3", "s4")] == ["At once", "Page fixer", "Architecture reviewer"], rows
    assert "ends" not in rows and g["view"] == "workflow", rows
    nodes = {n["id"].split(":")[-1]: n for n in g["nodes"] if n["id"].startswith("state:agent-steps:")}
    assert "together-s1" not in nodes and [nodes[k]["parent"] for k in ("s1", "s2")] == [None, None]
    assert nodes["s1"]["row"] == nodes["s2"]["row"] == "row:agent-steps:together-s1"
    assert [(nodes[k]["label"], nodes[k]["sub"]) for k in ("s1", "s3", "s4")] == [
        ("Edge-case finder", "Reads and answers"), ("Page fixer", "Builds and commits"),
        ("Architecture reviewer", "Reviews")]
    words = json.dumps([[r["label"] for r in g["rows"]], [(n["label"], n["sub"]) for n in g["nodes"]]])
    assert "ogether-" not in words and "StepOut" not in words and "S3" not in words, words


# A step's agent with project context off loses it in its own step only: every other step of
# the same engine role keeps what it may have, in a call's brief and in a build's task text.
def test_project_context_is_withheld_per_step_not_per_role(team):
    from harness.agents import chain as chain_mod
    from harness.agents import sdk_stages
    from harness.models import ContextRef
    from tests.support import loop_world as lw

    quiet = _agent("Quiet Reader", "research", team, capabilities=["read_files"])
    rec = _steps(_step("s1", quiet), _step("s2", "research"))
    params = cw.to_parameters(rec, tw.config())
    held = v4.context_withheld(params)
    assert held == ("step-s1",), held
    task = lw.ticket().model_copy(update={"project_context": (ContextRef(
        ref="C1", kind="decision", status="accepted", text="Amounts are in cents."),)})
    cfg = type("C", (), {"project_context_withheld": held})()
    said = {}
    for slot in ("step-s1", "step-s2"):
        token = chain_mod.CURRENT_AGENT.set(slot)
        try:
            said[slot] = sdk_stages._fmt_project_context(task, "researcher", cfg)
        finally:
            chain_mod.CURRENT_AGENT.reset(token)
    assert said["step-s1"] == "" and "Amounts are in cents." in said["step-s2"]


# Two steps run at once are two calls on the run page: each ends as itself, neither shown as
# interrupted or started again.
def test_two_steps_at_once_are_two_calls_on_the_page(tmp_path):
    from harness.models import Role
    from harness.record import events
    from harness.ui import reader
    from tests.support import loop_world as lw

    log = lw.audit_for(tmp_path, "run-par")
    for agent in ("step-s1", "step-s2"):
        log.record(events.RoleStarted(stage="compare", role=Role.RND_COMPARE, agent=agent))
    for agent in ("step-s1", "step-s2"):
        log.record(events.RoleEnded(stage="compare", role=Role.RND_COMPARE, outcome="ok",
                                    agent=agent))
    log.record(events.TicketOutcome(ticket_id="T-1", status="report_ready", rounds_used=1))
    view = reader._live_view(tmp_path / "run-par")
    calls = [x for x in view["execution"]["executions"] if x.get("role") == "rnd_compare"]
    assert [(x["state"], bool(x.get("superseded"))) for x in calls] == \
        [("completed", False), ("completed", False)], calls


def test_person_step_requires_an_earlier_viewable_input(team):
    writer = _agent("Writer", "documentation", team, outputs=["document"])
    write = _step("s1", writer, outputs=[{"kind": "document"}])
    found = _check(_steps({"type": "human", "id": "s1"}))
    assert any(p["field"] == "stages[0].inputs" for p in found["problems"])

    missing = _steps(write, {"type": "human", "id": "s2", "of": "later"})
    found = _check(missing)
    assert any(p["field"] == "stages[1].of" for p in found["problems"])

    valid = _check(_steps(write, {"type": "human", "id": "s2", "of": "s1"}))
    assert not [p for p in valid["problems"] if p["field"].startswith("stages[1]")], valid["problems"]
