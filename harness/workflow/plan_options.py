# harness/workflow/plan_options.py
# Purpose: Builds the validated plan choices Haskap recommendation carries.
# Used by: tests/planning/test_plan_options.py only (its one caller, the earlier planner, was deleted).
#
# The planner proposes structure only. This module resolves no stacks itself: the caller passes
# every setup through spec.recommendation_from first. Here those resolved plans are deduplicated,
# estimated with the workflow's ordinary request model, and compared deterministically.

from __future__ import annotations

import json

# Three keeps the choice readable and bounds estimation work for one planner answer.
MAX_PLAN_OPTIONS = 3

DEFAULT_TITLE = "Recommended plan"
DEFAULT_WHEN = "Choose this unless another option's trade-offs fit the task better."
RECOMMENDED_REASON = "Recommended by Haskap; it remains the fallback choice."

# Resolved fields that change what runs or the limits it runs with. Explanations, verification
# prose and repair notes are deliberately not identities: different wording is not another plan.
_MATERIAL = (
    "stack", "custom_workflow", "composed", "builders", "delegation", "variants", "hierarchy",
    "rounds", "allowance_usd", "continuation", "search_required", "search", "request_limit",
    "requirements",
)


# Returns: primary with an "options" comparison and its one-line "recommendation_reason".
# candidates are {"title", "when", "plan"} rows whose plans were already resolved by
# recommendation_from. At most MAX_PLAN_OPTIONS entries, including primary, are returned.
def build(primary: dict, candidates: list[dict], config) -> dict:
    entries = [_entry(DEFAULT_TITLE, DEFAULT_WHEN, primary, primary, config, recommended=True)]
    identities = {_identity(primary)}
    for candidate in candidates:
        plan = candidate["plan"]
        identity = _identity(plan)
        if identity in identities:
            if identity == _identity(primary):
                entries[0]["title"] = _words(candidate.get("title"), DEFAULT_TITLE, 80)
                entries[0]["when"] = _words(candidate.get("when"), DEFAULT_WHEN, 240)
            continue
        if len(entries) >= MAX_PLAN_OPTIONS:
            continue
        entries.append(_entry(candidate.get("title"), candidate.get("when"), plan, primary,
                              config))
        identities.add(identity)
    return {**primary, "options": entries, "recommendation_reason": RECOMMENDED_REASON}


# Returns: A stable identity of a resolved plan's material stack and parameters.
def _identity(plan: dict) -> str:
    material = {k: plan.get(k) for k in _MATERIAL if k in plan}
    if isinstance(material.get("custom_workflow"), dict):
        material["custom_workflow"] = {k: v for k, v in material["custom_workflow"].items()
                                       if k in ("id", "version")}
    if isinstance(material.get("composed"), dict):
        material["composed"] = {k: v for k, v in material["composed"].items() if k != "name"}
    if isinstance(material.get("hierarchy"), dict):
        hierarchy = material["hierarchy"]
        material["hierarchy"] = {
            "limits": hierarchy.get("limits") or {},
            "leads": [{k: row.get(k) for k in ("role", "lead", "children")}
                      for row in hierarchy.get("leads") or [] if isinstance(row, dict)],
        }
    if isinstance(material.get("search"), dict):
        material["search"] = {k: v for k, v in material["search"].items() if k != "why"}
    return json.dumps(material, sort_keys=True, separators=(",", ":"), default=str)


# Returns: One option entry with its estimate, affordability and deterministic give-ups.
def _entry(title, when, plan: dict, primary: dict, config, *, recommended: bool = False) -> dict:
    expected, worst = _estimate(plan, config)
    cap = plan.get("request_limit")
    explicit = isinstance(cap, int) and not isinstance(cap, bool) and cap > 0
    affordable = not (explicit and expected is not None and cap < expected)
    reason = ""
    if not affordable:
        reason = (f"The requested {cap}-request cap is below this option's {expected} expected "
                  "requests.")
    elif recommended:
        reason = RECOMMENDED_REASON
    return {
        "title": _words(title, DEFAULT_TITLE, 80),
        "when": _words(when, DEFAULT_WHEN, 240),
        "recommended": recommended,
        "plan": plan,
        "estimate": {"expected_requests": expected, "worst_case": worst},
        "giveups": _giveups(primary, plan) if not recommended else [],
        "affordable": affordable,
        "reason": reason,
        "time_estimated": False,
    }


# Returns: Text as one whitespace-normalised line, or fallback, at most limit characters.
def _words(value, fallback: str, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit] or fallback


# Returns: (expected requests, worst-case requests), either None when unavailable. No duration
# is estimated: the request model has no evidence for one.
def _estimate(plan: dict, config) -> tuple[int | None, int | None]:
    from harness.workflow import estimate

    params = None
    try:
        params = parameters_for(plan, config)
        expected = estimate.expected_requests(params)["requests"]
    except Exception:  # noqa: BLE001 - an unknown estimate stays unknown
        expected = None
    try:
        worst = estimate.worst_case(params, config) if params is not None else None
    except Exception:  # noqa: BLE001 - an unknown bound stays unknown
        worst = None
    return expected, worst


# Returns: Version-4 parameters for a resolved recommendation, using the same builders as the
# setup path for ordinary, saved custom and agent-step workflows. Only fields affecting the
# request estimate need to be copied from the recommendation afterwards.
def parameters_for(plan: dict, config) -> dict:
    from harness.workflow import custom_workflows, v4

    params = None
    own = plan.get("custom_workflow") or {}
    comp = plan.get("composed") or {}
    if own.get("id"):
        record = custom_workflows.get(str(own["id"]))
        if record is not None:
            params = custom_workflows.to_parameters(record, config)
    elif comp.get("stages"):
        body = {"name": str(comp.get("name") or "Steps"),
                "stages": list(comp.get("stages") or []),
                "settings": dict(comp.get("settings") or {})}
        params = custom_workflows.to_parameters(body, config, checked=True,
                                                builtin=str(comp.get("id") or ""))
    if params is None:
        hierarchy = plan.get("hierarchy") or {}
        delegation = {**v4.DELEGATION_DEFAULT, **dict(hierarchy.get("limits") or {}),
                      "enabled": bool(plan.get("delegation"))}
        params = v4.build_parameters(
            config, list(plan.get("stack") or []), builders=int(plan.get("builders") or 0),
            variants=dict(plan.get("variants") or {}), delegation=delegation,
            children={str(row["role"]): list(row.get("children") or [])
                      for row in hierarchy.get("leads") or [] if isinstance(row, dict)})
    if plan.get("rounds") and "max_rounds" in params:
        params["max_rounds"] = int(plan["rounds"])
    if plan.get("allowance_usd"):
        params["run_usd"] = float(plan["allowance_usd"])
    params["on_chain_exhausted"] = "save_and_resume" if plan.get("continuation") == "wait" else "pause"
    for key in ("requirements", "search_required", "request_limit"):
        if key in plan:
            params[key] = plan[key]
    return params


# Returns: What choice gives up relative to the recommended plan, computed only from resolved
# builders, review presence, rounds and workflows. Planner prose is never consulted.
def _giveups(primary: dict, choice: dict) -> list[str]:
    out: list[str] = []
    builders_a, builders_b = int(primary.get("builders") or 0), int(choice.get("builders") or 0)
    if builders_b < builders_a:
        n = builders_a - builders_b
        out.append(f"{n} fewer builder{'s' if n != 1 else ''}")
    a, b = list(primary.get("stack") or []), list(choice.get("stack") or [])
    if "independent-review" in a and "independent-review" not in b:
        out.append("independent review")
    rounds_a, rounds_b = int(primary.get("rounds") or 1), int(choice.get("rounds") or 1)
    if rounds_b < rounds_a:
        n = rounds_a - rounds_b
        out.append(f"{n} fewer revision round{'s' if n != 1 else ''}")
    removed = [x for x in a if x != "independent-review" and x not in b]
    out.extend(f"the {_workflow_name(x)} workflow" for x in removed)
    if not removed and _workflow_identity(primary) != _workflow_identity(choice):
        out.append("the recommended workflow order" if a != b else "the recommended workflow")
    return out


# Returns: The resolved workflow identity, including saved or agent-step definitions beside a
# stack that would otherwise look identical.
def _workflow_identity(plan: dict) -> tuple:
    return (tuple(plan.get("stack") or []), plan.get("custom_workflow"), plan.get("composed"))


# Returns: A workflow's catalogue name, or its id when it has none.
def _workflow_name(workflow: str) -> str:
    from harness.workflow import blueprints

    try:
        return blueprints.blueprint(workflow).name or workflow
    except Exception:  # noqa: BLE001 - a resolved custom id can name itself
        return workflow
