# harness/workflow/builtin_workflows.py
# Purpose: Haskap's own workflows made agent by agent (Design a CAD part): their records, whether this computer can run them, and their lines for the Task Planner.
# Used by: harness.agents.spec (custom_set, recommendation_from), harness.ui.server (setup),
#   harness.workflow.custom_workflows (to_parameters), harness.workflow.composed (name_of),
#   harness.workflow.v4 (snapshot_problems), harness.ui.plan_view (workflow_words),
#   tests/planning/test_cad_agents.py.
#
# A built-in composed workflow is an ordinary workflow body in the custom workflow format
# (harness.workflow.custom_workflows: stages of type "agent"), shipped in
# harness/catalog/workflows/<id>.json with the host programs it needs. It runs exactly as a
# person's own workflow of the same steps does: custom_workflows.validate, then
# custom_workflows.to_parameters, on the loop engine. Nothing here runs anything or grants
# anything; Haskap's own steps (the CAD check, the final checks, approval) are the compiler's
# and the engine's, never the record's. Its host programs are part of every installation
# (./setup.sh installs the CAD tools); when one is missing or broken
# the workflow is listed with that and refused before Start.

from __future__ import annotations

import json
from pathlib import Path

FORMAT = "haskap-builtin-workflow"
DIR = Path(__file__).resolve().parent.parent / "catalog" / "workflows"

_CACHE: dict[str, dict] | None = None


# Returns: Every built-in composed workflow by id: {"id", "version", "name", "description",
#   "needs", "body"} as shipped; a file that cannot be read, or is not of FORMAT, is left out
#   (tests/planning/test_cad_agents.py reads every one).
def listing() -> dict[str, dict]:
    global _CACHE
    if _CACHE is None:
        got: dict[str, dict] = {}
        for f in sorted(DIR.glob("*.json")):
            try:
                doc = json.loads(f.read_text())
            except (OSError, ValueError):
                continue
            if isinstance(doc, dict) and doc.get("format") == FORMAT and doc.get("id") == f.stem \
                    and isinstance(doc.get("body"), dict):
                got[f.stem] = {"id": f.stem, "version": doc.get("version"),
                               "name": str(doc.get("name") or f.stem),
                               "description": str(doc.get("description") or ""),
                               "needs": [str(n) for n in doc.get("needs") or []],
                               "body": doc["body"]}
        _CACHE = got
    return _CACHE


# Returns: The built-in composed workflow wid, or None.
def get(wid: str) -> dict | None:
    return listing().get(wid) if isinstance(wid, str) else None


# Returns: The built-in composed workflow a run's parameters were made from: the one
#   parameters.custom_workflow names with "builtin": true, as this build has it; None for any
#   other parameters (a person's own workflow, the Task Planner's own steps, a stack).
def of(params) -> dict | None:
    cw = params.get("custom_workflow") if isinstance(params, dict) else None
    if not isinstance(cw, dict) or cw.get("builtin") is not True:
        return None
    return get(cw.get("id"))


# Returns: Whether this computer has what wid needs: {"ok": bool, "why": "" or the missing
#   component's MISSING sentence}. The CAD tools (harness.cad.runtime) by their preflight,
#   without starting them.
def availability(wid: str) -> dict:
    w = get(wid)
    if w is None:
        return {"ok": False, "why": f"Haskap has no workflow {wid}."}
    for need in w["needs"]:
        if need != "cad":
            continue
        from harness.cad import runtime

        try:
            state = runtime.preflight(probe=False)["state"]
        except Exception:  # noqa: BLE001 - unreadable tools are missing tools
            state = "broken"
        if state != "ready":
            return {"ok": False, "why": runtime.MISSING}
    return {"ok": True, "why": ""}


# Returns: One line per built-in composed workflow for the Task Planner's WORKFLOWS section:
#   '<id> "<name>": <description> Steps: <agent> (<does>), ... [Not on this computer: <why>]'.
#   available is availability() of each (the host's, handed to a turn that cannot check).
def planner_lines(available: dict[str, dict] | None = None) -> list[str]:
    out = []
    for wid, w in listing().items():
        steps = []
        for s in w["body"].get("stages") or []:
            if isinstance(s, dict) and s.get("type") == "agent":
                steps.append(f"{s.get('label') or s.get('agent')} ({s.get('do', 'work')})")
        av = (available or {}).get(wid) or availability(wid)
        text = f'{wid} "{w["name"]}": {w["description"]} Steps: {", ".join(steps)}.'
        if not av.get("ok"):
            text += f" Not on this computer: {av.get('why')}"
        out.append(text)
    return out
