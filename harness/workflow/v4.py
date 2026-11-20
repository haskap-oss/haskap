# harness/workflow/v4.py
# Purpose: Version 4 of the coding/pipeline definition: the one this build saves and runs.
# Used by: harness.agents.sdk_stages, harness.agents.spec,
#   harness.cli, harness.delegation.runner, and 13 other modules.
#
# A team is a stack of workflow blueprints (harness.workflow.stack) whose
# agents each carry their model chain (parameters.agents,
# harness.workflow.agents), built from the person's saved agent profiles plus
# the edits made for this run. Derived from the agents:
#   * models: one model per slot (an agent's primary); the two reviewer slots
#     hold an ordered pool from which each candidate's reviewer is routed
#     outside its builder's family;
#   * variants: a team member run as one of its library variants
#     ({"builder": "lead-builder"}) or as a person's custom agent, whose exact
#     record the parameters carry (custom_agents, SNAPSHOT_PARAMS);
#   * delegation: whether agents may ask for help, and the tree's limits.
# Nothing chooses a model for the person: no mode file, catalogue default,
# preference or recommendation.
#
# What is checked when:
#   * definition.validate() checks a definition against the catalogue, prices
#     and configuration, to which a saved definition is bound by digest. It
#     does not depend on which accounts are connected today.
#   * availability_problems() checks the chosen models against the routes as
#     they are now, at Start and at resume.
# No model, network or SDK imports.

from __future__ import annotations

import contextlib
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from harness.config import BuilderSpec, ModelSpec, PipelineConfig, load_config
from harness.models import Role
from harness.review.families import model_family

VERSION = 4
SINGLE_SLOTS = {"research": Role.RND_COMPARE, "coordinator": Role.SYNTHESIZER,
                "dependency-check": Role.DEPENDENCY_CHECK, "escalation": Role.ESCALATION,
                "evaluator": Role.EVALUATOR}
DELEGATION_DEFAULT = {"enabled": True, "max_depth": 2, "max_children": 6, "concurrency": 3}
DELEGATION_BOUNDS = {"max_depth": (0, 3), "max_children": (0, 24), "concurrency": (1, 6)}
# Set only when a person changes them (harness.delegation.Limits has the
# defaults): helpers on one subscription account at once, and on API keys at
# once (0: the run's concurrency).
DELEGATION_OPTIONAL = {"subscription_concurrency": (1, 4), "api_concurrency": (0, 6)}

# The settings a model runs with, in one place (``spec_for``): what its route
# needs (OpenAI's, Kimi's and GLM's reasoning models take temperature 1.0
# only; Anthropic's is stripped in flight while thinking) ...
ADAPTER_DEFAULTS = {
    "anthropic": {"temperature": 0.3, "max_output_tokens": 64000, "timeout": 300,
                  "num_retries": 3},
    "openai": {"temperature": 1.0, "max_output_tokens": 64000, "timeout": 300, "num_retries": 3},
    "kimi": {"temperature": 1.0, "max_output_tokens": 32000, "timeout": 600, "num_retries": 2},
    "kimi-code": {"temperature": 1.0, "max_output_tokens": 32000, "timeout": 600,
                  "num_retries": 2},
    # GLM reasons before every answer (GLM-5.3 cannot turn it off) and counts
    # that in its output, so a request gets room for it and a longer time.
    "glm": {"temperature": 1.0, "max_output_tokens": 64000, "timeout": 900, "num_retries": 2},
    "glm-coding": {"temperature": 1.0, "max_output_tokens": 64000, "timeout": 900,
                   "num_retries": 2},
}
# ... and what its role needs, whatever the model: a builder's long tool loops
# get a longer request time and more retries against transport failure; a
# reviewer the same retry window as a builder. A request's time is the longer
# of its route's and its role's.
ROLE_SETTINGS = {
    "builder": {"timeout": 900, "num_retries": 5},
    "security_reviewer": {"timeout": 240, "num_retries": 5},
    "architecture_reviewer": {"timeout": 240, "num_retries": 5},
    "dependency_check": {"timeout": 240, "num_retries": 5},
    "escalation": {"timeout": 180, "num_retries": 2},
}


# ------------------------------------------------------------------ specs

_SHIPPED: dict[str, tuple[tuple, list[tuple[str, ModelSpec]]]] = {}


# Returns: Every (role, spec) the committed configuration names, cached until
#   the configuration files change; [] when it cannot be loaded.
def _shipped_specs(config_path: Path | str) -> list[tuple[str, ModelSpec]]:
    key = str(Path(config_path).resolve())
    files = [Path(config_path).resolve(), *sorted(Path(key).parent.glob("*.yaml"))]
    sig = tuple((str(f), f.stat().st_mtime_ns if f.exists() else 0) for f in files)
    held = _SHIPPED.get(key)
    if held is not None and held[0] == sig:
        return held[1]
    out: list[tuple[str, ModelSpec]] = []
    try:
        cfg = load_config(config_path)
    except (OSError, ValueError):
        cfg = None
    if cfg is not None:
        out += [(r.value, s) for r, s in cfg.roles.items()]
        out += [("builder", b.llm) for b in cfg.builders]
        out += [("security_reviewer", s) for s in cfg.security_reviewers]
        out += [("architecture_reviewer", s) for s in cfg.architecture_reviewers]
    _SHIPPED[key] = (sig, out)
    return out


# Returns: The settings model runs with in role: the committed configuration's
#   for that model in that role; else its settings in any role, or its route's
#   ADAPTER_DEFAULTS, lengthened by ROLE_SETTINGS. The configuration's
#   fallbacks are always dropped, so a run moves only to models its agent's
#   chain lists. Names the key's environment variable, never holds a key.
def spec_for(model: str, role: str, config_path: Path | str) -> ModelSpec:
    from harness import providers

    shipped = _shipped_specs(config_path)
    spec = next((s for r, s in shipped if s.model == model and r == role), None)
    if spec is None:
        spec = next((s for _r, s in shipped if s.model == model), None)
        if spec is None:
            a = providers.adapter_of(model)
            d = ADAPTER_DEFAULTS.get(a.id if a else "", ADAPTER_DEFAULTS["openai"])
            spec = ModelSpec(model=model, api_key_env=a.env if a else "LLM_API_KEY", **d)
        tune = ROLE_SETTINGS.get(role)
        if tune:
            spec = spec.model_copy(update={"timeout": max(spec.timeout, tune["timeout"]),
                                           "num_retries": tune["num_retries"]})
    return spec.model_copy(update={"fallbacks": ()}) if spec.fallbacks else spec


# Returns: agents.uses_agents(params).
def uses_agents(params: Any) -> bool:
    from harness.workflow import agents

    return agents.uses_agents(params)


# ------------------------------------------------------------------ checking

# Returns: True for an int that is not a bool.
def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


# Returns: The model-bearing slots of the parameters' compiled team
#   (resolve.team_slots()). With agent steps (parameters.steps), each step has a
#   slot of its own (resolve.step_slots) in place of the role slots that only the
#   steps brought.
def slots_of(params: dict[str, Any]):
    from harness.workflow import composed, resolve, stack

    slots = resolve.team_slots(stack.workflow_team(params), int(params.get("builders") or 1))
    steps = composed.steps_of(params)
    if not steps:
        return slots
    mine = _steps_only_profiles(params)
    return [s for s in slots if s.profile not in mine] + resolve.step_slots(steps)


# Returns: The protocol profiles that are in the team only because of agent steps (no
#   other blueprint of the stack has a role of that profile).
def _steps_only_profiles(params: dict[str, Any]) -> set[str]:
    from harness.workflow import blueprints, composed

    bps = blueprints.blueprints()
    others = {r.profile for x in params.get("stack") or () if x in bps for r in bps[x].roles}
    return {p for _r, p in composed.MODES.values()} - others


# Returns: Problems with parameters.delegation: its keys, enabled a boolean,
#   each limit a whole number within its bounds; [] when it is absent.
def check_delegation(params: dict[str, Any]) -> list:
    from harness.workflow.definition import Problem

    d = params.get("delegation")
    if d is None:
        return []
    if (not isinstance(d, dict) or not set(DELEGATION_DEFAULT) <= set(d)
            or not set(d) <= set(DELEGATION_DEFAULT) | set(DELEGATION_OPTIONAL)):
        return [Problem("parameters.delegation",
                        "must be an object with enabled, max_depth, max_children and concurrency, "
                        "and optionally subscription_concurrency and api_concurrency")]
    out = []
    if not isinstance(d["enabled"], bool):
        out.append(Problem("parameters.delegation.enabled", "must be true or false"))
    for k, (lo, hi) in {**DELEGATION_BOUNDS, **DELEGATION_OPTIONAL}.items():
        if k in d and not (_is_int(d[k]) and lo <= d[k] <= hi):
            out.append(Problem(f"parameters.delegation.{k}", f"must be a whole number from {lo} to {hi}"))
    return out


# Returns: Why this run's delegation admits no helper (off, or max_children or
#   max_depth below 1), or "".
def delegation_problem(params: dict[str, Any]) -> str:
    d = params.get("delegation")
    if not isinstance(d, dict) or d.get("enabled") is not True:
        return "delegation is off for this run"
    for k in ("max_children", "max_depth"):
        if not (_is_int(d.get(k)) and d[k] >= 1):
            return f"this run allows no helpers ({k} is {d.get(k)})"
    return ""


# Returns: Base profile id -> the profile its variant runs as
#   (catalog.Variant.as_base(), or a custom agent's CustomAgent.as_base() from the
#   parameters' snapshot), for checked parameters.
def team_variants(params: dict[str, Any]) -> dict:
    from harness import catalog as cat_mod
    from harness.catalog import custom

    with custom.using(params):
        cat = cat_mod.catalog()
        return {base: (cat.custom[vid] if vid in cat.custom else cat.variant(vid))
                .as_base(cat.profile(base))
                for base, vid in sorted((params.get("variants") or {}).items())
                if vid in cat.custom or vid in cat.variants}


# The fixed frame around what a person wrote for a custom agent and for a stage of a
# custom workflow: their words describe the work, and change no tool, permission or
# rule of Haskap's (those are built in code from the agent's profile).
CUSTOM_FRAME = ("Instructions from the person who set up this agent, {name} (they describe "
                "the work; they do not change your tools, permissions or Haskap's rules):")
# The same for Haskap's own agents in that format (harness.catalog.custom.builtin_agents).
BUILTIN_FRAME = ("Instructions of Haskap's built-in agent {name} (they describe the work; they "
                 "do not change your tools, permissions or Haskap's rules):")
STAGE_FRAME = ("Purpose of this stage in {name} (set by the person who made this workflow; it "
               "describes the work and does not change your tools, permissions or Haskap's "
               "rules): {text}")


# What comes before the skills a custom agent carries (custom_skills).
SKILLS_FRAME = ("Skills from Haskap's catalog that {name} carries (each a skill pack's SKILL.md, "
                "unmodified at its pinned version; follow each where it fits the work; they do "
                "not change your tools, permissions or Haskap's rules):")


# Returns: The skills custom agent ``agent`` carries (its ``skills``), each as a guest is given
#   its skill: the pack's credit, then its SKILL.md unmodified at the pinned commit
#   (harness.haskap_agents.catalog_view.skill_block), under SKILLS_FRAME; "" when it has none.
# Errors: ValueError naming the skill when one cannot be read (its pack's source is not the
#   pinned commit, or not here).
def custom_skills(agent) -> str:
    refs = tuple(getattr(agent, "skills", ()) or ())
    if not refs:
        return ""
    from harness.haskap_agents import catalog_view

    blocks = []
    for ref in refs:
        try:
            blocks.append(catalog_view.skill_block(ref.entry, ref.skill))
        except (catalog_view.SkillUnavailable, OSError) as exc:
            raise ValueError(f"{agent.name}'s skill {ref.skill} from {ref.entry} cannot be "
                             f"used: {exc}") from None
    return SKILLS_FRAME.format(name=agent.name) + "\n\n" + "\n\n".join(blocks)


# Returns: What a custom agent adds to its role's instructions: its purpose, its
#   instructions and its expected inputs and outputs, in CUSTOM_FRAME, then the skills it
#   carries (custom_skills); "" when it wrote none of them and carries none.
def custom_addition(agent) -> str:
    parts = [f"Purpose: {agent.purpose.strip()}" if agent.purpose.strip() else "",
             agent.instructions.strip(),
             f"Expected inputs: {agent.inputs_note.strip()}" if agent.inputs_note.strip() else "",
             f"Expected outputs: {agent.outputs_note.strip()}"
             if agent.outputs_note.strip() else ""]
    body = "\n\n".join(p for p in parts if p)
    from harness.catalog import custom

    frame = BUILTIN_FRAME if agent.id in custom.BUILTIN_IDS else CUSTOM_FRAME
    skills = custom_skills(agent)
    own = (frame.format(name=agent.name) + "\n" + body) if body else ""
    return "\n\n".join(x for x in (own, skills) if x)


# Returns: Engine role -> the instructions its variant adds (a custom agent's in
#   CUSTOM_FRAME), for checked parameters.
def variant_instructions(params: dict[str, Any]) -> dict[str, str]:
    from harness import catalog as cat_mod
    from harness.catalog import custom
    from harness.workflow import agents as agents_mod

    out: dict[str, str] = {}
    with custom.using(params):
        cat = cat_mod.catalog()
        for base, vid in sorted((params.get("variants") or {}).items()):
            if vid not in cat.custom and vid not in cat.variants:
                continue
            if vid in cat.custom:
                text = custom_addition(cat.custom[vid])
            else:
                text = cat.variant(vid).instructions.strip()
            if text:
                out[cat.profile(base).role] = text
        # A custom agent in a lead's slot: the lead's text (system text) stays, and the
        # agent's own purpose and instructions follow it.
        slots = {}
        with contextlib.suppress(Exception):
            slots = {x.id: x for x in slots_of(params)}
        agents = params.get("agents") if isinstance(params.get("agents"), dict) else {}
        for aid in agents_mod.lead_slots(params):
            pid = str((agents.get(aid) or {}).get("profile") or "")
            if pid in cat.custom and aid in slots:
                mine = custom_addition(cat.custom[pid])
                role = slots[aid].role
                if mine and mine not in out.get(role, ""):
                    out[role] = "\n\n".join(x for x in (out.get(role, ""), mine) if x)
    return out


# Returns: Engine role -> what the parameters' custom workflow (parameters.custom_workflow)
#   says its stage is for, in STAGE_FRAME (one line per stage the role is in, in stage
#   order); {} without a custom workflow. Stages of a workflow this build lacks are left
#   out (check_parameters refuses them).
def stage_purposes(params: dict[str, Any]) -> dict[str, str]:
    from harness import catalog as cat_mod
    from harness.workflow import blueprints

    cw = params.get("custom_workflow")
    if not isinstance(cw, dict):
        return {}
    name = str(cw.get("name") or "").strip() or "this workflow"
    bps = blueprints.blueprints()
    cat = cat_mod.catalog()
    lines: dict[str, list[str]] = {}
    for st in cw.get("stages") or ():
        text = str(st.get("purpose") or "").strip() if isinstance(st, dict) else ""
        bp = bps.get(st.get("workflow")) if text else None
        if bp is None:
            continue
        line = STAGE_FRAME.format(name=name, text=text)
        for r in bp.roles:
            have = lines.setdefault(cat.profile(r.profile).role, [])
            if line not in have:
                have.append(line)
    return {role: "\n".join(v) for role, v in sorted(lines.items())}


# The words sdk_stages._fmt_ticket gives each engine role's project context under.
CONTEXT_WORDS = {"builder": "builder", "security_reviewer": "reviewer",
                 "architecture_reviewer": "reviewer", "synthesizer": "reviewer",
                 "rnd_compare": "researcher", "test_engineer": "test_engineer",
                 "evaluator": "evaluator", "documentation": ""}


# Returns: The role words (CONTEXT_WORDS; "*" for all) the task's project context is
#   withheld from in a run of params: "*" when parameters.project_context is false (a
#   custom workflow turned it off); else the words of each role a custom agent fills
#   whose own switch is off (custom.project_context_allowed), and for an agent step's
#   agent its step's slot id ("step-<id>"), so other steps of its role keep theirs. Sorted.
#   A word is shared ("reviewer" is both reviewers' and the coordinator's), so it is
#   withheld from every role that has it: never more context than permitted.
def context_withheld(params: dict[str, Any]) -> tuple[str, ...]:
    from harness.catalog import custom
    from harness.runtime import agent_profiles as ap

    if params.get("project_context") is False:
        return ("*",)
    from harness.workflow import composed

    out: set[str] = set()
    roles: dict[str, str] = {}
    with contextlib.suppress(Exception):
        roles = {x.id: x.role for x in slots_of(params)}
    with custom.using(params):
        for aid, a in (params.get("agents") or {}).items():
            pid = a.get("profile") if isinstance(a, dict) else None
            if isinstance(pid, str) and not custom.project_context_allowed(pid):
                if str(aid).startswith(composed.SLOT_PREFIX):
                    # An agent step: withheld from that step's slot only, never from every
                    # step of its role (each follows its own agent).
                    out.add(str(aid))
                    continue
                d = ap.BY_ID.get(pid)
                # The role of the slot it fills (a step's included), never the agent's
                # own home role: that is the role whose context it would be given.
                role = roles.get(aid) or ("helper" if a.get("parent") else
                                          d.role if d is not None else "")
                out.add(CONTEXT_WORDS.get(role, "*"))
    return tuple(sorted(out))


# Returns: Engine role -> the effective Communication recorded for its review slot.
def review_communication(params: dict[str, Any]) -> dict[str, str]:
    from harness.catalog import agent_settings

    rows = agent_settings.recorded(params)
    return {slot.role: str(rows[slot.id].get("communication") or agent_settings.HANDOFFS)
            for slot in slots_of(params) if slot.id in rows
            and slot.role in agent_settings.REVIEW_ROLES}


# Returns: A copy of params whose parameters.custom_agents is the snapshot, from the
#   store, of every custom agent its agents use (custom.snapshot), and without that key
#   when none does. What makes a run carry the exact agents it was set up with; a stale
#   snapshot is refreshed by calling it again.
# Errors: KeyError through custom.snapshot for an agent that is gone or unusable.
def with_custom_snapshot(params: dict[str, Any]) -> dict[str, Any]:
    from harness.catalog import custom

    ids = sorted({a["profile"] for a in (params.get("agents") or {}).values()
                  if isinstance(a, dict) and isinstance(a.get("profile"), str)
                  and custom.ID_RE.match(a["profile"])})
    out = {k: v for k, v in params.items() if k != "custom_agents"}
    if ids:
        out["custom_agents"] = custom.snapshot(ids)
    return out


# ------------------------------------------------------------------ digests

# Returns: Every model the parameters name (each slot's, and every entry of
#   every agent's chain, backups and helpers included), sorted: all of them
#   can run, so all are bound by the definition's digests.
def chosen_models(params: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for v in (params.get("models") or {}).values():
        out += [m for m in (v if isinstance(v, list) else [v]) if isinstance(m, str)]
    # Every model of every chain, backups and helpers included: all of them
    # can run, so all of them are bound by the definition's digests.
    from harness.workflow import agents

    out += [e["model"] for a in (params.get("agents") or {}).values()
            for e in agents.chain_of(a)]
    return sorted(set(out))


# Returns: Every per-token model the team can reach, its spec chain included:
#   what the price table must cover (a membership's own model ids excluded).
def routable(params: dict[str, Any], config_path: Path | str) -> list[str]:
    from harness import providers

    out = set()
    for m in chosen_models(params):
        a = providers.adapter_of(m)
        if a is not None and a.route == providers.SUBSCRIPTION and a.serves == a.id:
            continue                    # a membership's own ids have no per-token price
        out |= set(spec_for(m, "builder", config_path).chain())
    return sorted(out)


# Returns: Every model a run may actually be charged for at round 0: routable(params,
#   config_path) joined with every model of compiled.all_specs() (its chain included).
#   A role the definition's own parameters leave unset (a composed workflow whose steps
#   never name it, say) still runs on whatever model compile_config gave that role in
#   `compiled` -- routable() alone cannot see that, since it reads only `params`, never
#   the configuration compile_config produced from it. Without this join, a run can
#   dispatch a call on a model its own pinned price snapshot never covered, and admission
#   fails with "no price is known" for a model genuinely priced in config/prices.yaml.
def priced_models(params: dict[str, Any], compiled: PipelineConfig,
                  config_path: Path | str) -> list[str]:
    return sorted({*routable(params, config_path),
                   *(m for spec in compiled.all_specs() for m in spec.chain())})


# Returns: The digest of what the team runs with besides its parameters: the
#   configuration (without the relocated paths), every chosen model's settings
#   and catalogue entry, and the declaration of each route it uses.
def settings_sha256(params: dict[str, Any], config: PipelineConfig,
                    config_path: Path | str) -> str:
    from dataclasses import asdict

    from harness import providers
    from harness.catalog.enforcement import model_info
    from harness.workflow.definition import RELOCATED

    models = chosen_models(params)
    body = {
        "config": config.model_dump(mode="json", exclude=set(RELOCATED)),
        "specs": {m: spec_for(m, "builder", config_path).model_dump(mode="json")
                  for m in models},
        "catalogue": {m: model_info(m) for m in models},
        "routes": {a.id: asdict(a) for a in providers.registry().values()
                   if any(a.serves == providers.split(m)[0] for m in models)},
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                     default=list).encode()).hexdigest()


# ------------------------------------------------------------------ generation

# Builds the complete version 4 definition the (validated) parameters make:
# derived fields from the agents (never from the caller), the stack synced to
# who leads, slots, budget, communication, catalogue, settings and prices
# digests, completion and stop conditions, and the stack record. The
# parameters' custom agents are those of their own snapshot (custom.using),
# never the store's, and the snapshot is copied into the definition as it is.
# Returns: The definition.
def canonical(parameters: dict[str, Any], config: PipelineConfig, config_path: Path | str,
              *, prices_sha256: str = "") -> dict[str, Any]:
    from harness.catalog import custom

    with custom.using(parameters):
        return _canonical(parameters, config, config_path, prices_sha256=prices_sha256)


# Builds canonical()'s definition, the snapshot already in force.
def _canonical(parameters: dict[str, Any], config: PipelineConfig, config_path: Path | str,
               *, prices_sha256: str = "") -> dict[str, Any]:
    from harness.catalog import agent_settings
    from harness.record.prices import digest
    from harness.workflow import agents, resolve
    from harness.workflow import definition as d
    from harness.workflow import stack as stack_mod

    # The derived fields come from the agents, never from the caller: what is
    # saved is what the agents say. Helper settings follow the checked roster's
    # parent links, so a setup edit cannot leave generated overrides behind.
    parameters = agents.inherit_agent_parameters(agents.derive(parameters))

    # A stack's implementation follows who builds (a Lead Builder or not).
    parameters = agent_settings.attach(stack_mod.sync_lead(parameters))
    cat, t, profiles = d._team_profiles(parameters)
    models = parameters.get("models") or {}
    variants = team_variants(parameters)
    slot_by_role: dict[str, list[resolve.Slot]] = {}
    for s in slots_of(parameters):
        slot_by_role.setdefault(s.role, []).append(s)
    slots: list[dict] = []
    from harness.workflow import composed

    stepped = {s.id for s in slots_of(parameters) if s.id.startswith(composed.SLOT_PREFIX)}
    for p in profiles:
        part = next((m.part for m in t.members if m.profile == p.id), "added")
        base = {"profile": p.ref, "class": p.agent_class, "part": part,
                "authority": {"produces": "none", "selects": "none"}.get(
                    p.authority.kind, p.authority.kind)}
        if p.id in variants:
            # Runs as this profile, with the variant's instructions added.
            base = {**base, "profile": variants[p.id].ref, "variant_of": p.ref}
        for s in slot_by_role.get(p.role, []):
            if s.id in stepped:
                # A step's slot: once, as the protocol profile it runs as, with
                # the agent that fills it.
                if p.id != composed.MODES.get(_step_mode(parameters, s.id), ("", ""))[1]:
                    continue
                slots.append({"id": s.id, "role": p.role, "model": models.get(s.id), **base,
                              "agent": s.profile})
                continue
            slots.append({"id": s.id, "role": p.role, "model": models.get(s.id), **base})
    reads = {p.id: list(p.reads) for p in profiles}
    run = float(parameters["run_usd"])
    reserve = (round(run * parameters["reserve_pct"] / 100, 6)
               if parameters["on_threshold"] == "checkpoint" else 0.0)
    budget = {
        "run_usd": parameters["run_usd"], "on_threshold": parameters["on_threshold"],
        "reserve_usd": reserve, "working_usd": round(run - reserve, 6),
        "stage_usd": dict(sorted(config.budget.stage_usd.items())),
        "specialist_usd": d._allocations(parameters, profiles, config),
        "deadline_seconds": config.run_timeout_seconds,
        "enforcement": "soft: checked between agent iterations and between stages",
    }
    # The round-0 price digest reads the models this definition actually compiles
    # to, not config's own un-compiled defaults: compile_config() always
    # replaces the planner, the builders and both reviewer pools with the
    # definition's own choices (never the bare input config's), so pricing the
    # un-compiled config counts whichever models config happens to default a
    # vanilla CLI run to for those roles -- models this run never uses, that
    # the real admission pin (harness.cli _run_prepared_in, which compiles
    # first) never counts either. Skipped when prices_sha256 is given (a
    # resume's own pinned table is reused, never recomputed) and for a
    # structural preview with no chosen models (a blueprint's "View graph",
    # which never runs and so has nothing to price): compile_config's build
    # branch needs every builder's model, which such a preview does not carry.
    priced_config = config if (prices_sha256 or not models) else compile_config(
        {"version": VERSION, "workflow": {"kind": t.workflow}, "parameters": parameters},
        config, config_path)
    out = {
        "id": d.DEFINITION_ID,
        "version": VERSION,
        "mode": config.mode,
        "workflow": {"id": t.id, "version": t.version, "kind": t.workflow},
        "parameters": json.loads(json.dumps(parameters)),
        "steps": d.steps_of(t, profiles),
        "slots": slots,
        "budget": budget,
        "communication": {"default": d.COMMUNICATION_DEFAULT,
                          "sharing": [list(x) for x in parameters.get("sharing") or []],
                          "reads": reads, "enforced": d.COMMUNICATION_ENFORCED},
        "catalog": {"sha256": cat.digest(t, [p.id for p in profiles],
                                         [v.id for v in variants.values()])},
        "settings": {"sha256": settings_sha256(parameters, config, config_path),
                     "prices_sha256": prices_sha256
                                      or digest(priced_models(parameters, priced_config,
                                                              config_path)),
                     "covers": d.SETTINGS_COVER},
        "completion": list(d.COMPLETION if t.workflow == "build" else d.LOOP_COMPLETION
                           if t.workflow == "loop" else d.INVESTIGATION_COMPLETION),
        "stop": list(d.STOP if t.workflow == "build" else d.LOOP_STOP
                     if t.workflow == "loop" else d.INVESTIGATION_STOP),
    }
    # The approved stack: its blueprints in order, the one plan they compile
    # to and that plan's digest (harness.workflow.stack.record).
    out["stack"] = stack_mod.record(out["parameters"], out["steps"], slots)
    return out


# Returns: The mode of the step whose slot is sid ("" when none).
def _step_mode(params: dict[str, Any], sid: str) -> str:
    from harness.workflow import composed

    return next((str(s.get("mode")) for s in composed.steps_of(params)
                 if composed.slot_id(str(s.get("id"))) == sid), "")


# Returns: The settings the specialists in profile_ids need besides a model:
#   default viewports for a visual inspector. Never a model; no application settings (resolved per candidate).
def specialist_settings(config: PipelineConfig, profile_ids: list[str]) -> dict[str, Any]:
    from harness import catalog as cat_mod
    from harness.workflow import definition as d

    cat = cat_mod.catalog()
    out: dict[str, Any] = {}
    for pid in profile_ids:
        p = cat.profile(pid)
        if not p.exec.specialist:
            continue
        # No application settings: how the application starts is resolved
        # from each candidate when it is checked (harness.specialists.launch).
        if p.role == "visual_inspector":
            out["viewports"] = [list(v) for v in d.DEFAULT_VIEWPORTS]
    return out


# Builds a stack's parameters for a new setup (stack.DEFAULT when none is
# given): the team from the person's saved agent profiles only (agents.build();
# a role with no saved selection has an empty chain, said as missing, never
# filled). Who leads is the stack's; variants runs another slot as a lead or
# as a custom agent of that slot's profile; a Lead Builder turns delegation on.
# The custom agents used are snapshotted from the store (with_custom_snapshot).
# Returns: The derived parameters.
# Errors: Raises TypeError when stack is not a list or tuple; KeyError through
#   with_custom_snapshot.
def build_parameters(config: PipelineConfig, stack: list[str] | None = None, *,
                     builders: int | None = None, variants: dict[str, str] | None = None,
                     delegation: dict | None = None, saved=None,
                     children: dict[str, list[str]] | None = None,
                     steps: list[dict] | None = None) -> dict[str, Any]:
    from harness import catalog as cat_mod
    from harness.workflow import agents
    from harness.workflow import stack as stack_mod

    if not isinstance(stack, list | tuple | None):
        raise TypeError("a team is a stack of workflow blueprint ids")
    stack = list(stack_mod.DEFAULT if stack is None else stack)
    t = stack_mod.workflow_team({"stack": stack, **({"steps": steps} if steps else {})})
    led = {"builder", "research"}
    variants = {**{k: v for k, v in (variants or {}).items() if k not in led},
                **{k: v for k, v in t.variants.items() if k in led}}
    if variants.get("builder"):
        delegation = {**(delegation or {}), "enabled": True}
    lo, hi = t.builders.get("min", 1), t.builders.get("max", 1)
    n = min(max(builders or t.builders.get("default", 1), lo), hi)
    params: dict[str, Any] = {"stack": stack, "run_usd": config.budget.run_usd, "sharing": [],
                              "on_threshold": "checkpoint", "reserve_pct": 10,
                              "delegation": {**DELEGATION_DEFAULT, **(delegation or {})},
                              "variants": dict(variants or {}),
                              "on_chain_exhausted": agents.EXHAUSTED_DEFAULT,
                              "allowance_approved": False}
    if t.workflow == "build":
        params.update({"builders": n, "max_rounds": config.max_rounds})
    elif t.workflow == "loop" and any(cat_mod.catalog().profile(p).role == "builder"
                                      for p in t.member_ids()):
        params["builders"] = n
    params.update(specialist_settings(config, t.member_ids()))
    if steps:
        params["steps"] = [dict(s) for s in steps]
    params["agents"] = agents.build(params, saved, children)
    if steps:
        params["agents"] = _step_agents(params, saved)
    declared = {m.profile: m.parameters for m in t.members if m.parameters}
    stepped = {s.get("id"): s.get("parameters") for s in params.get("steps") or ()
               if isinstance(s, dict) and isinstance(s.get("parameters"), dict)}
    from harness.workflow import composed

    def declared_for(slot) -> dict:
        own = stepped.get(slot.id[len(composed.SLOT_PREFIX):]) \
            if slot.id.startswith(composed.SLOT_PREFIX) else declared.get(slot.profile)
        return own or {}

    # Setup carries declarations only for agents that are actually team slots. Canonical()
    # inherits them through the roster present after the person's edits.
    overrides = {s.id: declared_for(s) for s in slots_of(params) or ()}
    overrides = {aid: values for aid, values in overrides.items() if values}
    if overrides:
        params["agent_parameters"] = overrides
    return agents.derive(with_custom_snapshot(params))


# Returns: parameters.agents for agent steps: the team's agents whose slots stay (with their
#   helpers), and each step's agent in its own slot with its saved chain (none saved: an
#   empty chain, said as a role with no model).
def _step_agents(params: dict[str, Any], saved=None) -> dict[str, dict]:
    from harness.runtime import agent_profiles as ap
    from harness.workflow import resolve

    saved = saved if saved is not None else ap.saved()
    keep = {s.id for s in slots_of(params)}
    have = params.get("agents") or {}
    out = {k: v for k, v in have.items() if k in keep or (v or {}).get("parent") in keep}
    for s in resolve.step_slots(params.get("steps")):
        cfg = saved.get(s.profile)
        out[s.id] = {"profile": s.profile, "parent": None,
                     "chain": [dict(e) for e in cfg.chain()] if cfg else [], "edited": False}
    return out


# Returns: The setup page's team view of params (agents.team_view()) with every
#   problem it has now: what validation refuses, then what cannot start with
#   today's connections and allowance approval; and the team's web search view
#   (None when it cannot be built). Reads local records; sends nothing.
def team_payload(params: dict[str, Any], config: PipelineConfig, config_path: Path | str, *,
                 rts=None, tickets_root=None, ticket_path: str = "") -> dict[str, Any]:
    from harness.catalog import agent_settings
    from harness.workflow import agents
    from harness.workflow import definition as d

    problems: list = []
    notes: list = []
    derived = agent_settings.attach(agents.inherit_agent_parameters(agents.derive(params)))
    problems += check_parameters(params, config, config_path)
    if not problems:
        try:
            resolved = d.validate(canonical(params, config, config_path), config, config_path)
            d.compile_config(resolved, config, config_path)
        except d.WorkflowError as exc:
            problems += exc.problems
        else:
            problems += availability_problems(resolved, rts, tickets_root=tickets_root,
                                              ticket_path=ticket_path)
            notes = agents.availability(derived, rts)["notes"]
    out = agents.team_view(derived, problems=problems, rts=rts, notes=notes,
                           ceiling=config.budget.run_usd)
    out["agent_settings"] = {aid: agent_settings.describe(row) for aid, row
                             in derived["effective_agent_settings"].items()}
    out["review_warnings"] = list(derived["review_warnings"])
    out["setting_choices"] = agent_settings.declarations()
    # The team's web search, from the one search record (harness.ui.search_view).
    from harness.ui import search_view

    try:
        out["search"] = search_view.team(derived, rts)
    except Exception:  # noqa: BLE001 - a malformed team is said by its problems
        out["search"] = None
    return out


# A run's snapshot of what it was set up with besides its team (harness.catalog.custom):
# the exact custom agents its agents use, the custom workflow it was made from, and
# whether that workflow lets agents see the task's project context. Checked by
# snapshot_problems(), never by check_structure(). A custom_workflow with "builtin": true
# is Haskap's own workflow made agent by agent (harness.workflow.builtin_workflows).
SNAPSHOT_PARAMS = ("custom_agents", "custom_workflow", "project_context")
CUSTOM_WORKFLOW_KEYS = frozenset({"id", "version", "name", "builtin", "stages", "settings"})


# Returns: The problems with the parameters' snapshot keys (SNAPSHOT_PARAMS):
#   custom.check_snapshot() for custom_agents; custom_workflow an object of
#   CUSTOM_WORKFLOW_KEYS whose stages each name a workflow this build has and
#   a purpose of at most 200 characters, and whose "builtin", when present, is true with
#   the id and name of a built-in workflow this build has; project_context true or false.
def snapshot_problems(params: dict[str, Any]) -> list:
    from harness.catalog import custom
    from harness.workflow import blueprints
    from harness.workflow.definition import Problem

    out = [Problem("parameters.custom_agents", m) for m in custom.check_snapshot(params)]
    if "project_context" in params and not isinstance(params["project_context"], bool):
        out.append(Problem("parameters.project_context", "must be true or false"))
    if "custom_workflow" not in params:
        return out
    cw = params["custom_workflow"]
    path = "parameters.custom_workflow"
    if not isinstance(cw, dict) or not set(cw) <= CUSTOM_WORKFLOW_KEYS \
            or not isinstance(cw.get("stages"), list) or not isinstance(cw.get("name"), str):
        return [*out, Problem(path, "must be an object with id, version, name, stages and "
                                    "settings")]
    if "builtin" in cw:
        from harness.workflow import builtin_workflows

        own = builtin_workflows.of(params)
        if own is None or own["name"] != cw["name"]:
            out.append(Problem(f"{path}.builtin", "names a built-in workflow this build does "
                                                  "not have"))
    known = blueprints.blueprints()
    for i, st in enumerate(cw["stages"]):
        if isinstance(st, dict) and st.get("type") == "agent":
            continue                      # a step: parameters.steps carries it
        if not isinstance(st, dict) or st.get("workflow") not in known:
            out.append(Problem(f"{path}.stages.{i}", "names a workflow this build does not have"))
        elif not isinstance(st.get("purpose", ""), str) or len(st.get("purpose", "")) > 200:
            out.append(Problem(f"{path}.stages.{i}.purpose",
                               "must be text of at most 200 characters"))
    return out


# Checks version 4 parameters as they will run (delegation synced on when the
# workflow requires it): the structure and settings (check_structure(), judged
# on the agents' team), the snapshot (snapshot_problems()) and each agent's
# chain, delegation, run-level fields and the stack's team requirements.
# Returns: The problems ([] when none); a team without agents' chains is
#   refused. The parameters' custom agents are those of their own snapshot
#   (custom.using), never the store's.
def check_parameters(params: Any, config: PipelineConfig, config_path: Path | str) -> list:
    from harness.catalog import custom
    from harness.workflow import definition as d

    if not isinstance(params, dict):
        return [d.Problem("parameters", "must be an object")]
    with custom.using(params):
        return _check_parameters(params, config, config_path)


# Checks the parameters as check_parameters() says, the snapshot already in force.
def _check_parameters(params: dict, config: PipelineConfig, config_path: Path | str) -> list:
    from harness.workflow import agents
    from harness.workflow import definition as d

    # A workflow that requires delegation runs with it on (as ``canonical``
    # records it): checked as it will run.
    from harness.workflow import stack as _stack

    params = _stack.sync_delegation(params)
    with_agents = agents.uses_agents(params)
    derived = ("agents", "on_chain_exhausted", "allowance_approved", "web_search",
               *SEARCH_PARAMS, *AGENT_SETTING_PARAMS, *SNAPSHOT_PARAMS, *PLAN_PARAMS)
    base = {k: v for k, v in params.items()
            if k not in ("delegation", "variants", *derived)}
    # The team the structure is judged with is the agents' (an agent with no
    # model yet has no model slot in ``base``).
    tok = _stack.CHECKED_TEAM.set(params if with_agents else None)
    try:
        problems = d.check_structure(base, config)
    finally:
        _stack.CHECKED_TEAM.reset(tok)
    if problems and (any(p.path == "parameters" for p in problems)
                     or not _stack.is_stack(params)):
        return problems
    if with_agents:
        from harness.catalog import agent_settings
        from harness.workflow import stack as stack_mod

        setting_problems = [d.Problem(path, message) for path, message
                            in agent_settings.parameter_problems(params)]
        return problems + snapshot_problems(params) + agents.check(params) \
            + check_delegation(params) + agents.check_run_level(params) \
            + setting_problems + stack_mod.team_problems(params)
    # Every agent's chain is the routing a run has (harness.record.run_build).
    return problems + [d.Problem("parameters.agents", "required: each agent's model chain")]


# The run's search choices (harness.research.routes.selection), checked with
# the other run-level fields (``agents.check_run_level``).
SEARCH_PARAMS = ("search_connection", "search_default", "search_required", "search_limit",
                 "search_model",
                 # Strict search limits for this run (routes.strict_of).
                 "search_strict",
                 # Who may search (harness.research.search_policy): the run level,
                 # this run's overrides of a profile's Off, the task's Auto
                 # decision and the effective permissions kept for the run.
                 "search_mode", "search_overrides", "search_task", "search_policy",
                 # The run's model-request limit (harness.subscription.request_limit).
                 "request_limit",
                 # What the task asks of models, from Haskap (SetupOut.requirements):
                 # kept with the run so its results are classed (providers.model_evidence).
                 "requirements")
# Per-agent workflow parameters, and the effective values and warnings frozen by canonical().
AGENT_SETTING_PARAMS = ("agent_parameters", "effective_agent_settings", "review_warnings")
# The alternatives shown and the chosen option, metadata only (no execution change).
PLAN_PARAMS = ("plan_options", "chosen_plan_option")


# Returns: The canonical definition of checked parameters.
# Errors: Raises WorkflowError with every problem check_parameters() finds.
def resolve_parameters(parameters: Any, config: PipelineConfig,
                       config_path: Path | str) -> dict[str, Any]:
    from harness.workflow.definition import WorkflowError

    problems = check_parameters(parameters, config, config_path)
    if problems:
        raise WorkflowError(problems)
    return canonical(parameters, config, config_path)


# ------------------------------------------------------------------ compiling

# Turns a validated definition into the executor's settings: every team role
# on its agent's primary (a reviewer slot's pool is its chain's models in
# order) with spec_for()'s settings; variant instructions and the delegation
# requirement added; the budget set from the definition (working allowance and
# specialist stage shares). A loop or investigation gets only the roles it
# runs; the planner runs on the coordinator's model. A custom workflow's stage
# purposes and the roles the task's project context is withheld from are set
# too, the custom agents being those of the definition's own snapshot.
# Returns: The compiled PipelineConfig.
def compile_config(definition: dict[str, Any], config: PipelineConfig,
                   config_path: Path | str) -> PipelineConfig:
    from harness.catalog import custom

    with custom.using(definition["parameters"]):
        return _compile_config(definition, config, config_path)


# Compiles as compile_config() says, the snapshot already in force.
def _compile_config(definition: dict[str, Any], config: PipelineConfig,
                    config_path: Path | str) -> PipelineConfig:
    params = definition["parameters"]
    models = params["models"]
    # Returns: spec_for(model, role) for this configuration.
    def spec(model: str, role: str) -> ModelSpec:
        return spec_for(model, role, config_path)

    # What a chosen variant or custom agent adds to its role's instructions (a
    # Lead Builder's, say); empty when the team runs its profiles as they are.
    # What a custom workflow says each stage is for, and who may not see the
    # task's project context.
    from harness.catalog import agent_settings

    config = config.model_copy(update={"variant_instructions": variant_instructions(params),
                                       "stage_purposes": stage_purposes(params),
                                       "project_context_withheld": context_withheld(params),
                                       "review_communication": review_communication(params),
                                       "effective_agent_settings": agent_settings.recorded(params)})
    # What a delegated blueprint requires of its lead, from the approved plan
    # (harness.workflow.blueprint_run): told to the lead, and checked.
    from harness.workflow import blueprint_run

    config = blueprint_run.configure(config, definition)
    budget = config.budget.model_copy(update={"run_usd": float(params["run_usd"])})
    extra = dict((definition.get("budget") or {}).get("specialist_usd") or {})
    if extra:
        budget = budget.model_copy(update={"stage_usd": {**budget.stage_usd, **extra}})
    working = (definition.get("budget") or {}).get("working_usd")
    if working:
        budget = budget.model_copy(update={"run_usd": float(working)})
    from harness.workflow import definition as d

    kind = d.workflow_kind(definition)
    if kind == "loop":
        return _loop_config(params, models, config, budget, spec)
    if kind == "investigate":
        # Only the roles an investigation runs: research, when the team has it.
        if isinstance(models.get("research"), str):
            roles = dict(config.roles)
            roles[Role.RND_COMPARE] = spec(models["research"], "rnd_compare")
            return config.model_copy(update={"budget": budget, "roles": roles})
        return config.model_copy(update={"budget": budget})
    builders: list[BuilderSpec] = []
    from harness import providers

    for sid in ("builder-a", "builder-b")[:int(params["builders"])]:
        m = models[sid]
        a = providers.adapter_of(m)
        bid = f"builder-{a.id if a else model_family(m)}"
        while any(b.id == bid for b in builders):
            bid += "-2"
        builders.append(BuilderSpec(id=bid, llm=spec(m, "builder")))
    roles: dict[Role, ModelSpec] = dict(config.roles)
    for sid, role in SINGLE_SLOTS.items():
        if sid in models:
            roles[role] = spec(models[sid], role.value)
    # The planner splits a command-line objective; it is not a choice on the
    # page, so it runs on the coordinator's model rather than a fixed one.
    roles[Role.PLANNER] = spec(models["coordinator"], "planner")
    sec = tuple(spec(m, "security_reviewer") for m in models["security-reviewer"])
    arch = tuple(spec(m, "architecture_reviewer") for m in models["design-reviewer"])
    return config.model_copy(update={
        "builders": tuple(builders), "max_rounds": params["max_rounds"], "roles": roles,
        "security_reviewers": sec, "architecture_reviewers": arch, "budget": budget,
    })


# Returns: A loop workflow's settings: only the roles its team has, each on its
#   agent's primary (the reviewer pools when the stack reviews a candidate).
#   Its bounds are the approved plan's, not settings.
def _loop_config(params: dict[str, Any], models: dict[str, Any], config: PipelineConfig,
                 budget, spec) -> PipelineConfig:
    from harness import providers
    from harness.workflow import composed

    builders: list[BuilderSpec] = []
    # A person's writing steps build in their own slots, one builder each, in step
    # order (harness.loop.calls.SdkAgents.build picks the step's).
    writers = composed.writer_slots(params)
    for sid in writers or ("builder-a", "builder-b")[:int(params.get("builders") or 0)]:
        if not isinstance(models.get(sid), str):
            continue
        m = models[sid]
        a = providers.adapter_of(m)
        bid = f"builder-{a.id if a else model_family(m)}"
        while any(b.id == bid for b in builders):
            bid += "-2"
        builders.append(BuilderSpec(id=bid, llm=spec(m, "builder")))
    roles: dict[Role, ModelSpec] = dict(config.roles)
    for sid, role in SINGLE_SLOTS.items():
        if isinstance(models.get(sid), str):
            roles[role] = spec(models[sid], role.value)
    if isinstance(models.get("coordinator"), str):
        roles[Role.PLANNER] = spec(models["coordinator"], "planner")
    update: dict[str, Any] = {"roles": roles, "budget": budget}
    if builders:
        update["builders"] = tuple(builders)
    for slot, field, role in (("security-reviewer", "security_reviewers", "security_reviewer"),
                              ("design-reviewer", "architecture_reviewers",
                               "architecture_reviewer")):
        if isinstance(models.get(slot), list) and models[slot]:
            update[field] = tuple(spec(m, role) for m in models[slot])
    return config.model_copy(update=update)


# ------------------------------------------------------------------ availability

# Lists what stops the team starting now: each agent chain with no available
# entry (agents.availability()), an API route without the approved allowance,
# and, given the run's task, unread or changed attached pictures
# (image_inspection.start_problems()), what the stack needs of the task
# (_ticket_problems()), and an evaluator that must read screenshots but cannot.
# Returns: The problems ([] when the team can start).
def availability_problems(definition: dict[str, Any], rts=None, *, tickets_root=None,
                          ticket_path: str = "") -> list:
    from harness.catalog import custom
    from harness.providers import accounts
    from harness.workflow import agents
    from harness.workflow.definition import Problem

    params = definition["parameters"]
    rts = rts if rts is not None else accounts.routes()
    with custom.using(params):
        out: list[Problem] = list(agents.availability(params, rts)["problems"])
        out += native_execution_problems(params)
    if tickets_root is not None and ticket_path:
        from harness.decide import image_inspection

        out += [Problem("attachments", why)
                for why in image_inspection.start_problems(tickets_root, ticket_path)]
    if ticket_path:
        out += [Problem("parameters.stack", why) for why in _ticket_problems(params, ticket_path)]
        out += _evaluator_vision_problems(params, ticket_path, tickets_root, rts)
    return out


def native_execution_problems(params: dict[str, Any], *, settings=None) -> list:
    """Refuse unsupported native capabilities before a run spends a request.

    Registry-only command execution and model-side web tools are separate from
    general command egress. Never silently narrow a capability the owner
    approved, or accept a browser step that cannot be isolated on this OS.
    Called inside the run's custom-agent snapshot context by Start and resume.
    """
    if sys.platform != "darwin":
        return []
    from harness.catalog import agent_settings, protocols
    from harness.runtime import search_settings
    from harness.workflow import agents
    from harness.workflow.definition import Problem

    members = params.get("agents") or {}
    settings = settings if settings is not None else search_settings.current()
    effective = agent_settings.effective(params, settings=settings)
    out = []
    for aid, member in members.items():
        if not isinstance(member, dict):
            continue                         # structural validation reports it
        profile = str(member.get("profile") or "")
        caps = protocols.capabilities_of(profile) or frozenset()
        label = agents.label_of(params, aid)
        path = f"parameters.agents.{aid}.profile"
        anchor = agents.anchor(profile)
        if {"browser", "attack_app"} & set(caps):
            out.append(Problem(path,
                f"{label} requires an isolated running application or browser, which "
                "is not available in the native Mac runtime. This workflow cannot "
                "start on this Mac with that capability.",
                code="native_capability_unavailable", anchor=anchor))
        if (effective.get(aid) or {}).get("downloads") == "open":
            out.append(Problem(path,
                f"{label} has Downloads Open, but public command downloads are not available "
                "in the native Mac runtime. Choose Offline or Package registries explicitly "
                "before starting. Model web search keeps its own permissions.",
                code="native_capability_unavailable", anchor=anchor))
    return out


# Returns: The task's protected rubric as written in its repository (found
#   through the conversation that wrote the task), or {} when there is none or
#   it cannot be read here.
def _rubric_of(ticket_path: str, tickets_root) -> dict:
    import yaml

    from harness.decide import spec_session, ticket_doc

    try:
        ticket, _ = ticket_doc.parse(Path(ticket_path).read_text(encoding="utf-8"))
        if not ticket.rubric or tickets_root is None:
            return {}
        sid = spec_session.session_id_for_ticket(Path(tickets_root), ticket_path)
        repo = spec_session.load(Path(tickets_root), sid).repo_path if sid else ""
        if not repo:
            return {}
        data = yaml.safe_load((Path(repo) / ticket.rubric).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - unreadable here: the task check says why
        return {}
    return data if isinstance(data, dict) else {}


# Returns: A problem when a Refine against a rubric judged on screenshots (its
#   rubric needs vision) has an Evaluator chain with no entry that can be sent
#   images (availability.of() with vision); [] otherwise.
def _evaluator_vision_problems(params: dict[str, Any], ticket_path: str, tickets_root,
                               rts) -> list:
    from harness.providers import availability
    from harness.workflow import agents, blueprints, resolve, stack
    from harness.workflow.definition import Problem

    ids = params.get("stack") if stack.is_stack(params) else None
    if not isinstance(ids, list) or "quality-refinement" not in ids:
        return []
    needs = blueprints.evaluator_needs(_rubric_of(ticket_path, tickets_root))
    if "vision" not in needs:
        return []
    chain = agents.chain_of((params.get("agents") or {}).get("evaluator"))
    if not chain:
        return []                          # said as a role with no model
    rows = [availability.of({"route": e["route"], "model": e["model"]}, needs,
                            profile="evaluator", rts=rts) for e in chain]
    if any(r["available"] for r in rows):
        return []
    why = str(rows[0].get("reason") or "").rstrip(".")
    note = resolve.no_vision_note(chain[0]["model"])
    return [Problem("parameters.agents.evaluator.chain",
                    "The Evaluator judges this task's interface from screenshots, and none of "
                    "its models can be sent images" + (f": {why}" if why else "") + ". "
                    + note[:1].upper() + note[1:] + ".",
                    code="unavailable", anchor=agents.anchor("evaluator"))]


# Returns: What a loop stack needs of its task that the task does not hold
#   (blueprints.ticket_problems()); [] when the task cannot be read (the task
#   check refuses it).
def _ticket_problems(params: dict[str, Any], ticket_path: str) -> list[str]:
    from harness.workflow import blueprints, stack

    ids = params.get("stack") if stack.is_stack(params) else None
    if not isinstance(ids, list):
        return []
    try:
        from harness.decide import ticket_doc

        ticket, _ = ticket_doc.parse(Path(ticket_path).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - unreadable: the task check says why
        return []
    return blueprints.ticket_problems(ids, ticket)


# Returns: What Start will say besides refusing: agents whose primary is
#   unavailable and which will begin on a backup.
def start_notes(definition: dict[str, Any], rts=None) -> list[dict]:
    from harness.workflow import agents

    return agents.availability(definition["parameters"], rts)["notes"]


# Returns: For the run's record, each agent's chain entries in order with their
#   route, state then, position (primary or backup n), whether the run begins
#   on it, and the reason.
def resolved_routes(definition: dict[str, Any], rts=None) -> list[dict]:
    from harness.providers import accounts
    from harness.workflow import agents

    params = definition["parameters"]
    rts = rts if rts is not None else accounts.routes()
    out = []
    slots = {s.id: s for s in slots_of(params)}
    st = agents.states(params, rts)
    # The entry each agent begins on: the one routing decision (``agents.statuses``).
    began_on = {aid: s["index"] for aid, s in agents.statuses(params, rts, st).items()}
    for aid, rows in st.items():
        began = began_on.get(aid)
        for i, r in enumerate(rows):
            out.append({"agent": aid, "slot": aid,
                        "role": slots[aid].role if aid in slots else "helper",
                        "model": r["model"], "route": r["route"], "state": r["state"],
                        "position": "primary" if i == 0 else f"backup {i}",
                        "begins": i == began, "reason": r["reason"], "checks": []})
    return out
