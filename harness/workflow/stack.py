# harness/workflow/stack.py
# Purpose: Compiles an ordered stack of workflow blueprints into one plan.
# Used by: harness.agents.spec, harness.decide.criteria_plan, harness.record.run_build,
#   harness.research.run, harness.ui.plan_preview, and 10 other modules.
#
# A stack is an ordered list of blueprint ids (harness/catalog/blueprints,
# harness.workflow.blueprints). compile_stack() checks it and turns it into one
# workflow team, which goes through the same generation as every team
# (definition.steps_of(), v4.canonical()): one execution plan of the engine,
# never several pipelines one after another.
#
# The approved stack is recorded in the run's definition (workflow.json,
# stack): the blueprint ids in order, the compiled plan and that plan's
# sha256. A definition with no stack, or one naming a workflow this build does
# not have, is unsupported (harness.record.run_build). No model, network or SDK
# imports.

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

# The id of the team a stack compiles to (``harness.catalog.WorkflowTeam``);
# its blueprints are in ``parameters.stack``.
STACK_ID = "stack"


# A stack that cannot be used; the message says why.
class StackError(ValueError):
    pass


# Returns: Blueprint id -> name, for display, with the agent steps named by the run's
#   parameters params (composed.name_of); {} when the blueprints cannot be loaded.
def names(params: Any = None) -> dict[str, str]:
    from harness.workflow import blueprints as bp_mod
    from harness.workflow import composed

    try:
        return {**{k: b.name for k, b in bp_mod.blueprints().items()},
                composed.COMPONENT: composed.name_of(params)}
    except bp_mod.BlueprintError:
        return {}


# ------------------------------------------------------------------ compiling

# One problem with a stack: index is the component's position in the list as
# given (-1: the stack as a whole), message one short sentence.
@dataclass(frozen=True)
class Issue:
    index: int
    component: str
    message: str


# What compiling a stack gave: its components in order (deduplicated), the
# workflow kind, issues and notes, the workflow team when valid, and the plan's
# format and wiring between blueprints.
@dataclass
class Compiled:
    components: list[str]                       # deduplicated, in order
    workflow: str = ""
    issues: list[Issue] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    team: Any = None                            # harness.catalog.WorkflowTeam, when valid
    # The plan format (``blueprints.FORMAT``), with the artifacts wired
    # between the blueprints.
    format: int = 2
    wiring: list = field(default_factory=list)

    # Returns: True when there are no issues and a team was compiled.
    @property
    def ok(self) -> bool:
        return not self.issues and self.team is not None


# Returns: The Compiled result of checking and composing an ordered list of
#   blueprint ids (harness.workflow.blueprints.compose()), problems placed
#   beside the blueprint they concern. steps are a person's agent steps
#   (parameters.steps, harness.workflow.composed), which the stack names as
#   composed.COMPONENT.
def compile_stack(ids: Any, steps: Any = None) -> Compiled:
    from harness.workflow import blueprints as bp_mod

    return bp_mod.compose(ids, steps)


# Returns: The workflow team a team's parameters run: their compiled stack (as
#   recorded, _as_recorded()).
# Errors: Raises StackError when the parameters name no stack or it does not
#   compile.
def workflow_team(params: dict) -> Any:
    if not is_stack(params):
        raise StackError("the team names no stack of workflows")
    c = _as_recorded(params, lambda: compile_stack(params.get("stack"), params.get("steps")))
    if not c.ok:
        raise StackError("; ".join(x.message for x in c.issues) or "the stack does not compile")
    return c.team


# Returns: fn() run with blueprints.RECORDED_TEAM set from params, so roles a
#   later revision added are in the team exactly when its agents hold them.
def _as_recorded(params: Any, fn):
    from harness.workflow import blueprints as bp_mod

    tok = bp_mod.RECORDED_TEAM.set(bp_mod.recorded_team(params))
    try:
        return fn()
    finally:
        bp_mod.RECORDED_TEAM.reset(tok)


# Returns: True when params is a dict with a stack key.
def is_stack(params: Any) -> bool:
    return isinstance(params, dict) and "stack" in params


# The parameters whose team ``problems`` judges when it is given a copy
# without the agents: version 4 checks its structure on such a copy
# (``v4.check_parameters``), whose models are derived from the chains, so an
# agent with no model yet is in no model slot. Its agent is still there: the
# role is missing a model (said as such), not removed.
CHECKED_TEAM: __import__("contextvars").ContextVar = \
    __import__("contextvars").ContextVar("haskap_stack_checked_team", default=None)


# Returns: The stack's issues as definition problems (parameters.stack[i]
#   beside the component, parameters.stack for the whole), plus a problem for
#   optional specialists and for each role a later compiler revision added
#   (RoleSpec.since) that the compiled team brings and the parameters (or
#   CHECKED_TEAM's copy) lack.
def problems(params: dict) -> list:
    from harness.workflow.definition import Problem

    out = []
    if "stack" not in params:
        return out + [Problem("parameters.stack", "required: the workflows, in order")]
    c = compile_stack(params.get("stack"), params.get("steps"))
    for x in c.issues:
        out.append(Problem("parameters.stack" + (f"[{x.index}]" if x.index >= 0 else ""),
                           x.message, code="stack"))
    if params.get("specialists"):
        out.append(Problem("parameters.specialists",
                           "a stack has no optional roles: add a workflow instead"))
    from harness.workflow import composed

    out += [Problem("parameters.steps", m, code="stack") for m in composed.problems(params)]
    from harness.workflow import blueprints as bp_mod

    if c.ok:
        # A role this revision added is part of the team like any other, and
        # a team without it is one approved before it, which is not run.
        from harness.runtime.agent_profiles import BY_ID

        brought = {m.profile for m in c.team.members}
        team = CHECKED_TEAM.get()
        for pid in sorted(bp_mod.later_roles_absent(params if team is None else team) & brought):
            name = BY_ID[pid].name if pid in BY_ID else pid
            out.append(Problem(f"parameters.agents.{pid}",
                               f"{name} is part of this team and cannot be removed"))
    return out


# Returns: The parameters with delegation turned on when the stack's workflow
#   requires it (blueprints.sync_delegation()); anything that is not a stack as
#   given.
def sync_delegation(params: Any) -> Any:
    if not is_stack(params):
        return params
    from harness.workflow import blueprints as bp_mod

    return bp_mod.sync_delegation(params)


# Returns: What a stack requires of its team beyond its structure (helpers a
#   delegated blueprint needs, delegation on, a plan for two builders:
#   blueprints.problems()); [] for a malformed stack (problems() says it) or
#   when the blueprints cannot be loaded.
def team_problems(params: dict) -> list:
    from harness.workflow import blueprints as bp_mod

    ids = params.get("stack") if is_stack(params) else None
    if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
        return []                       # said by ``problems``
    try:
        return bp_mod.problems(params)
    except bp_mod.BlueprintError:
        return []


# ------------------------------------------------------------------ hierarchy sync

# Returns: The parameters with the blueprints matched to who leads
#   (blueprints.sync_lead()) and delegation on when required, so the stack and
#   the hierarchy never disagree; anything that is not a list stack as given.
def sync_lead(params: dict) -> dict:
    if not is_stack(params) or not isinstance(params.get("stack"), list):
        return params
    from harness.workflow import blueprints as bp_mod

    return bp_mod.sync_delegation(bp_mod.sync_lead(params))


# ------------------------------------------------------------------ the plan

# Returns: Step id -> the condition it runs under, from
#   harness.workflow.presentation's step tables.
def _conditions(t, profiles, builders: int) -> dict[str, str]:
    from harness.workflow import presentation

    table = presentation.BUILD_STEPS if t.workflow == "build" else presentation.INVESTIGATE_STEPS
    names = {p.role: p.name for p in profiles}
    out = {}
    for sid in table:
        w = table[sid]
        _text, when = w(builders, names) if callable(w) else w
        if when:
            out[sid] = when
    return out


# Returns: The compiled plan of a stack's derived, checked parameters
#   (blueprints.plan()): which blueprint each step and slot comes from, the
#   condition each runs under, the hierarchy and each agent's starting model.
def plan(params: dict, steps: list[dict], slots: list[dict]) -> dict:
    from harness.workflow import blueprints as bp_mod

    c = _as_recorded(params, lambda: compile_stack(params["stack"], params.get("steps")))
    return _as_recorded(params, lambda: bp_mod.plan(params, steps, slots, c))


# Returns: The SHA-256 of the plan as compact, key-sorted JSON.
def plan_sha256(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"))
                          .encode()).hexdigest()


# Returns: What a definition records of its stack: the components in order,
#   the compiled plan and its sha256.
def record(params: dict, steps: list[dict], slots: list[dict]) -> dict:
    body = plan(params, steps, slots)
    return {"components": [x["id"] for x in body["components"]], "plan": body,
            "plan_sha256": plan_sha256(body)}


# ------------------------------------------------------------------ for pages

# Returns: The stack for the setup page (blueprints.view()), with a person's agent steps
#   when it has them, named name when given (Haskap's own workflow of steps by its name,
#   composed.name_of); a non-list is an empty, new stack.
def view(ids: Any, steps: Any = None, name: str = "", *, builders: int = 1) -> dict:
    from harness.workflow import blueprints as bp_mod
    from harness.workflow import composed

    out = bp_mod.view(ids if isinstance(ids, list) else [], steps, builders=builders)
    for row in out["components"]:
        if name and row["id"] == composed.COMPONENT:
            # Named steps that change files build the change (never "Refine").
            row["name"] = row["short"] = name
            if isinstance(steps, list) and composed.writes(steps):
                row["stage"] = "Build"
    return out


# What a new setup starts with when nothing else is chosen.
DEFAULT = ["prepare", "implement", "independent-review"]


# Returns: (the stack a new setup runs for ids, repaired, with research alone
#   turned into Research from sources; a note per change). A saved run's
#   stack is never passed through this.
def new_stack_of(ids: list[str], *, builders: int = 1) -> tuple[list[str], list[str]]:
    from harness.workflow import blueprints as bp_mod

    if builders > 1:
        ids = ["implement-compete" if x == "implement" else x for x in ids]
    out, notes = bp_mod.repair(list(ids))
    # A report of research alone becomes Research from sources (a new setup only).
    out, more = bp_mod.report_now(out)
    return out, notes + more


# Returns: What a run's saved definition says was selected, for
#   troubleshooting and the run page: a stack's blueprints (names, in order)
#   and plan digest; {} without a definition or a stack record. Compiles nothing.
def selected_of(definition: dict | None) -> dict:
    if not isinstance(definition, dict):
        return {}
    params = definition.get("parameters") if isinstance(definition.get("parameters"), dict) else {}
    shown = names(params)
    rec = definition.get("stack") if isinstance(definition.get("stack"), dict) else None
    if not rec:
        return {}
    ids = [str(x) for x in rec.get("components") or []]
    from harness.workflow import blueprints as bp_mod
    from harness.workflow import composed

    cw = params.get("custom_workflow") or {}
    if isinstance(cw, dict) and not cw.get("builtin") and str(cw.get("name") or "").strip():
        # A person's agent steps are named by their workflow.
        shown[composed.COMPONENT] = str(cw["name"]).strip()
    components = []
    for x in ids:
        row = {"id": x, "name": shown.get(x, x)}
        options = bp_mod.options_of(bp_mod.workflow_of(x), ids,
                                    builders=params.get("builders") or 1)
        option = next((o for o in options if o.get("choices") and any(
            x == c["part"] or x in (c.get("legacy") or ())
            for c in o["choices"])), None)
        if option is not None:
            choice = next(c for c in option["choices"] if c["on"])
            row["choice"] = {k: choice[k] for k in ("id", "label")}
            if option.get("earlier"):
                row["earlier"] = True
        components.append(row)
    return {"kind": "stack", "components": components,
            "plan_sha256": str(rec.get("plan_sha256") or "")}
