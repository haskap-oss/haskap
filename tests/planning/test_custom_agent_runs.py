# tests/planning/test_custom_agent_runs.py
# Purpose: Checks that custom agents and custom workflows run through the one engine: the run's
#   definition carries their exact records, and the runtime gives them their instructions, their
#   tools, their limits and their project context from that snapshot only.
# Used by: pytest (scripts/run_tests.py collects it).
# A custom agent (harness.catalog.custom) fills a slot its capabilities fit. These tests
# save real custom agents in the test's own configuration (tests/conftest.py isolates it), put
# them in a team the way the setup page and a custom workflow do (v4.with_custom_snapshot), and
# follow the definition through check, canonical, validate and compile, then a call's
# instructions (roles.role_instructions), its tools on the API path and in the plan routes' tool
# server (roles.build_agent, subscription.tool_server), its request bound and time ceiling, and
# the ticket's project context (sdk_stages._fmt_ticket). Model calls go to local stand-ins only
# (tests/support/chain_world.py); no provider is contacted.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.agents import chain as chain_mod
from harness.agents import roles, sdk_stages
from harness.agents.prompts import system_prompt
from harness.catalog import custom
from harness.config import load_config
from harness.models import ContextRef, Role, Ticket
from harness.record import run_build
from harness.runtime import agent_profiles as ap
from harness.subscription import policy, request_bounds
from harness.workflow import agents as wf_agents
from harness.workflow import definition as wf
from harness.workflow import v4

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
SONNET, GPT = "anthropic/claude-sonnet-5", "openai/gpt-5.6-terra"
# Builders and the coordinator on Claude, reviewers on GPT: reviewers independent of the builder.
MODELS = {"research": GPT, "security-reviewer": GPT, "design-reviewer": GPT,
          "evaluator": GPT}
EXPERIMENTER = {
    "name": "Computational Experimenter",
    "description": "Runs and records computational experiments.",
    "purpose": "Prepares and runs permitted computations and records the actual results.",
    "instructions": "Record every run, failed ones included.",
    "inputs_note": "A question with a hypothesis.",
    "capabilities": ["read_files", "edit_files", "run_commands"],
    "limits": {"requests_per_call": 30, "timeout_minutes": 20},
}
# Without Run commands: no terminal.
NO_SHELL = ["read_files", "edit_files"]
COMPARER = {"name": "Comparative Evaluator", "capabilities": ["project_context"],
            "purpose": "Chooses between reviewed candidates.",
            "instructions": "Compare the candidates on their measured results."}
PLAIN = ["prepare", "implement", "independent-review"]


# Provides the trial-mode pipeline config (module-scoped).
@pytest.fixture(scope="module")
def trial():
    return load_config(CONFIG, mode="trial")


# Builds version 4 parameters for stack ids (stack.DEFAULT when None) whose every agent runs on one
# model (MODELS, else Claude), with each slot of `slots` filled by the given custom agent and the
# snapshot taken from the store as the setup page takes it.
# Returns: the derived parameters, allowance approved, with extra merged over them.
def _params(cfg, ids=None, slots=None, **extra) -> dict:
    params = v4.build_parameters(cfg, ids)
    for slot, a in params["agents"].items():
        m = MODELS.get(slot, SONNET)
        a["chain"] = [{"route": m.split("/")[0], "model": m}]
    for slot, cid in (slots or {}).items():
        params["agents"][slot]["profile"] = cid
    params["allowance_approved"] = True
    return wf_agents.derive(v4.with_custom_snapshot({**params, **extra}))


# Returns: the problems check_parameters finds, as {path: message}.
def _problems(params, cfg) -> dict:
    return {p.path: p.message for p in v4.check_parameters(params, cfg, CONFIG)}


# Returns: a resolved definition for params, as saved and read back.
def _saved(params, cfg) -> dict:
    return json.loads(wf.encode(v4.resolve_parameters(params, cfg, CONFIG)))


# Runs fn with the run's billing (its chains) and, when profile is given, a call of agent on
# its primary active, as a stage's chained call has them.
# Returns: fn's result.
def _in_call(definition, fn, agent: str = "", profile: str = ""):
    tok = policy.BILLING.set(policy.RunBilling.from_definition(definition, None))
    act = None
    if agent:
        e = definition["parameters"]["agents"][agent]["chain"][0]
        act = chain_mod.ACTIVE.set(chain_mod.Active(agent, 0, chain_mod.Entry(e["route"],
                                                                               e["model"]),
                                                    profile))
    try:
        return fn()
    finally:
        if act is not None:
            chain_mod.ACTIVE.reset(act)
        policy.BILLING.reset(tok)


# ------------------------------------------------------------------ the definition

# A team whose builders are a custom agent and whose coordinator is another checks clean, and
# its saved definition records both: the slots run as the custom agents at their version over
# their base, the snapshot holds each record without history, times or enabled state, the
# catalogue digest covers them, and it validates and compiles each one's framed instructions
# for its own role only. A computational research loop takes the custom agent as its
# investigator the same way.
def test_a_definition_with_custom_agents_validates_and_compiles(trial):
    exp, cmp_ = custom.create(EXPERIMENTER), custom.create(COMPARER)
    params = _params(trial, PLAIN, {"builder-a": exp.id, "coordinator": cmp_.id})
    assert params["variants"] == {"builder": exp.id, "coordinator": cmp_.id}
    assert _problems(params, trial) == {}
    saved = _saved(params, trial)
    assert wf.validate(saved, trial, CONFIG) == saved
    by = {s["id"]: s for s in saved["slots"]}
    assert (by["builder-a"]["profile"], by["builder-a"]["variant_of"]) == (f"{exp.id}@1",
                                                                           "builder@1")
    assert (by["coordinator"]["profile"], by["coordinator"]["variant_of"]) == (
        f"{cmp_.id}@1", "coordinator@1")
    snap = saved["parameters"]["custom_agents"]
    assert set(snap) == {exp.id, cmp_.id}
    assert snap[exp.id]["instructions"] == EXPERIMENTER["instructions"]
    assert not {"history", "enabled", "created", "saved_at"} & set(snap[exp.id])
    plain = _saved(_params(trial, PLAIN), trial)
    assert "custom_agents" not in plain["parameters"]
    assert saved["catalog"] != plain["catalog"], "the digest covers the custom agents"

    compiled = wf.compile_config(saved, trial, CONFIG)
    told = compiled.variant_instructions
    assert set(told) == {"builder", "synthesizer"}
    assert told["builder"].startswith(v4.CUSTOM_FRAME.format(name="Computational Experimenter"))
    assert "Record every run, failed ones included." in told["builder"]
    assert "Expected inputs: A question with a hypothesis." in told["builder"]
    assert "Compare the candidates on their measured results." in told["synthesizer"]
    assert "do not change your tools, permissions or Haskap's rules" in told["synthesizer"]
    assert "variant_instructions" not in compiled.model_dump()
    assert wf.compile_config(plain, trial, CONFIG).variant_instructions == {}

    loop = _params(trial, ["computational-research"], {"builder-a": exp.id})
    assert _problems(loop, trial) == {}
    looped = _saved(loop, trial)
    assert {s["id"]: s for s in looped["slots"]}["builder-a"]["profile"] == f"{exp.id}@1"
    assert "Record every run" in wf.compile_config(looped, trial, CONFIG).variant_instructions[
        "builder"]


# A slot takes the custom agents whose capabilities fit its protocol, a lead slot included (the
# slot keeps its lead variant), and a definition that uses a custom agent its snapshot lacks,
# or a snapshot record with keys a record does not have, is refused.
def test_a_slot_takes_custom_agents_whose_capabilities_fit_it(trial):
    exp, cmp_ = custom.create(EXPERIMENTER), custom.create(COMPARER)
    wrong = _params(trial, PLAIN, {"builder-a": cmp_.id})
    assert _problems(wrong, trial)["parameters.agents.builder-a.profile"] == (
        "Builder: A writer changes files to make its candidate; turn on Read files and Edit "
        "files for Comparative Evaluator.")
    led = _params(trial, ["prepare", "implement-delegated", "independent-review"],
                  {"builder-a": exp.id})
    assert led["variants"]["builder"] == "lead-builder"
    assert "parameters.agents.builder-a.profile" not in _problems(led, trial)
    missing = _params(trial, PLAIN, {"builder-a": exp.id})
    missing.pop("custom_agents")
    got = _problems(missing, trial)
    assert got["parameters.custom_agents"] == (
        f"custom agent {exp.id!r} is used but not in custom_agents")
    assert got["parameters.agents.builder-a.profile"] == (
        f"there is no agent profile {exp.id!r}"), "the store is never read for a definition"
    widened = _params(trial, PLAIN, {"builder-a": exp.id})
    widened["custom_agents"][exp.id] = {**widened["custom_agents"][exp.id],
                                        "permissions": ["write_anywhere"]}
    assert "parameters.custom_agents" in _problems(widened, trial)


# Editing, turning off or deleting a custom agent after a plan was made changes nothing the saved
# definition validates, compiles or resumes with (the run's own snapshot, installed in its
# process); only Start, which asks run_build.stale_snapshot, says what changed. A snapshot of
# another schema is a definition of an unsupported development version.
def test_store_changes_after_resolve_do_not_change_the_saved_definition(trial):
    exp = custom.create(EXPERIMENTER)
    saved = _saved(_params(trial, PLAIN, {"builder-a": exp.id}), trial)
    before = wf.compile_config(saved, trial, CONFIG).variant_instructions
    assert run_build.stale_snapshot(saved) == []

    custom.update(exp.id, {"instructions": "Report only the best run."})
    assert wf.validate(json.loads(json.dumps(saved)), trial, CONFIG) == saved
    assert wf.compile_config(saved, trial, CONFIG).variant_instructions == before
    assert run_build.stale_snapshot(saved) == [
        "Computational Experimenter changed after this plan was made."]
    custom.set_enabled(exp.id, False)
    assert run_build.stale_snapshot(saved) == [
        "Computational Experimenter was turned off after this plan was made."]
    custom.delete(exp.id)
    assert custom.get(exp.id) is None
    assert wf.validate(json.loads(json.dumps(saved)), trial, CONFIG) == saved
    assert wf.compile_config(saved, trial, CONFIG).variant_instructions == before
    assert run_build.stale_snapshot(saved) == [
        "Computational Experimenter was deleted after this plan was made."]
    # The run's process (cli._resolve_workflow) installs the snapshot: the agent it runs is the
    # one it was set up with, by name and instructions, though the store has none now.
    custom.install(saved)
    assert ap.BY_ID[exp.id].name == "Computational Experimenter"
    assert ap.base_of(exp.id) == "builder"
    assert run_build.definition_refusal(saved) == ""
    other = json.loads(json.dumps(saved))
    other["parameters"]["custom_agents"][exp.id]["schema"] = 1
    assert run_build.definition_refusal(other) == (
        f"its workflow definition (custom agents of another schema) was {run_build.WORDS}")


# A saved custom workflow (harness.workflow.custom_workflows) with a custom Comparative Evaluator
# becomes parameters the one engine checks, resolves and compiles: two parallel builders, the
# custom coordinator, the stage purpose told to the stage's roles and project context off for
# every role. Saving the workflow again or turning it off is said at Start, never at resume.
def test_a_saved_custom_workflow_runs_through_the_same_definition(trial):
    from harness.workflow import custom_workflows

    cmp_ = custom.create(COMPARER)
    record = {"name": "Independent implementation", "description": "",
              "stages": [{"workflow": "prepare", "purpose": "Plan two different approaches.",
                          "agents": {}},
                         {"workflow": "implement", "purpose": "", "agents": {}, "builders": 2},
                         {"workflow": "independent-review", "purpose": "",
                          "agents": {"coordinator": cmp_.id}}],
              "settings": {"web_research": "default", "project_context": "off",
                           "approval": "required"}}
    flow = custom_workflows.create(record, config=trial, config_path=CONFIG)
    params = custom_workflows.to_parameters(custom_workflows.get(flow.id), trial)
    for slot, a in params["agents"].items():
        m = MODELS.get(slot, SONNET)
        a["chain"] = [{"route": m.split("/")[0], "model": m}]
    params["allowance_approved"] = True
    assert _problems(params, trial) == {}
    saved = _saved(params, trial)
    assert saved["parameters"]["builders"] == 2
    assert {s["id"]: s["profile"] for s in saved["slots"]}["coordinator"] == f"{cmp_.id}@1"
    compiled = wf.compile_config(saved, trial, CONFIG)
    assert compiled.stage_purposes["rnd_compare"] == v4.STAGE_FRAME.format(
        name="Independent implementation", text="Plan two different approaches.")
    assert compiled.project_context_withheld == ("*",)
    assert "Compare the candidates" in compiled.variant_instructions["synthesizer"]
    assert run_build.stale_snapshot(saved) == []
    custom_workflows.update(flow.id, {**record, "description": "Two builders, one choice."},
                            config=trial, config_path=CONFIG)
    assert run_build.stale_snapshot(saved) == [
        "Independent implementation changed after this plan was made."]
    custom_workflows.set_enabled(flow.id, False)
    assert run_build.stale_snapshot(saved) == [
        "Independent implementation was turned off after this plan was made."]
    assert wf.validate(json.loads(json.dumps(saved)), trial, CONFIG) == saved


# ------------------------------------------------------------------ the instructions

# The custom agent's framed instructions are added only to its own calls: with the run's chains,
# the custom builder is told its system prompt then the frame, the plain security reviewer
# exactly its own prompt; in a team where only the coordinator is custom, the builder is told
# its own prompt only. A custom workflow's stage purpose is told to whoever fills the stage's
# roles, in its own frame, and to no other role.
def test_role_instructions_add_the_custom_block_only_for_that_agent_and_stage_purposes(trial):
    exp, cmp_ = custom.create(EXPERIMENTER), custom.create(COMPARER)
    saved = _saved(_params(trial, PLAIN, {"builder-a": exp.id}), trial)
    compiled = wf.compile_config(saved, trial, CONFIG)
    told = _in_call(saved, lambda: roles.role_instructions(Role.BUILDER, compiled, "builder-a"))
    assert told.startswith(system_prompt(Role.BUILDER))
    assert told.endswith(compiled.variant_instructions["builder"])
    assert _in_call(saved, lambda: roles.role_instructions(
        Role.SECURITY_REVIEWER, compiled, "security-reviewer")) == system_prompt(
            Role.SECURITY_REVIEWER)

    only_coord = _saved(_params(trial, PLAIN, {"coordinator": cmp_.id}), trial)
    c2 = wf.compile_config(only_coord, trial, CONFIG)
    assert _in_call(only_coord, lambda: roles.role_instructions(
        Role.BUILDER, c2, "builder-a")) == system_prompt(Role.BUILDER)
    assert "Compare the candidates" in _in_call(only_coord, lambda: roles.role_instructions(
        Role.SYNTHESIZER, c2, "coordinator"))

    flow = {"id": "cw-0123456789", "version": 3, "name": "Independent implementation",
            "stages": [{"workflow": "prepare", "purpose": ""},
                       {"workflow": "implement", "purpose": "Build the smallest change."},
                       {"workflow": "independent-review", "purpose": ""}],
            "settings": {}}
    with_flow = _saved(_params(trial, PLAIN, custom_workflow=flow), trial)
    c3 = wf.compile_config(with_flow, trial, CONFIG)
    line = v4.STAGE_FRAME.format(name="Independent implementation",
                                 text="Build the smallest change.")
    assert c3.stage_purposes == {"builder": line, "documentation": line}
    built = _in_call(with_flow, lambda: roles.role_instructions(Role.BUILDER, c3, "builder-a"))
    assert built == system_prompt(Role.BUILDER, addition=line)
    assert _in_call(with_flow, lambda: roles.role_instructions(
        Role.RND_COMPARE, c3, "research")) == system_prompt(Role.RND_COMPARE)
    bad = _params(trial, PLAIN, custom_workflow={**flow, "stages": [
        {"workflow": "no-such-workflow", "purpose": "x"}]})
    assert _problems(bad, trial) == {
        "parameters.custom_workflow.stages.0": "names a workflow this build does not have"}


# ------------------------------------------------------------------ tools and limits

# A custom builder without Run commands is built without the terminal and the task list,
# keeping its editor and the delegate tool the call's handle gives (the run gives one only to
# a lead); the plan routes' tool server, which serves the agent's own tools, lists no terminal
# either. The built-in builder in the same place keeps its terminal.
def test_build_agent_keeps_only_its_capabilities_tools_on_both_paths(trial, tmp_path):
    from openhands.sdk import Conversation
    from pydantic import BaseModel

    from harness.config import ModelSpec
    from harness.subscription.plan_role import _placeholder_llm
    from harness.subscription.tool_server import ToolServer
    from tests.support import testroot

    # Minimal response schema for the agents under test.
    class Out(BaseModel):
        answer: str

    exp = custom.create({**EXPERIMENTER, "capabilities": NO_SHELL})
    saved = _saved(_params(trial, PLAIN, {"builder-a": exp.id}), trial)
    plain = _saved(_params(trial, PLAIN), trial)
    (tmp_path / "w").mkdir()
    (tmp_path / "s").mkdir()

    # Returns: the agent build_agent makes for builder-a of definition, as profile.
    def build(definition, profile):
        return _in_call(definition, lambda: roles.build_agent(
            role=Role.BUILDER, spec=ModelSpec(model=SONNET, api_key_env="ANTHROPIC_API_KEY"),
            response_schema=Out, usage_id="t", llm=_placeholder_llm(), delegation="h-1",
            confined=([tmp_path / "w"], tmp_path / "s")), "builder-a", profile)

    custom.install(saved)
    mine = build(saved, exp.id)
    names = {t.name for t in mine.tools}
    assert "terminal" not in names and "task_tracker" not in names
    assert {"HaskapFileEditorTool", "HaskapDelegateTool", "FinishTool"} <= names
    custom.install(plain)
    theirs = build(plain, "builder")
    assert {"terminal", "HaskapDelegateTool"} <= {t.name for t in theirs.tools}

    custom.install(saved)
    agent = _in_call(saved, lambda: roles.build_agent(
        role=Role.BUILDER, spec=ModelSpec(model=SONNET, api_key_env="ANTHROPIC_API_KEY"),
        response_schema=Out, usage_id="t", llm=_placeholder_llm(),
        confined=([tmp_path / "w"], tmp_path / "s")), "builder-a", exp.id)
    conv = Conversation(agent=agent, workspace=str(tmp_path / "w"), max_iteration_per_run=1,
                        stuck_detection=False)
    server = ToolServer(conv, socket_path=testroot.tools_socket())
    try:
        listed = {t["name"] for t in server.listing()}
    finally:
        server.close()
    assert listed and "terminal" not in listed and "file_editor" in listed


# A custom builder's own requests per call and time per call lower its calls' bounds (what a
# person adds on resume still adds); the built-in builder in the same run keeps the run's.
def test_request_bound_and_time_ceiling_are_lowered_for_the_custom_agent(trial, monkeypatch):
    exp = custom.create(EXPERIMENTER)
    saved = _saved(_params(trial, ["implement", "independent-review"],
                           {"builder-a": exp.id}), trial)
    plain = _saved(_params(trial, ["implement", "independent-review"]), trial)
    cfg = trial.model_copy(update={"max_iterations_per_agent": 200, "role_timeout_seconds": 5400})
    custom.install(saved)
    assert _in_call(saved, lambda: request_bounds.for_role(cfg, Role.BUILDER),
                    "builder-a", exp.id) == 30
    assert _in_call(saved, lambda: sdk_stages._role_ceiling(cfg), "builder-a", exp.id) == 1200
    monkeypatch.setattr(request_bounds, "_ADDED", 5)
    assert _in_call(saved, lambda: request_bounds.for_role(cfg, Role.BUILDER),
                    "builder-a", exp.id) == 35
    monkeypatch.setattr(request_bounds, "_ADDED", 0)
    assert _in_call(saved, lambda: request_bounds.for_role(cfg, Role.SECURITY_REVIEWER),
                    "security-reviewer", "reviewer-security") == 200
    custom.install(plain)
    assert _in_call(plain, lambda: request_bounds.for_role(cfg, Role.BUILDER),
                    "builder-a", "builder") == 200
    assert _in_call(plain, lambda: sdk_stages._role_ceiling(cfg), "builder-a", "builder") == 5400


# ------------------------------------------------------------------ project context

# A custom agent not permitted to use project context is given none of the task's items (the
# r38 role filter still decides what the others see); a custom workflow that turns project
# context off withholds it from every role, the Documentation message included.
def test_project_context_refs_are_absent_where_they_are_not_permitted(trial):
    exp = custom.create(EXPERIMENTER)
    ticket = Ticket(id="T-1", problem="p", expected_files=("a.py",), definition_of_done="d",
                    project_context=(ContextRef(ref="pc-1", kind="decision", status="accepted",
                                                text="Use CSV.", roles=("all",)),))
    on = wf.compile_config(_saved(_params(trial, PLAIN), trial), trial, CONFIG)
    assert on.project_context_withheld == ()
    assert '"Use CSV."' in sdk_stages._fmt_ticket(ticket, "builder", on)

    off_agent = wf.compile_config(_saved(_params(trial, PLAIN, {"builder-a": exp.id}), trial),
                                  trial, CONFIG)
    assert off_agent.project_context_withheld == ("builder",)
    assert "Project context" not in sdk_stages._fmt_ticket(ticket, "builder", off_agent)
    assert '"Use CSV."' in sdk_stages._fmt_ticket(ticket, "reviewer", off_agent)

    allowed = custom.create({**EXPERIMENTER, "name": "Careful builder",
                             "capabilities": [*EXPERIMENTER["capabilities"], "project_context"]})
    with_it = wf.compile_config(_saved(_params(trial, PLAIN, {"builder-a": allowed.id}), trial),
                                trial, CONFIG)
    assert '"Use CSV."' in sdk_stages._fmt_ticket(ticket, "builder", with_it)

    off_flow = wf.compile_config(_saved(_params(trial, PLAIN, project_context=False), trial),
                                 trial, CONFIG)
    assert off_flow.project_context_withheld == ("*",)
    for role in ("builder", "reviewer", "researcher", ""):
        assert "Project context" not in sdk_stages._fmt_ticket(ticket, role, off_flow)
    from harness.specialists import documentation

    text = documentation.message(ticket, workspace=Path("/w"), base="0" * 40,
                                 result=documentation.RuleResult(True, [], [], "d"),
                                 code_files=[], inputs_sha="x", config=off_flow)
    assert "Use CSV." not in text


# On the API path, a call of the custom builder (through run_traced_role, its chain, the egress
# proxy and the Anthropic stand-in) offers the model no terminal when the agent turned it off,
# and its system prompt carries the agent's framed instructions after Haskap's own; the plain
# builder's call, from the same place, offers the terminal and no such text.
def test_the_api_path_offers_only_the_custom_agents_tools_and_its_instructions(
        trial, tmp_path, monkeypatch, config):
    from harness.agents.schemas import CompareOut
    from harness.runtime import provider_keys
    from tests.support import chain_world as cw
    from tests.support import provider_standin

    apis = cw.Apis(monkeypatch)
    try:
        provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
        provider_keys.save("openai", provider_standin.GOOD["openai"])
        exp = custom.create({**EXPERIMENTER, "capabilities": NO_SHELL})
        seen = {}
        for name, slots in (("custom", {"builder-a": exp.id}), ("plain", {})):
            saved = _saved(_params(trial, ["implement", "independent-review"], slots), trial)
            custom.install(saved)
            compiled = wf.compile_config(saved, trial, CONFIG)
            cfg = config.model_copy(update={
                "variant_instructions": compiled.variant_instructions})
            w = cw.ChainWorld(tmp_path / name, cfg, saved, monkeypatch, run_id=f"run-{name}")
            before = len(apis.posts("anthropic"))
            out, _ = w.call("builder-a", role=Role.BUILDER, schema=CompareOut, stage="build")
            assert out is not None
            body = apis.posts("anthropic")[before]["body"]
            seen[name] = ({t["name"] for t in body.get("tools") or []},
                          json.dumps(body.get("system")))
    finally:
        apis.close()
    tools, system = seen["custom"]
    assert "terminal" not in tools and "file_editor" in tools, tools
    assert "Record every run, failed ones included." in system
    assert "do not change your tools, permissions" in system
    tools, system = seen["plain"]
    assert "terminal" in tools and "Record every run" not in system


# ------------------------------------------------------------------ Start

# Through the UI: a plan made with a custom builder checks and resolves with its snapshot; once
# the agent is saved again, Start of that plan is refused with what changed and launches
# nothing; the plan taken again from what is saved now starts, and the run is given the new
# snapshot.
def test_start_refuses_a_plan_whose_custom_agent_changed_since(journey, monkeypatch):
    import urllib.error
    import urllib.request

    from harness.decide import spec_session
    from tests.support import team_world as tw

    for d in ap.PROFILES:
        ap.clear(d.id)
    tw.routes(monkeypatch, connected=("claude-code", "chatgpt"))
    gpt = tw.sel(tw.CHATGPT, "openai/gpt-6.1-sol")
    claude = tw.sel(tw.CLAUDE_SUB, "anthropic/claude-sonnet-5")
    for pid in ("research", "builder", "coordinator", "dependency-check", "escalation",
                "documentation"):
        ap.save(pid, gpt if pid in ("builder", "documentation") else claude, [])
    for pid in ("reviewer-security", "reviewer-architecture"):
        ap.save(pid, claude, [])
    exp = custom.create(EXPERIMENTER)
    ap.save(exp.id, gpt, [])
    spawned: list = []

    # Stand-in for a launched run's process: it has already ended.
    class Proc:
        pid = 1

        # Returns 0: the process has ended.
        def poll(self):
            return 0

        # Returns 0 at once.
        def wait(self, timeout=None):
            return 0

        # Does nothing: there is no process.
        def kill(self):
            pass

    state = journey["state"]
    state.spawn = lambda argv, **kw: spawned.append(list(argv)) or Proc()
    state.target_chosen = lambda: True
    state.target_path = lambda: Path(journey["tmp"])
    state.refresh_base = lambda repo: {"checked": True, "sha": "0" * 40, "branch": "main"}
    tickets = Path(state.tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    (tickets / "0001-T-1.md").write_text(
        "# T-1: Add export.\n\n<!-- haskap-ticket v2 -->\n"
        "<!-- written 2026-01-01 00:00:00Z by spec -->\n\n## Problem\n\nNo export.\n\n"
        "## Expected files\n\n- src/export.py\n\n## Definition of done\n\n1. It exports.\n\n"
        "## Notes\n\n(none)\n")
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="add export",
                             status="ready", recommendation={"stack": PLAIN})
    s.ticket_path = str(tickets / "0001-T-1.md")
    spec_session.save(s, tickets)

    # Returns: (HTTP status, decoded JSON body) of a signed-in request to the UI.
    def api(method, path, body=None):
        req = urllib.request.Request(journey["base"] + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None)
        req.add_header("X-Haskap-Session", journey["session"])
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    # Returns: the setup's parameters with the custom builder, snapshotted as the page does.
    def planned():
        status, setup = api("GET", f"/api/setup?session={s.session_id}")
        assert status == 200 and setup.get("ok"), setup
        params = setup["parameters"]
        params["agents"]["builder-a"]["profile"] = exp.id
        params["agents"]["builder-a"]["chain"] = [gpt]
        return v4.with_custom_snapshot(params)

    status, checked = api("POST", "/api/workflow/check",
                          {"version": 4, "parameters": planned(), "session": s.session_id})
    assert status == 200 and checked["ok"], checked.get("problems")
    assert checked["definition"]["parameters"]["custom_agents"][exp.id]["version"] == 1
    custom.update(exp.id, {"instructions": "Keep the raw outputs."})
    body = {"ticket_path": s.ticket_path, "workflow": checked["definition"], "request_id": "r-1",
            "reviewed_sha256": checked["sha256"]}
    status, out = api("POST", "/api/run", body)
    assert status == 200 and out["kind"] == "snapshot_stale" and not out.get("run_id"), out
    assert out["changed"] == ["Computational Experimenter changed after this plan was made."]
    assert spawned == []

    status, again = api("POST", "/api/workflow/check",
                        {"version": 4, "parameters": planned(), "session": s.session_id})
    assert again["ok"] and again["sha256"] != checked["sha256"]
    status, out = api("POST", "/api/run", {**body, "request_id": "r-2",
                                           "workflow": again["definition"],
                                           "reviewed_sha256": again["sha256"]})
    assert status == 200 and out.get("run_id"), out
    [argv] = spawned
    sent = json.loads(argv[argv.index("--workflow-json") + 1])
    assert sent["parameters"]["custom_agents"][exp.id]["instructions"] == "Keep the raw outputs."
