# harness/ui/plan_preview.py
# Purpose: Answers the stack check and plan graph previews of a team, a blueprint or a stack without running anything.
# Used by: harness.ui.server.
#
# Previews of what a stack of workflows will execute, before anything runs. POST
# /api/stack/check answers whether an ordered list of workflow blueprints is a valid
# stack, with the reason beside each one that cannot run where it is
# (harness.workflow.stack.view). POST /api/plan/graph answers the plan graph of a team's
# parameters (the setup page's "View plan graph"), of one blueprint (the Workflows
# page's "View graph", its own fragment), of a stack, or of a custom workflow being edited
# (its Preview, harness.workflow.custom_workflows); the server sends a request
# with "review": true to harness.ui.review_graph instead. Both only compute from the
# catalogue, the saved agent profiles and the connection states; they send nothing to
# any provider and start, resume or charge nothing.

from __future__ import annotations

from pathlib import Path
from typing import Any


# Answers POST /api/stack/check for body["stack"], a list of at most 30 blueprint ids, with
# body["parameters"] (the setup's) when the stack holds agent steps: its steps are part of what
# compiles, and they are named as the plan names them (a Design a CAD part plan's "Design a CAD part").
# Returns: (200, stack.view(ids, steps, name)); (400, error) for any other shape; (422, error)
#   when stack.view raises StackError.
def stack_check(body: Any) -> tuple[int, dict]:
    from harness.workflow import composed, stack

    ids = (body or {}).get("stack") if isinstance(body, dict) else None
    if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids) or len(ids) > 30:
        return 400, {"error": "stack must be a list of workflow ids"}
    params = body.get("parameters") if isinstance(body.get("parameters"), dict) else {}
    steps = composed.steps_of(params) if composed.COMPONENT in ids else []
    try:
        builders = params.get("builders")
        return 200, stack.view(ids, steps or None,
                               composed.name_of(params) if steps else "",
                               builders=builders if isinstance(builders, int) else 1)
    except stack.StackError as exc:
        return 422, {"error": str(exc)}


# Returns (parameters, title) to preview: the body's own "parameters" ("Plan for this
# task"), parameters of a "custom_workflow" record (custom_workflows.to_parameters; its
# name), or parameters built from its "stack" by v4.build_parameters ("Stack"). With a
# "component" (one that is not a known blueprint reaches here) or none of the keys,
# parameters is None and title is the error to answer.
# Errors: through v4.build_parameters for a stack it cannot build;
#   custom_workflows.CustomWorkflowError (a ValueError) for a record its validator refuses.
def _params_for(body: dict, config) -> tuple[dict | None, str]:
    from harness.workflow import v4

    if isinstance(body.get("parameters"), dict):
        return body["parameters"], "Plan for this task"
    if isinstance(body.get("custom_workflow"), dict):
        from harness.workflow import custom_workflows as cw

        record = cw.editable(body["custom_workflow"])
        return cw.to_parameters(record, config), str(record.get("name") or "").strip() \
            or "My workflow"
    if isinstance(body.get("component"), str):
        return None, f"no workflow {body['component']!r}"
    if isinstance(body.get("stack"), list):
        return v4.build_parameters(config, [str(x) for x in body["stack"]]), "Stack"
    return None, "give parameters, a workflow or a stack"


# Answers POST /api/plan/graph with planned states only.
# Returns: (200, graph): a known blueprint "component" is drawn alone
#   (blueprint_graph.fragment_graph); otherwise the parameters are compiled, resolved
#   with v4.canonical and drawn by run_graph.plan_graph, with each agent's request
#   bound added (request_bounds.annotate) and "title" set; a "custom_workflow" is drawn
#   alone as its workflow view (workflow_view.view own=True), its description its purpose.
#   (400, error) for a body that
#   is not an object or names nothing; (422, error) when the blueprint cannot be drawn,
#   the stack does not compile or the plan cannot be resolved.
def plan_graph(body: Any, config, config_path: Path | str) -> tuple[int, dict]:
    from harness.ui import run_graph
    from harness.workflow import agents, stack, v4
    from harness.workflow.definition import WorkflowError

    if not isinstance(body, dict):
        return 400, {"error": "expected an object"}
    from harness.workflow import blueprints as bp_mod

    if isinstance(body.get("component"), str) and body["component"] in bp_mod.blueprints():
        # One workflow blueprint: its own stages, agents and boundaries only
        # (harness.ui.blueprint_graph), never a pipeline it sits in.
        from harness.ui import blueprint_graph

        try:
            return 200, blueprint_graph.fragment_graph(body["component"], config, config_path)
        except (stack.StackError, bp_mod.BlueprintError, WorkflowError, ValueError,
                KeyError) as exc:
            return 422, {"error": f"the workflow cannot be drawn: {exc}"}
    try:
        params, title = _params_for(body, config)
    except (stack.StackError, WorkflowError, ValueError, KeyError) as exc:
        return 422, {"error": str(exc)}
    if params is None:
        return 400, {"error": title}
    c = stack.compile_stack(params.get("stack"), params.get("steps"))
    if not c.ok:
        return 422, {"error": "these workflows cannot run together in this order", "stack": stack.view(
            params.get("stack") if isinstance(params.get("stack"), list) else [])}
    try:
        derived = agents.derive(params) if agents.uses_agents(params) else params
        definition = v4.canonical(derived, config, config_path)
        team = agents.team_view(derived, problems=[]) if agents.uses_agents(derived) else None
    except (stack.StackError, WorkflowError, ValueError, KeyError, TypeError) as exc:
        return 422, {"error": f"the plan cannot be drawn: {exc}"}
    own = isinstance(body.get("custom_workflow"), dict)
    graph = run_graph.plan_graph(definition, team, machine=own)
    if own:
        # A workflow's own graph, as a built-in workflow's "View graph" is: what it uses,
        # its steps and what it produces, with Haskap around it (harness.ui.workflow_view).
        from harness.ui import workflow_view

        plan = ((definition.get("stack") or {}).get("plan") or {})
        graph = workflow_view.view(graph, plan.get("phases") or [], definition.get("parameters"),
                                   own=True)
        record = body["custom_workflow"]
        # Its steps are the workflow (the review the compiler adds is around it).
        graph["stack"] = {**(graph.get("stack") or {}), "components": [
            {"id": x["id"], "name": title, "short": title} for x in
            (graph.get("stack") or {}).get("components") or () if x.get("id") == "agent-steps"]}
        if isinstance(graph.get("blueprint"), dict):
            graph["blueprint"] = {**graph["blueprint"], "name": title, "purpose": str(
                record.get("description") or "").strip() or graph["blueprint"].get("purpose", "")}
    # Each agent's requests per call (a browser role's own bound).
    from harness.subscription import request_bounds

    request_bounds.annotate(graph, config)
    graph["title"] = title
    return 200, graph
