# harness/workflow/custom_workflows.py
# Purpose: A person's own workflows: the record, its store with history, the deterministic validator, and what a run gets from one.
# Used by: harness.ui.custom_routes, harness.ui.plan_preview, harness.workflow.designer,
#   harness.catalog.custom (users_of), harness.agents.spec (planner_lines).
#
# A custom workflow is one of two things. Either a named, saved stack of
# built-in workflow blueprints (harness.workflow.blueprints; stages of type
# "workflow") with choices the existing parameters already express: which
# agent fills each role (the built-in profile, a reviewer's lead variant, or a
# custom agent whose capabilities fit the role's protocol:
# harness.catalog.protocols), how many builders, the round limit, loop bounds
# lowered, Web research and project context off. Or agent steps (stages of type
# "agent"): each an agent, its assignment, the artifacts it takes (from the task
# or an earlier step) and makes (harness.workflow.artifacts), a review of an
# earlier step with bounded revisions, steps run alongside one another,
# conditions and bounded repeats, run as one generated loop phase
# (harness.workflow.composed). It is not an engine of its own: to_parameters()
# turns it into version 4 parameters (v4.build_parameters), and from there
# everything is the path every run takes (check_parameters, canonical,
# definition.validate, compile_config, Start, review, gate, approval,
# publishing, resume).
#
# validate() is deterministic and never converts: a stage out of run order, a
# workflow listed twice, a link back to an earlier stage, a role the stage does
# not have or a request to skip approval is a problem with one actionable
# sentence; where one exists, a fix is offered as the whole corrected record,
# which the person applies. A workflow carries no model chain, allowance,
# request limit, search connection or authorization of any kind: none of those
# fields exists here.
#
# Records: <config dir>/custom-workflows/<id>.json (0600, atomic, one writer at
# a time). A file that cannot be read is set aside as <id>.json.damaged-<time>;
# a record of another schema is listed as unsupported and never used.
# No model, network or SDK imports.

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import os
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    Tag,
    ValidationError,
)

SCHEMA = 1
MAX_STAGES = 8
HISTORY_KEEP = 20
NAME_MIN, NAME_MAX = 2, 60
DESCRIPTION_MAX = 300
PURPOSE_MAX = 200
ID_RE = re.compile(r"cw-[0-9a-f]{10}")
# The fields a person edits; the store sets the others.
EDITABLE = ("name", "description", "stages", "connections", "settings")
META = ("schema", "id", "version", "enabled", "created", "saved_at", "history")
DIR_NAME = "custom-workflows"
LOCK_NAME = "custom-workflows.lock"
# A lead variant of builder or research means another blueprint (blueprints.LEAD_SWAP);
# in a custom workflow that is the stage's workflow, never converted silently.
_SWAPPED = {"builder", "research"}
# Roles of a stage that act after others of the same stage, whatever order a person
# or a draft gives them (role_order): the coordinator compares after both reviews, and
# Documentation works on a builder's candidate.
_AFTER = {"independent-review": {"coordinator": ("reviewer-security", "reviewer-architecture")},
          "implement": {"documentation": ("builder",)},
          "implement-delegated": {"documentation": ("builder",)},
          "implement-collaborate": {"documentation": ("builder",)},
          "implement-compete": {"documentation": ("builder",)}}
# Words a draft or an import may use for what is Haskap's, not a stage.
_APPROVAL_WORDS = frozenset({"approve", "approval", "human-approval", "publish", "merge", "push",
                             "release"})
_REPORT_WORDS = frozenset({"report", "documentation", "document", "write-report", "docs"})
# Problems Start says, not a workflow: the spending and request authorization of a task.
_START_ONLY = frozenset({"parameters.allowance_approved", "parameters.request_limit"})
BOUND_WORDS = {"iterations": "Iterations", "requests": "Model requests",
               "wall_seconds": "Seconds", "concurrency": "At once",
               "repairs_per_requirement": "Repairs per requirement",
               "patience": "Iterations without progress",
               "design_revisions": "Design revisions", "questions": "Questions"}


# A record that cannot be used or saved; problems are validate()'s problem dicts.
class CustomWorkflowError(ValueError):
    # Stores the problems; the message joins their sentences.
    def __init__(self, problems: list[dict]):
        self.problems = list(problems)
        super().__init__("; ".join(p.get("message", "") for p in self.problems) or "refused")


# ------------------------------------------------------------------ the record

# Agent settings a workflow sets for one role or step. None inherits the agent profile.
class AgentParametersIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    web_search: Literal["auto", "on", "off"] | None = None
    communication: Literal["blind", "handoffs", "board"] | None = None
    interrupts: Literal["silent", "notifies", "asks", "approval", "approve_all"] | None = None
    reason: StrictStr = Field(default="", max_length=200)


# One stage as a person, a draft or an import gives it: a whole built-in workflow. Unknown
# keys are refused.
class StageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["workflow"] = "workflow"
    workflow: StrictStr
    purpose: StrictStr = ""
    # Blueprint role profile id -> the profile, lead variant or custom agent filling it.
    agents: dict[StrictStr, StrictStr] = Field(default_factory=dict)
    builders: StrictInt | None = None
    rounds: StrictInt | None = None
    loop_bounds: dict[StrictStr, StrictInt] = Field(default_factory=dict)
    # The order the person or the draft gave the stage's roles (checked, never applied).
    role_order: list[StrictStr] = Field(default_factory=list)
    parameters: dict[StrictStr, AgentParametersIn] = Field(default_factory=dict)


# An artifact an agent step takes: its kind (harness.workflow.artifacts) and where it comes
# from ("task" or an earlier step's id).
class InputRef(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    kind: StrictStr
    from_: StrictStr = Field(default="task", alias="from")
    required: StrictBool = True


# An artifact an agent step must make: its kind, whether required, and for files in the
# candidate the path or pattern they are at.
class OutputRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: StrictStr
    required: StrictBool = True
    path: StrictStr = ""
    format: StrictStr = ""


# A bounded repeat: run again (from this step or an earlier one) until a condition holds,
# at most max more times.
class RepeatIn(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    until: StrictStr
    max: StrictInt = 1
    from_: StrictStr = Field(default="", alias="from")


# One agent step: an agent, what it does (work or review), its assignment, inputs, outputs
# and the rules it runs under. Unknown keys are refused.
class AgentStepIn(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    type: Literal["agent"]
    id: StrictStr
    agent: StrictStr = ""
    label: StrictStr = ""
    do: Literal["work", "review"] = "work"
    assignment: StrictStr = ""
    inputs: list[InputRef] = Field(default_factory=list)
    outputs: list[OutputRef] = Field(default_factory=list)
    needs: list[Literal["vision"]] = Field(default_factory=list)
    # A review: the work step it reviews, and how many times it may send that work back.
    of: StrictStr = ""
    revisions: StrictInt = 1
    with_: StrictStr = Field(default="", alias="with")
    when: StrictStr = ""
    repeat: RepeatIn | None = None
    parameters: AgentParametersIn = Field(default_factory=AgentParametersIn)
    # A step a catalog entry does (harness.entries): its id and entry point. The step's
    # agent still names the model slot whose chain the entry's model requests use.
    entry: StrictStr = ""
    entry_point: StrictStr = ""


# Returns: "write" when a step's catalog entry point changes the candidate (a files or
#   candidate output), "read" when it only makes other outputs, or None for a step no entry
#   does or an entry point that does not exist.
def _entry_mode(s: AgentStepIn) -> str | None:
    if not s.entry:
        return None
    from harness.entries import registry

    try:
        e = registry.get(s.entry)
    except ValueError:
        return None
    point = next((p for p in e.manifest.entry_points if p.id == s.entry_point),
                 None) if e is not None else None
    if point is None:
        return None
    return "write" if any(o.kind in ("files", "candidate") for o in point.outputs) else "read"


# Returns: The problems of a step a catalog entry does: the entry must be listed, have the
#   entry point, and do work (an entry never reviews).
def _entry_problems(i: int, s: AgentStepIn, f: str) -> list:
    if not s.entry and not s.entry_point:
        return []
    from harness.entries import registry

    try:
        e = registry.get(s.entry)
    except ValueError as exc:
        return [_p(i, f"{f}.entry", f"The catalog could not be read: {exc}", step=s.id)]
    if e is None:
        return [_p(i, f"{f}.entry", f"There is no catalog entry {s.entry!r}.", step=s.id)]
    if not any(p.id == s.entry_point for p in e.manifest.entry_points):
        return [_p(i, f"{f}.entry_point", f"{e.manifest.name} has no entry point "
                                          f"{s.entry_point!r}.", step=s.id)]
    if s.do != "work":
        return [_p(i, f"{f}.do", f"{e.manifest.name} does work; a review is an agent's.",
                   step=s.id)]
    return []


# A durable Person review between steps: viewable inputs in, annotations and a decision out.
class PersonStepIn(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    type: Literal["human"]
    id: StrictStr
    label: StrictStr = "Person review"
    purpose: StrictStr = ""
    inputs: list[InputRef] = Field(default_factory=list)
    of: StrictStr = ""
    revisions: StrictInt = 1
    when: StrictStr = ""


# Returns: The type of a stage as given ("workflow" when it names none).
def _stage_type(v: Any) -> str:
    t = v.get("type") if isinstance(v, dict) else getattr(v, "type", None)
    return t if t in ("workflow", "agent", "human") else "workflow"


Stage = Annotated[Annotated[StageIn, Tag("workflow")] | Annotated[AgentStepIn, Tag("agent")] |
                  Annotated[PersonStepIn, Tag("human")], Discriminator(_stage_type)]


# The workflow's settings: Web research and project context may only be turned off;
# approval may only be required.
class SettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    web_research: Literal["default", "off"] = "default"
    project_context: Literal["default", "off"] = "default"
    approval: Literal["required", "skip"] = "required"


# What a person edits: name, description, stages, links between stages (drafts and
# imports only) and settings.
class WorkflowBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: StrictStr
    description: StrictStr = ""
    stages: list[Stage]
    connections: list[list[StrictInt]] = Field(default_factory=list)
    settings: SettingsIn = Field(default_factory=SettingsIn)


# A saved record: the body with its id, version, enabled flag, times and history.
class CustomWorkflow(WorkflowBody):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    schema_version: Literal[1] = Field(alias="schema")
    id: StrictStr
    version: StrictInt = Field(ge=1)
    enabled: bool = True
    created: float
    saved_at: float
    history: list[dict] = Field(default_factory=list)

    # Returns: The editable part as a dict.
    def body(self) -> dict:
        return {k: v for k, v in self.dump().items() if k in EDITABLE}

    # Returns: The record as JSON data ("schema" as its key).
    def dump(self) -> dict:
        return self.model_dump(mode="json", by_alias=True)


# Returns: The editable part of a dict (meta keys dropped; other keys kept, so a shape
#   check refuses them).
def editable(record: Any) -> Any:
    if not isinstance(record, dict):
        return record
    return {k: v for k, v in record.items() if k not in META}


# Returns: (WorkflowBody or None, shape problems): pydantic's errors as problems, one per
#   field.
def parse(record: Any) -> tuple[WorkflowBody | None, list[dict]]:
    if not isinstance(record, dict):
        return None, [_p(None, "", "A workflow must be an object.")]
    try:
        return WorkflowBody.model_validate(editable(record)), []
    except ValidationError as exc:
        out, seen = [], set()
        for e in exc.errors():
            loc = [x for x in e.get("loc", ()) if not (isinstance(x, str) and x.startswith(
                ("function-", "constrained-")))]
            if len(loc) > 2 and loc[0] == "stages" and loc[2] in ("workflow", "agent") \
                    and isinstance(loc[1], int):
                loc = loc[:2] + loc[3:]           # the stage type's tag, not a field
            field = _field_of(loc)
            if field in seen:
                continue
            seen.add(field)
            stage = loc[1] if len(loc) > 1 and loc[0] == "stages" and isinstance(loc[1], int) \
                else None
            raw = (editable(record).get("stages") or [None])[stage] \
                if stage is not None and isinstance(editable(record).get("stages"), list) \
                and stage < len(editable(record)["stages"]) else None
            step = raw.get("id") if _stage_type(raw) == "agent" and isinstance(raw, dict) \
                and isinstance(raw.get("id"), str) else None
            words = _shape_words(e, loc)
            if step is not None:
                words = words.replace("is not a workflow setting", "is not a step setting")
            out.append(_p(stage, field, words, step=step))
        return None, out


# Returns: "stages[1].agents" for a pydantic location.
def _field_of(loc: list) -> str:
    out = ""
    for x in loc:
        out += f"[{x}]" if isinstance(x, int) else (f".{x}" if out else str(x))
    return out


# Returns: One sentence for a pydantic error.
def _shape_words(e: dict, loc: list) -> str:
    last = next((str(x) for x in reversed(loc) if isinstance(x, str)), "the workflow")
    word = last.replace("_", " ")
    kind = e.get("type", "")
    if kind == "extra_forbidden":
        return f"{word.capitalize()} is not a workflow setting."
    if kind == "missing":
        return f"{word.capitalize()} is required."
    if kind == "literal_error":
        return f"{word.capitalize()} must be {e.get('ctx', {}).get('expected', 'a listed value')}."
    if kind.startswith(("int", "string")) or kind.endswith("_type"):
        want = ("a whole number" if "int" in kind else "text" if "str" in kind
                else "a list" if "list" in kind else "an object" if "dict" in kind else "valid")
        return f"{word.capitalize()} must be {want}."
    return f"{word.capitalize()}: {e.get('msg', 'not valid')}."


# Returns: A problem dict. blocks is "save" (refused on save and run) or "run" (saved,
#   refused at run: a model not chosen, a connection not available); step is the agent
#   step's id when the stage is one.
def _p(stage: int | None, field: str, message: str, fix: dict | None = None,
       blocks: str = "save", step: str | None = None) -> dict:
    return {"stage": stage, "step": step, "field": field, "message": message, "fix": fix,
            "blocks": blocks}


# Returns: A fix: the corrected editable record the person applies, with its kind and label.
def _fix(kind: str, label: str, body: dict, **extra) -> dict:
    return {"kind": kind, "label": label, "record": body, **extra}


# ------------------------------------------------------------------ names

# Returns: The custom agents module (harness.catalog.custom).
def _custom():
    from harness.catalog import custom

    return custom


# Returns: The custom agent record for an id, or None; a built-in capability agent shipped
#   with Haskap (custom.builtin_agent, such as the CAD Builder) for an id that is not "ca-".
def _agent(cid: str):
    if not isinstance(cid, str):
        return None
    if not cid.startswith("ca-"):
        shipped = getattr(_custom(), "builtin_agent", None)
        try:
            return shipped(cid) if shipped is not None else None
        except (KeyError, ValueError, OSError):
            return None
    try:
        return _custom().get(cid)
    except (KeyError, ValueError, OSError):
        return None


# Returns: Why a custom id is listed unusable (damaged, unsupported, invalid), or "".
def _unusable(cid: str) -> str:
    try:
        rows = _custom().listing().get("unusable") or []
    except (OSError, ValueError):
        return ""
    for r in rows:
        if r.get("id") == cid:
            return str(r.get("message") or "it cannot be read")
    return ""


# Returns: The name of a profile, lead variant or custom agent id (the value itself when
#   none has it).
def agent_name(value: str) -> str:
    a = _agent(value)
    if a is not None:
        return a.name
    from harness.runtime import agent_profiles as ap

    d = ap.BY_ID.get(value)
    return d.name if d is not None else str(value)


# Returns: The blueprints by id ({} when the library cannot be loaded).
def _bps() -> dict:
    from harness.workflow import blueprints as bp_mod

    try:
        return bp_mod.blueprints()
    except bp_mod.BlueprintError:
        return {}


# Returns: The roles of blueprint b that are part of a team now.
def _roles(b) -> list:
    from harness.workflow import blueprints as bp_mod

    return [r for r in b.roles if bp_mod.in_team(r)]


# Returns: What a role is called on the page: its lead variant's name, its title, else its
#   profile's name.
def role_name(b, r) -> str:
    from harness.runtime import agent_profiles as ap

    if r.lead and r.lead in ap.BY_ID:
        return ap.BY_ID[r.lead].name
    if r.title:
        return r.title
    return ap.BY_ID[r.profile].name if r.profile in ap.BY_ID else r.profile


# Returns: The agents that may fill role r of blueprint b: [{"id", "name", "custom"}]. A
#   role run as a lead has its lead, or an enabled custom agent whose capabilities fit the
#   lead protocol; another may hold its profile, a reviewer's lead variant, or an enabled
#   custom agent whose capabilities fit the role's protocol (harness.catalog.protocols).
def choices(b, r) -> list[dict]:
    from harness.workflow import agents as agents_mod

    if r.lead:
        out = [{"id": r.lead, "name": agent_name(r.lead), "custom": False}]
        with contextlib.suppress(Exception):
            out += [{"id": x, "name": agent_name(x), "custom": True}
                    for x in _custom().custom_options(r.profile, lead=True)]
        return out
    ids = [r.profile]
    if r.profile not in _SWAPPED:
        ids += agents_mod.lead_options(r.profile)
    out = [{"id": x, "name": agent_name(x), "custom": False} for x in ids]
    with contextlib.suppress(Exception):
        out += [{"id": x, "name": agent_name(x), "custom": True}
                for x in _custom().custom_options(r.profile)]
    return out


# Returns: A stage's line word: its short name, with "(2 builders)" when it has two.
def _stage_word(b, s: StageIn | dict) -> str:
    n = s.builders if isinstance(s, StageIn) else s.get("builders")
    return (b.short or b.name) + (" (2 builders)" if n == 2 else "")


# Returns: The stages in one line: "Research → Build (2 builders) → Review".
def line_of(body: WorkflowBody | dict) -> str:
    bps = _bps()
    stages = body.stages if isinstance(body, WorkflowBody) else body.get("stages") or []
    out = []
    for s in stages:
        if _stage_type(s) == "agent":
            out.append(_step_word(s))
            continue
        wid = s.workflow if isinstance(s, StageIn) else str((s or {}).get("workflow"))
        out.append(_stage_word(bps[wid], s) if wid in bps else wid)
    return " → ".join(out)


# Returns: An agent step's line word: its label, else its agent's name, "(review)" for a
#   review.
def _step_word(s: Any) -> str:
    get = s.get if isinstance(s, dict) else (lambda k, d=None: getattr(s, k, d))
    word = str(get("label") or "").strip() or agent_name(str(get("agent") or "")) or "Step"
    return word + (" (review)" if get("do") == "review" else "")


# ------------------------------------------------------------------ editing helpers

# Returns: A copy of body with the stages in the order given (indexes into the old
#   stages), connections renumbered.
def _reordered(body: dict, order: list[int]) -> dict:
    out = copy.deepcopy(body)
    out["stages"] = [copy.deepcopy(body["stages"][i]) for i in order]
    where = {old: new for new, old in enumerate(order)}
    out["connections"] = [[where[a], where[b]] for a, b in body.get("connections") or []
                          if a in where and b in where]
    return out


# Returns: A copy of body without stage i; links to or from it dropped, the rest renumbered.
def _without_stage(body: dict, i: int) -> dict:
    keep = [j for j in range(len(body["stages"])) if j != i]
    return _reordered(body, keep)


# Returns: A copy of body with stage j merged into stage i (agents: i's kept where both
#   name one; purposes joined; role order dropped, so the stage runs in its run order).
def _merged(body: dict, i: int, j: int) -> dict:
    out = copy.deepcopy(body)
    a, b = out["stages"][i], out["stages"][j]
    a["agents"] = {**(b.get("agents") or {}), **(a.get("agents") or {})}
    words = [x for x in (a.get("purpose") or "", b.get("purpose") or "") if x]
    a["purpose"] = " ".join(words)[:PURPOSE_MAX]
    for k in ("builders", "rounds"):
        if a.get(k) is None and b.get(k) is not None:
            a[k] = b[k]
    a["loop_bounds"] = {**(b.get("loop_bounds") or {}), **(a.get("loop_bounds") or {})}
    a["parameters"] = {**(b.get("parameters") or {}), **(a.get("parameters") or {})}
    a["role_order"] = []
    return _without_stage(out, j)


# Returns: The body as plain data (defaults filled; "from" and "with" by their names), for
#   fixes.
def _data(body: WorkflowBody) -> dict:
    return body.model_dump(mode="json", by_alias=True)


# Returns: Only the agent settings a workflow actually sets, plus their optional reason.
def _parameter_data(parameters: AgentParametersIn) -> dict:
    return parameters.model_dump(mode="json", exclude_none=True,
                                 exclude={"reason"} if not parameters.reason else set())


# ------------------------------------------------------------------ the validator

# Checks a workflow record against every rule a run holds it to, deterministically, and
# never changes it: its shape and text lengths; approval never skipped; each stage a
# known workflow, each once, in run order (fix: Put in run order); links only forward and
# only where one stage hands something to the next; each role a role of its stage, filled
# by an agent that exists, is enabled and usable and has that role's base, never a custom
# agent in a lead's place; builders, rounds and loop bounds within the workflow's own;
# one agent per role across stages; the role order of a stage; the stack's own rules
# (blueprints.compose: requires, excludes, kind, hand-offs); then the version 4
# parameters and definition as a run checks them; with for_run, the models' availability
# and the hosts' capabilities.
# Inputs: record is an editable record (meta keys ignored); capabilities is the set of
#   host capabilities (None: not checked).
# Returns: {"ok" (nothing blocks saving), "ready" (nothing blocks running), "problems",
#   "summary", "notes", "plan"}.
def validate(record: Any, *, config, config_path: Path | str, rts=None, for_run: bool = False,
             capabilities=None) -> dict:
    if _blank(record):
        # An untouched blank workflow: nothing to judge yet, and no problem count.
        return answer([], [], None, empty=True)
    body, problems = parse(record)
    notes: list[str] = []
    plan = None
    if body is not None:
        problems, notes, plan = _check(body, config=config, config_path=config_path, rts=rts,
                                       for_run=for_run, capabilities=capabilities)
    return answer(problems, notes, plan)


# Returns: True for a record with no name, no description and no stages (a new, untouched
#   workflow), whatever its settings.
def _blank(record: Any) -> bool:
    if not isinstance(record, dict):
        return False
    r = editable(record)
    return not str(r.get("name") or "").strip() and not str(r.get("description") or "").strip() \
        and not r.get("stages") and not r.get("connections")


# Returns: The validator's answer for problems, notes and plan: state "empty" (an untouched
#   blank workflow: no problems and no summary), "problems" or "ok".
def answer(problems: list[dict], notes: list[str], plan: dict | None, *,
           empty: bool = False) -> dict:
    ok = not any(p["blocks"] == "save" for p in problems)
    stages = sorted({p["stage"] for p in problems if p["stage"] is not None})
    steps = {p["stage"] for p in problems if p.get("step") is not None}
    n = len(problems)
    summary = ""
    if n:
        summary = f"{n} problem{'s' if n > 1 else ''}."
        if stages:
            word = "step" if set(stages) <= steps else "stage"
            words = [str(s + 1) for s in stages]
            summary += (f" See {word} " + words[0] + "." if len(words) == 1 else
                        f" See {word}s " + ", ".join(words[:-1]) + " and " + words[-1] + ".")
    return {"state": "empty" if empty else "problems" if problems else "ok", "ok": ok,
            "ready": not problems and not empty, "problems": problems, "summary": summary,
            "notes": notes, "plan": plan}


# Returns: (problems, notes, plan) for a parsed body.
def _check(body: WorkflowBody, *, config, config_path, rts, for_run: bool, capabilities,
           structural: bool = False):
    from harness.workflow import blueprints as bp_mod

    data = _data(body)
    bps = _bps()
    out: list[dict] = []
    notes: list[str] = []
    name = body.name.strip()
    if not NAME_MIN <= len(name) <= NAME_MAX:
        out.append(_p(None, "name", f"Give the workflow a name of {NAME_MIN} to {NAME_MAX} "
                                    "characters."))
    if len(body.description) > DESCRIPTION_MAX:
        out.append(_p(None, "description", f"The description can be at most {DESCRIPTION_MAX} "
                                           "characters."))
    if not body.stages:
        out.append(_p(None, "stages", "Add a step to start."))
        return out, notes, None
    if any(isinstance(s, AgentStepIn | PersonStepIn) for s in body.stages):
        if body.settings.approval != "required":
            fixed = copy.deepcopy(data)
            fixed["settings"]["approval"] = "required"
            out.append(_p(None, "settings.approval", "A change always ends with your approval; "
                                                     "Haskap does not skip it.",
                          _fix("keep_approval", "Keep my approval", fixed)))
        return _steps_check(body, data, out, notes, config=config, config_path=config_path,
                            rts=rts, for_run=for_run, capabilities=capabilities,
                            structural=structural)
    if len(body.stages) > MAX_STAGES:
        out.append(_p(None, "stages", f"A workflow has at most {MAX_STAGES} stages."))
    if body.settings.approval != "required":
        fixed = copy.deepcopy(data)
        fixed["settings"]["approval"] = "required"
        out.append(_p(None, "settings.approval", "A change always ends with your approval; "
                                                 "Haskap does not skip it.",
                      _fix("keep_approval", "Keep my approval", fixed)))

    # Each stage a known workflow, once.
    known = True
    first: dict[str, int] = {}
    for i, s in enumerate(body.stages):
        if len(s.purpose) > PURPOSE_MAX:
            out.append(_p(i, f"stages[{i}].purpose", f"The purpose can be at most {PURPOSE_MAX} "
                                                     "characters."))
        wid = s.workflow.strip().lower()
        if s.workflow not in bps:
            known = False
            remove = _fix("remove_stage", "Remove this stage", _without_stage(data, i), stage=i)
            if wid in _APPROVAL_WORDS:
                out.append(_p(i, f"stages[{i}].workflow", (
                    "Your approval is always the last step of a change, and publishing needs "
                    "your own authorization; neither is a stage."), remove))
            elif wid in _REPORT_WORDS:
                out.append(_p(i, f"stages[{i}].workflow", (
                    "Haskap writes the report from the recorded results; no stage or agent "
                    "writes it."), remove))
            else:
                out.append(_p(i, f"stages[{i}].workflow",
                              bp_mod.removed_sentence(s.workflow)
                              or f"There is no workflow {s.workflow!r}. Choose one from the list.",
                              remove if len(body.stages) > 1 else None))
            continue
        if s.workflow in first:
            known = False
            j = first[s.workflow]
            b = bps[s.workflow]
            merged = _merged(data, j, i)
            compare_first = s.workflow == "independent-review" and _coordinator_only(
                body.stages[j]) and not _coordinator_only(s)
            if compare_first:
                msg = ("Haskap reviews each candidate before the comparison: Independent "
                       "review runs both reviewers, then the Coordinator, in one stage.")
                fix = _fix("merge", "Put in run order", merged, stage=i)
            else:
                msg = f"{b.name} is in stages {j + 1} and {i + 1}; a workflow runs once."
                fix = _fix("merge", "Merge the stages", merged, stage=i)
            out.append(_p(i, f"stages[{i}].workflow", msg, fix))
            continue
        first[s.workflow] = i

    # Links between stages: only forward, only where one hands something on.
    for k, pair in enumerate(body.connections):
        fixed = copy.deepcopy(data)
        fixed["connections"] = [x for n, x in enumerate(data["connections"]) if n != k]
        remove = _fix("remove_link", "Remove the link", fixed)
        if len(pair) != 2 or not all(0 <= x < len(body.stages) for x in pair):
            out.append(_p(None, f"connections[{k}]", "A link joins two stages of this workflow.",
                          remove))
            continue
        a, b = pair
        if a == b:
            out.append(_p(a, f"connections[{k}]", f"Stage {a + 1} links to itself. Repeats are "
                                                  "set by the stage's round limit.", remove))
        elif a > b:
            out.append(_p(a, f"connections[{k}]", (
                f"Stage {a + 1} links back to stage {b + 1}. Repeats are set by the stage's "
                "round or iteration limit."), remove))

    # Each stage's roles and options.
    chosen: dict[str, tuple[int, str]] = {}
    for i, s in enumerate(body.stages):
        b = bps.get(s.workflow)
        if b is None:
            continue
        out += _stage_problems(i, s, b, data, config)
        for r in _roles(b):
            value = s.agents.get(r.profile) or (r.lead or r.profile)
            if r.profile in chosen and chosen[r.profile][1] != value:
                j, other = chosen[r.profile]
                fixed = copy.deepcopy(data)
                fixed["stages"][i]["agents"][r.profile] = other
                out.append(_p(i, f"stages[{i}].agents.{r.profile}", (
                    f"The {role_name(b, r)} is in stages {j + 1} and {i + 1}; one agent does "
                    "this role in a run. Choose one agent for both."),
                    _fix("set", f"Use {agent_name(other)} in both", fixed, stage=i)))
            chosen.setdefault(r.profile, (i, value))

    if not known:
        return out, notes, None

    # The stack's own rules, in the order given.
    ids = [s.workflow for s in body.stages]
    c = bp_mod.compose(ids)
    if ids != c.components:
        order = [ids.index(x) for x in c.components]
        moved = next(k for k, x in enumerate(ids) if x != c.components[k])
        out.append(_p(moved, f"stages[{moved}].workflow", _order_words(ids, c.components, bps),
                      _fix("run_order", "Put in run order", _reordered(data, order),
                           order=order)))
        # The rest is judged in run order (no problem said twice).
        c = bp_mod.compose(c.components)
        at = order
    else:
        at = list(range(len(ids)))
    for x in c.issues:
        if x.message.startswith("Must come after"):
            continue
        stage = at[x.index] if 0 <= x.index < len(at) else None
        out.append(_p(stage, f"stages[{stage}].workflow" if stage is not None else "stages",
                      x.message))
    notes += [n for n in c.notes if not n.startswith("They run in the order")]
    if not c.ok:
        return out, notes, None
    by_id = {s.workflow: i for i, s in enumerate(body.stages)}
    out += _link_problems(body, c, data)
    plan = _plan(body, c, by_id)
    notes += _input_notes(body, c, by_id)
    if structural or any(p["blocks"] == "save" for p in out):
        return out, notes, plan
    # The parameters and definition, exactly as a run checks them.
    out, notes, plan = _run_checks(body, out, notes, plan, config=config,
                                   config_path=config_path, rts=rts, for_run=for_run,
                                   capabilities=None)
    if capabilities is not None:
        out += _host_problems(c, set(capabilities), body)
    return out, notes, plan


# Returns: True when a stage names only the coordinator among its roles (a comparison put
#   before the reviews).
def _coordinator_only(s: StageIn) -> bool:
    named = set(s.agents) | set(s.role_order)
    return bool(named) and named <= {"coordinator"}


# Returns: Why the stages given are not in run order: the first one out of place runs
#   after the one making what it uses, else the stage that runs first runs before it.
def _order_words(ids: list[str], order: list[str], bps: dict) -> str:
    from harness.workflow import blueprints as bp_mod

    moved = next(k for k, x in enumerate(ids) if x != order[k])
    b = bps[order[moved]]
    made = bp_mod.producers([bps[x] for x in ids])
    first = bps[ids[moved]]
    uses = next((p for p in first.inputs if made.get(p.artifact) and made[p.artifact] != first.id
                 and ids.index(made[p.artifact]) > moved), None)
    if uses is not None:
        src = bps[made[uses.artifact]]
        return (f"{first.name} runs after {src.name}: it uses its "
                f"{bp_mod.ARTIFACTS[uses.artifact][0].lower()}.")
    return f"{b.name} runs before {first.name} in a run."


# Returns: The problems of one stage's roles and options.
def _stage_problems(i: int, s: StageIn, b, data: dict, config) -> list[dict]:
    from harness.workflow import definition as d

    out = []
    roles = {r.profile: r for r in _roles(b)}
    report = "build" not in b.workflows
    for role in s.parameters:
        if role not in roles:
            out.append(_p(i, f"stages[{i}].parameters.{role}",
                          f"{b.name} has no {agent_name(role)} role."))
    for key, value in s.agents.items():
        field = f"stages[{i}].agents.{key}"
        unset = copy.deepcopy(data)
        unset["stages"][i]["agents"].pop(key, None)
        unset["stages"][i]["role_order"] = [x for x in unset["stages"][i].get("role_order") or []
                                            if x != key]
        r = roles.get(key)
        if r is None:
            if key == "documentation" and report:
                msg = ("In a report, Haskap writes the report from the recorded results; no "
                       "agent writes it.")
            else:
                msg = f"{b.name} has no {agent_name(key)} role."
            out.append(_p(i, field, msg, _fix("set", "Remove it", unset, stage=i)))
            continue
        out += _agent_problems(i, field, b, r, value, data, unset)
    if s.role_order:
        out += _role_order_problems(i, s, b, roles, data)
    if s.builders is not None:
        have = b.builders
        field = f"stages[{i}].builders"
        if not have:
            fixed = copy.deepcopy(data)
            fixed["stages"][i]["builders"] = None
            out.append(_p(i, field, f"{b.name} has no builders setting.",
                          _fix("set", "Remove it", fixed, stage=i)))
        elif not have.get("min", 1) <= s.builders <= have.get("max", 1):
            out.append(_p(i, field, f"Builders must be from {have.get('min', 1)} to "
                                    f"{have.get('max', 1)}."))
    if s.rounds is not None:
        field = f"stages[{i}].rounds"
        top = d.bounds(config)["max_rounds"]
        if "rounds" not in b.steps:
            fixed = copy.deepcopy(data)
            fixed["stages"][i]["rounds"] = None
            out.append(_p(i, field, f"{b.name} has no round limit"
                                    + ("; set its iterations instead." if b.loop else "."),
                          _fix("set", "Remove it", fixed, stage=i)))
        elif not 1 <= s.rounds <= top:
            out.append(_p(i, field, f"Rounds must be from 1 to {top}."))
    if s.loop_bounds:
        if b.loop is None:
            fixed = copy.deepcopy(data)
            fixed["stages"][i]["loop_bounds"] = {}
            out.append(_p(i, f"stages[{i}].loop_bounds", f"{b.name} has no loop bounds.",
                          _fix("set", "Remove them", fixed, stage=i)))
        else:
            have = b.loop.bounds.model_dump()
            for k, v in s.loop_bounds.items():
                field = f"stages[{i}].loop_bounds.{k}"
                if k not in BOUND_WORDS or k not in have:
                    fixed = copy.deepcopy(data)
                    fixed["stages"][i]["loop_bounds"].pop(k, None)
                    out.append(_p(i, field, f"{k!r} is not a bound of {b.name}.",
                                  _fix("set", "Remove it", fixed, stage=i)))
                elif not 1 <= v <= have[k]:
                    fixed = copy.deepcopy(data)
                    fixed["stages"][i]["loop_bounds"][k] = max(1, min(v, have[k]))
                    out.append(_p(i, field, (
                        f"{BOUND_WORDS[k]} must be from 1 to {have[k]}, the workflow's own "
                        "bound."), _fix("lower_bound", f"Use {max(1, min(v, have[k]))}", fixed,
                                        stage=i)))
    return out


# Returns: The problems of one role's agent: it exists, is enabled and usable, has the
#   role's base; a lead's place keeps its lead; a builder's or researcher's lead variant
#   means the delegated workflow.
def _agent_problems(i: int, field: str, b, r, value: str, data: dict, unset: dict) -> list:
    from harness.catalog import protocols
    from harness.runtime import agent_profiles as ap
    from harness.workflow import blueprints as bp_mod

    rname = role_name(b, r)
    custom = isinstance(value, str) and value.startswith("ca-")
    a = _agent(value) if custom else None
    if r.lead and not custom:
        if value == r.lead:
            return []
        fixed = copy.deepcopy(unset)
        return [_p(i, field, f"{b.name} runs this role as {rname}.",
                   _fix("set", f"Use {rname}", fixed, stage=i))]
    if custom:
        if a is None:
            why = _unusable(value)
            if why:
                return [_p(i, field, f"{value} cannot be used: {why}")]
            return [_p(i, field, f"{value} does not exist. Choose an agent.")]
        if not getattr(a, "enabled", True):
            return [_p(i, field, f"{a.name} is disabled. Enable it in Agents, or choose "
                                 "another agent.")]
        why = _usable_problem(a)
        if why:
            return [_p(i, field, f"{a.name} cannot be used: {why}")]
        # What the role's protocol demands, from the agent's capabilities (never its name);
        # a lead's place keeps the lead protocol and the workflow's delegation rule.
        pid = protocols.for_slot(r.profile, lead=bool(r.lead))
        return [_p(i, field, x["message"], blocks=x.get("blocks", "save"))
                for x in protocols.eligible(a, pid)] if pid else []
    if value == r.profile:
        return []
    d = ap.BY_ID.get(value)
    if d is None:
        return [_p(i, field, _custom().removed_sentence(value)
                   or f"{value} does not exist. Choose an agent.")]
    swap = bp_mod.LEAD_SWAP.get(b.id)
    if swap is not None and swap[0] == r.profile and value == swap[1]:
        fixed = copy.deepcopy(unset)
        fixed["stages"][i]["workflow"] = swap[2]
        option = next((o for o in bp_mod.OPTIONS.get(b.id, ()) if swap[2] in bp_mod.option_parts(o)
                       or any(swap[2] in (c.get("legacy") or ()) for c in o.get("choices") or ())), None)
        choice = next((c for c in (option or {}).get("choices") or ()
                       if swap[2] == c["part"] or swap[2] in (c.get("legacy") or ())), None)
        label = choice["label"] if choice else (option or {}).get("label", "Use helpers")
        said = f"{option['label']} = {label}" if choice else label
        return [_p(i, field, f"A {d.name} runs with {b.name}'s {said}. Select it for this stage.",
                   _fix("set", label, fixed, stage=i))]
    allowed = [x["id"] for x in choices(b, r)]
    if value in allowed:
        return []
    names = " or ".join(x["name"] for x in choices(b, r) if not x["custom"])
    return [_p(i, field, f"The {rname} can be {names} or a custom agent that works as one, not "
                         f"{d.name}.")]


# Returns: Why a custom agent record cannot run now (harness.catalog.custom.unusable: its
#   base no longer allows it), or "".
def _usable_problem(a) -> str:
    from harness import catalog as cat_mod

    try:
        why = _custom().unusable(a, cat_mod.library())
    except Exception:  # noqa: BLE001 - the library's own problem is said elsewhere
        return ""
    return str(why[0]) if why else ""


# Returns: The problems of a stage's role order: unknown roles, and a role put before one
#   it acts after (_AFTER), with the run order as the fix.
def _role_order_problems(i: int, s: StageIn, b, roles: dict, data: dict) -> list[dict]:
    field = f"stages[{i}].role_order"
    unknown = [x for x in s.role_order if x not in roles]
    if unknown:
        fixed = copy.deepcopy(data)
        fixed["stages"][i]["role_order"] = [x for x in s.role_order if x in roles]
        return [_p(i, field, f"{b.name} has no {agent_name(unknown[0])} role.",
                   _fix("set", "Remove it", fixed, stage=i))]
    after = _AFTER.get(b.id, {})
    pos = {x: k for k, x in enumerate(s.role_order)}
    run = [r.profile for r in _roles(b)]
    for late, early in after.items():
        before = [e for e in early if e in pos and late in pos and pos[e] > pos[late]]
        if not before:
            continue
        fixed = copy.deepcopy(data)
        fixed["stages"][i]["role_order"] = [x for x in run if x in pos]
        late_name = agent_name(s.agents.get(late) or late)
        if late == "coordinator":
            msg = (f"Haskap reviews each candidate before the comparison. {late_name} acts "
                   "after both reviewers.")
        else:
            msg = f"{late_name} acts after the {agent_name(before[0])} in {b.name}."
        return [_p(i, field, msg, _fix("run_order", "Put in run order", fixed, stage=i))]
    return []


# Returns: Problems of links that join two stages where the first hands nothing to the
#   second (forward links only; back links are said already).
def _link_problems(body: WorkflowBody, c, data: dict) -> list[dict]:
    out = []
    bps = _bps()
    for k, pair in enumerate(body.connections):
        if len(pair) != 2 or not all(0 <= x < len(body.stages) for x in pair) or pair[0] >= pair[1]:
            continue
        a, b = (body.stages[x].workflow for x in pair)
        if any(w["from"] == a and b in w["to"] for w in c.wiring or []):
            continue
        fixed = copy.deepcopy(data)
        fixed["connections"] = [x for n, x in enumerate(data["connections"]) if n != k]
        out.append(_p(pair[0], f"connections[{k}]", (
            f"Stage {pair[0] + 1} hands nothing to stage {pair[1] + 1}: {bps[b].name} does not "
            f"use what {bps[a].name} makes."), _fix("remove_link", "Remove the link", fixed)))
    return out


# Returns: Notes on inputs: what the task must name (a rubric, a fixed evaluator), and a
#   custom agent's expected inputs no earlier stage or the task gives.
def _input_notes(body: WorkflowBody, c, by_id: dict) -> list[str]:
    from harness.workflow import blueprints as bp_mod

    out = []
    for bid, arts in bp_mod.TICKET_USES.items():
        if bid in by_id:
            for a in arts:
                word = bp_mod.ARTIFACTS.get(a, (a,))[0].lower()
                out.append(f"{_bps()[bid].name} needs a {word} that the task names.")
    made = {w["artifact"]: w["from"] for w in c.wiring or [] if w.get("from")}
    for i, s in enumerate(body.stages):
        for value in s.agents.values():
            a = _agent(value)
            if a is None:
                continue
            for ref in getattr(a, "inputs", ()) or ():
                get = ref.get if isinstance(ref, dict) else (lambda k, r=ref: getattr(r, k, None))
                art = get("kind") if not isinstance(ref, str) else ref
                if not isinstance(ref, str) and get("required") is False:
                    continue
                src = made.get(art)
                if art == "task" or (src and by_id.get(src, 99) < i):
                    continue
                name = bp_mod.ARTIFACTS.get(art, (art,))[0]
                out.append(f"{a.name} expects a {name.lower()}; no earlier stage makes one.")
    return out


# Returns: A definition problem placed at the stage its path concerns, with its words;
#   a role with no model (code not_configured), any other problem of an agent's model
#   chain and availability problems block a run, not saving.
def _from_definition(p, params: dict, body: WorkflowBody, bps: dict, for_run: bool) -> dict:
    path = str(getattr(p, "path", "") or "")
    stage = None
    step = None
    m = re.match(r"parameters\.agents\.([^.]+)", path)
    workflows = [s for s in body.stages if isinstance(s, StageIn)]
    if m and m.group(1).startswith("step-"):
        # An agent step's slot: the step it is.
        step = m.group(1)[len("step-"):]
        stage = next((i for i, s in enumerate(body.stages)
                      if isinstance(s, AgentStepIn) and s.id == step), None)
        m = None
    if m:
        a = (params.get("agents") or {}).get(m.group(1)) or {}
        pid = str(a.get("profile") or "")
        try:
            from harness.runtime import agent_profiles as ap

            base = ap.base_of(pid) if hasattr(ap, "base_of") else pid
        except Exception:  # noqa: BLE001 - placed at no stage
            base = pid
        d = None
        with contextlib.suppress(Exception):
            from harness.runtime import agent_profiles as ap

            d = ap.BY_ID.get(pid)
        bases = {base, pid, getattr(d, "variant_of", "") or ""} - {""}
        stage = next((i for i, s in enumerate(body.stages) if s in workflows
                      and s.workflow in bps and any(r.profile in bases or r.lead in bases
                                                    for r in _roles(bps[s.workflow]))), None)
    m = re.match(r"parameters\.loop_bounds\.([^.]+)", path)
    if m:
        stage = next((i for i, s in enumerate(body.stages)
                      if s in workflows and s.workflow == m.group(1)), None)
    if path.startswith(("parameters.builders", "parameters.max_rounds")):
        stage = next((i for i, s in enumerate(body.stages) if s in workflows
                      and s.workflow in bps and bps[s.workflow].builders), None)
    m = re.match(r"parameters\.stack\[(\d+)\]", path)
    if m:
        stage = int(m.group(1)) if int(m.group(1)) < len(body.stages) else None
    code = str(getattr(p, "code", "") or "")
    # A model chain is the agent profile's, not the workflow's: a missing model or a
    # chain that is not independent enough refuses the run, never the save.
    chain = bool(re.match(r"parameters\.agents\.[^.]+\.chain", path))
    blocks = "run" if for_run or chain or code == "not_configured" else "save"
    msg = str(getattr(p, "message", p))
    msg = msg[:1].upper() + msg[1:]
    if not msg.endswith((".", "!", "?")):
        msg += "."
    out = _p(stage, path.replace("parameters.", "") or "stages", msg, None, blocks, step=step)
    if getattr(p, "anchor", ""):
        out["anchor"] = p.anchor
    return out


# Returns: Problems for profiles of the compiled team whose host needs are missing here.
def _host_problems(c, capabilities: set, body: WorkflowBody) -> list[dict]:
    from harness import catalog as cat_mod
    from harness.catalog.enforcement import EXECUTORS

    out = []
    cat = cat_mod.catalog()
    words = {"chrome": "Chrome", "playwright": "Playwright", "bubblewrap": "bubblewrap",
             "git": "Git"}
    for m in c.team.members:
        p = cat.profile(m.profile)
        ex = EXECUTORS.get(p.executor) if isinstance(EXECUTORS, dict) else None
        need = set(getattr(ex, "host_needs", ()) or ())
        missing = sorted(need - capabilities)
        if missing:
            stage = next((i for i, s in enumerate(body.stages)
                          if any(r.profile == m.profile for r in _roles(_bps()[s.workflow]))),
                         None)
            out.append(_p(stage, "hosts", f"{p.name} needs "
                          + " and ".join(words.get(x, x) for x in missing)
                          + " on this computer.", None, "run"))
    return out


# Returns: The plan a person sees for a valid stack: the stages in run order with their
#   roles (and who fills each), what each uses and makes, conditions and options, and
#   Haskap's fixed steps.
def _plan(body: WorkflowBody, c, by_id: dict) -> dict:
    from harness.catalog import agent_settings
    from harness.workflow import blueprints as bp_mod

    bps = _bps()
    stages = []
    made = {w["artifact"]: w for w in c.wiring or []}
    for bid in c.components:
        i = by_id[bid]
        s, b = body.stages[i], bps[bid]
        roles = []
        for r in _roles(b):
            value = s.agents.get(r.profile) or (r.lead or r.profile)
            declared = {**r.parameters, **_parameter_data(s.parameters.get(
                r.profile, AgentParametersIn()))}
            roles.append({"role": r.profile, "label": role_name(b, r), "agent": value,
                          "agent_name": agent_name(value), "custom": value.startswith("ca-"),
                          "fixed": bool(r.lead), "when": r.conditional_why,
                          "parameters": declared,
                          "agent_settings": agent_settings.workflow_view(value, declared)})
        uses = []
        for p in b.inputs:
            w = made.get(p.artifact)
            if p.artifact == "task":
                uses.append({"artifact": "task", "name": bp_mod.ARTIFACTS["task"][0],
                             "from_stage": None, "from": "task"})
            elif w and w.get("from") and w["from"] != bid:
                uses.append({"artifact": p.artifact, "name": bp_mod.ARTIFACTS[p.artifact][0],
                             "from_stage": by_id.get(w["from"]), "from": ""})
            elif w and w.get("from_ticket"):
                uses.append({"artifact": p.artifact, "name": bp_mod.ARTIFACTS[p.artifact][0],
                             "from_stage": None, "from": "task"})
        stages.append({"index": i, "workflow": bid, "name": b.name, "purpose": s.purpose,
                       "roles": roles, "uses": uses,
                       "makes": [{"artifact": p.artifact, "name": bp_mod.output_name(bid, p.artifact)}
                                 for p in b.outputs],
                       "conditions": [r.conditional_why for r in _roles(b) if r.conditional_why],
                       "options": options_of(b)})
    change = c.workflow == "build" or (c.workflow == "loop" and any(
        p.artifact == "candidate" for x in c.components for p in bps[x].outputs))
    haskap = (["Haskap checks: tests on each candidate, final checks", "Your approval"]
              if change else ["Haskap writes the report from the recorded results"])
    return {"workflow": c.workflow, "approval": change, "order": [by_id[x] for x in c.components],
            "stages": stages, "haskap": haskap}


# Returns: The options blueprint b offers a stage: builders (min, max, default), rounds
#   (max, default), loop bounds ({bound: {label, max, default}}); None where it has none.
def options_of(b, config=None) -> dict:
    from harness.workflow import definition as d

    top = d.ROUNDS_LIMIT
    if config is not None:
        with contextlib.suppress(Exception):
            top = d.bounds(config)["max_rounds"]
    out: dict[str, Any] = {"builders": None, "rounds": None, "loop_bounds": {}}
    if b.builders:
        out["builders"] = {"min": b.builders.get("min", 1), "max": b.builders.get("max", 1),
                           "default": b.builders.get("default", 1)}
    if "rounds" in b.steps:
        out["rounds"] = {"max": top, "default": None}
    if b.loop is not None:
        have = b.loop.bounds.model_dump()
        out["loop_bounds"] = {k: {"label": w, "max": have[k], "default": have[k]}
                              for k, w in BOUND_WORDS.items() if k in have}
    return out


# Returns: What the editor offers for every blueprint: its name, kind, roles with their
#   choices, options, and what it uses and makes.
def stage_options(config=None) -> dict:
    from harness.catalog import agent_settings
    from harness.workflow import blueprints as bp_mod

    out = {}
    for bid, b in _bps().items():
        kind = "loop" if b.loop is not None else "build" if "build" in b.workflows and \
            "investigate" not in b.workflows else "investigate" if "build" not in b.workflows \
            else "build"
        roles = [{"profile": r.profile, "name": role_name(b, r), "lead": r.lead,
                  "fixed": bool(r.lead),
                  "why": ("Runs with helpers: its agent leads them." if r.lead else ""),
                  "parameters": dict(r.parameters),
                  "agent_settings": agent_settings.workflow_view(r.lead or r.profile, r.parameters),
                  "choices": choices(b, r)} for r in _roles(b)]
        out[bid] = {"name": b.name, "short": b.short or b.name, "kind": kind,
                    "workflows": list(b.workflows), "roles": roles, **options_of(b, config),
                    "uses": [{"artifact": p.artifact, "name": bp_mod.ARTIFACTS[p.artifact][0]}
                             for p in b.inputs],
                    "makes": [{"artifact": p.artifact, "name": bp_mod.ARTIFACTS[p.artifact][0]}
                              for p in b.outputs],
                    # A part of a workflow (bp_mod.PARTS): the workflow it belongs to ("" for
                    # Haskap's independent reviews); a workflow: its options.
                    **({"part": bp_mod.PARTS[bid]} if bid in bp_mod.PARTS else {}),
                    "options": [{"id": o["id"], "label": o["label"],
                                 "part": bp_mod.selected_part(o, ()), "lead": bool(o.get("lead")),
                                 **({"choices": [{k: c[k] for k in ("id", "label", "part")}
                                                 for c in o["choices"]]}
                                     if o.get("choices") else {})}
                                for o in bp_mod.OPTIONS.get(bid, ())]}
    return out


# ------------------------------------------------------------------ agent steps

STEP_ID_RE = re.compile(r"s[1-9][0-9]?")
LABEL_MAX = 60
ASSIGNMENT_MAX = 600
PATH_MAX = 200
# What a step names as its input from the task: the task itself, and the repository's own
# files (each step works on the run's working copy of them).
_FROM_TASK = frozenset({"task", "files"})


# Returns: (the agent's facts for a step, problems with the agent itself): {"name",
#   "custom", "mode" ("write" or "read" for a work step)}; the facts are None when the agent
#   cannot be used at all.
def _step_agent(i: int, s: AgentStepIn) -> tuple[dict | None, list[dict]]:
    from harness.catalog import protocols
    from harness.runtime import agent_profiles as ap

    field = f"stages[{i}].agent"
    value = s.agent.strip()
    if not value:
        return None, [_p(i, field, "Choose the agent for this step.", step=s.id)]
    if value.startswith("ca-"):
        a = _agent(value)
        if a is None:
            why = _unusable(value)
            msg = f"{value} cannot be used: {why}" if why else \
                f"{value} does not exist. Choose an agent."
            return None, [_p(i, field, msg, step=s.id)]
        if not getattr(a, "enabled", True):
            return None, [_p(i, field, f"{a.name} is disabled. Enable it in Agents, or choose "
                                       "another agent.", step=s.id)]
        why = _usable_problem(a)
        if why:
            return None, [_p(i, field, f"{a.name} cannot be used: {why}", step=s.id)]
        name = a.name
    else:
        d = ap.BY_ID.get(value)
        if d is None:
            return None, [_p(i, field, _custom().removed_sentence(value)
                             or f"{value} does not exist. Choose an agent.", step=s.id)]
        name = d.name
        pid = protocols.for_slot(value)
        if pid and protocols.PROTOCOLS[pid].system_owned or d.mode == "interactive":
            return None, [_p(i, field, f"Haskap runs the {name} itself; no step can use it.",
                             step=s.id)]
        if d.helper:
            return None, [_p(i, field, f"A {name} works only for the agent that leads it. "
                                       "Choose another agent.", step=s.id)]
        if d.lead:
            base = ap.BY_ID.get(d.variant_of)
            return None, [_p(i, field, f"{name} leads helpers, and a step has none. Choose "
                                       f"{base.name if base else 'its base agent'} or another "
                                       "agent.", step=s.id)]
    mode = "review" if s.do == "review" else \
        ("write" if protocols.work_mode(value) == "writer" else "read")
    out = []
    for x in protocols.eligible(value, "step_review" if s.do == "review" else "step_work",
                                tuple(s.needs)):
        out.append(_p(i, field, x["message"], blocks=x.get("blocks", "save"), step=s.id))
    return {"name": name, "custom": value.startswith("ca-"), "mode": mode}, out


# Returns: The outputs a step makes when it declares none: a writer's candidate, a
#   reader's document, a review's findings.
def _default_outputs(mode: str) -> list[dict]:
    kind = {"write": "candidate", "read": "document", "review": "review-findings"}[mode]
    return [{"kind": kind, "required": True, "path": "", "format": ""}]


# Returns: The inputs a step takes when it declares none: the task, and what the work step
#   before it made (a review or Person review: what the step it reviews made).
def _default_inputs(s: AgentStepIn | PersonStepIn,
                    before: AgentStepIn | PersonStepIn | None, made: dict) -> list[dict]:
    if isinstance(s, PersonStepIn):
        src = s.of or (before.id if before is not None else "")
        return [{"kind": o["kind"], "from": src, "required": o.get("required", True)}
                for o in made.get(src) or ()]
    out = [{"kind": "task", "from": "task", "required": True}]
    src = s.of if s.do == "review" and s.of else (before.id if before is not None else "")
    for o in made.get(src) or ():
        out.append({"kind": o["kind"], "from": src, "required": o.get("required", True)})
    return out


# Returns: The step a step runs alongside, resolved to the first step of its group ("" when
#   it runs on its own).
def _group_of(steps: list[AgentStepIn | PersonStepIn], k: int) -> str:
    s = steps[k]
    if not getattr(s, "with_", "") or k == 0:
        return s.id
    prev = steps[k - 1]
    head = _group_of(steps, k - 1)
    return head if s.with_ in (prev.id, head) else s.id


# Checks the whole workflows of a body that also has agent steps: each a known workflow,
# once; the steps one section with the workflows before or after it, never between them;
# Haskap's build workflows (Build, Write tests first) refused with why (they run as the
# build pipeline, which does not run in a plan of loops); each block's own role choices.
# Returns: ({workflow id: (stage index, StageIn, Blueprint)}, problems).
def _block_problems(body: WorkflowBody, data: dict, idx: list[int], config):
    from harness.loop import handoff
    from harness.workflow import blueprints as bp_mod

    bps = _bps()
    out: list[dict] = []
    blocks: dict[str, tuple] = {}
    if idx and idx != list(range(idx[0], idx[-1] + 1)):
        k = next(x for x in range(idx[0], idx[-1]) if x not in idx)
        out.append(_p(k, f"stages[{k}].workflow", (
            "Agent steps run as one section: put whole workflows before or after them, not "
            "between them.")))
    for i, s in enumerate(body.stages):
        if not isinstance(s, StageIn):
            continue
        f = f"stages[{i}].workflow"
        b = bps.get(s.workflow)
        if b is None:
            out.append(_p(i, f, bp_mod.removed_sentence(s.workflow)
                          or f"There is no workflow {s.workflow!r}. Choose one from the list."))
            continue
        if s.workflow in blocks:
            out.append(_p(i, f, f"{b.name} is in stages {blocks[s.workflow][0] + 1} and {i + 1}; "
                                "a workflow runs once."))
            continue
        blocks[s.workflow] = (i, s, b)
        if b.loop is None and "build" in b.workflows and b.id not in handoff.RESEARCH_PHASES \
                and b.id not in bp_mod.SERVICES:
            out.append(_p(i, f, (
                f"{b.name} runs as Haskap's build workflow, which does not run with agent steps "
                "in one run. Use Build in milestones (it builds from a plan) or an agent step "
                "that changes files.")))
            continue
        out += _stage_problems(i, s, b, data, config)
    return blocks, out


# Returns: The problems of a step input taken from a whole workflow of the body: the
#   workflow runs before the step, makes something of the input's kind, and hands it to
#   agent steps through a hand-off contract (harness.loop.handoff.STEPS_TAKE).
def _from_block(i: int, field: str, s, ref, who: str, block: tuple, body) -> list[dict]:
    from harness.loop import handoff
    from harness.workflow import artifacts, composed

    j, _st, b = block
    if j > i:
        return [_p(i, f"{field}.from", f"Step {i + 1} uses {b.name}'s output; move {b.name} "
                                       "before it.", step=s.id)]
    makes = [p.artifact for p in b.outputs]
    fits = [a for a in makes if artifacts.satisfies(a, ref.kind)]
    if not fits:
        return [_p(i, f"{field}.kind", (
            f"{who} needs {artifacts.words(ref.kind)}; {b.name} only makes "
            f"{' and '.join(artifacts.words(a) for a in makes)}. Choose what it makes, or take "
            "the input from a step."), step=s.id)]
    if not any(handoff.contract(composed.COMPONENT, a, b.id) for a in fits):
        return [_p(i, f"{field}.from", (
            f"{b.name}'s {' or '.join(artifacts.words(a) for a in fits)} cannot be handed to "
            "agent steps in one run; agent steps take a sourced report, a plan or a verified "
            "candidate."), step=s.id)]
    return []


# Checks agent steps (every rule with one actionable sentence, at the step and field it
# concerns): ids; agents that exist, are enabled, usable and fit the step
# (protocols.eligible); inputs from the task or an earlier step, of a kind that step makes
# (compatible by kind, never by label), not from a step alongside, a conditional producer
# matched; outputs an agent may make (never Haskap's own, files only from a step that
# changes files); reviews of an earlier work step within MAX_REVISIONS; steps run alongside
# one another next to each other, at most HARD_MAX concurrency, one that changes files;
# conditions from the closed list after what they read; repeats bounded; then the machine
# itself and, with nothing that blocks saving, the exact run checks.
# Returns: (problems, notes, plan).
def _steps_check(body: WorkflowBody, data: dict, out: list[dict], notes: list[str], *, config,
                 config_path, rts, for_run: bool, capabilities, structural: bool):
    from harness.loop import spec as loop_spec
    from harness.workflow import artifacts, composed

    idx = [i for i, s in enumerate(body.stages) if isinstance(s, AgentStepIn | PersonStepIn)]
    steps: list[AgentStepIn | PersonStepIn] = [body.stages[i] for i in idx]
    blocks, block_out = _block_problems(body, data, idx, config)
    out += block_out
    if len(steps) > composed.MAX_STEPS:
        out.append(_p(None, "stages", f"A workflow has at most {composed.MAX_STEPS} steps."))
    if body.connections:
        out.append(_p(None, "connections", "Agent steps take what earlier steps make through "
                                           "their inputs; links between them are not used."))
    pos: dict[str, int] = {}
    for k, s in enumerate(steps):
        i = idx[k]
        if not STEP_ID_RE.fullmatch(s.id) or s.id in pos:
            out.append(_p(i, f"stages[{i}].id", "Each step needs its own id (s1, s2 ...).",
                          step=s.id))
        pos.setdefault(s.id, i)
    facts: dict[str, dict] = {}
    groups = {s.id: _group_of(steps, k) for k, s in enumerate(steps)}
    made: dict[str, list[dict]] = {}
    for k, s in enumerate(steps):
        i = idx[k]
        f = f"stages[{i}]"
        n = i + 1
        if isinstance(s, PersonStepIn):
            who = s.label.strip() or "Person review"
            facts[s.id] = {"mode": "human", "name": who}
            made[s.id] = [{"kind": "annotations", "path": ""}]
            if not s.inputs and not s.of:
                out.append(_p(i, f"{f}.inputs", "Person review needs a viewable input or an "
                                               "earlier step to review.", step=s.id))
            for j, ref in enumerate(s.inputs):
                if not artifacts.viewable(ref.kind):
                    out.append(_p(i, f"{f}.inputs[{j}].kind",
                                  "A Person review takes viewable artifacts.", step=s.id))
                if ref.from_ != "task" and (ref.from_ not in pos or pos[ref.from_] >= i):
                    out.append(_p(i, f"{f}.inputs[{j}].from",
                                  "Person review inputs come from an earlier step.", step=s.id))
                elif ref.from_ in made and not any(
                        artifacts.satisfies(o["kind"], ref.kind) for o in made[ref.from_]):
                    out.append(_p(i, f"{f}.inputs[{j}].kind",
                                  f"Step {ref.from_} does not make this input.", step=s.id))
            if s.of and (s.of not in pos or pos[s.of] >= i):
                out.append(_p(i, f"{f}.of", "Send back must name an earlier step.", step=s.id))
            elif s.of and not any(artifacts.viewable(o["kind"]) for o in made.get(s.of, [])):
                out.append(_p(i, f"{f}.of", "Send back must name a step with a viewable output.",
                              step=s.id))
            if not 0 <= s.revisions <= composed.MAX_REVISIONS:
                out.append(_p(i, f"{f}.revisions", "Revisions must be from 0 to "
                                                   f"{composed.MAX_REVISIONS}.", step=s.id))
            if s.when and s.when not in composed.CONDITIONS:
                out.append(_p(i, f"{f}.when", f"{s.when!r} is not a condition Haskap has.",
                              step=s.id))
            continue
        if len(s.label) > LABEL_MAX:
            out.append(_p(i, f"{f}.label", f"A step's name can be at most {LABEL_MAX} "
                                           "characters.", step=s.id))
        if len(s.assignment) > ASSIGNMENT_MAX:
            out.append(_p(i, f"{f}.assignment", f"The assignment can be at most "
                                                f"{ASSIGNMENT_MAX} characters.", step=s.id))
        info, found = _step_agent(i, s)
        out += found
        out += _entry_problems(i, s, f)
        mode = _entry_mode(s) or (info["mode"] if info else
                                  ("review" if s.do == "review" else "read"))
        who = s.label.strip() or (info["name"] if info else f"Step {n}")
        facts[s.id] = {"mode": mode, "name": who}
        outs = [o.model_dump(mode="json") for o in s.outputs] or _default_outputs(mode)
        made[s.id] = outs
        # Outputs: what an agent may make, and files only from a step that changes them.
        # (j, not k: k is the step's place, which the conditions below read.)
        for j, o in enumerate(s.outputs):
            of = f"{f}.outputs[{j}]"
            kind = artifacts.get(o.kind)
            if kind is None:
                out.append(_p(i, of, f"There is no artifact kind {o.kind!r}. Choose one from "
                                     "the list.", step=s.id))
                continue
            if o.kind == "review-findings":
                if s.do != "review":
                    out.append(_p(i, of, "Review findings come from a review step. Make this "
                                         "step a review, or declare a document.", step=s.id))
                continue
            why = artifacts.step_output_problem(o.kind)
            if why:
                out.append(_p(i, of, why, step=s.id))
                continue
            if s.do == "review" and o.kind != "document":
                out.append(_p(i, of, "A review step hands on its findings (and a document); it "
                                     "changes nothing.", step=s.id))
                continue
            if kind.carrier == "candidate" and mode != "write":
                out.append(_p(i, of, f"{who} cannot change files, so it cannot make "
                                     f"{artifacts.words(o.kind)}. Turn on Edit files for it, "
                                     "or declare a document or data output.", step=s.id))
                continue
            if o.path and (kind.carrier != "candidate" or ".." in o.path.split("/")
                           or o.path.startswith("/") or len(o.path) > PATH_MAX):
                out.append(_p(i, f"{of}.path", "A path names files inside the candidate "
                                               "(relative, without ..).", step=s.id))
        # Inputs: from the task or an earlier step that makes that kind.
        for j, ref in enumerate(s.inputs):
            inf = f"{f}.inputs[{j}]"
            src = ref.from_
            if artifacts.get(ref.kind) is None:
                out.append(_p(i, f"{inf}.kind", f"There is no artifact kind {ref.kind!r}. "
                                                "Choose one from the list.", step=s.id))
                continue
            if src == "task":
                if ref.kind not in _FROM_TASK:
                    out.append(_p(i, f"{inf}.from", (
                        f"The task gives the checked task and the repository's files; "
                        f"{artifacts.words(ref.kind)} must come from an earlier step."),
                        step=s.id))
                continue
            if src in blocks:
                out += _from_block(i, inf, s, ref, who, blocks[src], body)
                continue
            if src not in pos:
                out.append(_p(i, f"{inf}.from", f"Step {n} uses {src}, which is not a step of "
                                                "this workflow.", step=s.id))
                continue
            j = pos[src]
            if j >= i:
                out.append(_p(i, f"{inf}.from", f"Step {n} uses step {j + 1}'s output; move it "
                                                f"after step {j + 1}.", step=s.id))
                continue
            if groups[src] == groups[s.id]:
                out.append(_p(i, f"{inf}.from", "Steps that run alongside one another cannot use "
                                                "each other's outputs.", step=s.id))
                continue
            have = made.get(src) or []
            if not any(artifacts.satisfies(o["kind"], ref.kind) for o in have):
                src_who = facts.get(src, {}).get("name") or f"step {j + 1}"
                makes = " and ".join(artifacts.words(o["kind"]) for o in have) or "nothing"
                out.append(_p(i, f"{inf}.kind", (
                    f"{who} needs {artifacts.words(ref.kind)}; step {j + 1} ({src_who}) only "
                    f"makes {makes}. Add a step that makes {artifacts.words(ref.kind)} before "
                    "it, or change its inputs."), step=s.id))
                continue
            cond = body.stages[j].when
            if cond and ref.required and s.when != cond:
                out.append(_p(i, f"{inf}.required", (
                    f"Step {n} uses step {j + 1}'s output, but step {j + 1} runs only "
                    f"{composed.CONDITIONS.get(cond, cond).lower()}. Make the input optional "
                    "or give step "
                    f"{n} the same condition."), step=s.id))
        # Reviews.
        if s.do == "review":
            if not s.of:
                out.append(_p(i, f"{f}.of", "A review step reviews an earlier work step: choose "
                                            "which.", step=s.id))
            elif s.of not in pos or pos[s.of] >= i:
                out.append(_p(i, f"{f}.of", f"Step {n} reviews {s.of}, which is not an earlier "
                                            "step. Choose an earlier work step.", step=s.id))
            elif body.stages[pos[s.of]].do == "review":
                out.append(_p(i, f"{f}.of", "A review step reviews a work step, not another "
                                            "review.", step=s.id))
            elif s.revisions > 0 and (groups[s.of] != s.of or groups[s.id] != s.id
                                      or any(x.with_ == s.id for x in steps)):
                out.append(_p(i, f"{f}.revisions", "A review that sends work back runs on its own "
                                                   "and reviews a step that runs on its own. Set "
                                                   "its revisions to 0, or run the steps one "
                                                   "after another.", step=s.id))
            if not 0 <= s.revisions <= composed.MAX_REVISIONS:
                out.append(_p(i, f"{f}.revisions", f"Revisions must be from 0 to "
                                                   f"{composed.MAX_REVISIONS}.", step=s.id))
            if s.repeat is not None:
                out.append(_p(i, f"{f}.repeat", "A review sends work back with its revisions; it "
                                                "does not repeat.", step=s.id))
        elif s.of:
            out.append(_p(i, f"{f}.of", "Only a review step reviews another step.", step=s.id))
        # Run alongside.
        if s.with_:
            if k == 0 or groups[s.id] == s.id:
                out.append(_p(i, f"{f}.with", "A step runs alongside the step right before it "
                                              "(or the steps that run with that one).",
                              step=s.id))
            elif s.when and s.when != body.stages[pos[groups[s.id]]].when:
                out.append(_p(i, f"{f}.when", "Steps that run alongside one another run under one "
                                              "condition: set it on the first of them.",
                              step=s.id))
        # Conditions.
        if s.when:
            if s.when not in composed.CONDITIONS:
                out.append(_p(i, f"{f}.when", f"{s.when!r} is not a condition Haskap has. "
                                              "Choose one from the list.", step=s.id))
            elif k == 0:
                out.append(_p(i, f"{f}.when", "The first step always runs; a condition needs a "
                                              "step before it.", step=s.id))
            elif s.when.startswith("review_") and not any(x.do == "review" for x in steps[:k]):
                out.append(_p(i, f"{f}.when", (
                    f"'{composed.CONDITIONS[s.when]}' needs a review step before it."),
                    step=s.id))
        # Repeats.
        if s.repeat is not None and s.do != "review":
            r = s.repeat
            if r.until not in composed.CONDITIONS:
                out.append(_p(i, f"{f}.repeat.until", f"{r.until!r} is not a condition Haskap "
                                                      "has. Choose one from the list.",
                              step=s.id))
            if not 1 <= r.max <= composed.MAX_REPEAT:
                out.append(_p(i, f"{f}.repeat.max", f"A step repeats at most "
                                                    f"{composed.MAX_REPEAT} more times.",
                              step=s.id))
            start = pos.get(r.from_ or s.id, -1)
            if r.from_ and not (0 <= start <= i):
                out.append(_p(i, f"{f}.repeat.from", "A repeat goes back to this step or an "
                                                     "earlier one.", step=s.id))
            elif groups[s.id] != s.id or any(x.with_ == s.id for x in steps):
                out.append(_p(i, f"{f}.repeat", "A step that repeats runs on its own.",
                              step=s.id))
            elif r.until.startswith("review_") and not any(
                    x.do == "review" for x in steps if start <= pos.get(x.id, -1) <= i):
                out.append(_p(i, f"{f}.repeat.until", (
                    f"'{composed.CONDITIONS.get(r.until, r.until)}' needs a review step among "
                    "the steps that repeat."), step=s.id))
    # Steps alongside one another: how many, and one that changes files.
    sizes: dict[str, list[int]] = {}
    for k, s in enumerate(steps):
        sizes.setdefault(groups[s.id], []).append(idx[k])
    for members in sizes.values():
        if len(members) > loop_spec.HARD_MAX["concurrency"]:
            out.append(_p(members[-1], f"stages[{members[-1]}].with", (
                f"At most {loop_spec.HARD_MAX['concurrency']} steps run at once."),
                step=body.stages[members[-1]].id))
        if sum(1 for k in members if facts[body.stages[k].id]["mode"] == "write") > 1:
            k = members[-1]
            out.append(_p(k, f"stages[{k}].with", "At most one of the steps that run at once "
                                                  "changes files.", step=body.stages[k].id))
    plan = _steps_plan(body, facts, made)
    if any(p["blocks"] == "save" for p in out):
        return out, notes, plan
    compiled = compile_steps(body)
    bad = composed.problems({"stack": [composed.COMPONENT], "steps": compiled})
    if bad:
        return out + [_p(None, "stages", f"These steps cannot run: {bad[0]}")], notes, plan
    if blocks:
        # The stack the whole workflows and the steps make: each pair handed through a
        # contract, in the person's order.
        found = _stack_problems(body, compiled, idx)
        out += found
        if found:
            return out, notes, plan
    if structural:
        return out, notes, plan
    return _run_checks(body, out, notes, plan, config=config, config_path=config_path, rts=rts,
                       for_run=for_run, capabilities=capabilities)


# Returns: The problems blueprints.compose finds with the stack a body of whole workflows
#   and agent steps makes (stack_of): a pair that hands nothing on through a contract, a
#   workflow that needs another, an order other than the person's; each at its stage.
def _stack_problems(body: WorkflowBody, compiled: list[dict], idx: list[int]) -> list[dict]:
    from harness.workflow import blueprints as bp_mod
    from harness.workflow import composed

    ids = stack_of(body, compiled)
    c = bp_mod.compose(ids, compiled)
    at = {s.workflow: i for i, s in enumerate(body.stages) if isinstance(s, StageIn)}
    at[composed.COMPONENT] = idx[0]
    out = []
    for x in c.issues:
        stage = at.get(x.component)
        step = body.stages[stage].id if stage is not None and stage in idx else None
        out.append(_p(stage, f"stages[{stage}].workflow" if stage is not None else "stages",
                      x.message, step=step))
    if not out and c.components != ids:
        moved = next(k for k, x in enumerate(ids) if x != c.components[k])
        x = ids[moved]
        name = "The agent steps" if x == composed.COMPONENT else _bps()[x].name
        stage = at.get(x)
        out.append(_p(stage, f"stages[{stage}].workflow", (
            f"{name} cannot run where they stand: Haskap runs "
            + " → ".join("the agent steps" if y == composed.COMPONENT else _bps()[y].name
                         for y in c.components) + ". Put them in that order."),
            step=body.stages[stage].id if stage in idx else None))
    return out


# Returns: (problems, notes, plan) with the exact run checks of the parameters a body runs
#   as (v4.check_parameters, the definition, its compiled settings; with for_run, the
#   models' availability) and, given capabilities, the host programs the agents need.
def _run_checks(body: WorkflowBody, out: list[dict], notes: list[str], plan, *, config,
                config_path, rts, for_run: bool, capabilities):
    from harness.workflow import definition as d

    try:
        params = to_parameters(body, config, checked=True)
    except CustomWorkflowError as exc:
        return out + exc.problems, notes, plan
    except Exception as exc:  # noqa: BLE001 - said as a problem, never raised to the page
        return out + [_p(None, "stages", f"This workflow cannot be built: {exc}")], notes, plan
    found: list = []
    with _using(params):
        from harness.workflow import v4

        found = v4.check_parameters(params, config, config_path)
        if not found:
            try:
                definition = d.validate(v4.canonical(params, config, config_path), config,
                                        config_path)
                d.compile_config(definition, config, config_path)
            except d.WorkflowError as exc:
                found = exc.problems
            else:
                if for_run:
                    # Spending and request authorization belong to the task's Start, where
                    # the person gives them; a workflow carries none.
                    found = [p for p in v4.availability_problems(definition, rts)
                             if getattr(p, "path", "") not in _START_ONLY]
    from harness.catalog import agent_settings

    with _using(params):
        notes += [w["message"] for w in agent_settings.attach(params)["review_warnings"]
                  if w["message"] not in notes]
    bps = _bps()
    for p in found:
        out.append(_from_definition(p, params, body, bps, for_run))
    if capabilities is not None:
        out += _step_host_problems(body, set(capabilities))
    return out, notes, plan


# Returns: Problems for steps whose agent's capabilities need a program this computer lacks
#   (they block running, not saving).
def _step_host_problems(body: WorkflowBody, capabilities: set) -> list[dict]:
    out = []
    for i, s in enumerate(body.stages):
        a = _agent(s.agent) if isinstance(s, AgentStepIn) else None
        if a is None:
            continue
        with contextlib.suppress(Exception):
            for why in _custom().missing(a, capabilities):
                out.append(_p(i, "hosts", f"{a.name}: {why}", None, "run", step=s.id))
    return out


# Compiles a body's agent steps into what a run records as parameters.steps
# (harness.workflow.composed): each step's agent and its name, label, mode (write, read or
# review: a work step writes when its agent may edit files), assignment, the agent's
# instructions (framed: they describe the work and grant nothing), inputs and outputs (the
# defaults where it declares none), needs, the step it reviews, revisions and its rules.
# Returns: The steps as data.
def compile_steps(body: WorkflowBody) -> list[dict]:
    from harness.catalog import protocols
    from harness.loop import handoff
    from harness.runtime import agent_profiles as ap
    from harness.workflow import composed, v4

    out: list[dict] = []
    made: dict[str, list[dict]] = {}
    before: AgentStepIn | PersonStepIn | None = None
    bps = _bps()
    # What the whole workflows before the steps hand them (by contract), for the first
    # step's default inputs.
    handed = [{"kind": p.artifact, "from": s.workflow, "required": True}
              for s in body.stages[:next((k for k, x in enumerate(body.stages)
                                           if isinstance(x, AgentStepIn)), 0)]
              if isinstance(s, StageIn) and s.workflow in bps
              for p in bps[s.workflow].outputs
              if handoff.contract(composed.COMPONENT, p.artifact, s.workflow)]
    for s in body.stages:
        if isinstance(s, PersonStepIn):
            ins = [r.model_dump(mode="json", by_alias=True) for r in s.inputs] or \
                (_default_inputs(s, before, made) + (handed if before is None else []))
            out.append({"id": s.id, "type": "human", "label": s.label.strip() or "Person review",
                        "inputs": ins, "of": s.of, "revisions": s.revisions,
                        **({"when": s.when} if s.when else {})})
            made[s.id] = [{"kind": "annotations", "path": ""}]
            before = s
            continue
        if not isinstance(s, AgentStepIn):
            continue
        a = _agent(s.agent)
        d = ap.BY_ID.get(s.agent)
        name = a.name if a is not None else (d.name if d is not None else s.agent)
        mode = _entry_mode(s) or ("review" if s.do == "review" else
                                  ("write" if protocols.work_mode(s.agent) == "writer"
                                   else "read"))
        if a is not None:
            instructions = v4.custom_addition(a)
        else:
            instructions = (f"You work as {name}: {d.purpose}" if d is not None and d.purpose
                            else "")
        outs = [o.model_dump(mode="json") for o in s.outputs] or _default_outputs(mode)
        ins = [r.model_dump(mode="json", by_alias=True) for r in s.inputs] or \
            (_default_inputs(s, before, made) + (handed if before is None else []))
        made[s.id] = outs
        step = {"id": s.id, "agent": s.agent, "agent_name": name,
                "label": s.label.strip() or name, "mode": mode,
                "assignment": s.assignment.strip(), "instructions": instructions,
                "inputs": ins, "outputs": outs, "needs": list(s.needs)}
        if s.entry:
            step["entry"], step["entry_point"] = s.entry, s.entry_point
        parameters = _parameter_data(s.parameters)
        if parameters:
            step["parameters"] = parameters
        caps = protocols.capabilities_of(a if a is not None else s.agent) or ()
        if a is not None and "project_context" not in caps:
            # Its project context switch is off: the step's brief has none.
            step["context"] = False
        if s.do == "review" and "cad_view" in caps:
            # It looks at the CAD model in 3D: the viewer bound to Haskap's CAD check, and
            # only models that read images.
            step["cad_view"] = True
            if "vision" not in step["needs"]:
                step["needs"].append("vision")
        if s.do == "review":
            step.update(of=s.of, revisions=s.revisions)
        if s.with_:
            step["with"] = s.with_
        if s.when:
            step["when"] = s.when
        if s.repeat is not None:
            step["repeat"] = s.repeat.model_dump(mode="json", by_alias=True)
        out.append(step)
        if not s.with_:
            before = s
    return out


# Returns: The plan a person sees for agent steps: each step with its agent, what it does,
#   uses and makes and its rules, and Haskap's fixed steps after them.
def _steps_plan(body: WorkflowBody, facts: dict, made: dict) -> dict:
    from harness.catalog import agent_settings
    from harness.workflow import artifacts, composed

    stages = []
    writes = False
    bps = _bps()
    for i, s in enumerate(body.stages):
        if isinstance(s, StageIn):
            b = bps.get(s.workflow)
            writes = writes or bool(b and any(p.artifact == "candidate" for p in b.outputs))
            stages.append({"index": i, "type": "workflow", "workflow": s.workflow,
                           "name": b.name if b else s.workflow, "purpose": s.purpose,
                           "makes": [{"artifact": p.artifact, "name": p.artifact}
                                     for p in (b.outputs if b else ())]})
            continue
        if isinstance(s, PersonStepIn):
            uses = [{"artifact": r.kind, "name": (artifacts.get(r.kind).name
                                                 if artifacts.get(r.kind) else r.kind),
                     "from": r.from_, "required": r.required} for r in s.inputs]
            stages.append({"index": i, "type": "human", "id": s.id, "label": s.label,
                           "agent_name": "You", "uses": uses})
            continue
        f = facts.get(s.id) or {}
        writes = writes or f.get("mode") == "write"
        uses = [{"artifact": r.kind, "name": (artifacts.get(r.kind).name if artifacts.get(r.kind)
                                              else r.kind),
                 "from": r.from_, "required": r.required} for r in s.inputs]
        stages.append({"index": i, "type": "agent", "id": s.id, "label": f.get("name", s.id),
                       "agent": s.agent, "agent_name": agent_name(s.agent), "do": s.do,
                       "mode": f.get("mode", ""), "uses": uses,
                       "parameters": _parameter_data(s.parameters),
                       "agent_settings": agent_settings.workflow_view(s.agent, _parameter_data(
                           s.parameters)),
                       "makes": [{"artifact": o["kind"],
                                  "name": (artifacts.get(o["kind"]).name
                                           if artifacts.get(o["kind"]) else o["kind"])}
                                 for o in made.get(s.id) or ()],
                       "review_of": s.of, "revisions": s.revisions if s.do == "review" else 0,
                       "with": s.with_, "when": composed.CONDITIONS.get(s.when, s.when),
                       "repeat": s.repeat.model_dump(mode="json", by_alias=True)
                       if s.repeat else None})
    haskap = (["Haskap checks: tests on the candidate, independent review, final checks",
               "Your approval"] if writes else
              ["Haskap writes the report from the recorded results"])
    return {"workflow": "loop", "approval": writes, "order": list(range(len(stages))),
            "stages": stages, "haskap": haskap}


# Returns: What the editor offers for agent steps: the artifact kinds, the conditions, the
#   agents (custom first) with the kinds of step each may take and why not, and the limits.
def step_options() -> dict:
    from harness.catalog import agent_settings, protocols
    from harness.runtime import agent_profiles as ap
    from harness.workflow import artifacts, composed

    agents = []
    ids: list[str] = []
    with contextlib.suppress(Exception):
        ids += [cid for cid, a in sorted(_custom().listing()["agents"].items(),
                                         key=lambda kv: kv[1].name.lower()) if a.enabled]
    for d in ap.BY_ID.values():
        if d.custom or d.helper or d.lead or d.mode == "interactive":
            continue
        pid = protocols.for_slot(d.id)
        if not pid or protocols.PROTOCOLS[pid].system_owned:
            continue
        ids.append(d.id)
    for aid in ids:
        why = {}
        for do, pid in (("work", "step_work"), ("review", "step_review")):
            bad = [x for x in protocols.eligible(aid, pid) if x["blocks"] == "save"]
            why[do] = bad[0]["message"] if bad else ""
        agents.append({"id": aid, "name": agent_name(aid), "custom": aid.startswith("ca-"),
                       "can": [k for k, v in why.items() if not v], "why_not": why,
                       "writes": protocols.work_mode(aid) == "writer",
                       "agent_settings": agent_settings.profile_view(aid)})
    from harness.loop import spec as loop_spec

    return {"kinds": artifacts.view(),
            "conditions": [{"id": k, "label": v} for k, v in composed.CONDITIONS.items()],
            "agents": agents, "max_steps": composed.MAX_STEPS,
            "max_revisions": composed.MAX_REVISIONS, "max_repeat": composed.MAX_REPEAT,
            "max_parallel": loop_spec.HARD_MAX["concurrency"],
            "setting_choices": agent_settings.declarations()}


# ------------------------------------------------------------------ what a run gets

# Returns: A context in which the catalogue sees the parameters' custom agents and no
#   others (harness.catalog.custom.using).
def _using(params: dict):
    return _custom().using(params)


# Builds the version 4 parameters a custom workflow runs as: v4.build_parameters for its
# stack (in its order) with its builders and reviewer lead variants, then each role a
# custom agent fills set to that agent with its own saved chain; the round limit, loop
# bounds lowered, search_mode "disable" when Web research is off and project_context
# False when project context is off; and the snapshot keys the definition carries:
# custom_agents (each custom agent's engine record) and custom_workflow (id, version,
# name, stages, settings) for a saved record, or for Haskap's own workflow builtin
# (harness.workflow.builtin_workflows) its id, version and name as this build has them,
# marked "builtin": true.
# Inputs: record is a CustomWorkflow, a WorkflowBody or a dict; saved defaults to the
#   saved agent profiles; checked skips the structural check (validate() made it);
#   builtin is the id of the built-in workflow record is the body of ("" for none).
# Returns: The derived parameters.
# Errors: CustomWorkflowError with the problems when the record does not pass the
#   structural checks, or builtin is not a workflow this build has.
def to_parameters(record: Any, config, saved=None, *, checked: bool = False,
                  builtin: str = "") -> dict:
    from harness.runtime import agent_profiles as ap
    from harness.workflow import agents as agents_mod
    from harness.workflow import v4

    meta = record.dump() if isinstance(record, CustomWorkflow) else (
        record if isinstance(record, dict) else {})
    body = record if isinstance(record, WorkflowBody) else None
    if body is None:
        body, problems = parse(meta)
        if body is None:
            raise CustomWorkflowError(problems)
    if not checked:
        found, _notes, _plan = _check(body, config=config, config_path="", rts=None,
                                      for_run=False, capabilities=None, structural=True)
        bad = [p for p in found if p["blocks"] == "save"]
        if bad:
            raise CustomWorkflowError(bad)
    saved = saved if saved is not None else ap.saved()
    from harness.workflow import composed

    blocks = [s for s in body.stages if isinstance(s, StageIn)]
    steps = compile_steps(body) if len(blocks) < len(body.stages) else []
    ids = stack_of(body, steps)
    builders = next((s.builders for s in blocks if s.builders), None)
    variants = {}
    for s in blocks:
        for role, value in s.agents.items():
            if role not in _SWAPPED and not value.startswith("ca-") and value != role:
                variants[role] = value
    params = v4.build_parameters(config, ids, builders=builders, variants=variants, saved=saved,
                                 steps=steps or None)
    used: list[str] = list(dict.fromkeys(s["agent"] for s in steps
                                         if s["agent"].startswith("ca-")))
    for s in blocks:
        for role, value in s.agents.items():
            if not value.startswith("ca-"):
                continue
            cfg = saved.get(value)
            for sid, a in list((params.get("agents") or {}).items()):
                if a.get("parent") is None and not sid.startswith(composed.SLOT_PREFIX) \
                        and _slot_profile(params, sid) == role:
                    params["agents"][sid] = {"profile": value, "parent": None,
                                             "chain": [dict(e) for e in cfg.chain()] if cfg
                                             else [], "edited": False}
            if value not in used:
                used.append(value)
    for s in blocks:
        for role, declared in s.parameters.items():
            values = _parameter_data(declared)
            if not values:
                continue
            for sid, a in (params.get("agents") or {}).items():
                if a.get("parent") is None and not sid.startswith(composed.SLOT_PREFIX) \
                        and _slot_profile(params, sid) == role:
                    params.setdefault("agent_parameters", {})[sid] = {
                        **params.get("agent_parameters", {}).get(sid, {}), **values}
    rounds = next((s.rounds for s in blocks if s.rounds), None)
    if rounds is not None and "max_rounds" in params:
        params["max_rounds"] = rounds
    bounds = {s.workflow: dict(s.loop_bounds) for s in blocks if s.loop_bounds}
    if bounds:
        params["loop_bounds"] = bounds
    if body.settings.web_research == "off":
        params["search_mode"] = "disable"
    if body.settings.project_context == "off":
        params["project_context"] = False
    if used:
        params["custom_agents"] = _custom().snapshot(used)
    own = None
    if builtin:
        from harness.workflow import builtin_workflows

        own = builtin_workflows.get(builtin)
        if own is None:
            raise CustomWorkflowError([_p(None, "", f"Haskap has no workflow {builtin}.")])
    if own is not None or meta.get("id"):
        params["custom_workflow"] = {
            **({"id": own["id"], "version": own["version"], "name": own["name"], "builtin": True}
               if own is not None else
               {"id": meta["id"], "version": meta.get("version"), "name": body.name}),
            "stages": [s.model_dump(mode="json", by_alias=True) for s in body.stages],
            "settings": body.settings.model_dump(mode="json")}
    with _using(params):
        return agents_mod.derive(params)


# Returns: The stack a body runs as: its whole workflows in the person's order, the agent
#   steps as composed.COMPONENT where they stand, and Independent review after them when a
#   step changes files and the body has no review of its own (a change is always reviewed
#   independently, checked and approved).
def stack_of(body: WorkflowBody, steps: list[dict]) -> list[str]:
    from harness.workflow import artifacts, composed

    ids: list[str] = []
    for s in body.stages:
        x = s.workflow if isinstance(s, StageIn) else composed.COMPONENT
        if x not in ids:
            ids.append(x)
    # Shared code review is added only where an artifact kind declares it. Other kinds use
    # their declared checks and reviewers instead.
    if (steps and composed.writes(steps) and "independent-review" not in ids
            and artifacts.code_review_required(steps)):
        ids.append("independent-review")
    return ids


# Returns: The catalogue profile of a team slot of params (its Slot.profile), or "".
def _slot_profile(params: dict, sid: str) -> str:
    from harness.workflow import v4

    with contextlib.suppress(Exception):
        for s in v4.slots_of(params):
            if s.id == sid:
                return s.profile
    return ""


# ------------------------------------------------------------------ the store

# Returns: The folder of the records (not created).
def _dir() -> Path:
    from harness.runtime import private_json

    return private_json.config_dir() / DIR_NAME


# Returns: The record file of id wid.
# Errors: KeyError for an id that is not a workflow id.
def _path(wid: str) -> Path:
    if not isinstance(wid, str) or not ID_RE.fullmatch(wid):
        raise KeyError(wid)
    return _dir() / f"{wid}.json"


# Returns: A new workflow id.
def new_id() -> str:
    return f"cw-{secrets.token_hex(5)}"


# Moves a record that cannot be read aside, as <file>.damaged-<local time> (0600).
# Returns: The new path, or None when it could not be moved.
def _set_aside(path: Path) -> Path | None:
    kept = path.with_name(f"{path.name}.damaged-{time.strftime('%Y%m%d-%H%M%S')}")
    try:
        shutil.move(str(path), str(kept))
        os.chmod(kept, 0o600)
    except OSError:
        return None
    return kept


# Reads every record. A file that is not JSON or not a record of this schema's shape is
# set aside (never loaded); a record of another schema is listed unsupported.
# Returns: {"workflows": {id: CustomWorkflow}, "unsupported": [{"id", "file", "name",
#   "message"}], "set_aside": [{"file", "message"}]}.
def listing() -> dict:
    out: dict = {"workflows": {}, "unsupported": [], "set_aside": []}
    root = _dir()
    try:
        files = sorted(p for p in root.iterdir() if p.is_file() and not p.is_symlink())
    except OSError:
        return out
    for f in files:
        if ".damaged-" in f.name:
            out["set_aside"].append({"file": f.name, "message": (
                "A saved workflow could not be read and was kept aside.")})
            continue
        if not (f.suffix == ".json" and ID_RE.fullmatch(f.stem)):
            continue
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            doc = None
        if isinstance(doc, dict) and doc.get("schema") != SCHEMA and "schema" in doc:
            out["unsupported"].append({"id": f.stem, "file": f.name,
                                       "name": str(doc.get("name") or f.stem)[:NAME_MAX],
                                       "message": "Made by an unsupported version."})
            continue
        try:
            rec = CustomWorkflow.model_validate(doc)
            if rec.id != f.stem:
                raise ValueError("id")
        except (ValidationError, ValueError, TypeError):
            kept = _set_aside(f)
            out["set_aside"].append({"file": kept.name if kept else f.name, "message": (
                "A saved workflow could not be read and was kept aside.")})
            continue
        out["workflows"][rec.id] = rec
    return out


# Returns: The record of id wid, or None (no such usable record).
def get(wid: str) -> CustomWorkflow | None:
    try:
        path = _path(wid)
        doc = json.loads(path.read_text(encoding="utf-8"))
        rec = CustomWorkflow.model_validate(doc)
    except (KeyError, OSError, ValueError, ValidationError):
        return None
    return rec if rec.id == wid else None


# Writes a record. Side effects: writes its file (0600, atomically).
def _write(rec: CustomWorkflow) -> None:
    from harness.runtime import private_json

    private_json.write_json(_path(rec.id), rec.dump())


# Returns: A history entry for rec: its version, time, sha256 and the record without
#   its history.
def _history_entry(rec: CustomWorkflow) -> dict:
    plain = {k: v for k, v in rec.dump().items() if k != "history"}
    sha = hashlib.sha256(json.dumps(plain, sort_keys=True, separators=(",", ":"))
                         .encode()).hexdigest()
    return {"version": rec.version, "saved_at": rec.saved_at, "sha256": sha, "record": plain}


# Returns: rec with fields changed, its version raised and the previous record first in
#   its history (the last HISTORY_KEEP kept).
def _next(rec: CustomWorkflow, **changes) -> CustomWorkflow:
    data = rec.dump()
    data.update(changes)
    data["version"] = rec.version + 1
    data["saved_at"] = time.time()
    data["history"] = ([_history_entry(rec)] + list(rec.history))[:HISTORY_KEEP]
    return CustomWorkflow.model_validate(data)


# A save refused by the validator; validation is its answer.
class WorkflowRefused(ValueError):
    # Stores the validator's answer.
    def __init__(self, validation: dict):
        self.validation = validation
        super().__init__(validation.get("summary") or "the workflow has problems")


# Returns: The body with the person's text trimmed (name, description, a whole workflow's
#   purpose, an agent step's assignment).
def _trimmed(body: WorkflowBody) -> dict:
    data = _data(body)
    data["name"] = data["name"].strip()
    data["description"] = data["description"].strip()
    for s in data["stages"]:
        for key in ("purpose", "assignment"):
            if isinstance(s.get(key), str):
                s[key] = s[key].strip()
    return data


# Checks a body for saving: validate() with nothing that blocks saving.
# Returns: The body's data, trimmed.
# Errors: WorkflowRefused with the validator's answer.
def _checked_body(record: Any, config, config_path) -> dict:
    found = validate(record, config=config, config_path=config_path)
    if not found["ok"]:
        raise WorkflowRefused(found)
    body, _ = parse(record)
    return _trimmed(body)


# Returns: The record as saving writes it (parsed, defaults filled, text trimmed): what
#   create() or update() keeps for it, so what a person approves is what is saved.
# Errors: CustomWorkflowError with the shape problems for a record that does not parse.
def normalized(record: Any) -> dict:
    body, problems = parse(record)
    if body is None:
        raise CustomWorkflowError(problems)
    return _trimmed(body)


# Saves a new workflow from an editable record, after validate() finds nothing that
# blocks saving.
# Returns: The CustomWorkflow (new id, version 1, enabled).
# Errors: WorkflowRefused.
# Side effects: writes its record.
def create(record: Any, *, config, config_path) -> CustomWorkflow:
    from harness.runtime import private_json

    data = _checked_body(record, config, config_path)
    now = time.time()
    with private_json.locked(LOCK_NAME):
        wid = new_id()
        while _path(wid).exists():
            wid = new_id()
        rec = CustomWorkflow.model_validate({**data, "schema": SCHEMA, "id": wid, "version": 1,
                                             "enabled": True, "created": now, "saved_at": now,
                                             "history": []})
        _write(rec)
    return rec


# Saves an edited workflow over record wid, after validate(); its id stays, its version
# rises and the previous record goes to its history.
# Returns: The new CustomWorkflow.
# Errors: KeyError for no such record; WorkflowRefused.
# Side effects: writes its record.
def update(wid: str, record: Any, *, config, config_path) -> CustomWorkflow:
    from harness.runtime import private_json

    data = _checked_body(record, config, config_path)
    with private_json.locked(LOCK_NAME):
        rec = get(wid)
        if rec is None:
            raise KeyError(wid)
        new = _next(rec, **data)
        _write(new)
    return new


# Renames record wid (its id stays; its version rises).
# Returns: The new CustomWorkflow.
# Errors: KeyError; WorkflowRefused for a name that is too short or long.
def rename_workflow(wid: str, name: Any) -> CustomWorkflow:
    from harness.runtime import private_json

    text = name.strip() if isinstance(name, str) else ""
    if not NAME_MIN <= len(text) <= NAME_MAX:
        raise WorkflowRefused(answer([_p(None, "name", f"Give the workflow a name of {NAME_MIN} "
                                                       f"to {NAME_MAX} characters.")], [], None))
    with private_json.locked(LOCK_NAME):
        rec = get(wid)
        if rec is None:
            raise KeyError(wid)
        new = _next(rec, name=text)
        _write(new)
    return new


# Turns record wid on or off (a disabled workflow is not offered for new tasks; runs
# that use it are not changed).
# Returns: The new CustomWorkflow.
# Errors: KeyError.
def set_enabled(wid: str, enabled: bool) -> CustomWorkflow:
    from harness.runtime import private_json

    with private_json.locked(LOCK_NAME):
        rec = get(wid)
        if rec is None:
            raise KeyError(wid)
        if rec.enabled is bool(enabled):
            return rec
        new = _next(rec, enabled=bool(enabled))
        _write(new)
    return new


# Copies record wid as a new workflow ("<name> copy", new id, version 1, no history).
# Returns: The new CustomWorkflow.
# Errors: KeyError.
def duplicate(wid: str) -> CustomWorkflow:
    from harness.runtime import private_json

    rec = get(wid)
    if rec is None:
        raise KeyError(wid)
    now = time.time()
    name = (rec.name[:NAME_MAX - 5].rstrip() + " copy")
    with private_json.locked(LOCK_NAME):
        nid = new_id()
        while _path(nid).exists():
            nid = new_id()
        new = CustomWorkflow.model_validate({**rec.body(), "name": name, "schema": SCHEMA,
                                             "id": nid, "version": 1, "enabled": True,
                                             "created": now, "saved_at": now, "history": []})
        _write(new)
    return new


# Deletes record wid (an unsupported one too). Runs that used it keep their own copy.
# Errors: KeyError when there is no such file.
def delete(wid: str) -> None:
    from harness.runtime import private_json

    path = _path(wid)
    with private_json.locked(LOCK_NAME):
        try:
            path.unlink()
        except FileNotFoundError:
            raise KeyError(wid) from None


# Returns: The names of the saved workflows that use agent id cid in any stage.
def users_of(cid: str) -> list[str]:
    out = []
    for rec in listing()["workflows"].values():
        if any((s.agent == cid) if isinstance(s, AgentStepIn) else cid in s.agents.values()
               for s in rec.stages):
            out.append(rec.name)
    return sorted(out)


# ------------------------------------------------------------------ views

# Returns: A record for the Workflows page: the record without its history, its stage
#   line, its state ("" usable, "disabled", "attention" with the reason), its problems
#   and its history's versions.
def view(rec: CustomWorkflow, *, config, config_path) -> dict:
    found = validate(rec.body(), config=config, config_path=config_path)
    state, reason = "", ""
    if not rec.enabled:
        state, reason = "disabled", "Disabled."
    elif not found["ok"]:
        state, reason = "attention", found["problems"][0]["message"]
    data = {k: v for k, v in rec.dump().items() if k != "history"}
    return {**data, "line": line_of(rec), "state": state, "reason": reason,
            "problems": found["problems"], "notes": found["notes"],
            "history": [{"version": h.get("version"), "saved_at": h.get("saved_at")}
                        for h in rec.history]}


# Returns: Every record's view, the unsupported ones (Delete only) and what was set aside.
def views(*, config, config_path) -> dict:
    got = listing()
    rows = [view(r, config=config, config_path=config_path)
            for r in sorted(got["workflows"].values(), key=lambda r: (r.name.lower(), r.id))]
    rows += [{"id": u["id"], "name": u["name"], "state": "unsupported", "reason": u["message"],
              "line": "", "problems": [], "notes": [], "history": [], "enabled": False}
             for u in got["unsupported"]]
    options: dict = {}
    with contextlib.suppress(Exception):
        options = step_options()
    return {"workflows": rows, "set_aside": got["set_aside"], "step_options": options}


# Returns: One line per enabled workflow that can be saved as it is, for the Task
#   Planner's WORKFLOWS section: '<id> "<name>": <stage line>. <description>'.
def planner_lines(*, config=None, config_path="") -> list[str]:
    out = []
    for rec in sorted(listing()["workflows"].values(), key=lambda r: r.name.lower()):
        if not rec.enabled:
            continue
        if config is not None and not validate(rec.body(), config=config,
                                               config_path=config_path)["ok"]:
            continue
        text = f'{rec.id} "{rec.name}": {line_of(rec)}.'
        if rec.description.strip():
            text += " " + " ".join(rec.description.split())[:DESCRIPTION_MAX]
        out.append(text)
    return out


# ------------------------------------------------------------------ import and export

FORMAT = "haskap-workflow"
FORMAT_VERSION = 1
MAX_FILE_BYTES = 256 * 1024
MAX_AGENTS = 16
_REF = re.compile(r"a[0-9]{1,3}")
_FILE_KEYS = frozenset({"format", "version", "workflow", "agents"})


# Returns: The file a workflow is exported as: its name, description, stages and Web
#   research and project context settings, and each custom agent it uses as a local ref
#   with only the agent's portable fields (harness.catalog.custom.export_fields). Never
#   an id, version, history, time, model chain, Web search mode, project-context
#   permission, allowance, request limit, search connection, path or run content.
# Errors: KeyError for no such workflow.
def export_workflow(wid: str) -> dict:
    rec = get(wid)
    if rec is None:
        raise KeyError(wid)
    refs: dict[str, str] = {}
    agents = []
    stages = []
    for s in rec.stages:
        if isinstance(s, AgentStepIn):
            st = s.model_dump(mode="json", by_alias=True)
            if s.agent.startswith("ca-"):
                if s.agent not in refs:
                    a = _agent(s.agent)
                    if a is None:
                        stages.append(st)
                        continue
                    refs[s.agent] = f"a{len(refs) + 1}"
                    agents.append({"ref": refs[s.agent], **_custom().export_fields(a)})
                st["agent"] = refs[s.agent]
            stages.append(st)
            continue
        named = {}
        for role, value in s.agents.items():
            if value.startswith("ca-"):
                if value not in refs:
                    a = _agent(value)
                    if a is None:
                        continue
                    refs[value] = f"a{len(refs) + 1}"
                    agents.append({"ref": refs[value], **_custom().export_fields(a)})
                named[role] = refs[value]
            else:
                named[role] = value
        st = {"workflow": s.workflow, "purpose": s.purpose, "agents": named}
        for k in ("builders", "rounds"):
            if getattr(s, k) is not None:
                st[k] = getattr(s, k)
        if s.loop_bounds:
            st["loop_bounds"] = dict(s.loop_bounds)
        stages.append(st)
    return {"format": FORMAT, "version": FORMAT_VERSION,
            "workflow": {"name": rec.name, "description": rec.description, "stages": stages,
                         "settings": {"web_research": rec.settings.web_research,
                                      "project_context": rec.settings.project_context}},
            "agents": agents}


# Returns: A file name for an export: the name in lowercase words joined by hyphens.
def file_name(name: str, kind: str = "workflow") -> str:
    words = re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")[:48] or kind
    return f"{words}.haskap-{kind}.json"


# Reads an import file without writing anything: its format and version, its size, its
# keys, each agent through the custom agents' own import check, the workflow's shape,
# and every agent ref resolving to an agent of the file or a built-in profile.
# Returns: {"ok", "problems": [str], "kind": "workflow"|"agent", "workflow": body dict,
#   "agents": [{"ref", "fields"}]} ("agent" files: harness.catalog.custom.parse_import's
#   answer with kind "agent").
def parse_import(doc: Any) -> dict:
    refuse = (lambda *why: {"ok": False, "problems": list(why), "kind": "", "workflow": None,
                            "agents": []})
    try:
        size = len(json.dumps(doc, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError):
        return refuse("The file is not JSON.")
    if size > MAX_FILE_BYTES:
        return refuse(f"The file is larger than {MAX_FILE_BYTES // 1024} KB.")
    if not isinstance(doc, dict):
        return refuse("The file is not a Haskap workflow or agent.")
    if doc.get("format") == "haskap-agent":
        got = _custom().parse_import(doc)
        return {**got, "kind": "agent",
                "problems": [p.get("message", str(p)) if isinstance(p, dict) else str(p)
                             for p in got.get("problems") or []]}
    if doc.get("format") != FORMAT:
        return refuse("The file is not a Haskap workflow or agent.")
    if doc.get("version") != FORMAT_VERSION:
        return refuse(f"This file has version {doc.get('version')!r}; this Haskap reads version "
                      f"{FORMAT_VERSION} only.")
    extra = sorted(set(doc) - _FILE_KEYS)
    if extra:
        return refuse(f"The file has fields Haskap does not read: {', '.join(extra)}.")
    raw_agents = doc.get("agents", [])
    if not isinstance(raw_agents, list) or len(raw_agents) > MAX_AGENTS:
        return refuse(f"Agents must be a list of at most {MAX_AGENTS}.")
    problems: list[str] = []
    agents = []
    seen: set[str] = set()
    taken = taken_names()
    for k, a in enumerate(raw_agents):
        if not isinstance(a, dict) or not isinstance(a.get("ref"), str) \
                or not _REF.fullmatch(a["ref"]) or a["ref"] in seen:
            problems.append(f"Agent {k + 1} needs its own ref (a1, a2 ...).")
            continue
        seen.add(a["ref"])
        fields = {x: v for x, v in a.items() if x != "ref"}
        if isinstance(fields.get("name"), str):
            # A name already used here: the copy gets the next free one ("Planner 2").
            fields["name"] = free_name(fields["name"], taken)
            taken.add(fields["name"].lower())
        got = _custom().parse_import({"format": "haskap-agent",
                                        "version": _custom().EXPORT_VERSION, "agent": fields})
        if not got.get("ok"):
            for p in got.get("problems") or []:
                msg = p.get("message", str(p)) if isinstance(p, dict) else str(p)
                problems.append(f"Agent {a['ref']}: {msg}")
            continue
        agents.append({"ref": a["ref"], "fields": fields, "parsed": got.get("agent") or {}})
    wf = doc.get("workflow")
    if not isinstance(wf, dict):
        return refuse("The file has no workflow.")
    body, shape = parse(wf)
    if body is None:
        problems += [line_for(p) for p in shape]
        return {"ok": False, "problems": problems, "kind": "workflow", "workflow": None,
                "agents": agents}
    for i, s in enumerate(body.stages):
        for value in ([s.agent] if isinstance(s, AgentStepIn) else s.agents.values()):
            if value.startswith("ca-"):
                problems.append(f"Stage {i + 1}: {value} is an agent of another computer; "
                                "export the workflow with its agents.")
            elif _REF.fullmatch(value) and value not in seen:
                problems.append(f"Stage {i + 1}: the file has no agent {value}.")
    return {"ok": not problems, "problems": problems, "kind": "workflow",
            "workflow": _data(body), "agents": agents}


# Returns: The agent names in use here, in lower case: the custom agents' and the built-in
#   profiles'.
def taken_names() -> set[str]:
    from harness.runtime import agent_profiles as ap

    out = {d.name.lower() for d in ap.BY_ID.values()}
    with contextlib.suppress(Exception):
        out |= {a.name.lower() for a in _custom().listing()["agents"].values()}
    return out


# Returns: name when it is not taken, else "name 2", "name 3" ... (cut to fit NAME_MAX).
def free_name(name: str, taken: set[str]) -> str:
    if name.lower() not in taken:
        return name
    for n in range(2, 1000):
        cand = f"{name[:NAME_MAX - len(str(n)) - 1].rstrip()} {n}"
        if cand.lower() not in taken:
            return cand
    return name


# Returns: A problem as one line, its stage first ("Stage 2: ...").
def line_for(p: dict) -> str:
    return (f"Stage {p['stage'] + 1}: " if p.get("stage") is not None else "") + p["message"]


# Returns: The import preview: kind, name, each agent with what it can do, and lines
#   on what the import gives (no model, Web search Off, project context Off).
def preview(parsed: dict) -> dict:
    from harness.catalog.enforcement import CAPABILITIES_SELECTABLE as caps

    agents = []
    for a in parsed.get("agents") or []:
        f = a.get("parsed") or a["fields"]
        can = [caps[c].label for c in f.get("capabilities") or () if c in caps]
        tpl = str(f.get("template") or "")
        agents.append({"name": f.get("name", ""),
                       "template_name": agent_name(tpl) if tpl else "", "can": can})
    wf = parsed.get("workflow") or {}
    lines = []
    if wf:
        lines.append(line_of(wf))
    if agents:
        lines.append("Imported agents get no model, Web search Off, project context Off, and "
                     "no Web access, and Downloads set to Package registries.")
    lines.append("Nothing runs until you start a task with it.")
    return {"kind": parsed.get("kind") or "workflow", "name": wf.get("name", ""),
            "agents": agents, "lines": lines}


# Imports a workflow file: parse_import(), then each agent through the custom agents'
# own import (new id, version 1, no model chain, Web search Off, project context off),
# the workflow's refs replaced by those ids, the whole validator run, and the workflow
# saved (new id, version 1). When the workflow is refused, the agents made for it are
# removed again: nothing is kept from a refused import.
# Returns: (the CustomWorkflow, the new agent ids).
# Errors: WorkflowRefused (its validation, or a problems-only answer for a file refused).
# Side effects: writes agent and workflow records.
def import_workflow(doc: Any, *, config, config_path) -> tuple[CustomWorkflow, list[str]]:
    parsed = parse_import(doc)
    if not parsed["ok"] or parsed.get("kind") != "workflow":
        raise WorkflowRefused(answer([_p(None, "file", x) for x in parsed["problems"]
                                      or ["The file is not a Haskap workflow."]], [], None))
    made: dict[str, str] = {}
    try:
        for a in parsed["agents"]:
            agent = _custom().import_agent({"format": "haskap-agent",
                                            "version": _custom().EXPORT_VERSION,
                                            "agent": a["fields"]})
            made[a["ref"]] = agent.id
        wf = copy.deepcopy(parsed["workflow"])
        for s in wf["stages"]:
            if _stage_type(s) == "agent":
                s["agent"] = made.get(s.get("agent"), s.get("agent"))
                continue
            s["agents"] = {k: made.get(v, v) for k, v in s["agents"].items()}
        return create(wf, config=config, config_path=config_path), list(made.values())
    except BaseException:
        for cid in made.values():
            with contextlib.suppress(Exception):
                _custom().delete(cid)
        raise
