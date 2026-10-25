# harness/workflow/blueprint_run.py
# Purpose: What a run's blueprints ask of the engine while it runs.
# Used by: harness.agents.sdk_stages, harness.cli, harness.delegation.runner, harness.pipeline,
#   harness.record.resume_identity, and 2 other modules.
#
#   * A plan without Research and preparation runs no research call: the
#     builder works from the task as written (task_as_written()), and the
#     skipped step is recorded.
#   * A blueprint advertised as delegated (Delegated research and preparation,
#     Delegated implementation) requires its lead's helpers to contribute. The
#     lead is told so in its instructions (configure(), from the approved plan
#     whose digest covers the blueprint); after its answer Haskap reads the
#     delegation records (contributions()); with fewer than required, the lead
#     gets one correction turn (correction()); the result is recorded as a
#     blueprint_condition event, met or not, and read by the final gate
#     (gate_check()). A helper counts only when the tree holds its finished
#     result (a builder's helper only once integrated).
# Reads the delegation tree and the definition; calls no model.

from __future__ import annotations

from typing import Any

from harness.models import Approach, Role

AS_WRITTEN = "as-written"


# Returns: True when the run's plan has a research step (a slot with role
#   rnd_compare); True for a definition that is not a readable version.
def researched(definition: Any) -> bool:
    from harness.workflow.definition import READABLE

    if not isinstance(definition, dict) or definition.get("version") not in READABLE:
        return True
    return any(isinstance(s, dict) and s.get("role") == "rnd_compare"
               for s in definition.get("slots") or [])


# Records that research did not run and why.
# Returns: The one approach a builder gets when the plan has no research.
def task_as_written(ticket, audit) -> list[Approach]:
    from harness.record import events

    audit.record(events.StageSkipped(
        stage="compare", role=Role.RND_COMPARE, ticket_id=ticket.id,
        condition="the plan has no Research and preparation: the builder works from the task "
                  "as written"))
    return [Approach(
        id=AS_WRITTEN,
        summary=("No research step ran for this plan. Implement the task as its description "
                 "and definition of done state, with the simplest sound design that meets "
                 "them."),
        tradeoffs="Not compared with alternatives: the plan has no research step.")]


# Returns: What the lead is told of a delegation requirement: how many parts
#   to assign, how to use them, and that Haskap checks the records.
def requirement_text(req: dict) -> str:
    n = int(req.get("min") or 1)
    use = ("integrate its change into your candidate (`integrate`)" if req.get("integrated")
           else "weigh what it returns in your answer")
    when = (" In revision rounds helpers are optional." if req.get("rounds") == "first"
            and req.get("stage") == "build" else "")
    return (f"THIS RUN'S WORKFLOW REQUIRES DELEGATION ({req.get('name')}).\n"
            f"This workflow was approved as delegated work: assign at least {n} bounded "
            f"part{'s' if n != 1 else ''} of it to your configured helper"
            f"{'s' if n != 1 else ''} with the `delegate` tool, collect the result with "
            f"`results`, and {use}. Choose parts that are worth a separate agent: a separate "
            "module or question, or an independent check of what the work rests on. Haskap "
            "checks the delegation records after you answer; an answer without a helper's "
            f"contribution does not meet this workflow.{when}")


# Returns: config with the delegation the definition's approved plan requires:
#   set on delegation_required and added to each lead role's instructions;
#   config unchanged when the plan requires none.
def configure(config, definition: Any):
    plan = ((definition or {}).get("stack") or {}).get("plan") if isinstance(definition,
                                                                               dict) else None
    req = (plan or {}).get("delegation_required") if isinstance(plan, dict) else None
    if not isinstance(req, dict) or not req:
        return config
    instr = dict(getattr(config, "variant_instructions", None) or {})
    for role, r in sorted(req.items()):
        instr[role] = (instr.get(role, "").rstrip() + "\n\n" + requirement_text(r)).strip()
    return config.model_copy(update={"delegation_required": {k: dict(v) for k, v in req.items()},
                                     "variant_instructions": instr})


# Returns: The delegation requirement on role in this round, or None (none set,
#   or a first-round-only requirement in a later round).
def needed(config, role: str, round_no: int | None = None) -> dict | None:
    req = (getattr(config, "delegation_required", None) or {}).get(role)
    if not req:
        return None
    if req.get("rounds") == "first" and round_no is not None and round_no > 1:
        return None
    return req


# Returns: One row per helper of parent_label (its direct helpers only) in
#   stage (and round) that finished with a result (a finished helper of the run
#   being resumed counts), integrated when integrated is set: node, agent,
#   profile, the model and route that ran it, status, integrated and task.
def contributions(tree, parent_label: str, *, stage: str, round_no: int | None = None,
                  integrated: bool = False) -> list[dict]:
    if tree is None:
        return []
    from harness import delegation as dlg

    out = []
    with tree._lock:
        nodes = list(tree.nodes.values())
    for n in nodes:
        # Its own helpers (a nested lead's are its, not its lead's).
        if n.parent != parent_label or (stage and n.stage != stage):
            continue
        if round_no is not None and n.round not in (None, round_no):
            continue
        # A finished helper of the run being resumed counts as it did there.
        done = n.status in dlg.FINISHED or (n.status == "dormant"
                                             and (n.origin or {}).get("status") in dlg.FINISHED)
        if not done or not n.result:
            continue
        if integrated and not n.integrated:
            continue
        ran = n.entries[-1] if n.entries else {}
        out.append({"node": n.id, "agent": n.agent, "profile": n.profile,
                    "model": ran.get("model") or n.model, "route": ran.get("route") or n.route,
                    "status": n.status, "integrated": bool(n.integrated),
                    "task": (n.task or "")[:300]})
    return out


# Returns: The delegation tree a resume of run_dir starts from, built without
#   running anything (DelegationTree(replay_from=run_dir)), for resume-preview.
def recorded_tree(run_dir):
    from pathlib import Path

    from harness import delegation as dlg

    return dlg.DelegationTree(dlg.Limits(), run_dir=None, agents=None,
                              replay_from=Path(run_dir))


# Returns: (the contributions to parent_label's work in stage, whether they
#   fall short of req's minimum) for a lead checked after its call (the Lead
#   Researcher). Never short without a tree.
def shortfall(req: dict, tree, parent_label: str, *, stage: str) -> tuple[list[dict], bool]:
    found = contributions(tree, parent_label, stage=stage)
    return found, tree is not None and len(found) < int(req.get("min") or 1)


# Returns: True when the approved plan's requirement also holds the leads
#   under the lead to it (its nested flag); a plan approved without it is
#   judged by its own rule.
def nested_applies(req: dict | None) -> bool:
    return bool((req or {}).get("nested"))


# Returns: The leads the run's team declares directly under agent_id.
def nested_leads(tree, agent_id: str) -> list[str]:
    roster = getattr(tree, "roster", None)
    if roster is None or not agent_id:
        return []
    return [t.id for t in roster.children(agent_id) if t.lead]


# Returns: (met, missing nested leads): met when found has at least req's
#   minimum and every nested lead finished a share with a result (in found or
#   reached, which holds contributions integrated or not).
def unmet(req: dict, found: list[dict], nested: list[str],
          reached: list[dict] | None = None) -> tuple[bool, list[str]]:
    pool = [*found, *(reached or ())]
    missing = [x for x in nested if not any(f.get("agent") == x for f in pool)]
    return len(found) >= int(req.get("min") or 1) and not missing, missing


# Returns: The requirement a nested lead working in stage is under (its top
#   lead's, when the plan holds nested leads to it and the round applies), or
#   None.
def nested_requirement(config, stage: str, round_no: int | None) -> dict | None:
    for req in (getattr(config, "delegation_required", None) or {}).values():
        if req.get("stage") == stage and nested_applies(req):
            if req.get("rounds") == "first" and round_no is not None and round_no > 1:
                return None
            return req
    return None


# Returns: The correction turn's addition to the lead's message: either which
#   nested lead no assignment reached, or how many contributions are missing.
def correction(req: dict, found: list[dict], nested_missing=()) -> str:
    nested_missing = list(nested_missing or ())
    if len(found) >= int(req.get("min") or 1) and nested_missing:
        names = ", ".join(f'"{x}"' for x in nested_missing)
        how = ("integrate its change (`integrate`) and run the tests on the combined result"
               if req.get("integrated") else "weigh what it returns")
        return (f"\n\nHASKAP CHECKED THE DELEGATION RECORDS: this workflow ({req.get('name')}) "
                f"was approved with a lead under you ({names}), which no assignment of yours "
                "reached. Give it a bounded part of the work of its own with the `delegate` tool "
                f"(`agent`: {names}), collect it with `results`, {how}, and give your whole "
                "answer again.\n")
    n = int(req.get("min") or 1)
    have = len(found)
    how = ("integrate each helper's change you take (`integrate`), then run the tests on the "
           "combined result" if req.get("integrated") else
           "weigh each helper's finding by its evidence")
    return (f"\n\nHASKAP CHECKED THE DELEGATION RECORDS: {have} helper contribution"
            f"{'s' if have != 1 else ''} where this workflow ({req.get('name')}) requires at "
            f"least {n}. Assign {'the remaining' if have else 'at least ' + str(n)} bounded "
            f"part{'s' if n - have != 1 else ''} to your helper{'s' if n != 1 else ''} now with "
            f"the `delegate` tool, collect {'them' if n - have != 1 else 'it'} with `results`, "
            f"{how}, and give your whole answer again."
            + (" One part must go to the lead under you ("
               + ", ".join(f'`agent`: "{x}"' for x in nested_missing) + ")."
               if nested_missing else "") + "\n")


# What each run's (process's) delegation requirements came to, by ticket:
# ``[(role, builder_id, met, detail)]``, read by the final gate (``gate_check``).
_RESULTS: dict[str, list[tuple[str, str, bool, str]]] = {}
CHECK = "delegated_workflow"


# Forgets the requirement results recorded for ticket_id in this process (a
# run starts it).
def reset(ticket_id: str) -> None:
    _RESULTS.pop(ticket_id or "", None)


# The final gate's required check for a plan with a delegated workflow, from
# the results recorded in this process: the research requirement, the selected
# candidate's builder's, and every nested lead's within that candidate's work.
# Returns: (True, sentence) when all were met, (False, the reasons of those
#   not met), or None when the ticket recorded no requirement.
def gate_check(ticket_id: str, builder_id: str) -> tuple[bool, str] | None:
    # The research's, the candidate's own lead's, and every nested lead's
    # within that candidate's work (``<builder id>.<node>...``).
    rows = [r for r in _RESULTS.get(ticket_id or "", [])
            if r[0] not in ("builder", "helper") or r[1] == builder_id
            or (r[0] == "helper" and r[1].startswith(builder_id + "."))]
    if not rows:
        return None
    missed = [r for r in rows if not r[2]]
    if not missed:
        return True, "every delegation the approved workflow requires took place"
    return False, "; ".join(r[3] for r in missed)


# Records whether a delegation requirement was met (a blueprint_condition
# audit event, when audit is given) and keeps the result for gate_check().
# Returns: met: at least req's minimum contributions and no nested lead
#   missing.
def record(audit, *, ticket_id: str, req: dict, role: str, stage: str, round_no: int = 0,
           builder_id: str = "", found: list[dict], corrected: bool,
           nested_missing=()) -> bool:
    from harness.record import events

    n = int(req.get("min") or 1)
    nested_missing = list(nested_missing or ())
    met = len(found) >= n and not nested_missing
    what = "integrated helper change" if req.get("integrated") else "helper finding"
    detail = (f"{len(found)} {what}{'s' if len(found) != 1 else ''} (required: {n})"
              + ("; no share of the work reached the lead under it, "
                 + ", ".join(nested_missing) if nested_missing else "")
              + ("" if met else "; this work does not meet the delegated workflow it was "
                                "approved as")
              + (" after one correction turn" if corrected else ""))
    if audit is not None:
        audit.record(events.BlueprintCondition(
            ticket_id=ticket_id or "", blueprint=str(req.get("blueprint") or ""),
            role=Role(role), stage=stage, round=int(round_no or 0), builder_id=builder_id,
            required=n, met=met, corrected=corrected, helpers=found, detail=detail))
    _RESULTS.setdefault(ticket_id or "", []).append(
        (role, builder_id, met, f"{req.get('name')}: {detail}"))
    return met
