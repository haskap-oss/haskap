# harness/workflow/definition.py
# Purpose: The coding/pipeline workflow definition: versioned and validated.
# Used by: harness.agents.chain, harness.agents.spec, harness.cli, harness.decide.criteria_plan,
#   harness.delegation, and 24 other modules.
#
# The current definition is version 4 (harness.workflow.v4): a stack of
# workflow blueprints, and each agent's model chain from the person's saved
# agent profiles. A definition of another version, or without a stack or the
# agents' chains, was made by an unsupported development version: it is
# refused (harness.record.run_build), never read or converted.
#
# The engine (harness.pipeline.run_ticket(), or the loop engine for a loop
# workflow) executes it. What this module adds is a statement of what a run
# will execute, made before it starts and saved with it:
#   * Fixed structure: steps, dependencies, reviewer authority and routing,
#     the gate and human approval are generated (steps_of(), v4.canonical()). A
#     submitted definition that differs from them anywhere is refused, with the
#     path named.
#   * Explicit parameters, each checked for type and range before anything is
#     generated (check_structure(), v4.check_parameters()).
#   * What is saved is what runs: validate() regenerates the canonical
#     definition from the submitted parameters and compares the whole
#     submission with it as data; compile_config() turns it into the settings
#     the executor enforces; save() writes it once beside the run's records,
#     and its sha256 goes into run_start.
# No model, network or SDK imports.

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from harness.config import ModelSpec, PipelineConfig

DEFINITION_ID = "coding/pipeline"
# The one version this build saves and runs (harness.workflow.v4).
CURRENT = 4
# The versions whose records this build reads: the current one only.
READABLE = (CURRENT,)
FILE_NAME = "workflow.json"

BUILDER_SLOTS = ("builder-a", "builder-b")

# The pipeline's shape, as run_ticket executes it. `within` names the loop a
# step repeats in.
STEPS: tuple[dict, ...] = (
    {"id": "ticket", "kind": "check", "after": [], "label": "Task checked"},
    {"id": "compare", "kind": "agent", "after": ["ticket"], "slot": "research",
     "label": "Research approaches"},
    {"id": "rounds", "kind": "loop", "after": ["compare"], "label": "Revision rounds"},
    {"id": "build", "kind": "parallel", "after": [], "within": "rounds", "label": "Build"},
    {"id": "checks", "kind": "check", "after": ["build"], "within": "rounds",
     "label": "Tests"},
    {"id": "review", "kind": "parallel", "after": ["checks"], "within": "rounds",
     "label": "Reviews"},
    {"id": "decide", "kind": "agent", "after": ["review"], "within": "rounds",
     "slot": "coordinator", "label": "Coordinator, when needed"},
    {"id": "deps", "kind": "check", "after": ["rounds"], "label": "Dependency check, when needed"},
    {"id": "gate", "kind": "check", "after": ["rounds", "deps"], "label": "Final checks"},
    {"id": "approve", "kind": "human", "after": ["gate"], "label": "Your decision"},
)
COMPLETION = ["the gate passed on the selected revision", "a person approved that revision"]
STOP = ["run allowance", "run deadline", "round limit", "no usable candidate"]

# The step a specialist adds, by the budget stage it spends from.
SPECIALIST_STEPS: dict[str, dict] = {
    "test_design": {"id": "test_design", "kind": "agent", "label": "Acceptance tests written"},
    "acceptance": {"id": "acceptance", "kind": "parallel", "label": "Browser acceptance"},
    "inspection": {"id": "inspection", "kind": "parallel", "label": "Visual inspection"},
    "document": {"id": "document", "kind": "agent",
                 "label": "Documentation, when its rule holds"},
}
INVESTIGATION_LABELS = {"app": "Application started", "research": "Research",
                        "report": "Report written", "read": "You read the report"}
INVESTIGATION_COMPLETION = ["every specialist finished or stopped",
                            "the report was written from the recorded results"]
INVESTIGATION_STOP = ["run allowance", "run deadline", "a specialist's own limit"]
# A loop workflow (harness.loop): Haskap's records decide every transition.
LOOP_LABELS = {"loop": "Loop workflows", "gate": "Final checks", "approve": "Your decision",
               "report": "Report written", "read": "You read the report"}
LOOP_COMPLETION = ["each loop's success conditions hold on verified records",
                   ("a negative result, an unmet target, an exhausted bound or a blocker ends a "
                    "loop as that, never as completed"),
                   "a candidate is offered only after the final checks, with your approval"]
LOOP_STOP = ["each loop's iteration, request, time and repair bounds", "run allowance",
             "run deadline", "your Pause or Stop"]
# The screen sizes a visual inspection uses when none are given.
DEFAULT_VIEWPORTS = [[1280, 800], [390, 844]]
COMMUNICATION_DEFAULT = (
    "Each agent starts with its own context. Results pass between roles through the "
    "harness: candidates, reviews and specialist results reach the coordinator, and its "
    "instructions reach the next round's builders.")
COMMUNICATION_ENFORCED = (
    "What an agent is told is decided by the request the harness builds for it. Withholding "
    "context this way is not filesystem or network isolation; each agent's restrictions say "
    "what is enforced.")


# One problem with a definition: where (path) and what (message); code and
# anchor tell a page what to do with it and are not part of its identity.
@dataclass(frozen=True)
class Problem:
    path: str
    message: str
    # What a page does with it: "not_configured" (a role this run uses has no
    # model; ``anchor`` links the profile that would give it one), or "" for
    # a refusal of a value. Neither is part of a problem's identity.
    code: str = ""
    anchor: str = ""

    # Returns: "path: message", or the message alone.
    def __str__(self) -> str:
        return f"{self.path}: {self.message}" if self.path else self.message


# A definition that cannot run; problems names every field at fault.
class WorkflowError(ValueError):
    # Stores the problems; the message joins them.
    def __init__(self, problems: Iterable[Problem]):
        self.problems = list(problems)
        super().__init__("; ".join(str(p) for p in self.problems))


# The most rounds a definition may ask for when the configuration's max_rounds
# is lower (bounds() allows the larger of the two). Rounds are bounded by this, by the run's spending threshold and by its deadline,
# whichever comes first; asking for more rounds raises neither of the others.
ROUNDS_LIMIT = 6


# Returns: What a definition's parameters may ask for under config: builders
#   (at most the configured ones and the two slots), max_rounds (the larger of
#   config.max_rounds and ROUNDS_LIMIT), run_usd, requests_per_call and
#   browser_requests_per_call.
def bounds(config: PipelineConfig) -> dict[str, Any]:
    return {"builders": min(len(config.builders), len(BUILDER_SLOTS)),
            "max_rounds": max(config.max_rounds, ROUNDS_LIMIT),
            "run_usd": config.budget.run_usd,
            # Model requests one role's call may make: the SDK's step bound on
            # API keys, Claude Code's own --max-turns on the Claude subscription.
            "requests_per_call": _requests_per_call(config),
            # A browser role's own (harness.subscription.request_bounds).
            "browser_requests_per_call": _browser_requests()}


# Returns: The model-request bound of one call: HASKAP_PLAN_MAX_REQUESTS when
#   set (plan_role.limits()), else config.max_iterations_per_agent.
def _requests_per_call(config: PipelineConfig) -> int:
    from harness.subscription import plan_role

    bound, _retries = plan_role.limits()
    return bound or config.max_iterations_per_agent


# Returns: A browser role's default requests per call
#   (request_bounds.BROWSER_REQUESTS_DEFAULT).
def _browser_requests() -> int:
    from harness.subscription import request_bounds

    return request_bounds.BROWSER_REQUESTS_DEFAULT


# What a run's reload onto its working copy moves: the paths every repository
# rule reasons about. They are the one part of the configuration a definition
# does not bind; everything else it does (``settings_sha256``).
RELOCATED = frozenset({"repo_path", "worktree_root"})
SETTINGS_COVER = ("every setting the run executes with (gate, iteration and time limits, "
                  "budgets, test command, model specifications and reviewer pools) except "
                  "repo_path and worktree_root, which move onto the working copy")


# Returns: (the catalog, the stack's compiled workflow team, its profiles in
#   order).
def _team_profiles(parameters: dict[str, Any]):
    from harness import catalog as cat_mod
    from harness.workflow import stack

    cat = cat_mod.catalog()
    t = stack.workflow_team(parameters)
    return cat, t, [cat.profile(p) for p in t.member_ids()]


# Returns: The kind of workflow a saved definition runs ("build", "loop" or
#   "investigate"): its workflow.kind; "" when not a current definition.
def workflow_kind(definition: dict[str, Any] | None) -> str:
    if not isinstance(definition, dict) or definition.get("version") != CURRENT:
        return ""
    w = definition.get("workflow")
    return str(w.get("kind") or "") if isinstance(w, dict) else ""


# Returns: The compiled team a saved definition records as "<id>@<version>" (its
#   workflow), or "" when not a current definition.
def workflow_ref(definition: dict[str, Any] | None) -> str:
    if not isinstance(definition, dict) or definition.get("version") != CURRENT:
        return ""
    w = definition.get("workflow")
    return f"{w['id']}@{w.get('version')}" if isinstance(w, dict) and w.get("id") else ""


CANDIDATE_CHECKS = ("browser_acceptance", "visual_inspector")


# Lists the candidate checks a saved definition makes required (each slot it
# records with a blocking browser_acceptance or visual_inspector role).
# Approval needs each to pass on the approved revision. Read from the
# definition's own slots (bound by its sha256 in run_start).
# Returns: The role names, in order.
# Errors: Raises ValueError when the slots cannot be read.
def required_checks(definition: dict[str, Any]) -> list[str]:
    slots = definition.get("slots")
    if not isinstance(slots, list) or not all(isinstance(s, dict) for s in slots):
        raise ValueError("the definition records no readable slots")
    return list(dict.fromkeys(str(s.get("role")) for s in slots
                              if s.get("role") in CANDIDATE_CHECKS
                              and s.get("authority") == "blocking"))


# Returns: The steps a compiled workflow team executes: for a loop, the task
#   check, the loop step, then gate and approval (when it offers a candidate)
#   or report and reading; for an investigation, the task check, research,
#   application and specialist steps, report and reading; for a build, STEPS
#   with research only when the team has it and the specialists' steps
#   (acceptance tests, documentation, browser checks) where they run.
def steps_of(t, profiles) -> list[dict]:
    stages = {p.limits.stage for p in profiles if p.exec.specialist}
    slot_of = {p.limits.stage: p.model.slots[0] for p in profiles if p.exec.specialist}
    if t.workflow == "loop":
        # The loops run as one step whose phases and state machines the
        # approved plan records (harness.workflow.blueprints.phases); a
        # candidate they offer meets Haskap's final checks and your decision.
        steps = [{"id": "ticket", "kind": "check", "after": []},
                 {"id": "loop", "kind": "loop", "after": ["ticket"]}]
        if "candidate" in t.outputs:
            return steps + [{"id": "gate", "kind": "check", "after": ["loop"]},
                            {"id": "approve", "kind": "human", "after": ["gate"]}]
        return steps + [{"id": "report", "kind": "check", "after": ["loop"]},
                        {"id": "read", "kind": "human", "after": ["report"]}]
    if t.workflow == "investigate":
        # Research first when the team has it; the application only for the
        # roles that use it in a browser.
        steps = [{"id": "ticket", "kind": "check", "after": []}]
        done = []
        if any(p.role == "rnd_compare" for p in profiles):
            steps.append({"id": "research", "kind": "agent", "after": ["ticket"],
                          "slot": "research"})
            done.append("research")
        if stages or not done:
            steps.append({"id": "app", "kind": "check", "after": ["ticket"]})
        for stage in ("acceptance", "inspection"):
            if stage in stages:
                sp = SPECIALIST_STEPS[stage]
                steps.append({"id": sp["id"], "kind": "agent", "after": ["app"],
                              "slot": slot_of[stage]})
                done.append(sp["id"])
        steps += [{"id": "report", "kind": "check", "after": done},
                  {"id": "read", "kind": "human", "after": ["report"]}]
        return steps
    out: list[dict] = []
    # A change planned without research (a blueprint stack with no Research
    # and preparation): no research step, and what came after it starts from
    # the checked task.
    researched = any(p.role == "rnd_compare" for p in profiles)
    first = "compare" if researched else "ticket"
    for s in STEPS:
        step = {k: v for k, v in s.items() if k != "label"}
        if s["id"] == "compare" and not researched:
            continue
        if s["id"] == "rounds":
            step["after"] = [first]
        if s["id"] == "checks" and "document" in stages:
            # The Documentation role, after each build and before its tests
            # (harness.specialists.documentation): only when its rule holds.
            out.append({"id": "document", "kind": "agent", "after": ["build"],
                        "within": "rounds", "slot": slot_of["document"]})
            step["after"] = ["document"]
        if s["id"] == "rounds" and "test_design" in stages:
            out.append({"id": "test_design", "kind": "agent", "after": [first],
                        "slot": slot_of["test_design"]})
            step["after"] = ["test_design"]
        if s["id"] == "review":
            before = ["checks"]
            for stage in ("acceptance", "inspection"):
                if stage in stages:
                    out.append({"id": stage, "kind": "parallel", "after": ["checks"],
                                "within": "rounds", "slot": slot_of[stage]})
                    before.append(stage)
            step["after"] = before
        out.append(step)
    return out


# Returns: Each specialist stage's threshold: its profile's share_of_run of the
#   run threshold, rounded to cents. Adding a specialist does not raise the run
#   threshold.
def _allocations(parameters: dict[str, Any], profiles, config: PipelineConfig) -> dict[str, float]:
    run = float(parameters["run_usd"])
    return {p.limits.stage: round(run * float(p.limits.share_of_run or 0), 2)
            for p in profiles if p.exec.specialist}


# Builds a stack's default current definition (stack.DEFAULT when none is
# given) whose agents carry their chains (parameters.agents).
# Inputs: from_config (the command line without --workflow-json) gives a role
#   with no saved agent profile the configuration's model and fallbacks,
#   builder slots their configured builders, and Documentation the builder's
#   chain; without it nothing is filled in. approved_usd is the API spending
#   limit the person gave for this run (`harness run --api-spending-limit`):
#   the run budget becomes it and the allowance is approved. The
#   configuration's budget is a limit only, never an approval: without
#   approved_usd a team with a paid API route is not approved to spend.
# Returns: The canonical definition (v4.canonical()).
# Errors: WorkflowError when approved_usd is not above 0 and at most the
#   configuration's budget.run_usd.
def default_definition(config: PipelineConfig, config_path: Path | str,
                       stack: list[str] | None = None, *,
                       from_config: bool = True,
                       approved_usd: float | None = None) -> dict[str, Any]:
    from harness.runtime import agent_profiles as ap
    from harness.workflow import agents, v4

    saved = ap.saved()
    configured = agents.config_chains(config) if from_config else {}
    params = v4.build_parameters(config, stack, saved={**configured, **saved})
    if from_config and "builder" not in saved:
        # Each builder slot on its own configured builder, as the
        # configuration lists them.
        for slot, b in zip(BUILDER_SLOTS, config.builders, strict=False):
            if slot in params["agents"]:
                params["agents"][slot]["chain"] = agents.spec_chain(b.llm)
    if from_config and "documentation" not in saved and "documentation" in params["agents"] \
            and "builder-a" in params["agents"]:
        # Documentation contributes to the candidate: on the builder's own
        # models, so a reviewer independent of the builder stays independent.
        params["agents"]["documentation"]["chain"] = [
            dict(e) for e in params["agents"]["builder-a"]["chain"]]
    if approved_usd is not None:
        # The person's own approval to spend, typed for this run: the
        # amount is the run's API spending limit, within the configuration's
        # ceiling like the setup page's.
        top = bounds(config)["run_usd"]
        if not (_is_number(approved_usd) and 0 < approved_usd <= top):
            raise WorkflowError([Problem("parameters.run_usd", (
                f"the API spending limit must be a number above 0 and at most {top:g} "
                "(budget.run_usd)"))])
        params["run_usd"] = float(approved_usd)

        params["allowance_approved"] = True
    return v4.canonical(agents.derive(params), config, config_path)



# ------------------------------------------------------------------ validation

# Returns: True for an int that is not a bool.
def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


# Returns: True for an int or float that is not a bool.
def _is_number(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool)


# Returns: True for a string of at most limit characters without NUL.
def _text(v: Any, limit: int) -> bool:
    return isinstance(v, str) and len(v) <= limit and "\x00" not in v


# Checks a team's parameters for type and range before anything is generated
# from them: the stack (a template-named team is refused), builders and
# rounds, run_usd against the mode's ceiling, on_threshold, reserve_pct,
# sharing pairs the team allows (sorted), the viewports the
# specialists need, a usage policy (refused), and unknown or missing keys. The agents'
# chains are v4.check_parameters()'s.
# Returns: The problems ([] when none).
def check_structure(params: Any, config: PipelineConfig) -> list[Problem]:
    from harness import catalog as cat_mod

    if not isinstance(params, dict):
        return [Problem("parameters", "must be an object")]
    try:
        cat = cat_mod.catalog()
    except cat_mod.CatalogError as exc:
        return [Problem("parameters.stack", str(exc))]
    from harness.workflow import stack as stack_mod

    out: list[Problem] = []
    if not stack_mod.is_stack(params):
        return [Problem("parameters.stack", "required: the workflows, in order")]
    # The stack's blueprints, checked and compiled into one team. Each
    # problem stands beside the blueprint it concerns.
    found = stack_mod.problems(params)
    if found:
        return found
    t = stack_mod.workflow_team(params)
    build = t.workflow == "build"
    # A loop that builds has builders too, and its bounds may be lowered.
    loop_builds = t.workflow == "loop" and any(
        cat.profile(p).role == "builder" for p in t.member_ids())
    # Older definitions carry an empty `specialists` list (a
    # stack has no optional roles: harness.workflow.stack refuses any).
    if not isinstance(params.get("specialists", []), list):
        out.append(Problem("parameters.specialists", "must be a list (a stack's is empty)"))
    team = [cat.profile(p) for p in t.member_ids()]
    roles = {p.role for p in team}

    known = {"stack", "run_usd", "models", "specialists", "sharing",
             "on_threshold", "reserve_pct", "usage"}
    # Optional. No definition names its application: each candidate's launch
    # is resolved when it is checked (harness.specialists.launch).
    optional = {"usage", "specialists"}
    if build:
        known |= {"builders", "max_rounds"}
    if loop_builds:
        known.add("builders")
    if t.workflow == "loop":
        known.add("loop_bounds")
        optional = optional | {"loop_bounds"}
        if "steps" in params:
            # A person's agent steps (harness.workflow.composed; checked by the stack).
            known.add("steps")
            optional = optional | {"steps"}
    if "visual_inspector" in roles:
        known.add("viewports")
    out += [Problem(f"parameters.{k}", "unknown parameter" if k not in
                    {"builders", "max_rounds", "viewports"}
                    else f"not used by this team ({t.name})")
            for k in params if k not in known]
    out += [Problem(f"parameters.{k}", "required") for k in sorted(known - optional)
            if k not in params]
    if "usage" in params:
        # A run-level usage policy, which is not supported: each agent's
        # chain is the routing (harness.agents.chain).
        out.append(Problem("parameters.usage", "usage policies were removed: each agent's "
                                               "model chain says where it runs"))

    limits = bounds(config)
    if build or loop_builds:
        lo, hi = t.builders.get("min", 1), min(t.builders.get("max", 1), limits["builders"])
        b = params.get("builders")
        if "builders" in params and not (_is_int(b) and lo <= b <= hi):
            out.append(Problem("parameters.builders",
                               f"must be an integer from {lo} to {hi} for {t.name}"
                               if lo <= hi else
                               f"{t.name} needs {lo} builders; this plan has {limits['builders']}"))
        r = params.get("max_rounds")
        if "max_rounds" in params and build and not (_is_int(r) and 1 <= r <= limits["max_rounds"]):
            out.append(Problem("parameters.max_rounds",
                               f"must be an integer from 1 to {limits['max_rounds']}"))
    u = params.get("run_usd")
    if "run_usd" in params and not (_is_number(u) and 0 < u <= limits["run_usd"]):
        out.append(Problem("parameters.run_usd",
                           f"must be a number above 0 and at most {limits['run_usd']:g} "
                           "(the most this setup allows)"))
    if "on_threshold" in params and params["on_threshold"] not in ("checkpoint", "stop"):
        out.append(Problem("parameters.on_threshold", "must be checkpoint or stop"))
    rp = params.get("reserve_pct")
    if "reserve_pct" in params and not (_is_int(rp) and 5 <= rp <= 30):
        out.append(Problem("parameters.reserve_pct", "must be a whole percentage from 5 to 30"))

    if "models" in params and not isinstance(params["models"], dict):
        out.append(Problem("parameters.models", "must be an object"))

    sharing = params.get("sharing")
    if "sharing" in params:
        ids = {p.id for p in team}
        if not isinstance(sharing, list):
            out.append(Problem("parameters.sharing", "must be a list of [from, to] pairs"))
        else:
            for i, pair in enumerate(sharing):
                if not (isinstance(pair, list) and len(pair) == 2
                        and all(isinstance(x, str) for x in pair)):
                    out.append(Problem(f"parameters.sharing[{i}]", "must be [from, to]"))
                elif tuple(pair) not in t.sharing:
                    out.append(Problem(f"parameters.sharing[{i}]",
                                       f"{t.name} does not allow {pair[0]} to share with {pair[1]}"))
                elif not set(pair) <= ids:
                    out.append(Problem(f"parameters.sharing[{i}]",
                                       "names a role that is not in this team"))
            if sharing != sorted(sharing, key=lambda x: json.dumps(x)):
                out.append(Problem("parameters.sharing", "must be sorted"))

    if "visual_inspector" in roles and "viewports" in params:
        vp = params["viewports"]
        if not (isinstance(vp, list) and 1 <= len(vp) <= 4 and all(
                isinstance(v, list) and len(v) == 2 and _is_int(v[0]) and _is_int(v[1])
                and 240 <= v[0] <= 3840 and 240 <= v[1] <= 2160 for v in vp)):
            out.append(Problem("parameters.viewports",
                               "must be 1 to 4 [width, height] pairs, 240 to 3840 by 240 to 2160"))
    return out


# Returns: Every place got differs from want, compared as data (key order
#   irrelevant, list order and length significant, numbers of either type
#   equal by value).
def _diff(want: Any, got: Any, path: str) -> list[Problem]:
    if isinstance(want, dict):
        if not isinstance(got, dict):
            return [Problem(path, f"must be an object, not {_kind(got)}")]
        out = [Problem(_join(path, k), "unknown field; it would not be executed")
               for k in got if k not in want]
        out += [Problem(_join(path, k), "required") for k in want if k not in got]
        for k in want:
            if k in got:
                out += _diff(want[k], got[k], _join(path, k))
        return out
    if isinstance(want, list):
        if not isinstance(got, list):
            return [Problem(path, f"must be a list, not {_kind(got)}")]
        if len(got) != len(want):
            return [Problem(path, f"has {len(got)} entries; this definition has "
                                  f"{len(want)} (the structure is generated, not edited)")]
        out = []
        for i, (w, g) in enumerate(zip(want, got, strict=True)):
            out += _diff(w, g, f"{path}[{i}]")
        return out
    if type(got) is not type(want) and not (_is_number(got) and _is_number(want)):
        return [Problem(path, f"must be {_kind(want)}, not {_kind(got)}")]
    if got != want:
        return [Problem(path, f"is fixed at {want!r} for these parameters")]
    return []


# Returns: The JSON kind of a value in words ("an object", "a list", ...).
def _kind(v: Any) -> str:
    return {dict: "an object", list: "a list", str: "a string", bool: "true/false",
            type(None): "null"}.get(type(v), "a number")


# Returns: path.key, or key at the root.
def _join(path: str, key: Any) -> str:
    return f"{path}.{key}" if path else str(key)


# Returns: Readable problems for the structural edits people make to steps:
#   ids that are not steps of any workflow or not text, and dependencies that
#   are not text or name no step.
def _step_problems(steps: Any) -> list[Problem]:
    if not isinstance(steps, list):
        return []
    known = {s["id"] for s in STEPS} | set(SPECIALIST_STEPS) | set(INVESTIGATION_LABELS) \
        | set(LOOP_LABELS)
    # Types first: an id or a dependency that is a list or an object is not
    # hashable, and a set lookup on it raised instead of answering.
    ids = {s.get("id") for s in steps if isinstance(s, dict) and isinstance(s.get("id"), str)}
    out = []
    for i, s in enumerate(steps):
        if not isinstance(s, dict):
            continue
        sid = s.get("id")
        if not isinstance(sid, str):
            out.append(Problem(f"steps[{i}].id", f"must be a step id (text), not {_kind(sid)}"))
        elif sid not in known:
            out.append(Problem(f"steps[{i}].id", f"{sid!r}: steps come from the workflow "
                                                 "and its team; add a role to the team "
                                                 "instead of a step"))
        after = s.get("after")
        for j, a in enumerate(after if isinstance(after, list) else []):
            if not isinstance(a, str):
                out.append(Problem(f"steps[{i}].after[{j}]",
                                   f"must be a step id (text), not {_kind(a)}"))
            elif a not in ids:
                out.append(Problem(f"steps[{i}].after", f"depends on {a!r}, which does not exist"))
    return out


# Resolves a submitted definition. Malformed input of any type is answered with
# problems, never a crash.
# Returns: The canonical definition regenerated from the submitted parameters,
#   when the whole submission equals it.
# Errors: Raises WorkflowError naming every problem: an older definition
#   (run_build.definition_refusal()), another id, version or mode, parameter
#   problems, step edits, and any difference from the canonical form (changed
#   settings, prices, catalogue or stack plan digests get a sentence of their
#   own); one message per path.
def validate(submitted: Any, config: PipelineConfig,
             config_path: Path | str, *, prices_sha256: str = "") -> dict[str, Any]:
    if not isinstance(submitted, dict):
        raise WorkflowError([Problem("", f"a definition must be an object, not {_kind(submitted)}")])
    from harness.record import run_build

    earlier = run_build.definition_refusal(submitted)
    if earlier:
        raise WorkflowError([Problem("", earlier)])
    problems: list[Problem] = []
    if submitted.get("id") != DEFINITION_ID or submitted.get("version") != CURRENT:
        problems.append(Problem("id", f"must be {DEFINITION_ID} version {CURRENT} (a definition of "
                                      "another version was made by an unsupported development "
                                      "version)"))
    if submitted.get("mode") != config.mode:
        # Said without the settings' internal names: the plan was made with other settings.
        problems.append(Problem("mode", "the plan was made with other settings than this run "
                                        "uses; check the plan again"))
    from harness.workflow import v4 as v4_mod

    problems += v4_mod.check_parameters(submitted.get("parameters"), config, config_path)
    if "parameters" not in submitted:
        problems = [p for p in problems if p.path != "parameters"] + [Problem("parameters", "required")]
    if problems:
        raise WorkflowError(problems)
    want = v4_mod.canonical(submitted["parameters"], config, config_path,
                            prices_sha256=prices_sha256)
    changed = {
        "settings.sha256": "the configuration this definition was resolved against has "
                           "changed since (a gate, limit, budget, test command or model "
                           "setting); it would run with other settings than it records. "
                           "Resolve it again, or restore the configuration.",
        "settings.prices_sha256": "the prices in config/prices.yaml have changed since this "
                                  "definition was resolved, and a run charges at the table it "
                                  "starts with. Resolve it again, or restore the file.",
        "catalog.sha256": "an agent profile in this team has changed since this "
                          "definition was resolved; it would run another team than it "
                          "records. Resolve it again, or restore the profile.",
        "stack.plan_sha256": "the stacked plan this definition records is not the one its "
                             "workflows compile to now (a workflow changed); it would run "
                             "another plan than was approved. Resolve it again.",
    }
    problems = [Problem(p.path, changed[p.path]) if p.path in changed else p
                for p in _step_problems(submitted.get("steps")) + _diff(want, submitted, "")]
    if problems:
        # One message per path: the readable one first.
        seen, unique = set(), []
        for p in problems:
            if p.path not in seen:
                seen.add(p.path)
                unique.append(p)
        raise WorkflowError(unique)
    return want


# ------------------------------------------------------------------ compile

# Returns: The executor's settings for a validated definition
#   (harness.workflow.v4.compile_config()).
def compile_config(definition: dict[str, Any], config: PipelineConfig,
                   config_path: Path | str) -> PipelineConfig:
    from harness.workflow import v4 as v4_mod

    return v4_mod.compile_config(definition, config, config_path)


# One specialist in a run's team as the engine runs it: profile, model
# settings, dollar share, timeout and iteration bound.
@dataclass(frozen=True)
class Specialist:
    profile: Any
    model: ModelSpec
    usd: float
    timeout_seconds: int
    iterations: int

    # Returns: The profile's engine role.
    @property
    def role(self) -> str:
        return self.profile.role

    # Returns: The profile's budget stage.
    @property
    def stage(self) -> str:
        return self.profile.limits.stage


# What a validated definition asks the engine to run besides the fixed
# pipeline: its workflow kind, specialists and their settings.
@dataclass(frozen=True)
class Team:
    team_ref: str
    workflow: str
    specialists: tuple[Specialist, ...] = ()
    viewports: tuple[tuple[int, int], ...] = ()
    sharing: tuple[tuple[str, str], ...] = ()

    # Returns: The specialist with this role, or None.
    def get(self, role: str) -> Specialist | None:
        return next((s for s in self.specialists if s.role == role), None)

    # Returns: True when the definition lets source share with target.
    def shares(self, source: str, target: str) -> bool:
        return (source, target) in self.sharing


# Returns: The Team a validated definition runs: each specialist with the
#   model of its slot, its dollar share from the definition's budget, and its
#   timeout and iterations capped by the configuration's.
def team_of(definition: dict[str, Any], config: PipelineConfig,
            config_path: Path | str) -> Team:
    from harness.workflow import v4 as v4_mod

    params = definition["parameters"]
    _cat, t, profiles = _team_profiles(params)
    special = {p.model.slots[0]: {params["models"][p.model.slots[0]]: v4_mod.spec_for(
        params["models"][p.model.slots[0]], p.role, config_path)}
        for p in profiles if p.exec.specialist}
    usd = (definition.get("budget") or {}).get("specialist_usd") or {}
    out = []
    for p in profiles:
        if not p.exec.specialist:
            continue
        slot = p.model.slots[0]
        out.append(Specialist(
            profile=p, model=special[slot][params["models"][slot]],
            usd=float(usd.get(p.limits.stage, 0.0)),
            timeout_seconds=min(p.limits.timeout_seconds or config.role_timeout_seconds,
                                config.role_timeout_seconds),
            iterations=min(p.limits.iterations or config.max_iterations_per_agent,
                           config.max_iterations_per_agent)))
    return Team(team_ref=t.ref, workflow=t.workflow, specialists=tuple(out),
                viewports=tuple(tuple(v) for v in params.get("viewports") or ()),
                sharing=tuple(tuple(x) for x in params.get("sharing") or ()))


# ------------------------------------------------------------------ persistence

# Returns: The settings (other than RELOCATED) in which final differs from
#   checked; [] when the run executes what was validated.
def settings_drift(checked: PipelineConfig, final: PipelineConfig) -> list[str]:
    a = checked.model_dump(mode="json", exclude=set(RELOCATED))
    b = final.model_dump(mode="json", exclude=set(RELOCATED))
    return sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))


# Returns: The definition as key-sorted, indented JSON bytes with a trailing
#   newline.
def encode(definition: dict[str, Any]) -> bytes:
    return (json.dumps(definition, sort_keys=True, indent=2) + "\n").encode()


# Returns: The SHA-256 of encode(definition).
def sha256(definition: dict[str, Any]) -> str:
    return hashlib.sha256(encode(definition)).hexdigest()


# Writes the resolved definition once (O_CREAT, O_EXCL, O_NOFOLLOW; mode 0644,
# not read-only). What protects it is the exclusive create, agents'
# confinement and the digest in run_start.
# Returns: Its sha256 (also when the identical definition is already saved).
# Errors: Raises FileExistsError when a different definition is already
#   saved; OSError through writing.
def save(run_dir: Path, definition: dict[str, Any]) -> str:
    path = Path(run_dir) / FILE_NAME
    data = encode(definition)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o644)
    except FileExistsError:
        # The same definition saved again (a retried start) is the same record.
        # A different one is refused: the first is what was approved to run.
        with open(path, "rb") as fh:
            if fh.read() == data:
                return hashlib.sha256(data).hexdigest()
        raise
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    return hashlib.sha256(data).hexdigest()


# Returns: The definition a run saved, or None when there is none or it cannot
#   be read.
def load_saved(run_dir: Path) -> dict[str, Any] | None:
    from harness.record.jsonl import read_text_safely

    try:
        return json.loads(read_text_safely(Path(run_dir) / FILE_NAME))
    except (OSError, ValueError):
        return None


# Returns: Step id -> label for the build, specialist and investigation steps.
def labels() -> dict[str, str]:
    return {**{s["id"]: s["label"] for s in STEPS},
            **{k: v["label"] for k, v in SPECIALIST_STEPS.items()}, **INVESTIGATION_LABELS}
