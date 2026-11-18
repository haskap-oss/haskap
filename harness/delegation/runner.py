# harness/delegation/runner.py
# Purpose: Runs one admitted helper: workspace, handoff, then a role call on its own model and
#   connection.
# Used by: harness.cli, harness.delegation.
#
# DelegationTree admits a helper and decides when it may start; this module is
# what the tree runs once it does (DelegationTree.runner). It gives the helper
# the workspace its kind of permission allows (harness.delegation.workspaces),
# the explicit handoff it works from (harness.delegation.handoff), and runs it
# through harness.agents.sdk_stages.run_traced_role() as the helper role: the
# same admission, path guard, spans, conversation key and budget as any role's
# call.
#
# For a helper that is an instance of a declared child template
# (harness.delegation.agents) the call is given:
#   * spec: the model settings of the template's primary chain entry
#     (Node.start; for a review helper, the first entry whose family wrote none
#     of the candidate) from DelegationTree.spec_for, else from the shipped
#     configuration for that model; never its parent's;
#   * _billing_role: the engine role of the template's profile (helper, or
#     builder for a child that is a Lead Builder), which the run's billing
#     routes name beside each entry's model. _billing_problem() refuses to run
#     it when the run's billing would place it elsewhere than its template
#     says (a subscription helper never silently goes to API keys, nor the
#     other way);
#   * the declared agent it is, in harness.agents.chain.CURRENT_AGENT for the
#     length of the call, and its node in harness.delegation.HELPER_NODE, so
#     the call path records which chain entry it runs on;
#   * when it is itself a lead, its profile's instructions
#     (lead_instructions());
#   * in a turn whose billing frame holds no chains (a Task Planner conversation), the
#     template's entry itself, so it runs on that connection, not on the one its model's
#     name suggests;
#   * for Haskap's own helper (agent_profiles.SYSTEM_HELPERS: the Task Planner's
#     repository reader), its instructions (harness.agents.repository_reader), its own
#     requests per call (request_bounds.CALL_BOUND) and no web tools; its parent's
#     project_context scope, as any helper's.
# A helper without a declared template and chain is not started.
#
# A builder's helper commits its work on its own branch when it finishes, and
# what it reached when it is stopped (marked interrupted); the diff is kept in
# its record, so a resumed run can integrate the same work.

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path

NESTED_NOTE = """\
You are yourself a helper another agent asked for, and you lead helpers of
your own. Your assignment is one part of that agent's work: when you finish,
your answer goes to the agent that asked, in a helper's form (report,
findings, tests, what you could not finish), not as a candidate or a verdict
of your own. Everything above about splitting work, integrating it and
checking the combined result applies to your part."""


# A nested Lead Reviewer is told the instructions of a Lead Reviewer, which end in one
# verdict; here it is a helper of a review, so what it gives is evidence.
NESTED_REVIEW_NOTE = """\
You review one part for the reviewer that asked: you give no verdict of your
own and cast no block. The verdict for the area is that reviewer's alone, and
what you and your helpers find is evidence it weighs. Where the instructions
above say to return the one verdict, return your report and findings instead,
each finding marked "Demonstrated:" or "Suspected:". Your helpers' findings are
evidence for your report, not votes. Neither you nor your helpers change the
candidate: each of you works on a copy."""


# Returns: For a child whose profile is a lead (agent_profiles.BY_ID), its
#   catalogue variant's instructions followed by NESTED_NOTE (and
#   NESTED_REVIEW_NOTE for lead-reviewer); just the note when no variant has
#   that id; "" for any other child.
def lead_instructions(profile_id: str) -> str:
    from harness import catalog
    from harness.runtime import agent_profiles

    d = agent_profiles.BY_ID.get(profile_id)
    if d is None or not d.lead:
        return ""
    v = catalog.catalog().variants.get(profile_id)
    note = NESTED_NOTE + ("\n\n" + NESTED_REVIEW_NOTE if profile_id == "lead-reviewer" else "")
    return (v.instructions.strip() + "\n\n" + note) if v is not None else note


# Returns: The run's configuration for this helper, with the helper role's
#   instructions set to its template's lead instructions (or, for Haskap's own helper, its
#   instructions) or removed (never its parent's); config unchanged when there is nothing to
#   change.
def _config_for(config, node):
    if config is None:
        return config
    from harness.runtime.agent_profiles import SYSTEM_HELPERS

    variants = dict(getattr(config, "variant_instructions", None) or {})
    wanted = lead_instructions(node.profile) if node.agent else ""
    if node.agent and node.profile in SYSTEM_HELPERS:
        from harness.agents import repository_reader

        wanted = repository_reader.INSTRUCTIONS
    if "helper" not in variants and not wanted:
        return config
    variants.pop("helper", None)
    if wanted:
        variants["helper"] = wanted
    return config.model_copy(update={"variant_instructions": variants})


# Returns: The model settings the helper's call starts with: its template's
#   primary chain entry (through tree.spec_for, else
#   harness.workflow.v4.spec_for() without the shipped fallbacks).
# Errors: RuntimeError ("not started: ...") for a helper with no declared agent or chain.
def spec_of(tree, node, parent):
    if not node.agent or not node.chain:
        raise RuntimeError("not started: the helper has no declared template and chain")
    model = str(node.chain[node.start].get("model") or "")
    if tree.spec_for is not None:
        return tree.spec_for(model, "helper")
    from harness.workflow.v4 import spec_for

    # One entry of a saved chain: the shipped configuration's own fallbacks are
    # not carried into it, so no model is tried that the person did not list.
    return spec_for(model, "helper", parent.call["config_path"])


# Checked before the call, so a helper is refused rather than run on the wrong
# route.
# Returns: Why the run's billing would place this declared helper on another
#   backend (plan or API) than its template's billing says, or why the billing
#   routes cannot place it; "" when it fits, and for a run with per-agent chains.
def _billing_problem(node, spec) -> str:
    from harness.subscription.policy import current

    billing = current()
    if getattr(billing, "chains", None) and node.agent in billing.chains:
        # A run with per-agent chains runs each call on the entry of its
        # agent's chain it is on, whichever connection that is
        # (``harness.agents.chain``): there is no other routing to check.
        return ""
    try:
        backend = billing.backend_for(node.billing_role, spec.model)
    except Exception as exc:  # noqa: BLE001 - a routing that cannot be read is not a routing
        return f"the run's billing routes cannot place it ({type(exc).__name__}: {exc})"
    want = "plan" if node.billing == "subscription" else "api"
    if backend != want:
        return (f"{node.agent} is declared on {node.route} ({node.billing}), but the run's billing "
                f"would run it on {'a subscription' if backend == 'plan' else 'API keys'}")
    return ""


# Runs one admitted helper: prepares its workspace (a builder child worktree on
# its own opaque branch, with an interrupted attempt's patch reapplied; a
# reviewer's private snapshot copy; else the parent's workspace read-only),
# records delegation_admitted, builds the handoff and runs the traced helper
# call on its own model and connection.
# Returns: The helper's answer as a dict ({"report": "", "error": "no answer"}
#   without one); for a builder's helper, with its changed files, branch,
#   commit and out-of-scope changes.
# Errors: Raises RuntimeError when _billing_problem() refuses it; re-raises
#   any failure of the call after keeping a builder helper's partial work
#   (marked interrupted).
# Side effects: Sets and resets the HELPER_CALLS, HELPER_NODE, CURRENT_AGENT
#   and (for an API helper of a plan parent) concurrent_calls context
#   variables; git commits on the helper's branch.
async def run_helper(tree, node, parent) -> dict:
    from harness import delegation as dlg
    from harness.agents import chain as chain_mod
    from harness.agents.schemas import HelperOut
    from harness.agents.sdk_stages import run_traced_role
    from harness.delegation import handoff, workspaces
    from harness.models import Role
    from harness.record import events
    from harness.record.budget import concurrent_calls
    from harness.runtime import git_ops
    from harness.runtime.agent_profiles import SYSTEM_HELPERS
    from harness.subscription import request_bounds
    from harness.subscription.policy import current as billing_now

    perm = node.permissions
    wt = None
    note = ""
    if perm == "builder":
        branch = git_ops.opaque_branch_name(parent.call["run_id"] or "run",
                                            f"{parent.label}-{node.id}")
        wt, base = await asyncio.to_thread(
            workspaces.builder_child, parent=parent.workspace, repo=parent.repo,
            root=parent.worktree_root, branch=branch, node_id=node.id, parent_label=parent.label)
        ws = wt.path
        node.workspace, node.branch, node.base = str(wt.path), wt.branch, base
        partial = str(node.origin.get("patch") or "")
        if partial:
            # The run being resumed stopped this helper part way: it goes on
            # from what it reached, which is never taken unfinished.
            ok, _ = await asyncio.to_thread(workspaces.apply_partial, wt, partial)
            note = ("AN EARLIER ATTEMPT at this assignment was interrupted. "
                    + ("Its changes are already in your working copy: check them and continue."
                       if ok else "Its changes could not be put back; start again."))
    elif perm == "reviewer":
        ws = await asyncio.to_thread(workspaces.reviewer_child, Path(parent.workspace), node.id)
        node.workspace = str(ws)
    else:
        ws = parent.workspace
        node.workspace = str(ws) if ws else ""
        if ws and "base" not in parent.brief:
            parent.brief["base"] = ""
            with contextlib.suppress(Exception):
                parent.brief["base"] = (await asyncio.to_thread(
                    git_ops._agent_git, Path(ws), "rev-parse", "HEAD", writable=())).strip()
    if perm == "builder":
        parent.brief.setdefault("base", node.base)
    accepted = getattr(tree, "accepted", None) or {}
    spec = spec_of(tree, node, parent)
    tree._record(events.DelegationAdmitted(
        node_id=node.id, permissions=perm, model=node.model, route=node.route,
        workspace=node.workspace, ticket_id=str(accepted.get("ticket_id") or ""),
        ticket_sha256=str(accepted.get("sha256") or ""), builder_id=node.builder_id,
        parent=node.parent, parent_role=node.role, parent_node=node.parent_node,
        depth=node.depth, round=node.round, candidate_id=node.candidate_id,
        billing=node.billing, account=node.account, billing_role=node.billing_role,
        branch=node.branch, base=node.base, agent=node.agent, profile=node.profile,
        chain=list(node.chain),
        family=(node.chain[node.start].get("family", "") if node.chain else "")))
    message, identity = handoff.brief(node, parent, ws, accepted=accepted,
                                      test_command=getattr(tree, "test_command", "") or "",
                                      note=note)
    tree.mark(node, "running")
    call = parent.call
    calls = dlg.HELPER_CALLS.set(node.call_ids)
    here = dlg.HELPER_NODE.set((tree, node))
    # The agent this call is, for the chain it runs on (a helper started in
    # its parent's context would otherwise be taken for its parent).
    agent = chain_mod.CURRENT_AGENT.set(node.agent) if node.agent else None
    # An API helper of a parent that holds no money (a call on a plan) is
    # admitted against the run's allowance like any API call, which it shares
    # with the helpers that may run at once: the first would otherwise be
    # given all that is left and the others none.
    shared = (concurrent_calls.set(max(concurrent_calls.get(), tree.limits.concurrency))
              if node.billing == "api" and not call.get("call_id") else None)
    system = SYSTEM_HELPERS.get(node.profile) if node.agent else None
    bound = request_bounds.CALL_BOUND.set(("helper", system[2])) if system else None
    # A turn whose billing frame holds no chains runs the entry the template names.
    on = ({"_entry": chain_mod.Entry(node.route, node.model)}
          if node.route and node.model and not billing_now().chains else {})
    try:
        if why := _billing_problem(node, spec):
            raise RuntimeError(f"not started: {why}")
        if len(node.chain) - node.start <= 1 and node.agent:
            # One entry: it is the one that runs (a chain with backups says
            # which ran as it moves, ``dlg.note_ran``).
            tree.record_entry(node, node.route, node.model, reason="primary")
        # A lead under a lead, in a workflow that requires delegation: it must
        # delegate in turn (harness.workflow.blueprint_run), told so in its call
        # when it answers without, and recorded either way.
        nested = _nested_requirement(tree, node, parent, call)
        out, _conv = await run_traced_role(
            stage=parent.stage, tracer=call["tracer"], ledger=call["ledger"],
            run_id=call["run_id"], audit=call["audit"],
            ticket_id=parent.identity.get("ticket_id"),
            candidate_id=parent.identity.get("candidate_id"),
            builder_id=node.builder_id, round=parent.identity.get("round"),
            role=Role.HELPER, spec=spec, message=message, identity=identity,
            response_schema=HelperOut, _parent_call=call.get("call_id", ""),
            config=_config_for(call["config"], node), config_path=call["config_path"],
            workspace=ws, permissions=perm, hook_log=call["hook_log"],
            **({"resume_dir": call["resume_dir"]} if call.get("resume_dir") else {}),
            **({"replay_from": call["replay_from"]} if call.get("replay_from") else {}),
            # Its parent's ``run_records`` scope, when it has one (a loop's
            # agents): the same run and lineage (harness.context.records_tool).
            **({"records": call["records"]} if call.get("records") else {}),
            # Its parent's ``project_context`` handle, when it has one (the Task
            # Planner's call): the same conversation's project, within the same bound.
            **({"context": call["context"]} if call.get("context") else {}),
            **on,
            _helper_depth=node.depth, _helper_node=node.id,
            _web=frozenset() if system else parent.web,
            _billing_role=node.billing_role,
            _held=node.held, **({"followup": nested["followup"]} if nested else {}))
        if nested and out is not None:
            nested["record"]()
    except BaseException:
        if wt is not None:
            # What it reached, kept on its branch and in its record.
            with contextlib.suppress(Exception):
                await asyncio.shield(asyncio.to_thread(_keep_helper_work, wt, node, parent,
                                                       interrupted=True))
        raise
    finally:
        if bound is not None:
            request_bounds.CALL_BOUND.reset(bound)
        if shared is not None:
            concurrent_calls.reset(shared)
        if agent is not None:
            chain_mod.CURRENT_AGENT.reset(agent)
        dlg.HELPER_NODE.reset(here)
        dlg.HELPER_CALLS.reset(calls)
    result = out.model_dump() if out is not None else {"report": "", "error": "no answer"}
    if wt is not None:
        await asyncio.to_thread(_keep_helper_work, wt, node, parent, interrupted=False)
        result["changed_files"] = sorted(set(result.get("changed_files") or [])
                                         | set(node.changed_files))
        result["branch"], result["commit"] = wt.branch, node.tip
        if node.out_of_scope:
            result["out_of_scope"] = node.out_of_scope
    return result


# Commits a builder's helper's work on its branch (workspaces.finish_child())
# and records the tip, changed files, out-of-scope changes and patch on the
# node.
def _keep_helper_work(wt, node, parent, *, interrupted: bool) -> None:
    from harness.delegation import handoff, workspaces

    tip, changed = workspaces.finish_child(wt, base=node.base, node_id=node.id,
                                           parent_label=parent.label, interrupted=interrupted)
    node.tip, node.changed_files = tip, changed
    node.out_of_scope = handoff.outside(changed, node.scope)
    node.patch = workspaces.patch_between(wt.path, node.base, tip, git_dir=wt.git_dir)


# For a helper that is itself a lead, in a workflow that requires its top lead
# to delegate (harness.workflow.blueprint_run.nested_requirement()).
# Returns: {"followup": a callback that returns a correction while the
#   requirement is unmet, "record": a callback that records the outcome}, or
#   None for any other helper. A lead without builder permissions is held to
#   findings, not integrated changes.
def _nested_requirement(tree, node, parent, call) -> dict | None:
    from harness.workflow import blueprint_run as bp

    roster = getattr(tree, "roster", None)
    t = roster.get(node.agent) if roster is not None and node.agent else None
    if t is None or not t.lead:
        return None
    req = bp.nested_requirement(call.get("config"), node.stage or parent.stage, node.round)
    if req is None:
        return None
    integrated = bool(req.get("integrated")) and node.permissions == "builder"
    # What this lead is held to: a lead without a builder's permissions (a
    # Lead Researcher) is told of, and recorded with, findings, not changes.
    req = {**req, "integrated": integrated}
    corrected: list[bool] = []

    # Returns: (the helpers' contributions this helper took, bp.unmet()'s (met,
    #   missing) for them).
    def found():
        stage = node.stage or parent.stage
        got = bp.contributions(tree, node.builder_id, stage=stage,
                               round_no=node.round, integrated=integrated)
        return got, bp.unmet(req, got, bp.nested_leads(tree, node.agent),
                             reached=bp.contributions(tree, node.builder_id, stage=stage,
                                                      round_no=node.round))

    # Returns: The correction to send when the requirement is unmet, else None;
    #   notes that a correction was sent.
    def followup(_answer):
        got, (met, missing) = found()
        if met:
            return None
        corrected.append(True)
        return bp.correction(req, got, missing).strip()

    # Not on a taken-up helper: its work is put back only after the call.
    followup.on_replay = False

    # Records how the helper met its delegation requirement (bp.record()),
    # corrected or not.
    def record():
        from harness.models import Role

        got, (_met, missing) = found()
        bp.record(call.get("audit"), ticket_id=str(node.ticket_id or ""), req=req,
                  role=Role.HELPER.value, stage=node.stage or parent.stage,
                  round_no=int(node.round or 0), builder_id=node.builder_id, found=got,
                  corrected=bool(corrected), nested_missing=missing)

    return {"followup": followup, "record": record}
